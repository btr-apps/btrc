"""Formats programs with tools/formatter. That knows no word of the language: it gets the grammar as data, which this
writes into the store, once for each version of the language's files. Only that needs the rest of the engine, so `fmt`
starts without it."""

import functools
import json
import os
from pathlib import Path

from .build import ENGINE, LANGUAGE, sources
from .store import digest, key
from .tools import Refused, ask, store_of, tool

STORE = os.path.expanduser("~/.cache/btrc/store")


class FormatError(RuntimeError):
    """Why a text is no program, with the line and the column. Such a text is never rewritten."""


def syntax(loaded) -> bytes:
    """The grammar of a language, for tools/formatter/Grammar.btrc: the parser's states and the text of each pattern. A
    kind and a state are written as their number."""
    from . import parser
    grammar, kinds = loaded.grammar, {kind: number for number, kind in enumerate(loaded.grammar.prefix)}
    states = [*grammar.prefix.values(), *grammar.infix.values()]
    numbers = {state: number for number, state in enumerate(states)}

    def number(state) -> int:
        if state not in numbers:
            numbers[state] = len(states)
            states.append(state)
        return numbers[state]

    def shape(wanted: tuple) -> list:
        code, *rest = wanted
        if code == parser.CODE:
            return [code, kinds[rest[0]], rest[1]]
        if code == parser.GROUP_EACH:
            return [code, [[kind, shape(each) if kind == parser.ONE else each] for kind, each in rest[0]], rest[1]]
        return [code, shape(rest[0]), *rest[1:]] if code in (parser.EACH, parser.OPTIONAL) else [*wanted]

    expected = parser.Parser(parser.Tokens(""), grammar).expected
    written = [{"literals": {text: number(after) for text, after in state.literals.items()},
                "parameters": [[shape(wanted), number(after), state.guards.get(index)]
                               for index, (wanted, after) in enumerate(state.parameters)],
                "pattern": state.pattern, "precedence": state.precedence, "guess": state.guess,
                "stop_kind": kinds.get(state.stop_kind, -1), "start_kind": kinds.get(state.start_kind, -1),
                "expected": expected(state) if state.literals or state.parameters else ""} for state in states]
    patterns = [{"text": (feature.annotation("irreducible") or feature.annotation("reducible")).text(),
                 "parts": feature.parts, "groups": feature.groups, "absent": absent,
                 "parameters": [[each.name, each.takes == "code"] for each in feature.parameters]}
                for (feature, *_), absent in zip(grammar.patterns, grammar.absent)]
    return json.dumps({"name": loaded.name, "kinds": len(kinds), "tokens": [*parser.EXPECTED.values()],
                       "top": kinds[loaded.top], "value": kinds[parser.VALUE], "argument": kinds["Arguments"],
                       "function": kinds["Function"], "states": written, "patterns": patterns,
                       "symbols": loaded.symbols, "keywords": sorted(loaded.keywords)}).encode()


def keep(store: str, name: str, make) -> str:
    """The path of a grammar in the store, which `make` gives if it isn't there."""
    path = os.path.join(store_of(store), "lang", f"{name}.syntax")
    try:
        os.utime(path)  # so that the store keeps it
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        new = f"{path}.{os.getpid()}"
        Path(new).write_bytes(make())
        os.replace(new, path)
    return path


def command(store: str = STORE, language: str = LANGUAGE) -> list[str]:
    """The program and its grammar, to which `--check`, files and folders are added. This loads the language only if the
    store has no grammar for its files."""
    language = os.path.realpath(language)
    files = sorted((*sources(language, language, (".btrd",)), *sources(ENGINE, ENGINE, (".py",))))
    name = key("syntax", [digest(Path(path).read_bytes()) for path in files])

    def make() -> bytes:
        from . import jobs
        return syntax(jobs.language({"language": language, "identity": "fmt"}))

    return [tool(store, "formatter"), keep(store, name, make)]


@functools.cache
def grammar_of(loaded, store: str) -> str:
    data = syntax(loaded)
    return keep(store, digest(data), lambda: data)


def format_source(source: str, loaded, store: str = STORE) -> str:
    """The formatted text of a program."""
    try:
        return ask(store, "formatter", grammar_of(loaded, store).encode(), source.encode())[0].decode()
    except Refused as error:
        raise FormatError(str(error)) from None
