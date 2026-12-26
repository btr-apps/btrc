"""Constants and global variables of a foreign header, each bound as a function that reads it."""

from . import bind_shared as bshare, bind_rules as br
from .bind_shared import check_bind
from .bind_values import classify_memory_result
from .conventions import BindingError, BoundConst, RawConst, RawTypeRef, Surface


def c_number(surf: Surface, value: int) -> str:
    """A whole number as C writes one of any type. A type of 64 bits holds it, and the lowest has no literal in C."""
    if value < 0:
        return surf.part("module", "cNegative").format(value=-value - 1)
    return surf.part("module", "cPositive").format(value=value)


def classify_const(cls, c: RawConst, sym_key: str, inline_lit: bool = False) -> BoundConst:
    """Classifies a macro, an enum value or a global variable, which a function without parameters reads."""
    safe = cls._alloc_top_name(c.name, "item")
    if c.type_hint == "<int_lit>":
        kind, value = br.int_literal(cls, c.value, sym_key)
        return BoundConst(safe, "" if inline_lit else c.name, "scalar", kind, value=value)
    cref = cls._resolve_alias(RawTypeRef(
        c.type_hint, c.type_hint, nullable=c.nullable, in_nonnull_region=c.in_nonnull,
        c_tag=c.c_tag if cls.conv.reader == "c" else ""))
    if (ov := cls.overrides.get(sym_key)) == {"result": "str_array"}:
        cls._used_ov.add(sym_key)
        base = bshare.c_base_type(c.type_hint, cls.conv.first_token("const_tok"))
        lref = RawTypeRef(c.type_hint, base, c.type_hint.count("*"))
        return BoundConst(safe, c.name, "str_array", classify_memory_result(cls, ov["result"], lref, sym_key)[3])
    if c.type_hint == "<cstr>" or cls._has_rule("text", cref, "out") or cls._has_rule("text", cref, "inp"):
        check_bind(inline_lit, f"constant '{sym_key}' from non-C11 header cannot be inlined")
        is_null = not c.is_macro and cref.can_be_null
        return BoundConst(safe, c.name, "cstr", cls._opt(cls._mp("textType"), is_null),
                          nullable=is_null, value=c.value)
    if (h := cls._match_handle(cref.raw, cref.c_tag)) is not None:
        check_bind(inline_lit or h.ownership == "allocated" or (cls.conv.reader == "c" and cref.pointers == 0
                   and br.is_ptr_union_val(cref.base, cref.c_tag, cls.unit)),
                   f"{'' if inline_lit else 'union '}handle constant '{sym_key}' is not bindable")
        check_bind(h.release and not (h.ownership == "rc" and h.retain),
                   f"global constant '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
        is_null = not c.is_macro and (cref.nullable is True or h.raw_type == cls._mp("rawPtr") and cref.can_be_null)
        return BoundConst(safe, c.name, "handle", cls._opt(h.name, is_null), h.name, is_null, value=c.value)
    if (not cref.c_tag and (tm := cls.conv.type_maps.get(cref.raw)) and not tm.get("value")
            and (bt := tm["to"]) != cls._mp("rawVoid")):
        value = br.scalar_literal(cls, c, sym_key, bt) if cls.conv.reader != "c" or inline_lit else ""
        return BoundConst(safe, "" if inline_lit else c.name, "scalar", bt, value=value)
    raise BindingError(f"cannot classify constant '{sym_key}' (type '{c.type_hint}')")
