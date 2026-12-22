"""C11 declarator, type-reference, parameter-list, and attribute parser for foreign headers.

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts nullability,
ownership, SAL, and availability metadata, splits typedef bases and function prototypes, parses
recursive C/ObjC declarators and parameter lists, and collects unbindable declarator identifiers.
"""

from __future__ import annotations

from .bind_scan import collect_failed_ids, has_top_tok, skip_angle, skip_balanced, split_commas_strict, split_delim
from .conventions import Convention, RawFunc, RawParam, RawTypeRef


def parse_c_type_ref(toks: list[str], meta: dict, assume_nonnull: bool, conv: Convention,
                     s_const: frozenset[str], s_c_tags: frozenset[str],
                     arr_len: int | None = None, extra_ptrs: int = 0, top_const: bool = False) -> RawTypeRef:
    """Builds a `RawTypeRef` from cleaned C/ObjC/SAL type tokens and extracted attribute metadata."""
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


def strip_array_dims(toks: list[str], eval_fn) -> tuple[list[str], int | None, bool]:
    """Strips trailing `[...]` array dimensions from a C declarator, returning `(head, len, had_arr)`."""
    dims: list[list[str]] = []
    cur = toks
    while cur and cur[-1] == "]":
        depth, bi = 0, len(cur) - 1
        while bi >= 0:
            depth += 1 if cur[bi] == "]" else (-1 if cur[bi] == "[" else 0)
            if depth == 0:
                break
            bi -= 1
        if bi < 0:
            break
        dims.append(cur[bi + 1:-1])
        cur = cur[:bi]
    if not dims:
        return toks, None, False
    if len(dims) == 1 and dims[0] and (ev := eval_fn(" ".join(dims[0]))) is not None and ev > 0:
        return cur, ev, True
    return cur, 0, True


def split_typedef_base(toks: list[str], conv: Convention, s_const: frozenset[str],
                       s_c_tags: frozenset[str], allow_angle: bool = False) -> tuple[list[str], list[str]]:
    """Splits a C11/ObjC typedef's first declarator into `(base_specifiers, declarator_tokens)`."""
    s_at, s_tkw = conv.syntax_set("atomic_kw"), conv.syntax_set("c_type_kw")
    t_quals = (conv.syntax_set("qualifiers") - s_tkw) | s_const | s_at
    spec_words = s_tkw | {w for k in conv.type_maps if " " in k for w in k.split()}
    k, n, saw_at_spec = 0, len(toks), False
    while k < n and toks[k] in t_quals:
        if toks[k] in s_at and k + 1 < n and toks[k + 1] == "(":
            k, saw_at_spec = skip_balanced(toks, k + 1, "(", ")"), True
            break
        k += 1
    if not saw_at_spec:
        if k < n and toks[k] in s_c_tags:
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
                  in_atomic: bool = False, had_qual: bool = False, depth: int = 0) -> bool:
    """Validates a C11/ObjC declarator or abstract declarator token tail (deterministic C11 §6.7.6.3p11)."""
    if depth > 64:
        return False
    p_quals, type_kw, tag_kw, s_at, known_fn, allow_angle, _, ptr_ops = ctx
    i, n, seen_ptr, last_qual = 0, len(rest), False, False
    while i < n and (rest[i] in ptr_ops or (seen_ptr and rest[i] in p_quals)):
        if rest[i] in s_at and (in_atomic or (i + 1 < n and rest[i + 1] == "(")):
            return False
        seen_ptr, last_qual, i = (seen_ptr or rest[i] in ptr_ops), (rest[i] in p_quals), i + 1
    if in_atomic and last_qual:
        return False
    if i == n:
        return not (in_atomic and had_qual and not seen_ptr)
    has_ptr_group = False
    if rest[i].isidentifier() and allow_name and rest[i] not in (p_quals | type_kw | tag_kw):
        if in_atomic and had_qual and not seen_ptr:
            return False
        i += 1
    elif rest[i] == "(":
        rp = skip_balanced(rest, i, "(", ")")
        if rp <= i + 1 or rest[rp - 1] != ")":
            return False
        inner = rest[i + 1:rp - 1]
        if inner and inner[0] in ptr_ops:
            has_ptr_group = True
            if not _valid_c_decl(inner, ctx, allow_name, known_spec, in_atomic, False, depth + 1):
                return False
        elif in_atomic or not known_spec:
            return False
        elif not inner or inner[0] in (p_quals | type_kw | tag_kw) or (
                known_fn is not None and known_fn(inner[0])) or has_top_tok(inner, (",",), allow_angle):
            if not _valid_param_list(inner, ctx, False, depth + 1):
                return False
        elif not _valid_c_decl(inner, ctx, allow_name, known_spec, False, False, depth + 1):
            return False
        if in_atomic and had_qual and not (seen_ptr or has_ptr_group):
            return False
        i = rp
    elif rest[i] != "[" or in_atomic:
        return False
    while i < n:
        if rest[i] not in ("[", "(") or (in_atomic and not has_ptr_group):
            return False
        close = "]" if rest[i] == "[" else ")"
        end = skip_balanced(rest, i, rest[i], close)
        if end <= i + 1 or rest[end - 1] != close:
            return False
        if rest[i] == "(" and not _valid_param_list(rest[i + 1:end - 1], ctx, True, depth + 1):
            return False
        i = end
    return True


def _valid_c_param(ch: list[str], ctx: tuple, req_known: bool, allow_name: bool = True,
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
            rp = skip_balanced(ch, k + 1, "(", ")")
            if rp <= k + 3 or ch[rp - 1] != ")" or not _valid_c_param(
                    ch[k + 2:rp - 1], ctx, req_known, False, True, depth + 1):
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
                rb = skip_balanced(ch, k, "{", "}")
                if rb <= k + 1 or ch[rb - 1] != "}":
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
                if ach is None or not all(_valid_c_param(a, ctx, True, False, False, depth + 1, True) for a in ach):
                    return False
                k = ang[0]
        else:
            break
    return seen_spec and _valid_c_decl(ch[k:], ctx, allow_name, known_spec, in_atomic, had_qual, depth + 1)


def _valid_param_list(inner: list[str], ctx: tuple, is_fnptr: bool, depth: int = 0) -> bool:
    if depth > 64 or (chunks := split_commas_strict(inner, ctx[5])) is None:
        return False
    req_known = len(chunks) == 1 and not is_fnptr
    return all((ci == len(chunks) - 1 and ch == ["..."])
               or _valid_c_param(ch, ctx, req_known, True, False, depth + 1) for ci, ch in enumerate(chunks))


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
            i, prev_ptr_g = skip_balanced(toks, i, t, "]" if t == "[" else "}"), False
        elif t == "(":
            rp = skip_balanced(toks, i, "(", ")")
            inner = toks[i + 1:rp - 1]
            has_suf = rp < len(toks) and toks[rp] in ("(", "[")
            if (saw_id or prev_ptr_g) and not has_suf:
                if not _valid_param_list(inner, ctx, prev_ptr_g):
                    sub = collect_failed_ids(inner, skip_toks)
                    out.extend(sub)
                    saw_id = saw_id or bool(sub)
            else:
                recurse = (bool(inner) and inner[0] not in p_quals and not has_top_tok(inner, (",",), allow_angle)
                           and (not has_suf or inner[0] in ptr_ops))
                sub = (failed_decl_names(inner, ctx, depth + 1) if recurse else collect_failed_ids(inner, skip_toks))
                out.extend(sub)
                saw_id = saw_id or bool(sub)
            i, prev_ptr_g = rp, has_top_tok(inner, ptr_ops)
        else:
            if t.isidentifier() and t not in skip_toks:
                out.append(t)
                saw_id = True
            elif t in ptr_ops or t == "," or t in s_at:
                saw_id = False
            i, prev_ptr_g = i + 1, False
    return out


def _valid_fn_suf(suf: list[str], ctx: tuple, is_fnptr: bool, depth: int = 0) -> bool:
    return (skip_balanced(suf, 0, "(", ")") == len(suf) and suf[-1] == ")"
            and _valid_param_list(suf[1:-1], ctx, is_fnptr, depth + 1))


def parse_c_declarator(toks: list[str], block_ops: frozenset[str], drop_quals: frozenset[str],
                       eval_fn, s_const: frozenset[str], forbid: frozenset[str], bad_quals: frozenset[str],
                       p_ctx: tuple, depth: int = 0) -> tuple[str, int, str, int | None, bool, bool, bool] | None:
    """Recursively parses one C/ObjC declarator into `(name, ptrs, kind, arr_len, had_arr, ptr_const, top_const)`."""
    if depth > 64:
        return None
    i, ptrs, is_blk, c_seen, p_const, has_bad = 0, 0, False, False, False, False
    while i < len(toks) and (toks[i] == "*" or toks[i] in block_ops
                             or (ptrs > 0 and (toks[i] in drop_quals or toks[i] in bad_quals))):
        if toks[i] == "*" or toks[i] in block_ops:
            is_blk = is_blk or toks[i] in block_ops
            p_const, ptrs, c_seen = (p_const or c_seen), ptrs + 1, False
        elif toks[i] in bad_quals:
            has_bad = True
        elif toks[i] in s_const:
            c_seen = True
        i += 1
    if not (core := toks[i:]):
        return None
    if core[0] == "(":
        rp = skip_balanced(core, 0, "(", ")")
        sub = parse_c_declarator(core[1:rp - 1], block_ops, drop_quals, eval_fn, s_const, forbid, bad_quals,
                                 p_ctx, depth + 1)
        if sub is None:
            return None
        name, sp, sk, sa, sh, spc, stc = sub
        pc, tc = (p_const or spc or (c_seen and sp > 0)), (stc if sp > 0 else (stc or c_seen))
        rk = "unbindable" if (has_bad or sk == "unbindable") else sk
        suf = core[rp:]
        if suf and suf[0] == "(":
            if not _valid_fn_suf(suf, p_ctx, sp > 0 or is_blk, depth):
                return None
            return name, ptrs + sp, "unbindable" if rk == "unbindable" else "callable", None, False, pc, tc
        if suf and suf[0] == "[":
            head, alen, harr = strip_array_dims(["_"] + suf, eval_fn)
            if not harr or head != ["_"]:
                return None
            if sp > 0 or rk != "plain" or sh:
                return name, ptrs + sp, "ptr_array" if (sp > 0 and rk == "plain") else rk, 0, True, pc, tc
            return name, ptrs, "plain", alen, harr, pc, tc
        k_out = "unbindable" if rk == "unbindable" else ("callable" if is_blk else rk)
        return (name, ptrs + sp, k_out, sa, sh, pc, tc) if not suf else None
    if not core[0].isidentifier() or core[0] in forbid:
        return None
    name, suf = core[0], core[1:]
    if suf and suf[0] == "(":
        if not _valid_fn_suf(suf, p_ctx, False, depth):
            return None
        return name, ptrs, "unbindable" if has_bad else "callable", None, False, p_const, c_seen
    if is_blk:
        return (name, ptrs, "unbindable" if has_bad else "callable", None, False, p_const, c_seen) if not suf else None
    if suf and suf[0] == "[":
        head, alen, harr = strip_array_dims([name] + suf, eval_fn)
        if not harr or head != [name]:
            return None
        return name, ptrs, "unbindable" if has_bad else "plain", alen, harr, p_const, c_seen
    return (name, ptrs, "unbindable" if has_bad else "plain", None, False, p_const, c_seen) if not suf else None


def clean_attrs(toks: list[str], conv: Convention, s_ign: frozenset[str]) -> tuple[list[str], dict]:
    """Extracts nullability, ownership, SAL, and availability attrs while keeping pointee vs outer nullability."""
    out = []
    meta = {"nullable": None, "inner_null": None, "own": "", "sal_dir": "", "sal_count": "", "sal_bytes": False,
            "avail": ""}
    (s_in_r, s_out_w, s_in, s_out, s_opt, s_nl, s_nn, s_sbytes, s_avail, s_stor, s_rr, s_rnr, s_co, s_bare) = (
        conv.syntax_set(r) for r in ("sal_in_reads", "sal_out_writes", "sal_in", "sal_out", "sal_opt", "nullable",
                                     "nonnull", "sal_bytes", "avail_macro", "storage", "returns_retained",
                                     "returns_not_retained", "consumed", "bare_ignored"))
    last_star, i, n = max((idx for idx, tk in enumerate(toks) if tk == "*"), default=-1), 0, len(toks)
    while i < n:
        t = toks[i]
        if t in s_nl or t in s_nn:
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
        elif t in s_bare or t in s_stor:
            i += 1
        elif t in s_ign:
            i = skip_balanced(toks, i + 1, "(", ")") if i + 1 < n and toks[i + 1] == "(" else i + 1
        else:
            out.append(t)
            i += 1
    return out, meta


def is_ptr_only_union(raw_members: list[list[str]], clean_fn, parse_ref, assume_nonnull: bool, outer: list[str],
                      s_tu_mac: frozenset[str], s_tu_attr: frozenset[str], s_gnu: frozenset[str], skip_bal) -> bool:
    """True iff a C union has a transparent-union attr/macro without other `(...)` attrs and only pointer fields."""
    has_tu, i = False, 0
    while i < len(outer):
        if outer[i] in s_tu_mac:
            has_tu, i = True, i + 1
        elif outer[i] == "(":
            rp = skip_bal(outer, i, "(", ")")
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
        cl, meta = clean_fn(cur)
        if not cl:
            continue
        count += 1
        if ({"{", "(", "[", ",", ":"} & set(cl)) or len(cl) < 2 or not cl[-1].isidentifier() or (
                parse_ref(cl[:-1], meta, assume_nonnull).pointers < 1):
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
