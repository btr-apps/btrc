"""C11 declarator, type-reference, parameter-list, and attribute parser for foreign headers.

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts nullability,
ownership, SAL, and availability metadata, splits typedef bases and function prototypes, parses
recursive C/ObjC declarators and parameter lists, and collects unbindable declarator identifiers.
"""

from __future__ import annotations

from dataclasses import replace

from .bind_c_valid import valid_param_list
from .bind_scan import (C_TOKEN, match_angles, matched_close, skip_angle, skip_balanced, split_delim, strip_angles,
                        strip_array_dims)
from .conventions import Convention, RawFunc, RawParam, RawTypeRef

PARAM_NUMBERS = frozenset("(),0123456789")


def parse_c_type_ref(toks: list[str], meta: dict, assume_nonnull: bool, conv: Convention,
                     s_const: frozenset[str], s_c_tags: frozenset[str], arr_len: int | None = None,
                     extra_ptrs: int = 0, top_const: bool = False, allow_angle: bool = False) -> RawTypeRef:
    """Builds a `RawTypeRef` from cleaned C/ObjC/SAL type tokens and extracted attribute metadata."""
    toks = strip_angles(toks) if allow_angle else toks
    stars = [i for i, t in enumerate(toks) if t == "*"]
    ptrs = len(stars) + extra_ptrs
    first_star = stars[0] if stars else len(toks)
    last_star = len(toks) if extra_ptrs else (stars[-1] if stars else len(toks))
    base_const = any(t in s_const for t in (toks[:first_star] if ptrs else toks))
    mid_const = ptrs == 2 and bool(stars) and any(
        t in s_const for t in toks[first_star + 1:(stars[1] if len(stars) >= 2 else len(toks))])
    is_const = base_const or mid_const or any(t in s_const for t in (toks[:last_star] if ptrs else toks))
    tc = top_const or (ptrs > 0 and not extra_ptrs and any(t in s_const for t in toks[last_star + 1:]))
    c_tag = next((t for t in toks if t in s_c_tags), "")
    if c_tag and c_tag in conv.syntax_set("struct_kw"):
        c_tag = conv.first_token("struct_kw")
    skip = s_const | s_c_tags | conv.syntax_set("ptr_drop_qual")
    base_toks = [t for t in toks if t != "*" and t not in skip]
    base = " ".join(base_toks).strip()
    if len(base_toks) > 1 and base not in conv.type_maps:
        sb = tuple(sorted(base_toks))
        base = next((k for k in conv.type_maps if " " in k and tuple(sorted(k.split())) == sb), base)
    c_tok = conv.first_token("const_tok")
    if mid_const and c_tok:
        raw = " ".join(([c_tok] if base_const else []) + ([base] if base else []) + ["*", c_tok, "*"])
    else:
        raw = " ".join(([c_tok] if is_const and ptrs and c_tok else []) + ([base] if base else []))
        raw = f"{raw} {'*' * ptrs}" if ptrs else raw
    raw = f"{raw} [{arr_len}]" if arr_len is not None else raw
    inner_null, outer_null = meta.get("inner_null"), meta.get("nullable")
    nv = outer_null if ptrs >= 2 else (outer_null if outer_null is not None else inner_null)
    nullable = False if (nv is None and assume_nonnull and ptrs == 1) else nv
    return RawTypeRef(raw, base, ptrs, is_const, nullable, arr_len, None, meta.get("sal_dir", ""),
                      meta.get("sal_count", ""), meta.get("own", ""), in_nonnull_region=assume_nonnull,
                      sal_bytes=bool(meta.get("sal_bytes")), inner_null=inner_null, c_tag=c_tag,
                      top_const=tc, mid_const=mid_const)


def split_typedef_base(toks: list[str], conv: Convention, s_const: frozenset[str],
                       s_c_tags: frozenset[str], allow_angle: bool = False) -> tuple[list[str], list[str]]:
    """Splits a C11/ObjC typedef's first declarator into `(base_specifiers, declarator_tokens)`."""
    s_at, s_tkw, s_to = conv.syntax_set("atomic_kw"), conv.syntax_set("c_type_kw"), conv.syntax_set("typeof_kw")
    t_quals = (conv.syntax_set("qualifiers") - s_tkw) | s_const | s_at
    spec_words = s_tkw | {w for k in conv.type_maps if " " in k for w in k.split()}
    k, n, saw_at_spec = 0, len(toks), False
    while k < n and toks[k] in t_quals:
        if toks[k] in s_at and k + 1 < n and toks[k + 1] == "(":
            k, saw_at_spec = skip_balanced(toks, k + 1, "(", ")"), True
            break
        k += 1
    if not saw_at_spec:
        if k < n and toks[k] in s_to and k + 1 < n and toks[k + 1] == "(":
            k = skip_balanced(toks, k + 1, "(", ")")
        elif k < n and toks[k] in s_c_tags:
            k += 2 if k + 1 < n and toks[k + 1].isidentifier() else 1
        elif k < n and toks[k] in spec_words:
            while k + 1 < n and toks[k] in (spec_words | t_quals):
                k = skip_balanced(toks, k + 1, "(", ")") if toks[k] in s_at and toks[k + 1] == "(" else k + 1
        elif k < n and toks[k].isidentifier():
            k += 1
            if allow_angle and k < n and toks[k] == "<" and (ang := skip_angle(toks, k)) is not None:
                k = ang[0]
    while k < n and toks[k] in t_quals:
        k = skip_balanced(toks, k + 1, "(", ")") if toks[k] in s_at and k + 1 < n and toks[k + 1] == "(" else k + 1
    return toks[:k], toks[k:]


def _valid_fn_suf(suf: list[str], ctx: tuple, is_fnptr: bool, depth: int = 0) -> bool:
    return matched_close(suf, 0, "(", ")") == len(suf) and valid_param_list(suf[1:-1], ctx, is_fnptr, depth + 1)


def parse_c_declarator(toks: list[str], block_ops: frozenset[str], drop_quals: frozenset[str],
                       eval_fn, s_const: frozenset[str], forbid: frozenset[str], bad_quals: frozenset[str],
                       p_ctx: tuple, depth: int = 0) -> tuple[str, int, str, int | None, bool, bool, bool, str] | None:
    """Parses a C/ObjC declarator into `(name, ptrs, kind, arr_len, had_arr, ptr_const, top_const, shape)`."""
    if depth > 64:
        return None
    i, ptrs, is_blk, c_seen, p_const, has_bad = 0, 0, False, False, False, False
    while i < len(toks) and (toks[i] == "*" or toks[i] in block_ops
                             or (ptrs > 0 and (toks[i] in drop_quals or toks[i] in bad_quals))):
        if toks[i] == "*" or toks[i] in block_ops:
            is_blk, p_const, ptrs, c_seen = (is_blk or toks[i] in block_ops), (p_const or c_seen), ptrs + 1, False
        elif toks[i] in bad_quals:
            if toks[i] in p_ctx[3] and i + 1 < len(toks) and toks[i + 1] == "(":
                return None
            has_bad = True
        elif toks[i] in s_const:
            c_seen = True
        i += 1
    if not (core := toks[i:]):
        return None
    if core[0] == "(":
        if (rp := matched_close(core, 0, "(", ")")) < 0:
            return None
        sub = parse_c_declarator(core[1:rp - 1], block_ops, drop_quals, eval_fn, s_const, forbid, bad_quals,
                                 p_ctx, depth + 1)
        if sub is None:
            return None
        name, sp, sk, sa, sh, spc, stc, sshape = sub
        pc, tc = (p_const or spc or (c_seen and sp > 0)), (stc if sp > 0 else (stc or c_seen))
        rk, suf = ("unbindable" if (has_bad or sk == "unbindable") else sk), core[rp:]
        if suf and suf[0] == "(":
            if sshape in ("fn", "arr") or not _valid_fn_suf(suf, p_ctx, sshape == "ptr", depth):
                return None
            return (name, ptrs + sp, "unbindable" if rk == "unbindable" else "callable", None, False, pc, tc,
                    "ptr" if ptrs else "fn")
        if suf and suf[0] == "[":
            if sshape == "fn":
                return None
            head, alen, harr = strip_array_dims(["_"] + suf, eval_fn)
            if not harr or head != ["_"]:
                return None
            out_s = "ptr" if ptrs else "arr"
            if sp > 0 or rk != "plain" or sh:
                return name, ptrs + sp, "ptr_array" if (sp > 0 and rk == "plain") else rk, 0, True, pc, tc, out_s
            return name, ptrs, "plain", alen, harr, pc, tc, out_s
        k_out = "unbindable" if rk == "unbindable" else ("callable" if is_blk else rk)
        return (name, ptrs + sp, k_out, sa, sh, pc, tc, "ptr" if ptrs else sshape) if not suf else None
    if not core[0].isidentifier() or core[0] in forbid or core[0] in drop_quals or core[0] in bad_quals:
        return None
    name, suf = core[0], core[1:]
    ck = "unbindable" if has_bad else "callable"
    if suf and suf[0] == "(":
        return (name, ptrs, ck, None, False, p_const, c_seen, "ptr" if ptrs else "fn") if _valid_fn_suf(
            suf, p_ctx, False, depth) else None
    if is_blk:
        return (name, ptrs, ck, None, False, p_const, c_seen, "ptr") if not suf else None
    if suf and suf[0] == "[":
        head, alen, harr = strip_array_dims([name] + suf, eval_fn)
        if not harr or head != [name]:
            return None
        return name, ptrs, "unbindable" if has_bad else "plain", alen, harr, p_const, c_seen, "ptr" if ptrs else "arr"
    return (name, ptrs, "unbindable" if has_bad else "plain", None, False, p_const, c_seen,
            "ptr" if ptrs else "plain") if not suf else None


OWNERS = {"retained": "returns_retained", "not_retained": "returns_not_retained", "consumed": "consumed"}


def clean_attrs(toks: list[str], conv: Convention, s_ign: frozenset[str], s_bare: frozenset[str] = frozenset(),
                allow_angle: bool = False) -> tuple[list[str], dict]:
    """Extracts nullability, ownership, SAL, and availability attrs while keeping pointee vs outer nullability."""
    out = []
    meta = {"nullable": None, "inner_null": None, "own": "", "sal_dir": "", "sal_count": "", "sal_bytes": False,
            "avail": ""}
    (s_in_r, s_out_w, s_in, s_out, s_opt, s_nl, s_nn, s_sbytes, s_avail, s_bavail, s_stor) = (
        conv.syntax_set(r) for r in ("sal_in_reads", "sal_out_writes", "sal_in", "sal_out", "sal_opt", "nullable",
                                     "nonnull", "sal_bytes", "avail_macro", "bare_avail", "storage"))
    owners = {each: own for own, role in OWNERS.items() for each in conv.syntax_set(role)}
    s_skip_p = s_ign | s_avail | s_in_r | s_out_w
    ang = match_angles(toks) if (allow_angle and "<" in toks) else {}
    last_star, idx, n, kind, s_mode, s_kind = (
        -1, 0, len(toks), "", conv.syntax_set("attribute_mode"), conv.syntax_set("attribute_type"))
    while idx < n:
        if idx in ang:
            idx = ang[idx]
        elif toks[idx] == "[":
            idx = skip_balanced(toks, idx, "[", "]")
        elif toks[idx] in s_skip_p and idx + 1 < n and toks[idx + 1] == "(":
            idx = skip_balanced(toks, idx + 1, "(", ")")
        else:
            last_star, idx = (idx if toks[idx] == "*" else last_star), idx + 1
    i = 0
    while i < n:
        t = toks[i]
        if i in ang and (sa := skip_angle(toks, i)) is not None:
            out.extend(("<", *clean_attrs(sa[1], conv, s_ign, s_bare, False)[0], ">"))
            i = ang[i]
        elif t in s_nn and toks[i + 1:i + 2] == ["("] and PARAM_NUMBERS.issuperset(
                "".join(toks[i + 1:(end := skip_balanced(toks, i + 1, "(", ")"))])):
            i = end  # glibc's `__nonnull ((1, 2))`: those parameters are never null, and the result still can be
        elif t in s_nl or t in s_nn:
            nv = t in s_nl
            if t in s_out:
                meta["inner_null"], meta["sal_dir"] = nv, "out"
            elif last_star >= 0 and i < last_star and out:
                meta["inner_null"] = nv
            else:
                meta["nullable"] = nv
            i += 1
        elif t in owners:
            meta["own"], i = owners[t], i + 1
        elif t in s_in_r or t in s_out_w or t in s_in or t in s_out:
            meta["sal_dir"] = "out" if (t in s_out_w or t in s_out) else "inp"
            if t in s_opt:
                meta["nullable"], meta["inner_null"] = True, (True if t in s_out else meta["inner_null"])
            meta["sal_bytes"], i = (meta["sal_bytes"] or t in s_sbytes), i + 1
            if (t in s_in_r or t in s_out_w) and i < n and toks[i] == "(":
                if (end := matched_close(toks, i, "(", ")")) > 0:
                    meta["sal_count"], i = "".join(toks[i + 1:end - 1]).strip(), end
                else:
                    i = n
        elif t in s_avail:
            if i + 1 < n and toks[i + 1] == "(":
                end = matched_close(toks, i + 1, "(", ")")
                meta["avail"], i = (" ".join(toks[i + 2:end - 1]), end) if end > 0 else (meta["avail"], n)
            else:
                meta["avail"], i = t, i + 1
        elif t in s_bavail:
            meta["avail"], i = t, i + 1
        elif t in s_bare or t in s_stor:
            i += 1
        elif t in s_ign:
            end = skip_balanced(toks, i + 1, "(", ")") if i + 1 < n and toks[i + 1] == "(" else i + 1
            meta["own"] = next((owners[tok] for tok in toks[i:end] if tok in owners), meta["own"])
            since = [" ".join(toks[j + 2:skip_balanced(toks, j + 1, "(", ")") - 1]) for j in range(i, end - 2)
                     if toks[j] in s_avail and toks[j + 1] == "("]
            meta["avail"] = "; ".join(filter(None, (meta["avail"], *since)))
            kind, i = next((toks[j + 2 * (toks[j] in s_mode)] for j in range(i, end - 2)
                            if toks[j] in s_kind or toks[j] in s_mode and toks[j + 1] == "("), kind), end
        else:
            out.append(t)
            i += 1
    if kind:  # another type than its words say, and none that is known if no rule has it
        rule = next((each for each in conv.rules_of("mode") if kind in each["names"].split(",")), {"of": "", "to": ""})
        out = ([] if rule["of"] in out else [kind]) + [rule["to"] if tok == rule["of"] else tok for tok in out]
    return out, meta


def is_ptr_only_union(raw_members: list[list[str]], reader, assume_nonnull: bool, outer: list[str]) -> bool:
    """True iff a C union has a transparent-union attr/macro without other `(...)` attrs and only pointer fields."""
    cs = reader.conv.syntax_set
    s_tu_mac, s_tu_attr, s_gnu = cs("transparent_union_macro"), cs("transparent_union_attr"), cs("gnu_attr")
    has_tu, i = False, 0
    while i < len(outer):
        if outer[i] in s_tu_mac:
            has_tu, i = True, i + 1
        elif outer[i] == "(":
            if (rp := matched_close(outer, i, "(", ")")) < 0:
                return False
            inner = outer[i + 1:rp - 1]
            if (i == 0 or outer[i - 1] not in s_gnu or len(inner) < 3 or inner[0] != "(" or inner[-1] != ")"
                    or not all(t in s_tu_attr for t in inner[1:-1])):
                return False
            has_tu, i = True, rp
        else:
            i += 1
    if not has_tu:
        return False
    count = 0
    for cur in raw_members:
        if "(" in cur:
            return False
        cl, meta = reader._clean_attrs(cur)
        if not cl:
            continue
        count += 1
        if ({"{", "(", "[", ",", ":"} & set(cl)) or len(cl) < 2 or not cl[-1].isidentifier() or (
                reader._parse_type_ref(cl[:-1], meta, assume_nonnull).pointers < 1):
            return False
    return count > 0


def never_null(toks: list[str], count: int, conv: Convention) -> frozenset[int]:
    """The positions of the parameters that a function's attributes call never null: all `count` if one lists none."""
    found, names = set(), conv.syntax_set("nonnull")
    for i, t in enumerate(toks):
        if t in names and toks[i + 1:i + 2] == ["("]:
            found.update(int(n) - 1 for n in toks[i + 2:skip_balanced(toks, i + 1, "(", ")")] if n.isdecimal())
        elif t in names and toks[i - 1] in ("(", ","):
            found.update(range(count))
    return frozenset(found)


def declared_again(was: RawFunc | None, now: RawFunc) -> RawFunc:
    """A function with what each of its declarations says of ownership and null: a later one needn't repeat it."""
    def both(old: RawTypeRef, new: RawTypeRef) -> RawTypeRef:
        return replace(new, ownership_attr=new.ownership_attr or old.ownership_attr,
                       nullable=old.nullable if new.nullable is None else new.nullable,
                       inner_null=old.inner_null if new.inner_null is None else new.inner_null,
                       in_nonnull_region=new.in_nonnull_region or old.in_nonnull_region)

    if was is None or len(was.params) != len(now.params):
        return now
    return replace(now, result=both(was.result, now.result), availability=now.availability or was.availability,
                   params=[replace(new, type=both(old.type, new.type)) for old, new in zip(was.params, now.params)],
                   never_null=was.never_null | now.never_null)


def parse_c_params(reader, toks: list[str], assume_nonnull: bool, depth: int = 0) -> tuple[list[RawParam], bool]:
    """Parses a C function parameter list into `(params, is_variadic)`."""
    if depth > 64:
        return [], False
    chunks = split_delim(toks, ",", allow_angle=bool(reader.s_objc_if))
    s_void = reader.conv.syntax_set("void_tok")
    if not chunks or (len(chunks) == 1 and len(chunks[0]) == 1 and chunks[0][0] in s_void):
        return [], False
    params, variadic = [], False
    s_var, s_qual = reader.conv.syntax_set("varargs"), reader.conv.syntax_set("qualifiers")
    for ch in chunks:
        if len(ch) == 1 and ch[0] in s_var:
            variadic = True
            continue
        cl, meta = reader._clean_attrs(ch)
        if reader.s_objc_if and "<" in cl:
            cl = strip_angles(cl)
        if not cl:
            continue
        lp = next((i for i, t in enumerate(cl) if t == "("), -1)
        if lp > 0 and lp + 1 < len(cl) and (cl[lp + 1] == "*" or cl[lp + 1] in reader.s_block):
            if (rp1 := matched_close(cl, lp, "(", ")")) > 0:
                if (rp1 < len(cl) and cl[rp1] == "(") or cl[lp + 1] in reader.s_block:
                    inner = [tok for tok in cl[lp + 2:rp1 - 1] if tok not in s_qual]
                    pname = next(filter(str.isidentifier, inner), "")
                    rp2 = (matched_close(cl, rp1, "(", ")") - 1
                           if rp1 < len(cl) and cl[rp1] == "(" else rp1)
                    fp_p, fp_v = (parse_c_params(reader, cl[rp1 + 1:rp2], assume_nonnull, depth + 1)
                                  if rp2 > rp1 else ([], False))
                    fn = RawFunc(pname, reader._parse_type_ref(cl[:lp], {}, assume_nonnull), fp_p, fp_v, "c_fn")
                    tref = RawTypeRef(" ".join(cl), pname or "cb", 1, fn_ptr=None if "*" in inner else fn,
                                      nullable=meta["nullable"], in_nonnull_region=assume_nonnull,
                                      array_len=0 if "[" in inner else None)
                    params.append(RawParam(pname, tref))
                    continue
                if rp1 == len(cl):
                    cl = cl[:lp] + cl[lp + 1:rp1 - 1]
        arr_len, decayed = None, 0
        if cl.count("[") == 1 and cl[-1] == "]":
            bi = cl.index("[")
            if not (inner_b := [t for t in cl[bi + 1:-1] if t not in reader.drop_quals]):
                decayed, cl = 1, cl[:bi]
            elif (arr_len := reader._eval(" ".join(inner_b))) is not None:
                cl = cl[:bi]
        pname = ""
        if (len(cl) >= 2 and cl[-1].isidentifier() and cl[-1] not in s_qual and cl[-1] not in s_void
                and cl[-1] not in reader.s_forbid and cl[-1] not in reader.drop_quals and cl[-2] not in reader.s_c_tags
                and cl[-1] not in reader.conv.type_maps and cl[-1] not in reader.unit.types):
            pname, cl = cl[-1], cl[:-1]
        params.append(RawParam(pname, reader._parse_type_ref(cl, meta, assume_nonnull, arr_len, decayed)))
    return params, variadic


def parse_variadic_types(c_types: list[str], conv: Convention) -> list[RawParam]:
    """Parses explicit manifest `variadic = [...]` C type strings into `RawParam` entries."""
    s_const = conv.syntax_union("const_tok", "const_kw")
    s_c_tags = conv.syntax_union("struct_kw", "union_kw", "enum_kw")
    out: list[RawParam] = []
    for idx, spec in enumerate(c_types):
        toks = C_TOKEN.findall(spec)
        out.append(RawParam(f"varg{idx}", parse_c_type_ref(toks, {}, False, conv, s_const, s_c_tags)))
    return out


def declarations(toks: list[str]) -> list[list[str]]:
    """A declaration for each name of a field's: `int a` and `int *b[2]` for `int a, *b[2]`."""
    first, *rest = split_delim(toks, ",")
    end = next((i - (tok == "[") for i, tok in enumerate(first) if tok in ("*", "(", "[")), len(first) - 1)
    return [first, *([*first[:end], *each] for each in rest)]


def parse_callable_sig(reader, name: str, base_spec: list[str], decl_toks: list[str], dm: dict,
                       assume_nonnull: bool) -> RawFunc | None:
    """Parses a simple `typedef R (*Name)(params...)` callable declarator into its `RawFunc`."""
    lp = next((i for i, t in enumerate(decl_toks)
               if t == "(" and matched_close(decl_toks, i, "(", ")") == len(decl_toks)), -1)
    if lp < 4 or decl_toks[lp - 1] != ")":
        return None
    gl = next((i for i in range(lp - 1, -1, -1)
               if decl_toks[i] == "(" and matched_close(decl_toks, i, "(", ")") == lp), -1)
    if gl < 0 or any(t in ("(", ")") for t in decl_toks[:gl]):
        return None
    inner = decl_toks[gl + 1:lp - 1]
    if len(inner) < 2 or inner[0] not in reader._ptr_ops or inner[-1] != name or any(
            t not in reader.drop_quals for t in inner[1:-1]):
        return None
    ret = reader._parse_type_ref(base_spec + decl_toks[:gl], dm, assume_nonnull)
    params, variadic = parse_c_params(reader, decl_toks[lp + 1:-1], assume_nonnull)
    return RawFunc(name, ret, params, variadic, "c_fn")
