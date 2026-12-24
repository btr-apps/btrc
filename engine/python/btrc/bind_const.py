"""Constants and global variables of a foreign header, each bound as a function that reads it."""

from __future__ import annotations

import re

from . import bind_report as brep, bind_rules as br
from .bind_eval import parse_const_int
from .bind_valrec import classify_memory_result
from .conventions import BindingError, BoundConst, HandleSpec, RawConst, RawTypeRef, Surface

LIT_STR_RE = re.compile(r'\A"(?:\\["\\nrt0]|[^"\\\r\n])*"\Z')


def check_c_sym(val: str, what: str = "symbol") -> str:
    if not (val.isascii() and val.isidentifier()):
        raise BindingError("E0144", f"unsafe C {what} '{val}'")
    return val


def c_number(surf: Surface, value: int) -> str:
    """A whole number as C writes one of any type. A type of 64 bits holds it, and the lowest has no literal in C."""
    if value < 0:
        return surf.part("module", "cNegative").format(value=-value - 1)
    return surf.part("module", "cPositive").format(value=value)


def classify_const(cls, c: RawConst, sym_key: str, inline_lit: bool = False) -> BoundConst:
    """Classifies a macro, an enum value or a global variable, which a function without parameters reads."""
    safe = cls._alloc_top_name(c.name, "item")
    if c.type_hint == "<int_lit>":
        bt, cerr = br.int_lit_type(c.value, sym_key, cls._mp("rawI64"), cls._mp("rawU64"), cls.type_ranges)
        if cerr is not None:
            raise cls._err(cerr)
        return BoundConst(safe, "" if inline_lit else c.name, "scalar", bt, value=c.value)
    cref = cls._resolve_alias(RawTypeRef(
        c.type_hint, c.type_hint, nullable=c.nullable, in_nonnull_region=c.in_nonnull,
        c_tag=c.c_tag if cls.conv.reader == "c" else ""))
    if (ov := cls.overrides.get(sym_key)) == {"result": "str_array"}:
        cls._used_ov.add(sym_key)
        base = brep.c_base_type(c.type_hint, cls.conv.first_token("const_tok"))
        lref = RawTypeRef(c.type_hint, base, c.type_hint.count("*"))
        return BoundConst(safe, c.name, "str_array", classify_memory_result(cls, ov["result"], lref, sym_key)[3])
    if c.type_hint == "<cstr>" or cls._has_rule("text", cref, "out") or cls._has_rule("text", cref, "inp"):
        if inline_lit:
            raise cls._err(f"constant '{sym_key}' from non-C11 header cannot be inlined")
        is_null = not c.is_macro and (cref.nullable is True
                                      or (cref.nullable is not False and not cref.in_nonnull_region))
        return BoundConst(safe, c.name, "cstr", cls._opt(cls._mp("textType"), is_null),
                          nullable=is_null, value=c.value)
    if (h := cls._match_handle(cref.raw, cref.c_tag)) is not None:
        if inline_lit or h.ownership == "rec_alloc" or (cls.conv.reader == "c" and cref.pointers == 0
                                                        and br.is_ptr_union_val(cref.base, cref.c_tag, cls.unit)):
            raise cls._err(f"{'' if inline_lit else 'union '}handle constant '{sym_key}' is not bindable")
        if h.release and not (h.ownership == "rc" and h.retain):
            raise cls._err(f"global constant '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
        is_null = not c.is_macro and bool(cref.nullable is True or (
            h.raw_type == cls._mp("rawPtr") and cref.nullable is not False and not cref.in_nonnull_region))
        return BoundConst(safe, c.name, "handle", cls._opt(h.name, is_null), h.name, is_null, value=c.value)
    if (not cref.c_tag and (tm := cls.conv.type_maps.get(cref.raw)) and not tm.get("valueRecord")
            and (bt := tm["to"]) != cls._mp("rawVoid")):
        if (cls.conv.reader != "c" or inline_lit) and (
                cerr := br.check_const_scalar(c, sym_key, bt, cls.surf, cls.type_ranges)):
            raise cls._err(cerr)
        return BoundConst(safe, "" if inline_lit else c.name, "scalar", bt, value=c.value)
    raise cls._err(f"cannot classify constant '{sym_key}' (type '{c.type_hint}')")


def emit_const(surf: Surface, reader_kind: str, c: BoundConst, handles: dict[str, HandleSpec]) -> str:
    if reader_kind != "c" or not c.symbol:
        if c.kind == "cstr":
            if not LIT_STR_RE.match(c.value) or any(ord(ch) < 32 for ch in c.value):
                raise BindingError("E0144", f"non-C constant '{c.symbol}' has unsafe text literal")
            return surf.part("value_const", "litStr").format(name=c.name, value=c.value)
        if c.kind != "scalar":
            raise BindingError("E0144", f"non-C constant '{c.symbol}' of kind '{c.kind}' is not supported")
        if c.btrc_type == surf.part("module", "rawBool"):
            tb, fb = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")
            if c.value in (tb, fb):
                val_s = c.value
            else:
                ev = parse_const_int(c.value)
                if ev not in (0, 1):
                    raise BindingError("E0144", f"non-C constant '{c.symbol}' has invalid literal '{c.value}'")
                val_s = tb if ev == 1 else fb
            return surf.part("value_const", "lit").format(type=c.btrc_type, name=c.name, value=val_s)
        ev = parse_const_int(c.value)
        if ev is None:
            raise BindingError("E0144", f"non-C constant '{c.symbol}' has non-literal value '{c.value}'")
        return surf.part("value_const", "lit").format(type=c.btrc_type, name=c.name, value=str(ev))
    if c.kind == "cstr":
        return surf.part("value_const", "optCstr" if c.nullable else "cstr").format(
            name=c.name, symbol=check_c_sym(c.symbol))
    if c.kind == "str_array":
        return surf.part("value_const", "strArray").format(
            type=c.btrc_type, name=c.name, symbol=check_c_sym(c.symbol),
            copy=surf.part("wrapper", "wrapStrArray").format(list="raw_res"))
    if c.kind == "handle" and c.handle in handles:
        h, vc = handles[c.handle], lambda k: surf.part("value_const", k)
        has_ret, is_ptr = h.ownership == "rc" and bool(h.retain), h.raw_type == surf.part("module", "rawPtr")
        retain = vc("constRetain").format(retain_fn=brep.hlp_name(h.retain)) if has_ret else ""
        return vc("optHandle" if c.nullable else "handle").format(
            type=h.name, name=c.name, symbol=check_c_sym(c.symbol), raw_type=h.raw_type,
            null_cond=vc("nullPtr" if is_ptr else "nullScalar"), retain=retain,
        )
    return surf.main("value_const").format(type=c.btrc_type, name=c.name, symbol=check_c_sym(c.symbol))
