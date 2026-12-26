"""The text of a binding's module, which tools/binder writes with the templates of `spec/language/bindings.btrd`."""

import json
import re
from dataclasses import asdict

from .bind_headers import ask
from .bind_rules import format_c_abi, format_declared
from .bind_shared import listed
from .conventions import ClassifiedModule, Convention, RawFunc, RawUnit, Surface


def _facts(fn: RawFunc, const: str) -> dict:
    """What the tool has to know of a function of the headers."""
    types = [each.type for each in fn.params]
    return {"result": fn.result.raw, "symbol": fn.symbol, "types": [each.raw for each in types],
            "tagged": [format_c_abi(each.raw, each.c_tag, const) for each in types],
            "declared": [format_declared(each, const) for each in types]}


def emit_module(surf: Surface, conv: Convention, mod: ClassifiedModule, unit: RawUnit,
                extra_blocks: list[str] = ()) -> str:
    module, blocks = asdict(mod), [*extra_blocks]
    module["enums"] = [[name, kind, [[each, str(value)] for each, value in all]] for name, kind, all in mod.enums]
    named = {*re.findall(r"\w+", json.dumps([module, blocks], default=sorted)), *(
        fn.sym_key for fn in [*mod.functions, *(fn for _, of in mod.tables for fn in of)])}
    given = {
        "module": module, "blocks": blocks, "declared": unit.declared, "surfaces": surf.templates,
        "headers": [] if unit.declared or mod.reader != "c" else [
            each for each in mod.headers if tuple(each) not in unit.objc_headers],
        "functions": {name: _facts(unit.functions[name], conv.first_token("const_tok"))
                      for name in sorted(named & unit.functions.keys())},
        "processors": sorted(conv.syntax_union("processors") & conv.syntax_union("predefined"), reverse=True),
        "preludes": {name: rule["role"] for rule in conv.rules_of("runtime_prelude")
                     for name in listed(rule, "symbols")},
        "structs": [each["to"] for each in conv.type_maps.values() if each.get("value")], "reader": conv.reader,
        "object": conv.first_token("objc_id"), "selector": conv.first_token("objc_sel"),
        "highest": {name: str(high) for name, (_, high) in surf.ranges.items()}, "floats": surf.floats}
    [text] = ask(conv, "binder", json.dumps(given, default=sorted).encode())
    return text.decode()


def made_by_tool(surf: Surface, conv: Convention, job: dict, unit: RawUnit) -> dict:
    """The module of a binding whose files another reader has read: tools/binder decides on it and writes it."""
    language = {
        "surfaces": surf.templates, "ranges": {name: [str(each) for each in both] for name, both in surf.ranges.items()},
        "highest": {name: str(high) for name, (_, high) in surf.ranges.items()}, "floats": surf.floats,
        "scalars": surf.scalars, "names": surf.names, "layouts": {
            name: [str(each) for each in both] for name, both in surf.layouts.items()}}
    head, text = ask(conv, "binder", json.dumps({
        "module": job["module"], "symbols": job["symbols"], "overrides": job["overrides"], "entry": job["extras"],
        "load": job.get("load", []), "headers": [[name, is_sdk] for name, is_sdk, _ in job["files"]],
        "language": language, "convention": {
            "name": conv.name, "reader": conv.reader, "syntax": conv.syntax, "types": conv.type_maps,
            "handles": conv.handles, "rules": conv.rules, "system": conv.system}}, default=sorted).encode(),
        *(rows.text for rows in (unit.functions, unit.types, unit.tags, unit.consts)))
    return {**json.loads(head), "classes": {}, "source": text.decode()}
