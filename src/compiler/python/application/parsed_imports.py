"""Parsed free-function imports preceding the root file of a strict summary build."""

from __future__ import annotations

import hashlib
import time

from ..frontend.sources import ResolvedSource
from ..parser.parser import Parser
from ..syntax.ast.binary import AstBinaryReader, AstBinaryWriter
from ..syntax.ast.generated import FunctionDecl, ImportDecl, Program, TypedefDecl
from ..syntax.ast.interface_file import VERSION as AST_VERSION
from ..syntax.ast.interface_file import InterfaceFile
from ..syntax.tokens import TokenKind
from .modules import ModuleUnitCompiler, ModuleUnitStore, ProgramInterface


class ParsedImports:
    """Reuse a verified top-level prefix before stamping files and checking visibility."""

    INPUT = "parsed-imports-input-v1"
    FILE = "parsed-imports-file-v1"
    MAX_FILE = 1 << 20

    def __init__(self, source: ResolvedSource, store: ModuleUnitStore, input_path: str | None):
        self.source = source
        self.store = store
        self.input_path = input_path
        self.reused = 0
        self.reuse_seconds = 0.0
        self.key = ""
        self.pending = b""

    def _boundary(self, parser: Parser) -> int:
        source = self.source
        positions = source.source_positions
        end = len(positions)
        while end and positions[end - 1][0] == source.root_source_path:
            end -= 1
        if not 0 < end < len(positions) or end > 4096:
            return 0
        index = 0
        tokens = parser.tokens
        while index <= 4096 and index < len(tokens) and tokens[index].line <= end:
            index += 1
        if not 0 < index <= 4096 or index >= len(tokens) - 1 or tokens[index - 1].type != TokenKind.RBRACE:
            return 0
        # A declaration cannot continue after a top-level function's closing
        # brace. A previous complete parse must have reached this exact cut.
        lines = source.user_source.split("\n", end)
        if len(lines) != end + 1:
            return 0
        digest = hashlib.sha256()
        size = 0
        for i in range(end):
            file, line = positions[i]
            text = lines[i]
            size += len(file.encode("utf-8", "surrogatepass")) + len(text.encode("utf-8", "surrogatepass"))
            if size > 262144:
                return 0
            ModuleUnitCompiler._append_source_line(digest, file, line, text)
        self.key = ProgramInterface.cache_key(
            f"{self.INPUT};ast={AST_VERSION}", source.root_source_path, digest.hexdigest()
        )
        return index

    @staticmethod
    def _supported(program: Program) -> bool:
        if not program.declarations or program.doc_comments or not isinstance(program.declarations[-1], FunctionDecl):
            return False
        for item in program.declarations:
            if isinstance(item, (ImportDecl, TypedefDecl)):
                continue
            if (
                not isinstance(item, FunctionDecl)
                or item.body is None
                or item.gpu is not None
                or item.dsp_mode
                or item.decorators
            ):
                return False
        return True

    def _load(self) -> Program | None:
        digest = ProgramInterface.cached_input(self.store, self.key, self.INPUT, self.input_path)
        if digest is None:
            return None
        data = ProgramInterface.load_binary(self.store, self.FILE, self.key, digest, self.MAX_FILE, self.input_path)
        version, sections = InterfaceFile.sections(data, b"BTRP")
        if version != AST_VERSION or len(sections) != 4 or sections[0] != self.key.encode("ascii"):
            return None
        reader = AstBinaryReader(*sections[1:], strict_text=True)
        prefix = reader.decode()
        if not reader.at_end(positions=True) or not isinstance(prefix, Program) or not self._supported(prefix):
            return None
        return prefix

    def parse(self, parser: Parser) -> Program:
        started = time.perf_counter()
        boundary = self._boundary(parser)
        if not boundary:
            return parser.parse()
        try:
            prefix = self._load()
        except ValueError, OSError, RecursionError, OverflowError:
            prefix = None
        if prefix is not None:
            self.reuse_seconds = time.perf_counter() - started
            parser.pos = boundary
            tail = parser.parse()
            self.reused = len(prefix.declarations)
            tail.declarations[:0] = prefix.declarations
            return tail
        # Generic argument parsing may insert synthetic tokens. Match the
        # original token object, not its index in the mutated list.
        parser.import_boundary = parser.tokens[boundary]
        program = parser.parse()
        if parser.import_count:
            prefix = Program(declarations=program.declarations[: parser.import_count])
            if self._supported(prefix):
                try:
                    writer = AstBinaryWriter()
                    writer.encode(prefix)
                    sections = (
                        self.key.encode("ascii"),
                        writer.string_table(),
                        bytes(writer.nodes),
                        bytes(writer.positions),
                    )
                    data = InterfaceFile.container(b"BTRP", AST_VERSION, sections)
                    if len(data) <= self.MAX_FILE:
                        self.pending = data
                except ValueError, RecursionError, OverflowError:
                    return program
        return program

    def publish(self, remaining: int) -> None:
        if self.pending and len(self.pending) <= remaining:
            digest = ProgramInterface.store_binary(self.store, self.FILE, self.key, self.pending, self.input_path)
            binding = ProgramInterface.input_receipt(self.key, digest)
            self.store.store_module_unit(self.key, self.INPUT, binding, self.input_path)
