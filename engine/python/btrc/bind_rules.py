"""Pure declarative convention-rule helpers used by `bind_classify.py`.

Separates stateless type-alias resolution, ownership/status rule matching, and non-C scalar
constant validation from the `Classifier` orchestration pass.
"""

import re
from collections.abc import Iterable
from dataclasses import replace

from .bind_eval import enum_underlying_kind, parse_const_int
from .bind_report import STATUS, check_bind
from .conventions import Convention, HandleSpec, RawConst, RawFunc, RawParam, RawTypeRef, RawUnit

OUT_ROLES = ("out_scalar", "inout_scalar", "out_handle", "out_view", "out_array", "inout_buffer")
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


def _declared(name: str, c_tag: str, unit: RawUnit):
    """The declaration of a name or a tag, and while it is a typedef, that of the type that it stands for. A name that
    stands for itself again has None as its last."""
    seen = set()
    while (known := (unit.tags if c_tag else unit.types).get(name)) is not None:
        again = not c_tag and name in seen
        yield None if again else known
        if again or c_tag or known.kind != "type_alias" or known.target is None:
            return
        seen.add(name)
        name, c_tag = known.target.base, known.target.c_tag


def format_declared(ref: RawTypeRef, const_tok: str) -> str:
    """The C type of a parameter or result as the header has it. `raw` leaves out the `const` of a value, whose type
    can be an array."""
    is_value = ref.is_const and not ref.pointers and not ref.dims
    return format_c_abi(f"{const_tok} {ref.raw}" if is_value else ref.raw, ref.c_tag, const_tok)


def _alias_props(name: str, unit: RawUnit) -> tuple[bool, bool | None]:
    """Returns `(is_top_const, explicit_nullable)` across typedef `name`'s alias chain."""
    top_c = nl = None
    for tgt in (td.target for td in _declared(name, "", unit) if td and td.kind == "type_alias" and td.target):
        if top_c is None and (tgt.pointers > 0 or tgt.is_const or tgt.c_tag):
            top_c = tgt.top_const if tgt.pointers > 0 else (tgt.is_const and not tgt.c_tag)
        if nl is None and (tgt.nullable is not None or tgt.c_tag):
            nl = tgt.nullable
    return bool(top_c), nl


def _has_keyword(c_type: str, conv: Convention) -> bool:
    """Whether a type has a keyword of C, or a token that isn't an identifier."""
    own = conv.syntax_set("c_type_kw") | (
        conv.syntax_set("qualifiers") - conv.syntax_union("const_tok", "const_kw", "ptr_drop_qual"))
    return any(word in own or not word.isidentifier() for word in c_type.split())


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


def _has_bad_alias(name: str, unit: RawUnit, conv: Convention, type_ranges: dict[str, tuple[int, int]] | None,
                   raw_bool: str) -> bool:
    """Whether a header declares a type of the conventions as something else than the number that they have for it."""
    known, is_c = conv.type_maps.get(name, {}), conv.reader == "c"
    for td in () if known.get("valueRecord") else _declared(name, "", unit):
        if td is None or td.kind != "type_alias" or td.target is None:
            return td is None or is_c and td.kind != "type_alias"
        tgt, number = td.target, conv.type_maps.get(td.target.base)
        if is_c and (tgt.pointers > 0 or tgt.array_len is not None or tgt.fn_ptr or tgt.c_tag):
            return True
        if number is None and (not tgt.base or _has_keyword(tgt.base, conv)):
            return True
        if number and is_c and known and not _compat_scalar(known, number["to"], type_ranges, raw_bool):
            return True
    return False


def enum_scalar(ref: RawTypeRef, conv: Convention, unit: RawUnit) -> str:
    """The integer that a C `choice_set` (typedef or named tag) is declared with, or that holds its values."""
    if ref.pointers != 0 or conv.reader != "c" or ref.c_tag not in ("", conv.first_token("enum_kw")):
        return ""
    td = (unit.tags if ref.c_tag else unit.types).get(ref.base)
    if td is None or td.kind != "choice_set" or td.eval_failed or not td.variants:
        return ""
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
    seen, cur, const = set(), ref, conv.first_token("const_tok")
    while not cur.c_tag and cur.base in unit.types and cur.base not in seen:
        td, tm_e = unit.types[cur.base], conv.type_maps.get(cur.raw) or conv.type_maps.get(cur.base) or {}
        if conv.reader == "c" and td.kind != "type_alias" and tm_e and not tm_e.get("valueRecord"):
            return RawTypeRef("<unbindable>", "<unbindable>")
        out_h = cur.pointers >= 2 and has_specific_handle(f"{cur.base} {'*' * (cur.pointers - 1)}", cur.c_tag)
        in_tm = (cur.raw in conv.type_maps or cur.base in conv.type_maps) and not _has_bad_alias(
            cur.base, unit, conv, type_ranges, raw_bool)
        if has_specific_handle(cur.raw, cur.c_tag) or has_specific_handle(cur.base, cur.c_tag) or out_h or in_tm:
            a_top_c, a_nl = _alias_props(cur.base, unit)
            mk_c = (cur.pointers > 0 or cur.array_len is not None) and not cur.is_const and a_top_c
            nl = cur.nullable if (cur.nullable is not None or cur.pointers > 0) else a_nl
            in_nl = cur.inner_null if (cur.inner_null is not None or cur.pointers == 0) else a_nl
            raw = f"{const} {cur.raw}" if mk_c and const and cur.pointers else cur.raw
            return replace(cur, raw=raw, is_const=cur.is_const or mk_c, nullable=nl, inner_null=in_nl)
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
        if tgt.seq_elem and not tgt.base:
            raw = tgt.raw
        elif mid_c and const:
            raw = f"{const + ' ' if tgt.is_const else ''}{tgt.base} * {const} *"
        else:
            raw = f"{const + ' ' if const and is_c and ptrs else ''}{tgt.base}{' ' + '*' * ptrs if ptrs else ''}"
            raw = f"{raw} [{arr_len}]" if arr_len is not None else raw
        in_nl = (cur.inner_null if cur.inner_null is not None
                 else ((tgt.nullable if tgt.nullable is not None else tgt.inner_null)
                       if cur.pointers > 0 else tgt.inner_null))
        cur = RawTypeRef(
            raw, tgt.base, ptrs, is_c, cur.nullable if cur.nullable is not None else tgt.nullable,
            arr_len, cur.fn_ptr or tgt.fn_ptr, cur.sal_dir, cur.sal_count, cur.ownership_attr,
            cur.is_promise or tgt.is_promise, cur.seq_elem or tgt.seq_elem,
            cur.in_nonnull_region or tgt.in_nonnull_region, cur.sal_bytes or tgt.sal_bytes,
            in_nl, cur.c_tag or tgt.c_tag, top_c, cur.mid_const or tgt.mid_const or mid_c, (*cur.dims, *tgt.dims),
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
    check_bind(lent and bool(h.release) and not h.retain,
               f"C keeps the '{ref.raw}' that it gives, and '{h.name}' would end it: it needs 'retain'")
    return "borrowed" if lent else ""


def _is_number_array(ref: RawTypeRef, conv: Convention, raw_void: str) -> bool:
    known = conv.type_maps.get(ref.base, {"to": raw_void})
    return (not ref.c_tag and not ref.sal_count and ref.pointers == 0 and (ref.array_len or 0) > 0
            and not known.get("valueRecord") and known["to"] != raw_void)


def is_valid_out_array(ref: RawTypeRef, po: str, conv: Convention, raw_void: str) -> bool:
    """True when a fixed-size C array parameter qualifies as a safe non-const scalar `out_array`."""
    return _is_number_array(ref, conv, raw_void) and not ref.is_const and (po == "out_array" or not po and any(
        r.get("elem") == ref.base and int(r.get("count", "0")) == ref.array_len for r in conv.rules_of("out_array")))


def is_valid_in_array(ref: RawTypeRef, po: str, conv: Convention, raw_void: str) -> bool:
    """True when a fixed-size C array parameter qualifies as a safe `in_array` override."""
    return po == "in_array" and _is_number_array(ref, conv, raw_void)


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


def function_named(name: str, unit: RawUnit) -> RawFunc | None:
    """The function type of a typedef, or of a field, as in `pw_stream_events.process`."""
    owner, _, field = name.rpartition(".")
    fields = fields_of(RawTypeRef(owner, owner, c_tag="" if owner in unit.types else owner), unit)
    return function_of(next((each.type for each in fields if each.name == field), RawTypeRef("", name)), unit)


def norm_handle_key(raw: str, const_tok: str) -> str:
    """Normalizes a foreign handle type spelling for collision detection across distinct foreign types."""
    s = " ".join(raw.split())
    if const_tok and s.startswith(const_tok + " "):
        s = s[len(const_tok) + 1:].strip()
    return s


def is_non_handle_type(raw: str, c_tag: str, unit: RawUnit, conv: Convention, raw_type: str, raw_ptr: str,
                       raw_void: str, no_aggregate: bool, allow_union: bool, no_tag: bool) -> bool:
    """Whether the C type `raw` is one that a class with a `raw_type` can't hold: an enum, a function, an array, a
    number of another type, or a struct itself where the class has a pointer. A typedef counts as the type it means."""
    stars, has_star = raw.count("*"), raw.strip().endswith("*")
    is_c, is_ptr = conv.reader == "c", raw_type == raw_ptr
    is_number, bad_tags = is_c and not is_ptr, {conv.first_token("enum_kw"), conv.first_token("union_kw")} - {""}
    no_struct = lambda stars: no_aggregate or is_number or is_ptr and stars == 0
    base = norm_handle_key(raw.strip().rstrip("*").strip(), conv.first_token("const_tok"))
    if (c_tag in bad_tags or c_tag and (no_tag or no_struct(stars)) or is_number and stars > 0
            or not c_tag and base in conv.type_maps or is_c and _has_keyword(base, conv)):
        return True
    for td in _declared(base, c_tag, unit):
        if (td is None or td.kind in ("choice_set", "callable_sig", "union_agg")
                or td.kind == "ptr_union" and not (is_ptr and allow_union)
                or td.kind == "aggregate" and no_struct(stars)):
            return True
        if td.kind != "type_alias" or td.target is None:
            return False
        tgt = td.target
        stars += tgt.pointers
        if (not tgt.base or tgt.fn_ptr is not None or tgt.array_len is not None or tgt.seq_elem or tgt.is_promise
                or has_star and (tgt.pointers > 0 or tgt.is_const) or is_number and stars > 0 or is_ptr and stars >= 2
                or tgt.c_tag in bad_tags or tgt.c_tag and no_struct(stars)
                or conv.reader not in ("c", "java") and (tgt.nullable is True or not tgt.base.isidentifier())):
            return True
        known = None if tgt.c_tag else conv.type_maps.get(tgt.base)
        if known and is_ptr and (has_star or stars == 0 or known["to"] != raw_void):
            return True
        if known and not is_ptr and (not is_c or stars > 0 or known["to"] != raw_type):
            return True
        if known is None and is_c and _has_keyword(tgt.base, conv):
            return True
    return False


def is_ptr_union_val(base: str, c_tag: str, unit: RawUnit) -> bool:
    """True when `base` (walking typedef aliases) resolves by value to a C transparent pointer union."""
    for td in _declared(base, c_tag, unit):
        if td is None or td.kind == "ptr_union" or td.target is None or td.target.pointers:
            return td is not None and td.kind == "ptr_union"
    return False


def fields_of(ref: RawTypeRef, unit: RawUnit) -> list[RawParam]:
    """The fields of a record that a program can name: those of a member without a name are the record's own."""
    known = (unit.tags if ref.c_tag else unit.types).get(ref.base)
    return [field for each in (known.fields if known else ())
            for field in ([each] if each.name or each.bits is not None else fields_of(each.type, unit))]


def argument_type(ref: RawTypeRef, unit: RawUnit, has_handle) -> RawTypeRef:
    """What a call passes to a parameter of the type `ref`: for a transparent union, what its first member takes."""
    known = None if ref.c_tag or ref.pointers or has_handle(ref.raw) else unit.types.get(ref.base)
    return known.fields[0].type if known is not None and known.kind == "ptr_union" and known.fields else ref


def validate_choice_set(cls, td, sym: str) -> tuple[str, list[tuple[str, int]]]:
    """The integer type of a C enum in btrc, and its names, each with its value: one at least, and no value twice."""
    check_bind(td.eval_failed, f"choice type '{sym}' has unevaluable variant expr")
    check_bind(not td.variants, f"choice type '{sym}' has no variants")
    under = cls._mp("rawI32")
    if td.underlying:
        ref = cls._resolve_alias(RawTypeRef(td.underlying, td.underlying))
        under = "" if ref.c_tag else cls.conv.type_maps.get(ref.raw, {}).get("to", "")
        check_bind(under not in cls.int_types, f"choice type '{sym}' has unsupported underlying type '{td.underlying}'")
    limits, used, found = cls.type_ranges.get(under), set(), {}
    for at, (name, value) in enumerate(td.variants):
        check_bind(value in found, f"choice type '{sym}' has duplicate variant value {value} on '{name}'")
        check_bind(limits is not None and not limits[0] <= value <= limits[1],
                   f"choice type '{sym}' variant '{name}' value {value} does not fit in '{under}'")
        found[value] = safe_name(name, at, used, cls.reserved)
    return under, [(name, value) for value, name in found.items()]


def int_literal(cls, value: str, sym: str) -> tuple[str, str]:
    """The type of an integer macro, for which C has none, and its number: `i64`, or `u64` for what only that holds."""
    number, types = parse_const_int(value), (cls._mp("rawI64"), cls._mp("rawU64"))
    check_bind(number is None, f"constant '{sym}' has non-literal value '{value}'")
    fits = [each for each in types if each in cls.type_ranges
            and cls.type_ranges[each][0] <= number <= cls.type_ranges[each][1]]
    check_bind(not fits, f"constant '{sym}' value '{value}' does not fit in '{types[0]}' or '{types[1]}'")
    return fits[0], str(number)


def check_helper_headers(handles: Iterable[HandleSpec], conv: Convention, unit: RawUnit) -> None:
    """Refuses a class whose retain or release function no header of the C file has, nor a prelude of the runtime."""
    known = {"", *(s.strip() for r in conv.rules_of("runtime_prelude") for s in r["symbols"].split(","))}
    for h in handles:
        for sym in (h.retain, "" if h.module else h.release):
            fn = unit.functions.get(sym)
            check_bind(sym not in known and unit.not_in_c(fn.header_path if fn else None),
                       f"handle '{h.name}' helper '{sym}' is not declared in any C11-included header")


def scalar_literal(cls, c: RawConst, sym: str, kind: str) -> str:
    """The number or flag of a constant that no C file can read, as btrc writes it."""
    number, flags = parse_const_int(c.value), [cls.surf.part("wrapper", each) for each in ("zeroBool", "trueBool")]
    if kind == cls._mp("rawBool"):
        check_bind(c.value not in flags and (number not in (0, 1) or c.c_tag == "long"),
                   f"constant '{sym}' has invalid flag literal '{c.value}'")
        return c.value if c.value in flags else flags[number]
    check_bind(number is None, f"non-C constant '{sym}' has non-literal value '{c.value}'")
    check_bind(kind not in cls.type_ranges, f"non-C constant '{sym}' cannot use scalar type '{kind}'")
    low, high = cls.type_ranges[kind]
    of_c = high >= 1 << 62 if c.c_tag == "int" else high < 1 << 62 if c.c_tag == "long" else False
    check_bind(not low <= number <= high or of_c, f"constant '{sym}' value '{c.value}' mismatches type '{kind}'")
    return str(number)
