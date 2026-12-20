"""The build's units of work for a language read from btrd: parse one file, check one unit.

Each takes a dict of plain data and returns bytes, so it can run on any thread or in a
subinterpreter, and its result can be kept under the hash of what it was given.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import code_generator, loader, lowering, rules, symbol_table
from .lexer import NAME, LexError, lex, place
from .parser import Grammar, ParseError, Parser
from .store import key
from .types import Checker

_languages: dict[tuple[str, str], loader.Language] = {}


def language(job: dict) -> loader.Language:
    """The language with all that is built from it once: its grammar, its shorthands' bodies and
    its target. Loaded once per interpreter and kept."""
    known = job["language"], job["identity"]
    if known not in _languages:
        loaded = loader.load(Path(job["language"]))
        loaded.grammar = Grammar(loaded)
        lowering.prepare(loaded)
        loaded.target = code_generator.target(loaded)
        _languages[known] = loaded
    return _languages[known]


def parse(job: dict) -> bytes:
    """Reads one file into its units, and never needs another file. For each unit it keeps the
    tree, as one text so that the build's saved graph loads fast, a hash of it, what the unit
    shows the others, the names it may need from them, and the token it starts at. Comments and
    spacing aren't tokens, so they change no tree."""
    source, loaded = job["source"], language(job)
    try:
        tokens = lex(source, loaded.symbols)
    except LexError as error:
        return encode({"diagnostics": [[*place(source, error.offset), "E0001", str(error)]]})
    parser = Parser(tokens, loaded.grammar)
    try:
        found = parser.units(loaded.top)
    except ParseError:
        offset = tokens.starts[parser.furthest.token]
        return encode({"diagnostics": [[*place(source, offset), "E0001", str(parser.furthest)]]})
    separator, diagnostics = loaded.target.separator, []
    for index in range(len(tokens.kinds)) if separator in source else []:
        if tokens.kinds[index] == NAME and separator in tokens.text(index):
            diagnostics.append([*place(source, tokens.starts[index]), "E0001", f"a name can't contain `{separator}`"])
    units, imports, counts = [], [], {}
    for base, tree in found:
        feature = loaded.grammar.patterns[tree[1]][0]
        shown = symbol_table.interface(loaded, tree, {"name": None, "takes": []})
        functions, modules = set(), []
        symbol_table.mentions(loaded, tree, functions, modules)
        imports += [[module, *place(source, tokens.starts[base + token])] for module, token in modules]
        label = shown["name"] or feature.label
        counts[label] = counts.get(label, 0) + 1
        text = written(tree)
        units.append({"label": label, "n": counts[label] - 1, "tree": text, "hash": key(text), "interface": shown,
                      "mentions": sorted(functions), "exported": feature.fact("exported") is not None,
                      "entry": feature.fact("entry") is not None, "first": base})
    return encode({"units": units, "imports": imports, "diagnostics": diagnostics})


def check(job: dict) -> bytes:
    """Checks one unit and writes it in the target. It sees the functions the build found for the
    names it may call, and nothing else. An error points at a token of the unit, not at a line, so
    the result holds wherever the unit moves."""
    loaded = language(job)
    checker = Checker(loaded, symbol_table.SymbolTable(job["functions"], job["own"]))
    writer = code_generator.Writer(loaded.target)
    try:
        unit = checker.unit(json.loads(job["tree"]))
        rules.check(checker, unit)
        definition, declare = writer.unit(unit)
    except symbol_table.CheckError as error:
        return encode({"diagnostics": [lowering.located(error)]})
    return encode({"definition": definition, "declare": declare, "includes": sorted(writer.includes),
                   "calls": sorted(writer.calls), "diagnostics": []})


def written(data: dict | list) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def encode(data: dict | list) -> bytes:
    return written(data).encode()
