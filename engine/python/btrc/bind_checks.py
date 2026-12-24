"""What the C compiler has to agree with in a binding: the functions, numbers and constants as the binder read them."""

from __future__ import annotations

from functools import partial

from .bind_const import c_number
from .bind_emit import _abi_order
from .bind_eval import parse_const_int
from .bind_report import c_base_type, check_lit
from .bind_rules import format_c_abi
from .conventions import ClassifiedModule, Convention, RawUnit, Surface


def _functions(surf: Surface, conv: Convention, unit: RawUnit, symbols: set[str]) -> list[str]:
    part, const, blocks = partial(surf.part, "module"), conv.first_token("const_tok"), []
    for symbol in sorted(symbols & unit.functions.keys()):
        fn = unit.functions[symbol]
        types = [format_c_abi(each.type.raw, each.type.c_tag, const) for each in fn.params]
        types += [conv.first_token("varargs")] if fn.variadic else []
        blocks.append(part("functionCheck").format(
            symbol=symbol, c_result=check_lit(format_c_abi(fn.result.raw, fn.result.c_tag, const), "abi"),
            c_types=check_lit(", ".join(types), "abi") or part("rawVoid")))
    return blocks


def emit_checks(surf: Surface, conv: Convention, mod: ClassifiedModule, unit: RawUnit,
                type_ranges: dict[str, tuple[int, int]], records: list[dict]) -> list[str]:
    part, c_types = partial(surf.part, "module"), set()
    called = {name for each in mod.handles.values() for name in (each.retain, each.release)}
    called |= {each.get(key, "") for each in records for key in ("release", "destroy")}
    for fn in mod.functions:
        if fn.kind == "c_fn":
            called.add(fn.name)
            c_types |= {c_type for _, item, c_type, _, _ in _abi_order(fn, unit)
                        if isinstance(item, str) or item.role != "text"}
            c_types |= {fn.c_result} if fn.ret_role != "text" else set()
    blocks = _functions(surf, conv, unit, called)
    for name in sorted({c_base_type(each, conv.first_token("const_tok")) for each in c_types}):
        known, raw = conv.type_maps.get(name, {}), name
        while known.get("compat") and (alias := unit.types.get(raw)) is not None and alias.target is not None:
            raw = alias.target.raw  # the header has another width than the convention, which allows that
        known = conv.type_maps.get(raw, known)
        limits = type_ranges.get(kind := known.get("to", ""))
        if known.get("check") == "nonNegative" and limits:
            kind = next(each for each, held in type_ranges.items() if held == (0, limits[1] - limits[0]))
        if limits:
            blocks.append(part("numberCheck").format(c_type=name, type=kind))
    for const in mod.consts:
        raw = unit.consts.get(const.symbol)
        if raw is not None and raw.is_variable:
            blocks.append(part("variableCheck").format(
                symbol=const.symbol, c_type=check_lit(raw.type_hint, "abi")))
        elif raw is not None and (value := parse_const_int(raw.value)) is not None:
            blocks.append(part("valueCheck").format(symbol=const.symbol, value=c_number(surf, value)))
    return blocks
