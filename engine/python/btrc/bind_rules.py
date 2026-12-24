"""Pure declarative convention-rule helpers used by `bind_classify.py`.

Separates stateless type-alias resolution, ownership/status rule matching, and non-C scalar
constant validation from the `Classifier` orchestration pass.
"""

from __future__ import annotations

import re

from .bind_eval import enum_underlying_kind, parse_const_int
from .bind_report import (  # noqa: F401
    STATUS,
    check_bind,
    compute_emitted_result,
    consumes_result,
    has_multi_closes,
)
from .conventions import Convention, HandleSpec, RawConst, RawFunc, RawTypeRef, RawUnit, Surface

WORD_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z0-9]+")
SYNTH_SUFFIXES = ("raw", "buf", "bufs", "ptrs", "tmp", "out", "arr", "wrap", "len", "i", "jref", "h")


def safe_ident(raw: str, reserved: frozenset[str], fallback: str = "item") -> str:
    """Sanitizes a foreign symbol/parameter name into a safe, non-reserved btrc identifier."""
    clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", raw)).strip("_")
    clean = f"v_{clean}" if clean and clean[0].isdigit() else clean
    cand = clean if clean and clean.isidentifier() else fallback
    return f"{cand}_p" if cand in reserved else cand


def safe_param_name(name: str, idx: int, taken: set[str]) -> str:
    """Produces a unique safe parameter name whose synthetic wrapper locals cannot collide with siblings."""
    cand = safe_ident(name, taken, f"arg{idx}")
    while cand in taken or any(f"{cand}_{s}" in taken for s in SYNTH_SUFFIXES):
        cand = f"{cand}_{idx}"
    taken.add(cand)
    taken.update(f"{cand}_{s}" for s in SYNTH_SUFFIXES)
    return cand


def safe_name(name: str, idx: int, used: set[str], reserved: frozenset[str]) -> str:
    """Produces a unique safe identifier for an enum variant or symbol."""
    cand = safe_ident(name, reserved, f"arg{idx}")
    while cand in used:
        cand = f"{cand}_{idx}"
    used.add(cand)
    return cand


def prefix_hit(name: str, words: set[str]) -> bool:
    """True when `name` starts with a word in `words` at an ObjC selector/camelCase boundary."""
    return any(name.startswith(w) and (len(name) == len(w) or name[len(w)] in (":", "_")
                                       or name[len(w)].isupper()) for w in words)


def consumes_self(fn: RawFunc, conv: Convention) -> bool:
    """True when a convention `ownership_name` rule marks `fn` as consuming its receiver."""
    return any(r.get("target") == fn.kind
               and prefix_hit(fn.name, {w for w in r.get("consumesSelf", "").split(",") if w})
               for r in conv.rules_of("ownership_name"))


def format_c_abi(raw: str, c_tag: str, const_tok: str) -> str:
    """Formats a C ABI type string with `const` placed before `struct`/`union`/`enum` tags."""
    if not c_tag:
        return raw
    if const_tok and raw.startswith(const_tok + " "):
        return f"{const_tok} {c_tag} {raw[len(const_tok) + 1:]}"
    return f"{c_tag} {raw}"


def format_declared(ref: RawTypeRef, const_tok: str) -> str:
    """The C type of a parameter or result as the header has it. `raw` leaves out the `const` of an array's elements,
    and of a value, whose type can be an array too."""
    raw = ref.raw
    if ref.array_len is not None and ref.pointers and ref.top_const:
        raw = raw.replace(" [", f" {const_tok} [", 1)
    if ref.is_const and not ref.pointers and not raw.startswith(const_tok + " "):
        raw = f"{const_tok} {raw}"
    return format_c_abi(raw, ref.c_tag, const_tok)


def _alias_props(name: str, unit: RawUnit) -> tuple[bool, bool | None]:
    """Returns `(is_top_const, explicit_nullable)` across typedef `name`'s alias chain."""
    cur, seen, top_c, nl = name, set(), None, None
    while cur in unit.types and cur not in seen:
        td = unit.types[cur]
        if td.kind != "type_alias" or td.target is None:
            break
        seen.add(cur)
        tgt = td.target
        if top_c is None and (tgt.pointers > 0 or tgt.is_const or tgt.c_tag):
            top_c = tgt.top_const if tgt.pointers > 0 else (tgt.is_const and not tgt.c_tag)
        if nl is None and (tgt.nullable is not None or tgt.c_tag):
            nl = tgt.nullable
        if (top_c is not None and nl is not None) or tgt.c_tag:
            break
        cur = tgt.base
    return bool(top_c), nl


def _bad_c_tokens(conv: Convention) -> frozenset[str]:
    return conv.syntax_set("c_type_kw") | (
        conv.syntax_set("qualifiers") - conv.syntax_union("const_tok", "const_kw", "ptr_drop_qual"))


def _compat_scalar(tm_entry: dict[str, str], got: str, type_ranges: dict[str, tuple[int, int]] | None,
                   raw_bool: str) -> bool:
    exp = tm_entry.get("to", "")
    if got == exp:
        return True
    if not type_ranges or got not in type_ranges:
        return False
    g_span = type_ranges[got][1] - type_ranges[got][0]
    if exp == raw_bool:
        return g_span == 255
    if tm_entry.get("compat") == "sameSign" and exp in type_ranges:
        return (type_ranges[got][0] < 0) == (type_ranges[exp][0] < 0)
    return (tm_entry.get("check") == "nonNegative" and exp in type_ranges
            and (type_ranges[exp][1] - type_ranges[exp][0]) == g_span)


def _has_bad_alias(name: str, unit: RawUnit, conv: Convention, bad_toks: frozenset[str],
                   type_ranges: dict[str, tuple[int, int]] | None = None, raw_bool: str = "") -> bool:
    if (tm_e := conv.type_maps.get(name, {})).get("valueRecord"):
        return False
    cur, seen = name, set()
    while cur in unit.types:
        if cur in seen or (td := unit.types[cur]).kind == "unbindable":
            return True
        if conv.reader == "c" and td.kind != "type_alias":
            return True
        if td.kind != "type_alias" or td.target is None:
            return False
        seen.add(cur)
        tgt = td.target
        if conv.reader == "c" and (tgt.pointers > 0 or tgt.array_len is not None or tgt.fn_ptr or tgt.c_tag):
            return True
        if tgt.base in conv.type_maps:
            if conv.reader == "c" and tm_e and not _compat_scalar(tm_e, conv.type_maps[tgt.base]["to"],
                                                                  type_ranges, raw_bool):
                return True
        elif not tgt.base or any(p in bad_toks or not p.isidentifier() for p in tgt.base.split()):
            return True
        if tgt.c_tag:
            return False
        cur = tgt.base
    return False


def enum_scalar(ref: RawTypeRef, conv: Convention, unit: RawUnit) -> str:
    """The integer that a convention gives a valid C `choice_set` (typedef or named tag), or else the one it is
    declared with or that holds its values."""
    ek = conv.first_token("enum_kw")
    if ref.pointers != 0 or ref.c_tag not in ("", ek):
        return ""
    tagged = ref.c_tag == ek and ek
    keys = {ref.raw, ref.base, f"{ek} {ref.base}" if tagged else ref.base}
    hit = next((r.get("to", "") for r in conv.rules_of("enum_scalar") if r.get("foreign") in keys), "")
    td = (unit.tags if tagged else unit.types).get(ref.base)
    if td is None or td.kind != "choice_set" or td.eval_failed:
        return ""
    if hit or not td.variants or conv.reader != "c":
        return hit
    under = td.underlying or conv.syntax["enum_types"][enum_underlying_kind(td.variants)]
    under = resolve_alias(RawTypeRef(under, under), unit, conv, lambda _r, _t="": False).raw
    return conv.type_maps.get(under, {}).get("to", "")


def find_choice_type(sym: str, unit: RawUnit):
    """Finds a `choice_set` by symbol name, checking ordinary typedefs before C enum tags."""
    if (td := unit.types.get(sym)) is not None and td.kind == "choice_set":
        return td
    return td if (td := unit.tags.get(sym)) is not None and td.kind == "choice_set" else None


def resolve_alias(ref: RawTypeRef, unit: RawUnit, conv: Convention, has_specific_handle,
                  type_ranges: dict[str, tuple[int, int]] | None = None, raw_bool: str = "") -> RawTypeRef:
    """Unfolds foreign `type_alias` chains until reaching a specific handle, `typeMap`, or leaf type."""
    seen, cur, bad_toks = set(), ref, _bad_c_tokens(conv)
    while not cur.c_tag and cur.base in unit.types and cur.base not in seen:
        td, tm_e = unit.types[cur.base], conv.type_maps.get(cur.raw) or conv.type_maps.get(cur.base) or {}
        if td.kind == "unbindable" or (conv.reader == "c" and td.kind != "type_alias"
                                       and tm_e and not tm_e.get("valueRecord")):
            return RawTypeRef("<unbindable>", "<unbindable>")
        out_h = cur.pointers >= 2 and has_specific_handle(f"{cur.base} {'*' * (cur.pointers - 1)}", cur.c_tag)
        in_tm = (cur.raw in conv.type_maps or cur.base in conv.type_maps) and not _has_bad_alias(
            cur.base, unit, conv, bad_toks, type_ranges, raw_bool)
        if has_specific_handle(cur.raw, cur.c_tag) or has_specific_handle(cur.base, cur.c_tag) or out_h or in_tm:
            a_top_c, a_nl = _alias_props(cur.base, unit)
            mk_c = (cur.pointers > 0 or cur.array_len is not None) and not cur.is_const and a_top_c
            nl = cur.nullable if (cur.nullable is not None or cur.pointers > 0) else a_nl
            in_nl = cur.inner_null if (cur.inner_null is not None or cur.pointers == 0) else a_nl
            if mk_c or nl != cur.nullable or in_nl != cur.inner_null:
                c_tok = conv.first_token("const_tok")
                raw = f"{c_tok} {cur.raw}" if mk_c and c_tok and cur.pointers else cur.raw
                cur = RawTypeRef(raw, cur.base, cur.pointers, cur.is_const or mk_c, nl, cur.array_len, cur.fn_ptr,
                                 cur.sal_dir, cur.sal_count, cur.ownership_attr, cur.is_promise, cur.seq_elem,
                                 cur.in_nonnull_region, cur.sal_bytes, in_nl, cur.c_tag, cur.top_const, cur.mid_const)
            break
        if td.kind != "type_alias" or td.target is None:
            break
        seen.add(cur.base)
        tgt = td.target
        ptrs = cur.pointers + tgt.pointers
        mid_c = cur.pointers == 1 and tgt.pointers == 1 and (cur.is_const or tgt.top_const)
        is_c = (tgt.is_const or mid_c or (cur.pointers > 0 and tgt.top_const)
                or (cur.is_const and (cur.pointers > 0 or tgt.pointers == 0)))
        top_c = cur.top_const if cur.pointers > 0 else (cur.top_const or tgt.top_const)
        arr_len = (0 if cur.array_len is not None and tgt.array_len is not None
                   else (cur.array_len if cur.array_len is not None else tgt.array_len))
        ct, c_tok = (conv.first_token("const_tok") if is_c and ptrs else ""), conv.first_token("const_tok")
        if tgt.seq_elem and not tgt.base:
            raw = tgt.raw
        elif mid_c and c_tok:
            raw = f"{c_tok + ' ' if tgt.is_const else ''}{tgt.base} * {c_tok} *"
        else:
            raw = f"{ct + ' ' if ct else ''}{tgt.base}{' ' + '*' * ptrs if ptrs else ''}"
            raw = f"{raw} [{arr_len}]" if arr_len is not None else raw
        in_nl = (cur.inner_null if cur.inner_null is not None
                 else ((tgt.nullable if tgt.nullable is not None else tgt.inner_null)
                       if cur.pointers > 0 else tgt.inner_null))
        cur = RawTypeRef(
            raw, tgt.base, ptrs, is_c, cur.nullable if cur.nullable is not None else tgt.nullable,
            arr_len, cur.fn_ptr or tgt.fn_ptr, cur.sal_dir, cur.sal_count, cur.ownership_attr,
            cur.is_promise or tgt.is_promise, cur.seq_elem or tgt.seq_elem,
            cur.in_nonnull_region or tgt.in_nonnull_region, cur.sal_bytes or tgt.sal_bytes,
            in_nl, cur.c_tag or tgt.c_tag, top_c, cur.mid_const or tgt.mid_const or mid_c,
        )
    return cur


def checked(check: str, fail: str = "-1") -> dict[str, str]:
    """What a manifest says of an error by the name of its `check`."""
    kept = ("nullErrno", "nullWin", "invalidWin", "invalidErrno", "endErrno", "jniException", "errno", "wsa")
    return {} if check == "none" else {"check": check, "ok": "0", "fail": fail,
                                       "consumes": "f" if check in kept else "t", "tier": "manifest"}


def status_rule(fn: RawFunc, ov: dict, conv: Convention, infallible: set[str]) -> dict[str, str]:
    """Resolves the active error-status checking rule from manifest override or convention."""
    rules = conv.rules_of("status")
    if "status" in ov:
        st = ov["status"]
        check_bind(st not in STATUS, f"override for '{fn.name}' has unknown status '{st}'")
        res_ts = {fn.result.base, fn.result.raw}
        fval = next((r.get("fail", "-1") for r in rules if r.get("check") == st and not fn.result.c_tag
                     and (res_ts & {t.strip() for t in r.get("types", "").split(",")})), "-1")
        return checked(st, fval)
    if fn.name in infallible:
        return {}
    for r in rules:
        types = {t.strip() for t in r.get("types", "").split(",") if t.strip()}
        if "*" in types or (not fn.result.c_tag and (fn.result.base in types or fn.result.raw in types)):
            return {"tier": "convention", **r} if r.get("check") else {}
    return {}


def waiting(conv: Convention, kinds: str) -> dict[str, str]:
    """The functions that the convention marks because they can wait, each with the kind of its work. A name goes with
    each of the rule's `endings` too."""
    def words(rule: dict, key: str) -> list[str]:
        return [word.strip() for word in rule.get(key, "").split(",")]
    rules = conv.rules_of("blocking")
    for rule in rules:
        check_bind(rule.get("to") not in kinds.split(","), f"rule '{rule['_id']}' needs one of these as `to`: {kinds}")
    return {name + end: rule["to"] for rule in reversed(rules) for name in words(rule, "symbols")
            for end in ("", *words(rule, "endings"))}


def blocking_kind(fn: RawFunc, ov: dict, unit: RawUnit, waits: dict[str, str], otherwise: str) -> str:
    """The kind of work that a caller waits for, or nothing: the manifest says, or the convention by the function's name
    in C. A method counts as the one of its class's superclasses and protocols does."""
    names = [f"{each}.{fn.name}" for each in unit.family(fn.owner)] if fn.owner else [fn.name, fn.symbol]
    return ov.get("blocking", next((waits[name] for name in names if name in waits), otherwise))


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


def out_ownership(ref: RawTypeRef, h: HandleSpec) -> str:
    """`borrowed` if an out parameter gives an object that something else owns. The header says, or else its type."""
    lent = ref.ownership_attr == "not_retained" or h.out_retain and ref.ownership_attr != "retained"
    if lent and h.release and not h.retain:
        raise BindingError("E0144", f"C keeps the '{ref.raw}' that it gives, and '{h.name}' would end it: it needs 'retain'")
    return "borrowed" if lent else ""


def is_valid_out_array(ref: RawTypeRef, po: str, conv: Convention, raw_void: str) -> bool:
    """True when a fixed-size C array parameter qualifies as a safe non-const scalar `out_array`."""
    return (not ref.c_tag and not ref.sal_count and ref.pointers == 0 and (ref.array_len or 0) > 0 and not ref.is_const
            and po in ("", "out_array") and ref.base in conv.type_maps
            and not conv.type_maps[ref.base].get("valueRecord")
            and conv.type_maps[ref.base]["to"] != raw_void and (
                po == "out_array" or any(r.get("elem") == ref.base and int(r.get("count", "0")) == ref.array_len
                                         for r in conv.rules_of("out_array"))))


def is_valid_in_array(ref: RawTypeRef, po: str, conv: Convention, raw_void: str) -> bool:
    """True when a fixed-size C array parameter qualifies as a safe `in_array` override."""
    return (po == "in_array" and not ref.c_tag and not ref.sal_count and ref.pointers == 0
            and (ref.array_len or 0) > 0 and ref.base in conv.type_maps
            and not conv.type_maps[ref.base].get("valueRecord")
            and conv.type_maps[ref.base]["to"] != raw_void)


def check_status_compat(chk: str, fn_kind: str, ret_role: str, raw_res: str, raw_ptr: str,
                        signed_types: frozenset[str], int_types: frozenset[str]) -> bool:
    """True when `chk` is incompatible with the function's kind and classified result type."""
    return bool(
        (chk in ("nullErrno", "nullWin", "invalidWin", "invalidErrno") and raw_res != raw_ptr)
        or (chk == "endErrno" and raw_res != raw_ptr and (ret_role != "scalar" or raw_res not in signed_types))
        or (chk == "jniException" and fn_kind != "jvm_fn")
        or (chk == "wsa" and not ((ret_role == "scalar" and raw_res in signed_types)
                                  or (ret_role == "handle" and raw_res in int_types)))
        or (chk in ("errno", "negative") and (ret_role != "scalar" or raw_res not in signed_types))
        or (chk in ("nonZero", "winBool") and (ret_role != "scalar" or raw_res not in int_types))
    )


def pascal_handle(raw_base: str, strip: str) -> str:
    """Derives a clean PascalCase btrc handle name from a foreign C/ObjC/JVM type name."""
    s = raw_base.strip().rstrip("*").strip()
    if s.startswith("L") and s.endswith(";"):
        s = s[1:-1].rsplit("/", 1)[-1].replace("$", "_")
    s = s.rsplit(None, 1)[-1] if " " in s else s
    if strip and s.endswith(strip) and len(s) > len(strip):
        s = s[:-len(strip)]
    if s.endswith("_t") and len(s) > 2:
        s = s[:-2]
    out = "".join(p[:1].upper() + p[1:] for p in s.split("_") if p)
    out = f"H_{out}" if out and out[0].isdigit() else out
    return out if out and out.isidentifier() else "Handle"


def is_callback_ref(ref: RawTypeRef, unit: RawUnit) -> bool:
    """True when `ref` is a function pointer or names a foreign `callable_sig` typedef."""
    return ref.fn_ptr is not None or (not ref.c_tag and ref.base in unit.types
                                      and unit.types[ref.base].kind == "callable_sig")


def function_of(ref: RawTypeRef, unit: RawUnit) -> RawFunc | None:
    """The function that `ref` points to, itself or through a typedef."""
    known = None if ref.c_tag else unit.types.get(ref.base)
    return ref.fn_ptr or (known.target.fn_ptr if known is not None and known.kind == "callable_sig" and known.target
                          else None)


def norm_handle_key(raw: str, const_tok: str) -> str:
    """Normalizes a foreign handle type spelling for collision detection across distinct foreign types."""
    s = " ".join(raw.split())
    if const_tok and s.startswith(const_tok + " "):
        s = s[len(const_tok) + 1:].strip()
    return s


def is_non_handle_type(raw: str, unit: RawUnit, conv: Convention, no_aggregate: bool = False,
                       c_tag: str = "", raw_type: str = "", raw_ptr: str = "", raw_void: str = "",
                       allow_aggregate: bool = False, no_tag: bool = False) -> bool:
    """True when `raw` names (directly or via aliases) an enum, callback, array, scalar, or C aggregate."""
    s = raw.strip()
    ptrs, has_ptr = s.count("*"), s.endswith("*")
    is_ptr_h = bool(raw_ptr and raw_type == raw_ptr)
    c_scalar_h = conv.reader == "c" and not is_ptr_h
    bad_tag = {t for t in (conv.first_token("enum_kw"), conv.first_token("union_kw")) if t}
    if ((no_aggregate or no_tag or c_scalar_h or (is_ptr_h and ptrs == 0)) and c_tag) or c_tag in bad_tag:
        return True
    if c_scalar_h and ptrs > 0:
        return True
    base, bad_toks = norm_handle_key(s.rstrip("*").strip(), conv.first_token("const_tok")), _bad_c_tokens(conv)
    cur, seen, in_tag = base, set(), bool(c_tag)
    while cur:
        if (cur, in_tag) in seen:
            return True
        if not in_tag and cur in conv.type_maps:
            mapped = conv.type_maps[cur].get("to", "")
            if not seen:
                return True
            if is_ptr_h:
                if has_ptr or ptrs == 0 or (raw_void and mapped != raw_void):
                    return True
            elif not c_scalar_h or ptrs > 0 or (raw_type and mapped != raw_type):
                return True
        elif conv.reader == "c" and any(p in bad_toks or not p.isidentifier() for p in cur.split()):
            return True
        tbl = unit.tags if in_tag else unit.types
        if cur not in tbl:
            break
        seen.add((cur, in_tag))
        td = tbl[cur]
        if td.kind in ("choice_set", "callable_sig", "unbindable", "union_agg"):
            return True
        if td.kind == "ptr_union":
            if not (is_ptr_h and allow_aggregate):
                return True
        elif td.kind == "aggregate" and (no_aggregate or c_scalar_h or (is_ptr_h and ptrs == 0)):
            return True
        if in_tag or td.kind != "type_alias" or td.target is None:
            break
        tgt = td.target
        new_ptrs = ptrs + tgt.pointers
        if (not tgt.base or tgt.fn_ptr is not None or tgt.array_len is not None
                or (has_ptr and (tgt.pointers > 0 or tgt.is_const))
                or (c_scalar_h and (new_ptrs > 0 or tgt.c_tag)) or (is_ptr_h and new_ptrs >= 2)
                or tgt.c_tag in bad_tag or (tgt.c_tag and (no_aggregate or (is_ptr_h and new_ptrs == 0)))
                or tgt.seq_elem or tgt.is_promise
                or (conv.reader not in ("c", "java") and (tgt.nullable is True or not tgt.base.isidentifier()))):
            return True
        ptrs, cur, in_tag = new_ptrs, tgt.base, bool(tgt.c_tag)
    return False


def is_ptr_union_val(base: str, c_tag: str, unit: RawUnit) -> bool:
    """True when `base` (walking typedef aliases) resolves by value to a C transparent pointer union."""
    cur, in_tag, seen = base, bool(c_tag), set()
    while cur and (cur, in_tag) not in seen:
        seen.add((cur, in_tag))
        td = (unit.tags if in_tag else unit.types).get(cur)
        if td is None:
            return False
        if td.kind == "ptr_union":
            return True
        if in_tag or td.kind != "type_alias" or td.target is None or td.target.pointers != 0:
            return False
        cur, in_tag = td.target.base, bool(td.target.c_tag)
    return False


def argument_type(ref: RawTypeRef, unit: RawUnit, has_handle) -> RawTypeRef:
    """What a call passes to a parameter of the type `ref`: for a transparent union, what its first member takes."""
    known = None if ref.c_tag or ref.pointers or has_handle(ref.raw) else unit.types.get(ref.base)
    return known.fields[0].type if known is not None and known.kind == "ptr_union" and known.fields else ref


def validate_choice_set(td, sym: str, conv: Convention, raw_i32: str, int_types: frozenset[str],
                        type_ranges: dict[str, tuple[int, int]], alias_fn,
                        reserved: frozenset[str]) -> tuple[str, list[tuple[str, int]], str | None]:
    """Validates a foreign `choice_set` enum's underlying type, non-emptiness, uniqueness, and range."""
    if td.eval_failed:
        return "", [], f"choice type '{sym}' has unevaluable variant expr"
    if not td.variants:
        return "", [], f"choice type '{sym}' has no variants"
    if td.underlying:
        uref = alias_fn(RawTypeRef(td.underlying, td.underlying))
        under = "" if uref.c_tag else conv.type_maps.get(uref.raw, {}).get("to", "")
        if under not in int_types:
            return "", [], f"choice type '{sym}' has unsupported underlying type '{td.underlying}'"
    else:
        under = raw_i32
    seen_vals, rng, used_vs, safe_vs = set(), type_ranges.get(under), set(), []
    for idx, (vn, vv) in enumerate(td.variants):
        if vv in seen_vals:
            return "", [], f"choice type '{sym}' has duplicate variant value {vv} on '{vn}'"
        seen_vals.add(vv)
        if rng is not None and not (rng[0] <= vv <= rng[1]):
            return "", [], f"choice type '{sym}' variant '{vn}' value {vv} does not fit in '{under}'"
        safe_vs.append((safe_name(vn, idx, used_vs, reserved), vv))
    return under, safe_vs, None


def int_lit_type(val_str: str, sym_key: str, raw_i64: str, raw_u64: str,
                 type_ranges: dict[str, tuple[int, int]]) -> tuple[str, str | None]:
    """Selects `raw_i64` then `raw_u64` for an integer macro literal, rejecting out-of-range values."""
    ev = parse_const_int(val_str)
    if ev is None:
        return "", f"constant '{sym_key}' has non-literal value '{val_str}'"
    for bt in (raw_i64, raw_u64):
        rng = type_ranges.get(bt)
        if rng is not None and rng[0] <= ev <= rng[1]:
            return bt, None
    return "", f"constant '{sym_key}' value '{val_str}' does not fit in '{raw_i64}' or '{raw_u64}'"


def check_helper_headers(handles: dict[str, HandleSpec], conv: Convention, unit: RawUnit) -> str | None:
    """Verifies every emitted C retain/release helper is declared in a C11-included header or runtime prelude."""
    preludes = {s.strip() for r in conv.rules_of("runtime_prelude")
                for s in r.get("symbols", "").split(",") if s.strip()}
    for h in handles.values():
        for sym in (h.retain, h.release):
            if not sym or sym in preludes:
                continue
            if unit.not_in_c(sym in unit.functions and unit.functions[sym].header_path or None):
                return f"handle '{h.name}' helper '{sym}' is not declared in any C11-included header"
    return None


def check_const_scalar(c: RawConst, sym_key: str, bt: str, surf: Surface,
                       type_ranges: dict[str, tuple[int, int]]) -> str | None:
    """Validates a non-C scalar constant literal against target ranges and JVM tag width."""
    ev = parse_const_int(c.value)
    if bt == surf.part("module", "rawBool"):
        if c.value in (surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")):
            return None
        return None if (ev in (0, 1) and c.c_tag != "long") else (
            f"constant '{sym_key}' has invalid flag literal '{c.value}'")
    if ev is None:
        return f"non-C constant '{sym_key}' has non-literal value '{c.value}'"
    if (rng := type_ranges.get(bt)) is None:
        return f"non-C constant '{sym_key}' cannot use scalar type '{bt}'"
    if not (rng[0] <= ev <= rng[1]) or (c.c_tag == "long" and rng[1] < (1 << 62)) or (
            c.c_tag == "int" and rng[1] >= (1 << 62)):
        return f"constant '{sym_key}' value '{c.value}' mismatches type '{bt}'"
    return None
