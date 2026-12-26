"""What the C compiler has to agree with in a binding: the functions, numbers and constants as the binder read them."""

from functools import partial

from .bind_const import c_number
from .bind_shared import c_base_type, check_bind, check_lit, whole
from .bind_rules import enum_type, format_c_abi, format_declared, resolve_alias
from .conventions import ANON_TAG, ClassifiedModule, Convention, RawParam, RawTypeRef, RawUnit, Surface


PAIRED = ("buffer", "text", "utf16", "inout_buffer", "handle")  # the roles that have a length beside them


def _checked_type(conv: Convention, unit: RawUnit, ref: RawTypeRef) -> str:
    """Use the number type that the binder saw. Checking a typedef against itself misses a change in the C file."""
    if ref.base in unit.types and not (ref.c_tag or ref.fn_ptr or ref.dims or ref.mid_const):
        found = resolve_alias(ref, unit, conv, lambda *_: False)
        if found.base in conv.type_maps and found.pointers == ref.pointers and not (
                found.c_tag or found.fn_ptr or found.dims):
            ref = found
    return format_declared(ref, conv.first_token("const_tok"))


def _functions(surf: Surface, conv: Convention, unit: RawUnit, symbols: set[str]) -> list[str]:
    part, blocks = partial(surf.part, "module"), []
    for symbol in sorted(symbols & unit.functions.keys()):
        fn = unit.functions[symbol]
        types = [_checked_type(conv, unit, each.type) for each in fn.params]
        types += [conv.first_token("varargs")] if fn.variadic else []
        check_bind(any(each.type.base.startswith(ANON_TAG) for each in (RawParam("", fn.result), *fn.params)),
                   f"'{symbol}' has a type without a name, which no other C file can write")
        blocks.append(part("functionCheck").format(
            symbol=symbol, c_result=check_lit(_checked_type(conv, unit, fn.result), "abi"),
            c_types=check_lit(", ".join(types), "abi") or part("rawVoid")))
    return blocks


def in_c(conv: Convention, unit: RawUnit, ref: RawTypeRef, blocks: dict[str, str], part) -> str:
    """The C for a type of an Objective-C header, which the C file can't include. `blocks` get the structs it needs."""
    known = (unit.tags if ref.c_tag else unit.types).get(ref.base)
    if ref.pointers or ref.fn_ptr is not None:
        return conv.syntax["any_pointer"][0]
    if known is None or ref.base not in unit.objc_types:
        return format_c_abi(ref.base, ref.c_tag, "")
    if known.kind == "type_alias":
        return in_c(conv, unit, known.target, blocks, part)
    if known.kind == "choice_set":
        under = enum_type(known, conv)
        return in_c(conv, unit, RawTypeRef(under, under), blocks, part)
    name = format_c_abi(ref.base, ref.c_tag, "")
    check_bind(known.kind != "aggregate" or any(
        each.bits == -1 or not each.name and each.bits is None for each in known.fields),
               f"'{name}' is declared in Objective-C, and is no structure that C can have too")
    if name not in blocks:
        fields = [part("recordCopyField").format(
            c_type=in_c(conv, unit, each.type, blocks, part), name=each.name,
            length="".join(f"[{length}]" for length in each.type.dims) if each.bits is None else f" : {each.bits}")
            for each in known.fields]
        blocks[name] = part("recordCopyTag" if ref.c_tag else "recordCopy").format(
            c_type=name, guard=name.replace(" ", "_"), fields=check_lit("".join(fields), "abi"),
            limit=f", {known.pack}" if known.pack else "")
    return name


def _declared(conv: Convention, unit: RawUnit, mod: ClassifiedModule, blocks: dict[str, str], part) -> None:
    """The functions and variables that only Objective-C headers declare, declared again for the C file. `blocks` get
    them, and the module's functions the types that C has for theirs."""
    for bound in mod.functions:
        fn = unit.functions.get(bound.sym_key) or unit.functions.get(bound.name)
        if bound.kind != "c_fn" or bound.method or not unit.not_in_c(fn.header_path):
            continue
        result, *types = [  # an array is given by address
            conv.syntax["any_pointer"][0] if each.array_len is not None else in_c(conv, unit, each, blocks, part)
            for each in (fn.result, *(p.type for p in fn.params))]
        bound.c_result = result
        for param in bound.params:
            param.c_type = types[param.orig_idx]
        blocks[fn.name] = part("functionCopy").format(
            symbol=fn.name, c_result=check_lit(result, "abi"),
            c_types=check_lit(", ".join(types), "abi") or part("rawVoid"))
    for const in mod.consts:
        raw = unit.consts.get(const.symbol)
        if raw is not None and raw.is_variable and unit.not_in_c(raw.header_path):
            base = c_base_type(raw.type_hint, conv.first_token("const_tok"))
            ref = RawTypeRef(raw.type_hint, base, raw.type_hint.count("*"), c_tag=raw.c_tag)
            blocks[const.symbol] = part("variableCopy").format(
                symbol=const.symbol, c_type=check_lit(in_c(conv, unit, ref, blocks, part), "abi"))


def _structs(conv: Convention, unit: RawUnit, structs: list[dict], blocks: dict[str, str], part) -> None:
    """The structs that only Objective-C headers declare, declared again for the C file."""
    tags = conv.syntax_union("struct_kw", "union_kw")
    for each in structs:
        words = each.get("c-type", "").split()
        tag = words[0] if words and words[0] in tags else ""
        if words and words[-1] in unit.objc_types:
            in_c(conv, unit, RawTypeRef(words[-1], words[-1], c_tag=tag), blocks, part)


def emit_checks(surf: Surface, conv: Convention, mod: ClassifiedModule, unit: RawUnit,
                structs: list[dict]) -> list[str]:
    part, c_types, again = partial(surf.part, "module"), set(), {}
    _structs(conv, unit, structs, again, part)
    _declared(conv, unit, mod, again, part)
    called = {name for each in mod.handles.values() for name in (each.retain, each.release)}
    for fn in mod.functions:
        if fn.kind == "c_fn":
            called |= set() if fn.method else {fn.name}
            known = unit.functions.get(fn.sym_key) or unit.functions.get(fn.name)
            c_types |= {each.c_type for each in fn.params if each.role != "text"}
            c_types |= {each.len_c_type or known and known.params[each.paired_idx].type.raw for each in fn.params
                        if each.paired_idx >= 0 and each.role in PAIRED} - {"", None}
            c_types |= {fn.c_result} if fn.ret_role != "text" else set()
    blocks = [*again.values(), *_functions(surf, conv, unit, called - again.keys())]
    for name in sorted({c_base_type(each, conv.first_token("const_tok")) for each in c_types}):
        known, raw = conv.type_maps.get(name, {}), name
        while known.get("compat") and (alias := unit.types.get(raw)) is not None and alias.target is not None:
            raw = alias.target.raw  # the header has another width than the convention, which allows that
        known = conv.type_maps.get(raw, known)
        limits = surf.ranges.get(kind := known.get("to", ""))
        if known.get("check") == "nonNegative" and limits:
            kind = next(each for each, held in surf.ranges.items() if held == (0, limits[1] - limits[0]))
        if limits:
            blocks.append(part("numberCheck").format(c_type=name, type=kind))
    for const in mod.consts:
        raw = None if const.symbol in again else unit.consts.get(const.symbol)
        if raw is not None and raw.is_variable:
            ref = RawTypeRef(raw.type_hint, raw.type_hint, c_tag=raw.c_tag)
            blocks.append(part("variableCheck").format(
                symbol=const.symbol, c_type=check_lit(_checked_type(conv, unit, ref), "abi")))
        elif raw is not None and (value := whole(raw.value)) is not None:
            blocks.append(part("valueCheck").format(symbol=const.symbol, value=c_number(surf, value)))
    return blocks
