"""Ownership checks and codegen helpers: `@weak` validation, weak reads/writes, and (in later
commits) `@closes` linear obligations and borrowed-local ARC elision.

Knows no target syntax and no btrc keywords: reads `@weak` directly from the language's `.btrd`
definitions and fills named templates from the language's `@weak` declaration feature.
"""

from __future__ import annotations

from .flow_analysis import every
from .inference import Core
from .loader import ACCESS, HELPER
from .symbol_table import CheckError, Local, Types, Word
from .templates import Slot


def is_weak_field(types: Types, obj_type: str | None, field_name: str) -> bool:
    """Whether `field_name` on `obj_type` (or an extended ancestor) is declared `@weak`."""
    if not obj_type:
        return False
    for each in types.chain(obj_type):
        info = each.fields.get(field_name)
        if info is not None:
            return len(info) > 3 and bool(info[3])
    return False


def has_rc_edges(types: Types, owner_name: str | None) -> bool:
    """Whether instances of `owner_name` can hold any outgoing strong reference-counted edge."""
    if not owner_name:
        return False
    for each in types.chain(owner_name):
        skip = each.shape.get("variants") or ()
        for fname, info in each.fields.items():
            if fname in skip or (len(info) > 3 and info[3]):
                continue
            ft = types.get(info[0])
            if ft is not None and ft.reference_counted:
                return True
        for fname in each.shape.get("traced") or ():
            info = each.fields.get(fname)
            ft = types.get(info[0]) if info else None
            if ft is not None and ft.arguments:
                for arg in ft.arguments.values():
                    for elem in (arg if isinstance(arg, tuple) else (arg,)):
                        et = types.get(elem)
                        if et is not None and et.reference_counted:
                            return True
    return False


def is_weak_expr(types: Types, core) -> bool:
    """Whether `core` directly addresses a `@weak` local variable or a `@weak` field."""
    if not isinstance(core, Core) or core.values is None or core.feature.annotation("assignable") is None:
        return False
    if len(core.values) == 1 and isinstance(core.values[0], Local):
        return core.values[0].weak
    field_idx = next((i for i, p in enumerate(core.feature.parameters)
                      if p.takes == "Field" and p.has("memberOf")), None)
    if field_idx is None or not isinstance(core.values[field_idx], Word):
        return False
    recv_idx = next((i for i, p in enumerate(core.feature.parameters)
                     if p.takes == "value" and isinstance(core.values[i], Core) and core.values[i].type), None)
    return recv_idx is not None and is_weak_field(types, core.values[recv_idx].type, core.values[field_idx].text)


def unwrap_narrowed(checker, type_name: str, word: Word) -> str | None:
    """Unwraps an optional type via the language's `@implicit(narrowed)` feature, or None."""
    for feat in checker.language.narrowed:
        probe = Core(feat, [None], word)
        if checker.binds(probe, feat.parameters[0].kind, type_name, word):
            known, inner = probe.resolve(feat.result)
            if known:
                return inner
    return None


def check_weak_type(checker, type_name: str | None, category: str | None, label: str, word: Word) -> None:
    """Validates that a `@weak` variable or field has an optional heap-object type (`E0140`)."""
    inner_name = unwrap_narrowed(checker, type_name, word) if type_name else None
    inner = checker.types.get(inner_name) if inner_name else None
    ok = inner is not None and (category in inner.categories if category else inner.heap)
    if not ok:
        found = checker.language.spell(type_name) if type_name else "this type"
        want = f"an optional {category} type" if category else "an optional heap type"
        raise CheckError(word, "E0140", f"'{label}' requires {want}, found {found}")


def check(checker, declaration: Core) -> None:
    """Validates every `@weak` member wrapper and variable declaration in `declaration`."""
    for node in every(declaration):
        feat = node.feature
        if not feat.weak:
            continue
        if "Variable" in feat.declares:
            local = next(v for p, v in zip(feat.parameters, node.values)
                         if p.has("declares") and isinstance(v, Local))
            check_weak_type(checker, local.type, feat.weak_category, feat.label, node.word)
            continue
        inner = next((v for p, v in zip(feat.parameters, node.values) if p.takes == "code" and isinstance(v, Core)),
                     None)
        while inner is not None and any(inner.feature.annotation(a) is not None for a in ACCESS):
            inner = next((v for p, v in zip(inner.feature.parameters, inner.values)
                          if p.takes == "code" and isinstance(v, Core)), None)
        field_param = (next((p for p in inner.feature.parameters if p.has("declares") and p.takes == "Field"), None)
                       if inner is not None and inner.values is not None else None)
        if field_param is None:
            raise CheckError(node.word, "E0140", f"'{feat.label}' only goes on a field or local variable")
        field_type = inner.resolve(field_param.of)[1]
        check_weak_type(checker, field_type, feat.weak_category, feat.label, node.word)


def fill_weak(writer, named: str, type_name: str = "", **vals: str) -> tuple[str, int, str]:
    """Fills a named template (`load`, `store`, `release`) on the language's `@weak` declaration."""
    feat = writer.target.language.weak_declare
    emit = writer.target.emits[feat.name][-1]
    writer.includes.update(emit.includes)
    tpl = emit.named[named]

    def sub(slot: Slot) -> str:
        if slot.name == HELPER:
            return writer.helper(slot.named)
        if slot.name in vals:
            return vals[slot.name]
        return writer.type(type_name, slot.named)

    return tpl.fill(sub), tpl.precedence, tpl.operator


def maybe_weak_load(writer, core: Core, result: tuple[str, int, str]) -> tuple[str, int, str]:
    """Wraps a raw `@weak` read expression with its target's atomic weak-load template."""
    if id(core) != writer.skip_weak_id and not writer.raw_cell and is_weak_expr(writer.types, core):
        return fill_weak(writer, "load", core.type, expr=result[0])
    return result


def emit_weak_assign(writer, core: Core) -> tuple[str, int, str]:
    """Emits an assignment whose target is a `@weak` local or field without strong retention."""
    place_idx, val_idx = core.feature.assigns[0]
    left_core = core.values[place_idx]
    val_param, val_core = core.feature.parameters[val_idx], core.values[val_idx]
    saved_skip, saved_weak = writer.skip_weak_id, writer.in_weak
    writer.skip_weak_id = id(left_core)
    try:
        raw_left = writer.emit(left_core)[0]
    finally:
        writer.skip_weak_id = saved_skip
    writer.in_weak = True
    try:
        val_text = writer.value(core, val_param, val_core, Slot(val_param.name, None, None, None, None))[0]
    finally:
        writer.in_weak = saved_weak
    return fill_weak(writer, "store", left_core.type or "", expr=raw_left, value=val_text)
