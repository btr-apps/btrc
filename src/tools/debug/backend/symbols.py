"""Source names for LLDB and offline Linux stack traces."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class MethodSymbol:
    """Disambiguate underscores in native symbols with the enclosing btrc method."""

    owner: str
    name: str
    generic_owner: bool
    generic_method: bool
    first: int
    last: int

    def matches(self, symbol: str) -> bool:
        if not self.generic_owner and not self.generic_method:
            return symbol == f"{self.owner}_{self.name}"
        # TypeIdentity spells simple specializations with underscores, and
        # nested ones with length-prefixed fields. Ignore only type arguments.
        owner = re.escape(self.owner)
        method = re.escape(self.name)
        args = r"[a-zA-Z0-9_]+"
        if self.generic_owner:
            owner = f"btrc_{owner}_{args}"
        if self.generic_method:
            method = f"{method}_{args}"
        if re.fullmatch(f"{owner}_{method}", symbol):
            return True
        owner_hex = self.owner.encode().hex()
        encoded = f"b{len(owner_hex)}_{owner_hex}"
        types = r"k[0-9]+(?:t[0-9]+_[a-z0-9_]+)?"
        if self.generic_method:
            name_hex = self.name.encode().hex()
            field = f"m{len(name_hex)}_{name_hex}"
            return bool(re.fullmatch(f"btrc_ZQm{encoded}{types}{field}{types}", symbol))
        return bool(re.fullmatch(f"btrc_ZQg{encoded}{types}_{method}", symbol))

    @classmethod
    @lru_cache(maxsize=64)
    def _index(cls, source: Path, version: tuple[int, ...]) -> tuple[MethodSymbol, ...]:
        # The adapter can re-exec under LLDB's Python. Loading the compiler
        # lazily keeps native frames usable there even without the front end.
        from src.compiler.python.lexer.lexer import Lexer, LexerError
        from src.compiler.python.parser.parser import ParseError, Parser
        from src.compiler.python.syntax.ast.generated import ClassDecl, MethodDecl
        from src.compiler.python.syntax.tokens import TokenKind

        parse_errors = (LexerError, ParseError)
        lexer = Lexer(source.read_text(encoding="utf-8"), str(source))
        try:
            tokens = lexer.tokenize()
            program = Parser(tokens, lexer.doc_comments).parse()
        except parse_errors:
            return ()
        starts = []
        ends = {}
        for token in tokens:
            if token.type == TokenKind.LBRACE:
                starts.append((token.line, token.col))
            elif token.type == TokenKind.RBRACE and starts:
                ends[starts.pop()] = token.line
        methods = []
        for decl in program.declarations:
            if not isinstance(decl, ClassDecl):
                continue
            for method in decl.members:
                if not isinstance(method, MethodDecl) or method.body is None:
                    continue
                last = ends.get((method.body.line, method.body.col))
                if last is not None:
                    methods.append(
                        cls(
                            decl.name,
                            method.name,
                            bool(decl.generic_params or decl.generic_value_params),
                            bool(method.generic_params or method.generic_value_params),
                            method.line,
                            last,
                        )
                    )
        return tuple(methods)

    @classmethod
    def display(cls, symbol: str, filename: str, line: int) -> str:
        if not filename or not filename.endswith(".btrc") or "_" not in symbol or line < 1:
            return symbol
        path = Path(filename)
        display_errors = (OSError, ValueError, RecursionError, ImportError, SyntaxError)
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * 1024 * 1024:
                return symbol
            methods = cls._index(path, (info.st_ino, info.st_mtime_ns, info.st_size))
        except display_errors:
            return symbol
        names = {f"{m.owner}.{m.name}" for m in methods if m.first <= line <= m.last and m.matches(symbol)}
        return names.pop() if len(names) == 1 else symbol


@dataclass(frozen=True)
class TraceFrame:
    address: int
    symbol: str
    path: str
    line: int
    column: int

    def __str__(self) -> str:
        name = MethodSymbol.display(self.symbol, self.path, self.line)
        location = self.path or "??"
        if self.line:
            location += f":{self.line}"
            if self.column:
                location += f":{self.column}"
        return f"{self.address:#x} {name} at {location}"


class LinuxTrace:
    """Resolve one ELF image's PCs after capture, outside the target process."""

    @staticmethod
    def _run(tool: str, *args: str) -> str:
        result = subprocess.run(
            [tool, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env={**os.environ, "LLVM_SYMBOLIZER_OPTS": ""},
            text=True,
            errors="replace",
            timeout=15,
        )
        if result.returncode:
            raise ValueError(result.stderr.strip() or f"{tool} exited with {result.returncode}")
        return result.stdout

    @staticmethod
    def _llvm(output: str):
        for item in json.loads(output):
            if "Error" in item:
                raise ValueError(str(item["Error"]))
            address = int(item["Address"], 16)
            for row in item.get("Symbol") or [{}]:
                yield TraceFrame(
                    address,
                    row.get("FunctionName") or "??",
                    row.get("FileName") or "",
                    row.get("Line") or 0,
                    row.get("Column") or 0,
                )

    @staticmethod
    def _gnu(output: str):
        lines = iter(output.splitlines())
        address = None
        for name in lines:
            if re.fullmatch(r"0x[0-9a-fA-F]+", name):
                address = int(name, 16)
                continue
            location = next(lines, "")
            match = re.fullmatch(r"(.+):([0-9]+|\?)(?: \(discriminator [0-9]+\))?", location)
            if address is None or not match:
                raise ValueError(f"invalid addr2line result: {location!r}")
            path, line = match.groups()
            yield TraceFrame(address, name, path, 0 if line == "?" else int(line), 0)

    @classmethod
    def resolve(cls, image: Path, pcs: list[int], *, load_bias: int = 0, return_addresses: bool = False):
        if not 1 <= len(pcs) <= 256 or load_bias < 0:
            raise ValueError("expected 1 to 256 addresses and a nonnegative ELF load bias")
        # A saved return address points just past the call instruction.
        addresses = [pc - load_bias - int(return_addresses) for pc in pcs]
        if any(address < 0 or address >= 1 << 64 for address in addresses):
            raise ValueError("address outside this image's unsigned 64-bit range")
        args = [hex(address) for address in addresses]
        executable = str(image.resolve(strict=True))
        llvm = shutil.which("llvm-symbolizer")
        if llvm:
            output = cls._run(llvm, "--output-style=JSON", "--inlines", f"--obj={executable}", *args)
            return list(cls._llvm(output))
        output = cls._run("addr2line", "-a", "-f", "-i", "-e", executable, *args)
        return list(cls._gnu(output))

    @classmethod
    def main(cls) -> None:
        parser = argparse.ArgumentParser(description=cls.__doc__)
        parser.add_argument("image", type=Path)
        parser.add_argument("pc", type=lambda value: int(value, 0), nargs="+")
        parser.add_argument("--load-bias", type=lambda value: int(value, 0), default=0)
        parser.add_argument("--return-addresses", action="store_true")
        args = parser.parse_args()
        try:
            frames = cls.resolve(args.image, args.pc, load_bias=args.load_bias, return_addresses=args.return_addresses)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            parser.error(str(error))
        for frame in frames:
            print(frame)


if __name__ == "__main__":
    LinuxTrace.main()
