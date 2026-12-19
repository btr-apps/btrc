"""The build's units of work.

Each unit takes a dict of plain data and returns bytes, so it can run on any thread or in a
subinterpreter, and its result can be kept under the hash of its inputs.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from .checker import CheckError, FunctionChecker
from .language import Language
from .lexer import LexError, TokenKind, Tokens, lex, line_and_column
from .parser import BodyParser, Declaration, DeclarationParser, ParseError

_languages: dict[tuple[str, str], Language] = {}


def language(job: dict) -> Language:
    """The language, loaded once per interpreter and kept."""
    cache_key = (job["language"], job["identity"])
    if cache_key not in _languages:
        _languages[cache_key] = Language.load(Path(job["language"]))
    return _languages[cache_key]


def parse_file(job: dict) -> bytes:
    """Reads one file's declarations, skipping bodies, so it never needs another file. For each
    function it keeps the source text, a hash of its tokens and the names the body mentions."""
    source, words = job["source"], language(job)
    tokens = None
    try:
        tokens = lex(source, words.symbols)
        file = DeclarationParser(tokens).file()
    except (LexError, ParseError) as error:
        offset = error.offset if isinstance(error, LexError) else tokens.starts[error.token]
        return encode({"diagnostics": [[*line_and_column(source, offset), "E0001", str(error)]]})
    declarations, diagnostics = [], []
    for declaration in file.declarations:
        entry = {"name": declaration.name, "kind": declaration.kind, "visibility": declaration.visibility,
                 "annotations": [annotation.name for annotation in declaration.annotations],
                 "signature": declaration.signature(), "data": declaration.data()}
        if declaration.body is not None:
            if job["btrd"]:
                line, column = line_and_column(source, tokens.starts[declaration.body[0]])
                diagnostics.append([line, column, "E0002", "btrd files hold declarations, so a function here "
                                                           "can't have a body"])
                continue
            start, end = tokens.starts[declaration.first], tokens.ends[declaration.last]
            entry["text"] = source[start:end]
            entry["line"], entry["column"] = line_and_column(source, start)
            # Comments and spacing aren't tokens, so changing them leaves this hash and the check alone.
            words_of_function = "\n".join(tokens.text(index) for index in range(declaration.first, declaration.last + 1))
            entry["tokens"] = hashlib.sha256(words_of_function.encode()).hexdigest()
            entry["mentions"] = mentions(tokens, declaration.body, words.words | set(words.types))
        declarations.append(entry)
    imports = [[name, *line_and_column(source, tokens.starts[token])] for name, token in file.imports]
    # What another module's checks can read from this one: every declaration, without bodies.
    interface = hashlib.sha256(encode([entry["data"] for entry in declarations])).hexdigest()
    return encode({"imports": imports, "declarations": declarations, "diagnostics": diagnostics,
                   "interface": interface})


def mentions(tokens: Tokens, body: tuple[int, int], reserved: set[str]) -> list[str]:
    """Every name a body uses that could resolve outside it: where the build starts when it gathers
    the declarations a check may read. Names after a dot belong to whatever is before the dot."""
    found = set()
    for index in range(body[0] + 1, body[1]):
        if tokens.kind(index) == TokenKind.Name and tokens.text(index - 1) != ".":
            found.add(tokens.text(index))
    return sorted(found - reserved)


def check_function(job: dict) -> bytes:
    """Type checks one function and writes its C. It sees the declarations the build resolved for
    the names it might look up, and nothing else, and reports the names it did look up. Diagnostics
    point at tokens, not lines, so the result holds for any spacing of the same tokens."""
    text, words = job["text"], language(job)
    tokens = lex(text, words.symbols)
    checker = None
    try:
        function = DeclarationParser(tokens).declaration()
        body = BodyParser(tokens, words, function.body[0])
        body.block()
        names = {name: [(module, Declaration.load(data)) for module, data in entries]
                 for name, entries in job["names"].items()}
        checker = FunctionChecker(words, tokens, body.tree, function, job["module"], names)
        prototype, definition = checker.check()
    except (ParseError, CheckError) as error:
        reads = sorted(checker.reads) if checker else []
        return encode({"diagnostics": [[error.token, getattr(error, "code", "E0001"), str(error)]], "reads": reads})
    return encode({"prototype": prototype, "definition": definition, "needs": sorted(checker.needs),
                   "includes": sorted(checker.includes), "result": function.result,
                   "parameters": len(function.parameters), "diagnostics": [], "reads": sorted(checker.reads)})


def where(job: dict, text: str, token: int) -> tuple[int, int]:
    """The line and column of a token in a function's text."""
    return line_and_column(text, lex(text, language(job).symbols).starts[token])


def compile_c(job: dict) -> bytes:
    """Runs the C compiler on one module's C, read from standard input, and returns the object file."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        output = Path(directory) / "module.o"
        command = [job["cc"], *job["flags"], "-x", "c", "-", "-c", "-o", str(output)]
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


def encode(data: dict | list) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
