"""The tables of a binding that speak of C types: whose objects a class holds, and which of their values are errors."""

import re

from . import bind_rules as br
from .bind_handles import spec_ok
from .bind_params import is_id
from .bind_shared import check_bind
from .bind_values import tag_aliases
from .conventions import BoundFunc, Convention, RawTypeRef, RawUnit, Surface

STRUCT_KINDS = frozenset({"aggregate", "union_agg", "ptr_union"})
OWNERSHIP = {"unique": "unique", "counted": "rc", "borrowed": "borrowed"}


def _said(spec: dict) -> str:
    """Who ends an object, by the functions that the table names; "" where it leaves that to the convention."""
    return "counted" if spec.get("retain") else "unique" if spec.get("release") else (
        "borrowed" if spec.get("ownership") == "borrowed" else "")


def _spellings(written: str, conv: Convention, unit: RawUnit, needed: bool = True) -> tuple[list[tuple[str, str]], str]:
    """How C writes an object of the type `written`, each with its `struct` or `union`, and the type of a number that
    is one. The name of a struct, a class or `void` stands for a pointer to one. Of a type that no header declares there
    is nothing, if it isn't `needed`."""
    words, stars = written.replace("*", " ").split(), written.count("*")
    check_bind(not words, f"'{written}' isn't a type of C")
    name, keywords = " ".join(words), conv.syntax_union("struct_kw", "union_kw")
    if conv.reader == "java" and any(re.match(each["pattern"], name) for each in conv.handles):
        return [(name, "")], ""
    if words[0] in keywords:
        return [(f"{words[-1]} {'*' * (stars or 1)}", words[0])], ""
    ref = br.resolve_alias(RawTypeRef(name, name), unit, conv, lambda *_: False)
    if stars or ref.pointers or name in conv.syntax_union("objc_id", "objc_sel"):
        return [(f"{name} {'*' * stars}".rstrip(), "")], ""
    if ref.c_tag in keywords or ref.base in conv.syntax_set("void_tok") or (
            ref.base in unit.types and unit.types[ref.base].kind in STRUCT_KINDS):
        names, tag = tag_aliases(name, conv, unit)
        return [(f"{each} *", "") for each in names] + ([(f"{tag[1]} *", tag[0])] if tag else []), ""
    if ref.array_len is None and not ref.c_tag and (number := conv.type_maps.get(ref.raw)):
        return [(name, "")], number["to"]
    known = name in unit.classes or name in unit.tags
    check_bind(needed and not known,
               f"no header of the binding declares '{written}' as an object, a pointer or a number")
    return [(f"{name} *", conv.first_token("struct_kw") if name in unit.tags else "")] * known, ""


def name_errors(surf: Surface, functions: list[BoundFunc], names: list[str]) -> None:
    """Finds the text of each error whose number is the library's own. It's the first of the functions `names` that the
    failed call has arguments for: the number, and an object that it had itself."""
    known = {fn.sym_key: fn for fn in functions}
    for name in names:
        check_bind(known[name].ret_role != "text", f"'{name}' in 'error-text' gives no text")
    for fn in functions:
        if "own" not in fn.status:
            continue
        had = {p.handle: p.name for p in reversed(fn.params) if p.role == "handle" and p.ownership != "consumed"
               and not p.nullable}
        said = surf.part("wrapper", "ownError")
        for text in (known[name] for name in reversed(names) if name != fn.sym_key):
            given = [had.get(p.handle, "") if p.role == "handle" else surf.part("cb", "castExpr").format(
                type=p.btrc_type, expr="raw_res") * (p.role == "scalar") for p in text.params]
            if all(given):
                call = f"{text.safe_name}({', '.join(given)})"
                said = surf.part("wrapper", "ownErrorOf").format(call=call, other=said)
        fn.status = {**fn.status, "text": said}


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
        check_bind(not is_id(name), f"resource '{name}' can't be the name of a type in btrc")
        check_bind(spec.get("retain") and not spec.get("release") or spec.get("ownership", _said(spec)) != _said(spec),
                   f"resource '{name}': 'release' ends the one owner of a \"unique\" object, a \"counted\" one has "
                   "'retain' and 'release', and a \"borrowed\" one has neither")
        prefixes = spec.get("prefixes", [])
        found = [each for each in (_spellings(each, conv, unit, not spec.get("module")) for each in spec.get(
            "types", [] if prefixes else [name])) if each[0]]
        if not found and not prefixes:
            continue  # another binding has the class, and the headers of this one have none of its objects
        spelled, numbers = [each for part, _ in found for each in part], {number for _, number in found}
        check_bind(len(numbers) > 1, f"resource '{name}' has pointers and numbers, or numbers of several types")
        samples = [*spelled, *((f"{each}X{end}", "") for each in prefixes for end in ends)]
        base = next(filter(None, (known(raw, tag) for raw, tag in samples)), {})
        said = {"ownership": OWNERSHIP[_said(spec)], "retain": spec.get("retain", ""),
                "release": spec.get("release", "")} if _said(spec) else base
        check_bind(not said, f"resource '{name}' needs 'release', the function that ends one, or "
                             "ownership = 'borrowed' if something else ends it")
        rule = {"name": name, "unify": yes[True], "module": spec.get("module", ""), "memory": spec.get("memory", ""),
                "nullable": base.get("nullable", ""),
                "rawType": base.get("rawType") or "".join(numbers) or surf.part("module", "rawPtr"),
                "cType": base.get("cType") or (
                    br.format_c_abi(*spelled[0], conv.first_token("const_tok")) if len(found) == 1 or any(numbers)
                    else surf.part("cb", "cVoidPtr")),
                **{key: said.get(key, "") for key in ("ownership", "retain", "release", "closes")},
                **{key: base[key] for key in ("holds", "elem") if key in base},
                **{key: yes[spec[key]] for key in ("closes", "nullable", "send") if key in spec}}
        const = f"^(?:{re.escape(conv.first_token('const_tok'))}\\s+)?"
        exact += [{**rule, "pattern": f"{const}{re.escape(raw)}$", "keyword": tag or "*" * (conv.reader == "c"),
                   "outRetain": known(raw, tag).get("outRetain", "")} for raw, tag in spelled]
        for prefix in prefixes:
            more = [h for h in conv.handles if any(re.match(h["pattern"], f"{prefix}X{end}") for end in ends)]
            check_bind(not more, f"resource '{name}': the convention '{conv.name}' has no objects whose type begins "
                                 f"with '{prefix}'")
            wide += [{**h, **rule, "pattern": f"^(?={re.escape(prefix)}){h['pattern'].removeprefix('^')}"}
                     for h in more]
    return [*exact, *(h for h in conv.handles if h.get("name")), *wide, *(h for h in conv.handles if not h.get("name"))]
