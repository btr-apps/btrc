"""C11 declarator, type-reference, parameter-list, and attribute parser for foreign headers.

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts nullability,
ownership, SAL, and availability metadata, splits typedef bases and function prototypes, parses
recursive C/ObjC declarators and parameter lists, and collects unbindable declarator identifiers.
"""

from __future__ import annotations

from .bind_scan import (collect_failed_ids, has_top_tok, is_ptr_group, matched_close, skip_angle, skip_balanced,
                        split_commas_strict, split_delim, strip_angles, strip_array_dims)
from .conventions import Convention, RawFunc, RawParam, RawTypeRef


def parse_c_type_ref(toks: list[str], meta: dict, assume_nonnull: bool, conv: Convention,
                     s_const: frozenset[str], s_c_tags: frozenset[str],
                     arr_len: int | None = None, extra_ptrs: int = 0, top_const: bool = False) -> RawTypeRef:
    """Builds a `RawTypeRef` from cleaned C/ObjC/SAL type tokens and extracted attribute metadata."""
    toks = strip_angles(toks)
    last_star = len(toks) if extra_ptrs else max((i for i, t in enumerate(toks) if t == "*"), default=len(toks))
    ptrs = sum(1 for t in toks if t == "*") + extra_ptrs
    is_const = any(t in s_const for t in (toks[:last_star] if ptrs else toks))
    tc = top_const or (ptrs > 0 and not extra_ptrs and any(t in s_const for t in toks[last_star + 1:]))
    c_tag = next((t for t in toks if t in s_c_tags), "")
    skip = s_const | s_c_tags | conv.syntax_set("ptr_drop_qual")
    base_toks = [t for t in toks if t != "*" and t not in skip]
    base = " ".join(base_toks).strip()
    if len(base_toks) > 1 and base not in conv.type_maps:
        sb = tuple(sorted(base_toks))
        base = next((k for k in conv.type_maps if " " in k and tuple(sorted(k.split())) == sb), base)
    c_tok = conv.first_token("const_tok")
    raw = " ".join(([c_tok] if is_const and ptrs and c_tok else []) + ([base] if base else []))
    raw = f"{raw} {'*' * ptrs}" if ptrs else raw
    raw = f"{raw} [{arr_len}]" if arr_len is not None else raw
    inner_null, outer_null = meta.get("inner_null"), meta.get("nullable")
    nv = outer_null if ptrs >= 2 else (outer_null if outer_null is not None else inner_null)
    nullable = False if (nv is None and assume_nonnull and ptrs == 1) else nv
    return RawTypeRef(raw, base, ptrs, is_const, nullable, arr_len, None, meta.get("sal_dir", ""),
                      meta.get("sal_count", ""), meta.get("own", ""), in_nonnull_region=assume_nonnull,
                      sal_bytes=bool(meta.get("sal_bytes")), inner_null=inner_null, c_tag=c_tag, top_const=tc)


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
        k += 1
    return toks[:k], toks[k:]


def _valid_c_decl(rest: list[str], ctx: tuple, allow_name: bool, known_spec: bool,
                  in_atomic: bool = False, had_qual: bool = False, depth: int = 0) -> str:
    """Validates a C11/ObjC declarator tail, returning `""` (invalid) or outer shape `plain`/`ptr`/`fn`/`arr`."""
    if depth > 64:
        return ""
    p_quals, type_kw, tag_kw, s_at, known_fn, allow_angle, _, ptr_ops = ctx
    i, n, seen_ptr, last_qual = 0, len(rest), False, False
    while i < n and (rest[i] in ptr_ops or (seen_ptr and rest[i] in p_quals)):
        if rest[i] in s_at and (in_atomic or (i + 1 < n and rest[i + 1] == "(")):
            return ""
        seen_ptr, last_qual, i = (seen_ptr or rest[i] in ptr_ops), (rest[i] in p_quals), i + 1
    if in_atomic and last_qual:
        return ""
    if i == n:
        return "" if (in_atomic and had_qual and not seen_ptr) else ("ptr" if seen_ptr else "plain")
    has_ptr_group, shape = False, "plain"
    if rest[i].isidentifier() and allow_name and rest[i] not in (p_quals | type_kw | tag_kw):
        if in_atomic and had_qual and not seen_ptr:
            return ""
        i += 1
    elif rest[i] == "(":
        if (rp := matched_close(rest, i, "(", ")")) < 0:
            return ""
        inner = rest[i + 1:rp - 1]
        if inner and inner[0] in ptr_ops:
            has_ptr_group = True
            if not (shape := _valid_c_decl(inner, ctx, allow_name, known_spec, in_atomic, False, depth + 1)):
                return ""
        elif in_atomic or not known_spec:
            return ""
        elif not inner or inner[0] in (p_quals | type_kw | tag_kw) or (
                known_fn is not None and known_fn(inner[0])) or has_top_tok(inner, (",",), allow_angle):
            if not _valid_param_list(inner, ctx, False, depth + 1):
                return ""
            shape = "fn"
        elif not (shape := _valid_c_decl(inner, ctx, allow_name, known_spec, False, False, depth + 1)):
            return ""
        if in_atomic and had_qual and not (seen_ptr or has_ptr_group):
            return ""
        i = rp
    elif rest[i] != "[" or in_atomic:
        return ""
    while i < n:
        if rest[i] not in ("[", "(") or (in_atomic and not has_ptr_group):
            return ""
        if shape == "fn" or (shape == "arr" and rest[i] == "("):
            return ""
        if (end := matched_close(rest, i, rest[i], "]" if rest[i] == "[" else ")")) < 0:
            return ""
        if rest[i] == "(":
            if not _valid_param_list(rest[i + 1:end - 1], ctx, True, depth + 1):
                return ""
            shape = "fn"
        else:
            shape = "arr"
        i = end
    return "ptr" if seen_ptr else shape


def valid_c_param(ch: list[str], ctx: tuple, req_known: bool, allow_name: bool = True,
                  in_atomic: bool = False, depth: int = 0, objc_only: bool = False) -> bool:
    """Validates one C11/ObjC parameter declaration, `_Atomic(...)` type-name, or ObjC `<...>` type argument."""
    if depth > 64:
        return False
    p_quals, type_kw, tag_kw, s_at, known_fn, allow_angle, is_objc, _ = ctx
    k, n, seen_spec, saw_td, known_spec, had_qual = 0, len(ch), False, False, False, False
    while k < n:
        t = ch[k]
        if not objc_only and t in s_at and k + 1 < n and ch[k + 1] == "(":
            if in_atomic:
                return False
            if seen_spec:
                break
            rp = matched_close(ch, k + 1, "(", ")")
            if rp <= k + 3 or not valid_c_param(ch[k + 2:rp - 1], ctx, req_known, False, True, depth + 1):
                return False
            seen_spec, saw_td, known_spec, k = True, True, True, rp
        elif t in p_quals:
            if in_atomic and t in s_at:
                return False
            had_qual, k = True, k + 1
        elif not objc_only and t in tag_kw and not seen_spec:
            k += 1
            has_tag = k < n and ch[k].isidentifier() and ch[k] not in (p_quals | type_kw | tag_kw)
            k += 1 if has_tag else 0
            has_body = k < n and ch[k] == "{"
            if has_body:
                if (rb := matched_close(ch, k, "{", "}")) < 0:
                    return False
                k = rb
            if not (has_tag or has_body):
                return False
            seen_spec, saw_td, known_spec = True, True, True
        elif not objc_only and t in type_kw and not saw_td:
            seen_spec, known_spec, k = True, True, k + 1
        elif not seen_spec and t.isidentifier() and t not in (type_kw | tag_kw):
            if objc_only and not is_objc(t):
                return False
            is_kn = known_fn is None or known_fn(t)
            if req_known and not objc_only and not is_kn:
                return False
            seen_spec, saw_td, known_spec, k = True, True, is_kn or objc_only, k + 1
            if allow_angle and is_objc(t) and k < n and ch[k] == "<":
                ang = skip_angle(ch, k)
                ach = None if ang is None else split_commas_strict(ang[1], True)
                if ach is None or not all(valid_c_param(a, ctx, True, False, False, depth + 1, True) for a in ach):
                    return False
                k = ang[0]
        else:
            break
    if objc_only:
        return seen_spec and all(x == "*" or x in p_quals for x in ch[k:])
    return seen_spec and bool(_valid_c_decl(ch[k:], ctx, allow_name, known_spec, in_atomic, had_qual, depth + 1))


def _valid_param_list(inner: list[str], ctx: tuple, is_fnptr: bool, depth: int = 0) -> bool:
    if depth > 64 or (chunks := split_commas_strict(inner, ctx[5])) is None:
        return False
    req_known = len(chunks) == 1 and not is_fnptr
    return all((ci == len(chunks) - 1 and ch == ["..."])
               or valid_c_param(ch, ctx, req_known, True, False, depth + 1) for ci, ch in enumerate(chunks))


def check_typedef_base(base_spec: list[str], p_ctx: tuple, s_at: frozenset[str], s_to: frozenset[str]) -> int:
    """Returns `0` (valid), `1` (`typeof` base), or `2` (malformed `_Atomic`/`<...>` base)."""
    if not base_spec:
        return 1
    if ("<" in base_spec or any(t in s_at for t in base_spec)) and not valid_c_param(base_spec, p_ctx, False, False):
        return 2
    return 1 if any(t in s_to for t in base_spec) else 0


def failed_decl_names(toks: list[str], ctx: tuple, depth: int = 0) -> list[str]:
    """Collects candidate declarator identifiers from an unparsed C declarator in O(N)."""
    p_quals, type_kw, tag_kw, s_at, _, allow_angle, _, ptr_ops = ctx
    skip_toks = p_quals | type_kw | tag_kw
    if depth > 64:
        return collect_failed_ids(toks, skip_toks)
    out, i, saw_id, prev_ptr_g = [], 0, False, False
    while i < len(toks):
        t = toks[i]
        if t in ("[", "{"):
            i, saw_id, prev_ptr_g = skip_balanced(toks, i, t, "]" if t == "[" else "}"), False, False
        elif t == "(":
            mc = matched_close(toks, i, "(", ")")
            rp, inner = (mc, toks[i + 1:mc - 1]) if mc >= 0 else (len(toks), toks[i + 1:])
            has_suf = mc >= 0 and rp < len(toks) and toks[rp] in ("(", "[")
            if mc >= 0 and (saw_id or prev_ptr_g) and not has_suf:
                if not _valid_param_list(inner, ctx, prev_ptr_g):
                    out.extend(collect_failed_ids(inner, skip_toks))
                i, saw_id, prev_ptr_g = rp, False, False
            else:
                recurse = (mc >= 0 and bool(inner) and inner[0] not in p_quals
                           and not has_top_tok(inner, (",",), allow_angle) and (not has_suf or inner[0] in ptr_ops))
                sub = failed_decl_names(inner, ctx, depth + 1) if recurse else collect_failed_ids(inner, skip_toks)
                out.extend(sub)
                pg = is_ptr_group(inner, ptr_ops, allow_angle, skip_toks, ctx[4]) if mc >= 0 else 0
                i, saw_id, prev_ptr_g = rp, (pg == 1), (pg == 2)
        else:
            if t.isidentifier() and t not in skip_toks:
                out.append(t)
                saw_id = True
            elif t in ptr_ops or t == "," or t in s_at:
                saw_id = False
            i, prev_ptr_g = i + 1, False
    return out


def _valid_fn_suf(suf: list[str], ctx: tuple, is_fnptr: bool, depth: int = 0) -> bool:
    return matched_close(suf, 0, "(", ")") == len(suf) and _valid_param_list(suf[1:-1], ctx, is_fnptr, depth + 1)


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
            if sshape in ("fn", "arr") or not _valid_fn_suf(suf, p_ctx, sshape == "ptr" or is_blk, depth):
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


def clean_attrs(toks: list[str], conv: Convention, s_ign: frozenset[str], s_bare: frozenset[str] = frozenset(),
                allow_angle: bool = False, depth: int = 0) -> tuple[list[str], dict]:
    """Extracts nullability, ownership, SAL, and availability attrs while keeping pointee vs outer nullability."""
    out = []
    meta = {"nullable": None, "inner_null": None, "own": "", "sal_dir": "", "sal_count": "", "sal_bytes": False,
            "avail": ""}
    (s_in_r, s_out_w, s_in, s_out, s_opt, s_nl, s_nn, s_sbytes, s_avail, s_bavail, s_stor, s_rr, s_rnr, s_co) = (
        conv.syntax_set(r) for r in ("sal_in_reads", "sal_out_writes", "sal_in", "sal_out", "sal_opt", "nullable",
                                     "nonnull", "sal_bytes", "avail_macro", "bare_avail", "storage",
                                     "returns_retained", "returns_not_retained", "consumed"))
    last_star, idx, n = -1, 0, len(toks)
    while idx < n:
        if allow_angle and toks[idx] == "<" and (ang := skip_angle(toks, idx)) is not None:
            idx = ang[0]
        else:
            last_star, idx = (idx if toks[idx] == "*" else last_star), idx + 1
    i = 0
    while i < n:
        t = toks[i]
        if allow_angle and t == "<" and (ang := skip_angle(toks, i)) is not None:
            inner_cl = ang[1] if depth > 64 else clean_attrs(ang[1], conv, s_ign, s_bare, True, depth + 1)[0]
            out.extend(("<", *inner_cl, ">"))
            i = ang[0]
        elif t in s_nl or t in s_nn:
            nv = t in s_nl
            if t in s_out:
                meta["inner_null"], meta["sal_dir"] = nv, "out"
            elif last_star >= 0 and i < last_star and out:
                meta["inner_null"] = nv
            else:
                meta["nullable"] = nv
            i += 1
        elif t in s_rr or t in s_rnr or t in s_co:
            meta["own"], i = ("retained" if t in s_rr else ("not_retained" if t in s_rnr else "consumed")), i + 1
        elif t in s_in_r or t in s_out_w or t in s_in or t in s_out:
            meta["sal_dir"] = "out" if (t in s_out_w or t in s_out) else "inp"
            if t in s_opt:
                meta["nullable"], meta["inner_null"] = True, (True if t in s_out else meta["inner_null"])
            meta["sal_bytes"], i = (meta["sal_bytes"] or t in s_sbytes), i + 1
            if (t in s_in_r or t in s_out_w) and i < n and toks[i] == "(":
                end = skip_balanced(toks, i, "(", ")")
                meta["sal_count"], i = "".join(toks[i + 1:end - 1]).strip(), end
        elif t in s_avail:
            has_p = i + 1 < n and toks[i + 1] == "("
            end = skip_balanced(toks, i + 1, "(", ")") if has_p else i + 1
            meta["avail"], i = (" ".join(toks[i + 2:end - 1]) if has_p else t), end
        elif t in s_bavail:
            meta["avail"], i = t, i + 1
        elif t in s_bare or t in s_stor:
            i += 1
        elif t in s_ign:
            i = skip_balanced(toks, i + 1, "(", ")") if i + 1 < n and toks[i + 1] == "(" else i + 1
        else:
            out.append(t)
            i += 1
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
            rp = skip_balanced(outer, i, "(", ")")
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


def parse_c_params(reader, toks: list[str], assume_nonnull: bool, depth: int = 0) -> tuple[list[RawParam], bool]:
    """Parses a C function parameter list into `(params, is_variadic)`."""
    if depth > 64:
        return [], False
    chunks, s_void = split_delim(toks, ","), reader.conv.syntax_set("void_tok")
    if not chunks or (len(chunks) == 1 and len(chunks[0]) == 1 and chunks[0][0] in s_void):
        return [], False
    params, variadic = [], False
    s_var, s_qual = reader.conv.syntax_set("varargs"), reader.conv.syntax_set("qualifiers")
    for ch in chunks:
        if len(ch) == 1 and ch[0] in s_var:
            variadic = True
            continue
        cl, meta = reader._clean_attrs(ch)
        if not cl:
            continue
        lp = next((i for i, t in enumerate(cl) if t == "("), -1)
        if lp > 0 and lp + 1 < len(cl) and (cl[lp + 1] == "*" or cl[lp + 1] in reader.s_block):
            rp1 = skip_balanced(cl, lp, "(", ")")
            if (rp1 < len(cl) and cl[rp1] == "(") or cl[lp + 1] in reader.s_block:
                pname = cl[lp + 2] if lp + 2 < rp1 - 1 and cl[lp + 2].isidentifier() else ""
                rp2 = skip_balanced(cl, rp1, "(", ")") - 1 if rp1 < len(cl) and cl[rp1] == "(" else rp1
                fp_p, fp_v = (parse_c_params(reader, cl[rp1 + 1:rp2], assume_nonnull, depth + 1)
                              if rp2 > rp1 else ([], False))
                fn = RawFunc(pname, reader._parse_type_ref(cl[:lp], {}, assume_nonnull), fp_p, fp_v, "c_fn")
                tref = RawTypeRef(" ".join(cl), pname or "cb", 1, fn_ptr=fn, nullable=meta["nullable"])
                params.append(RawParam(pname, tref))
                continue
            if rp1 == len(cl):
                cl = cl[:lp] + cl[lp + 1:rp1 - 1]
        arr_len, decayed = None, 0
        if cl.count("[") == 1 and cl[-1] == "]":
            bi = cl.index("[")
            if not (inner_b := cl[bi + 1:-1]):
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
