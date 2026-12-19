"""The build's units of work that run in Python: parse a file, check a function. The ones that
run the C toolchain are in toolchain.py.

Each unit takes a dict of plain data and returns bytes, so it can run on any thread or in a
subinterpreter, and its result can be kept under the hash of its inputs.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .old import objects
from .old.checker import CheckError, FunctionChecker
from .old.language import Language
from .old.lexer import LexError, TokenKind, Tokens, lex, line_and_column
from .old.parser import BodyParser, Declaration, DeclarationParser, ParseError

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
        if declaration.kind == "class":  # where its own check reports errors in it
            entry["line"], entry["column"] = line_and_column(source, tokens.starts[declaration.first])
            entry["places"] = [list(line_and_column(source, tokens.starts[member.first]))
                               for member in declaration.members]
        bodies = [(declaration, None)] if declaration.body is not None else []
        bodies += [(member, declaration.name) for member in declaration.members if member.body is not None]
        members, keep = [], True
        for function, owner in bodies:
            if job["btrd"]:
                line, column = line_and_column(source, tokens.starts[function.body[0]])
                diagnostics.append([line, column, "E0002", "btrd files hold declarations, so a function here "
                                                           "can't have a body"])
                keep = keep and owner is not None
                continue
            # A method, constructor or destructor is checked on its own, as `Class.name`.
            unit = entry if owner is None else {"name": f"{owner}.{function.name}", "kind": function.kind,
                                                "owner": owner, "data": function.data()}
            start, end = tokens.starts[function.first], tokens.ends[function.last]
            unit["text"] = source[start:end]
            unit["line"], unit["column"] = line_and_column(source, start)
            # Comments and spacing aren't tokens, so changing them leaves this hash and the check alone.
            words_of_function = "\n".join(tokens.text(index) for index in range(function.first, function.last + 1))
            unit["tokens"] = hashlib.sha256(words_of_function.encode()).hexdigest()
            found = mentions(tokens, function.body, words.words | set(words.types))
            unit["mentions"] = found if owner is None else sorted({*found, owner})
            if owner is not None:
                members.append(unit)
        if keep:
            declarations.append(entry)
        declarations += members
    imports = [[name, *line_and_column(source, tokens.starts[token])] for name, token in file.imports]
    # What another module's checks can read from this one: every declaration, without bodies.
    interface = hashlib.sha256(encode([entry["data"] for entry in declarations if "owner" not in entry])).hexdigest()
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
        function = DeclarationParser(tokens, owner=job.get("owner")).declaration()
        body = BodyParser(tokens, words, function.body[0])
        body.block()
        names = {name: [(module, Declaration.load(data)) for module, data in entries]
                 for name, entries in job["names"].items()}
        classes = {name: (found[0], Declaration.load(found[1])) for name, found in job["classes"].items() if found}
        checker = FunctionChecker(words, tokens, body.tree, function, job["module"], names, job.get("bindings"),
                                  classes, job["owner"], job["package"])
        prototype, definition = checker.check()
    except (ParseError, CheckError) as error:
        reads = sorted(checker.reads) if checker else []
        return encode({"diagnostics": [[error.token, getattr(error, "code", "E0001"), str(error)]], "reads": reads})
    return encode({"prototype": prototype, "definition": definition, "needs": sorted(checker.needs),
                   "includes": sorted(checker.includes), "typedefs": sorted(checker.typedefs),
                   "structures": sorted(checker.structures), "result": function.result,
                   "parameters": len(function.parameters), "diagnostics": [], "reads": sorted(checker.reads),
                   "requests": sorted([*request[:3], list(request[3])] for request in checker.requests)})


def check_class(job: dict) -> bytes:
    """A class's own C, written from its declaration alone, and the errors in the declaration."""
    writer = objects.Writer(language(job))
    return encode(writer.check(job["module"], Declaration.load(job["data"])))


def where(job: dict, text: str, token: int) -> tuple[int, int]:
    """The line and column of a token in a function's text."""
    return line_and_column(text, lex(text, language(job).symbols).starts[token])


def encode(data: dict | list) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
