"""The build's units of work.

Each unit takes a dict of plain data and returns bytes, so it can run in any worker, inline, in a
subinterpreter or in another process, and its result can be kept under the hash of its inputs.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from .checker import CheckError, FunctionChecker
from .language import Language
from .lexer import LexError, TokenKind, Tokens, lex, line_and_column
from .parser import BodyParser, DeclarationParser, ParseError

_languages: dict[tuple[str, str], Language] = {}


def language(job: dict) -> Language:
    """The language each worker loads once and keeps."""
    cache_key = (job["language"], job["identity"])
    if cache_key not in _languages:
        _languages[cache_key] = Language.load(Path(job["language"]))
    return _languages[cache_key]


def parse_file(job: dict) -> bytes:
    """Reads one file's declarations, skipping bodies, so it never needs another file. For each
    function it keeps the source text and the names the body mentions."""
    source, words = job["source"], language(job)
    tokens = None
    try:
        tokens = lex(source, words.symbols)
        file = DeclarationParser(tokens).file()
    except (LexError, ParseError) as error:
        return encode({"diagnostics": [diagnostic(source, error, tokens)]})
    declarations, diagnostics = [], []
    for declaration in file.declarations:
        entry = {"name": declaration.name, "kind": declaration.kind, "visibility": declaration.visibility,
                 "annotations": [annotation.name for annotation in declaration.annotations],
                 "signature": declaration.signature()}
        if declaration.body is not None:
            if job["btrd"]:
                diagnostics.append(diagnostic(source, ParseError(declaration.body[0], "btrd files hold declarations, "
                                                                 "so a function here can't have a body"), tokens))
                continue
            start, end = tokens.starts[declaration.first], tokens.ends[declaration.last]
            entry["text"] = source[start:end]
            entry["line"], entry["column"] = line_and_column(source, start)
            entry["mentions"] = mentions(tokens, declaration.body, words.words | set(words.types))
        declarations.append(entry)
    imports = [[name, *line_and_column(source, tokens.starts[token])] for name, token in file.imports]
    return encode({"imports": imports, "declarations": declarations, "diagnostics": diagnostics})


def mentions(tokens: Tokens, body: tuple[int, int], reserved: set[str]) -> list[str]:
    """Every name a body uses that could resolve outside it. Names after a dot belong to whatever is
    before the dot, so they're left out."""
    found = set()
    for index in range(body[0] + 1, body[1]):
        if tokens.kind(index) == TokenKind.Name and tokens.text(index - 1) != ".":
            found.add(tokens.text(index))
    return sorted(found - reserved)


def check_function(job: dict) -> bytes:
    """Type checks one function and writes its C. It sees the declarations the build resolved for
    each name it mentions, and nothing else."""
    text, words = job["text"], language(job)
    tokens = None
    try:
        tokens = lex(text, words.symbols)
        function = DeclarationParser(tokens).declaration()
        body = BodyParser(tokens, words, function.body[0])
        body.block()
        names = {name: [(module, DeclarationParser(lex(signature, words.symbols)).declaration())
                        for module, signature in entries]
                 for name, entries in job["names"].items()}
        checker = FunctionChecker(words, tokens, body.tree, function, job["module"], names)
        prototype, definition = checker.check()
    except (LexError, ParseError, CheckError) as error:
        return encode({"diagnostics": [diagnostic(text, error, tokens)]})
    return encode({"prototype": prototype, "definition": definition, "needs": sorted(checker.needs),
                   "result": function.result, "parameters": len(function.parameters), "diagnostics": []})


def compile_c(job: dict) -> bytes:
    """Runs the C compiler on one module's C, read from standard input, and returns the object file."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        output = Path(directory) / "module.o"
        command = [job["cc"], *job["flags"], "-I", job["runtime"], "-x", "c", "-", "-c", "-o", str(output)]
        process = subprocess.run(command, input=job["c"], capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise RuntimeError(f"the C compiler rejected {job['module']}:\n{process.stderr}")
        return output.read_bytes()


def link(job: dict) -> bytes:
    """Links the object files into an executable and returns its bytes."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        paths = []
        for index, data in enumerate(job["objects"]):
            paths.append(Path(directory) / f"{index}.o")
            paths[-1].write_bytes(data)
        output = Path(directory) / "program"
        process = subprocess.run([job["cc"], *map(str, paths), "-o", str(output)],
                                 capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise RuntimeError(f"the linker failed:\n{process.stderr}")
        return output.read_bytes()


def diagnostic(source: str, error: Exception, tokens: Tokens | None) -> list:
    """[line, column, code, message], with line and column counted within `source`."""
    if isinstance(error, LexError):
        offset = error.offset
    else:
        offset = tokens.starts[error.token] if tokens is not None else 0
    line, column = line_and_column(source, offset)
    return [line, column, getattr(error, "code", "E0001"), str(error)]


def encode(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
