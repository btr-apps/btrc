"""The tables of a binding that speak of C types: whose objects a class holds, and which of their values are errors."""

from __future__ import annotations

import re

from . import bind_rules as br
from .bind_handles import spec_ok
from .bind_rec import is_id
from .bind_report import OV_VALUES, check_bind
from .bind_valrec import rec_tag_aliases
from .conventions import Convention, RawTypeRef, RawUnit, Surface

RECORD_KINDS = frozenset({"aggregate", "union_agg", "ptr_union"})
RESOURCE_KEYS = {"types": list, "prefixes": list, "ownership": str, "retain": str, "release": str, "closes": bool,
                 "nullable": bool, "send": bool, "memory": str}
OWNERSHIP = {"unique": "unique", "counted": "rc", "borrowed": "borrowed"}


def wrong_tables(entry: dict) -> str | None:
    """What is wrong in `resources`, `errors` and `infallible`, the tables of an entry that speak of C types."""
    for table in ("resources", "errors"):
        if not isinstance(entry.get(table, {}), dict):
            return f"binding field '{table}' must be a table"
    for ctype, check in entry.get("errors", {}).items():
        if check not in OV_VALUES["status"]:
            return f"errors of '{ctype}' has unknown value '{check}'"
    if not isinstance(names := entry.get("infallible", []), list) or not all(isinstance(each, str) for each in names):
        return "binding field 'infallible' must be a list of strings"
    for name, spec in entry.get("resources", {}).items():
        if not is_id(name) or not isinstance(spec, dict):
            return f"resource '{name}' must be a table with the name of a class"
        for key, value in spec.items():
            if key not in RESOURCE_KEYS:
                return f"resource '{name}' has unknown field '{key}'"
            if type(value) is not RESOURCE_KEYS[key] or type(value) is list and not all(
                    isinstance(each, str) and each.strip(" *") for each in value):
                return f"resource '{name}' has an invalid '{key}'"
        retain, release, said = spec.get("retain"), spec.get("release"), spec.get("ownership")
        if said not in (None, *OWNERSHIP) or spec.get("memory") not in (None, "readOnly", "readWrite"):
            return f"resource '{name}' has unknown ownership or memory"
        if retain and not release or said and said != _said(spec):
            return (f"resource '{name}': 'release' ends the one owner of a \"unique\" object, a \"counted\" one has "
                    "'retain' and 'release', and a \"borrowed\" one has neither")
    return None


def _said(spec: dict) -> str:
    return "counted" if spec.get("retain") else "unique" if spec.get("release") else spec.get("ownership", "")


def _spellings(written: str, conv: Convention, unit: RawUnit) -> tuple[list[tuple[str, str]], str]:
    """How C writes an object of the type `written`, each with its `struct` or `union`, and the type of a number that
    is one. The name of a record, a class or `void` stands for a pointer to one."""
    words, stars = written.replace("*", " ").split(), written.count("*")
    name, keywords = " ".join(words), conv.syntax_union("struct_kw", "union_kw")
    if words[0] in keywords:
        return [(f"{words[-1]} {'*' * (stars or 1)}", words[0])], ""
    ref = br.resolve_alias(RawTypeRef(name, name), unit, conv, lambda *_: False)
    if stars or ref.pointers or name in conv.syntax_union("objc_id", "objc_sel"):
        return [(f"{name} {'*' * stars}".rstrip(), "")], ""
    if ref.c_tag in keywords or ref.base in conv.syntax_set("void_tok") or (
            ref.base in unit.types and unit.types[ref.base].kind in RECORD_KINDS):
        names, tag = rec_tag_aliases(name, conv, unit)
        return [(f"{each} *", "") for each in names] + ([(f"{tag[1]} *", tag[0])] if tag else []), ""
    if ref.array_len is None and not ref.c_tag and (number := conv.type_maps.get(ref.raw)):
        return [(name, "")], number["to"]
    check_bind(name not in unit.classes and name not in unit.tags,
               f"no header of the binding declares '{written}' as an object, a pointer or a number")
    return [(f"{name} *", conv.first_token("struct_kw") if name in unit.tags else "")], ""


def with_resources(conv: Convention, entry: dict, unit: RawUnit, surf: Surface) -> list[dict[str, str]]:
    """The convention's handles and those of `[native.bindings.resources]`: for each class the C `types` that it holds
    (without them the one of its own name), and which function ends an object. `release` alone is for an object with one
    owner, `retain` and `release` for a counted one, and one that something else ends is `ownership = "borrowed"`. Where
    the table says nothing, it is as the system's convention has it for the first type that it knows. `prefixes` adds
    each type of the convention whose name begins so. With `closes` a program has to close each object itself."""
    def known(raw: str, tag: str) -> dict[str, str]:
        return next((h for h in conv.handles if not h.get("catchAll") and re.match(h["pattern"], raw)
                     and spec_ok(h, raw, tag, conv, unit, surf)), {})

    exact, wide, ends = [], [], ("Ref", " *")
    yes = {True: surf.part("wrapper", "trueBool"), False: surf.part("wrapper", "zeroBool")}
    for name, spec in entry.get("resources", {}).items():
        prefixes = spec.get("prefixes", [])
        found = [_spellings(each, conv, unit) for each in spec.get("types", [] if prefixes else [name])]
        spelled, numbers = [each for part, _ in found for each in part], {number for _, number in found}
        check_bind(len(numbers) > 1, f"resource '{name}' has pointers and numbers, or numbers of several types")
        samples = [*spelled, *((f"{each}X{end}", "") for each in prefixes for end in ends)]
        base = next(filter(None, (known(raw, tag) for raw, tag in samples)), {})
        said = {"ownership": OWNERSHIP[_said(spec)], "retain": spec.get("retain", ""),
                "release": spec.get("release", "")} if _said(spec) else base
        check_bind(not said, f"resource '{name}' needs 'release', the function that ends one, or "
                             "ownership = 'borrowed' if something else ends it")
        rule = {"name": name, "unify": yes[True], "memory": spec.get("memory", ""), "nullable": base.get("nullable", ""),
                "rawType": base.get("rawType") or "".join(numbers) or surf.part("module", "rawPtr"),
                "cType": base.get("cType") or (
                    br.format_c_abi(*spelled[0], conv.first_token("const_tok")) if len(found) == 1 or any(numbers)
                    else surf.part("cb", "cVoidPtr")),
                **{key: said.get(key, "") for key in ("ownership", "retain", "release", "closes")},
                **{key: yes[spec[key]] for key in ("closes", "nullable", "send") if key in spec}}
        const = f"^(?:{re.escape(conv.first_token('const_tok'))}\\s+)?"
        exact += [{**rule, "pattern": f"{const}{re.escape(raw)}$", "recTag": tag or "*",
                   "outRetain": known(raw, tag).get("outRetain", "")} for raw, tag in spelled]
        for prefix in prefixes:
            more = [h for h in conv.handles if any(re.match(h["pattern"], f"{prefix}X{end}") for end in ends)]
            check_bind(not more, f"resource '{name}': the convention '{conv.name}' has no objects whose type begins "
                                 f"with '{prefix}'")
            wide += [{**h, **rule, "pattern": f"^(?={re.escape(prefix)}){h['pattern'].removeprefix('^')}"}
                     for h in more]
    return [*exact, *(h for h in conv.handles if h.get("name")), *wide, *(h for h in conv.handles if not h.get("name"))]
