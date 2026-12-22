"""Pure declarative convention-rule helpers used by `bind_classify.py`.

Separates stateless type-alias resolution, ownership/status rule matching, and non-C scalar
constant validation from the `Classifier` orchestration pass.
"""

from __future__ import annotations

import re

from .bind_scan import eval_int
from .conventions import Convention, HandleSpec, RawConst, RawFunc, RawTypeRef, RawUnit, Surface

WORD_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z0-9]+")


def prefix_hit(name: str, words: set[str]) -> bool:
    """True when `name` starts with a word in `words` at an ObjC selector/camelCase boundary."""
    return any(name.startswith(w) and (len(name) == len(w) or name[len(w)] in (":", "_")
                                       or name[len(w)].isupper()) for w in words)


def resolve_alias(ref: RawTypeRef, unit: RawUnit, conv: Convention, has_specific_handle) -> RawTypeRef:
    """Unfolds foreign `type_alias` chains until reaching a specific handle, `typeMap`, or leaf type."""
    seen, cur = set(), ref
    while cur.base in unit.types and cur.base not in seen:
        if (has_specific_handle(cur.raw) or has_specific_handle(cur.base)
                or cur.raw in conv.type_maps or cur.base in conv.type_maps):
            break
        td = unit.types[cur.base]
        if td.kind != "type_alias" or td.target is None:
            break
        seen.add(cur.base)
        tgt = td.target
        ptrs = cur.pointers + tgt.pointers
        is_c = tgt.is_const or (cur.is_const and (cur.pointers > 0 or tgt.pointers == 0))
        arr_len = cur.array_len if cur.array_len is not None else tgt.array_len
        ct = conv.first_token("const_tok") if is_c and ptrs else ""
        raw = f"{ct + ' ' if ct else ''}{tgt.base}{' ' + '*' * ptrs if ptrs else ''}"
        raw = f"{raw} [{arr_len}]" if arr_len is not None else raw
        in_nl = (cur.inner_null if cur.inner_null is not None
                 else (tgt.nullable if cur.pointers > 0 and tgt.pointers == 0 else tgt.inner_null))
        cur = RawTypeRef(
            raw, tgt.base, ptrs, is_c, cur.nullable if cur.nullable is not None else tgt.nullable,
            arr_len, cur.fn_ptr or tgt.fn_ptr, cur.sal_dir, cur.sal_count, cur.ownership_attr,
            cur.is_promise or tgt.is_promise, cur.seq_elem or tgt.seq_elem,
            cur.in_nonnull_region or tgt.in_nonnull_region, cur.sal_bytes or tgt.sal_bytes,
            in_nl, cur.c_tag or tgt.c_tag,
        )
    return cur


def status_rule(fn: RawFunc, ov: dict, conv: Convention, infallible: set[str]) -> dict[str, str]:
    """Resolves the active error-status checking rule from manifest override or convention."""
    if "status" in ov:
        st = ov["status"]
        return ({} if st == "none" else {
            "check": st, "ok": "0", "fail": "-1",
            "consumes": "f" if st in ("nullErrno", "jniException", "errno") else "t", "tier": "manifest",
        })
    if fn.name in infallible:
        return {}
    for r in conv.rules_of("status"):
        types = {t.strip() for t in r.get("types", "").split(",") if t.strip()}
        if "*" in types or fn.result.base in types or fn.result.raw in types:
            return {**r, "tier": "convention"}
    return {}


def ret_ownership(fn: RawFunc, h: HandleSpec, ov: dict, conv: Convention) -> tuple[str, str]:
    """Determines whether a returned handle is `retained` (+1) or `borrowed` (+0) and which tier decided."""
    if ov.get("result") in ("retained", "borrowed", "owned"):
        return ("retained" if ov["result"] in ("retained", "owned") else "borrowed"), "manifest"
    if fn.result.ownership_attr in ("retained", "not_retained"):
        return ("retained" if fn.result.ownership_attr == "retained" else "borrowed"), "decl"
    if h.ownership in ("unique", "borrowed"):
        return ("retained" if h.ownership == "unique" else "borrowed"), "convention"
    words = set(WORD_SPLIT.findall(fn.name))
    for r in conv.rules_of("ownership_name"):
        if r.get("target") and r["target"] != fn.kind:
            continue
        for tag, key in (("retained", "owned"), ("borrowed", "borrowed")):
            ws = {w for w in r.get(key, "").split(",") if w}
            if prefix_hit(fn.name, ws) if r.get("match") == "prefix" else bool(words & ws):
                return tag, "convention"
    return "borrowed", "convention"


def check_const_scalar(c: RawConst, sym_key: str, bt: str, surf: Surface,
                       type_ranges: dict[str, tuple[int, int]]) -> str | None:
    """Validates a non-C scalar constant literal against target ranges and JVM tag width."""
    if bt == surf.part("module", "rawBool"):
        if c.value in (surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")):
            return None
        ev = eval_int(c.value, {})
        if ev is None or c.c_tag == "long" or ev not in (0, 1):
            return f"constant '{sym_key}' has invalid flag literal '{c.value}'"
        return None
    ev = eval_int(c.value, {})
    if ev is None:
        return f"non-C constant '{sym_key}' has non-literal value '{c.value}'"
    if (rng := type_ranges.get(bt)) is None:
        return f"non-C constant '{sym_key}' cannot use scalar type '{bt}'"
    lo, hi = rng
    if not (lo <= ev <= hi) or (c.c_tag == "long" and hi < (1 << 62)) or (c.c_tag == "int" and hi >= (1 << 62)):
        return f"constant '{sym_key}' value '{c.value}' mismatches type '{bt}'"
    return None
