"""C11 declarator, type-reference, parameter-list, and attribute parser for foreign headers.

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts nullability,
ownership, SAL, and availability metadata, splits typedef bases and function prototypes, parses
recursive C/ObjC declarators and parameter lists, and collects unbindable declarator identifiers.
"""

from __future__ import annotations

from .bind_scan import skip_balanced, split_delim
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
                       s_c_tags: frozenset[str]) -> tuple[list[str], list[str]]:
    """Splits a C11 typedef's first declarator into `(base_specifiers, declarator_tokens)`."""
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
    while k < n and toks[k] in t_quals:
        k += 1
    return toks[:k], toks[k:]


def top_group_ops(toks: list[str]) -> tuple[bool, int]:
    """Returns `(has_top_comma, last_top_ptr_idx)` scanning `toks` at parenthesis/bracket depth 0."""
    dep, comma, last_p = 0, False, -1
    for j, x in enumerate(toks):
        if x in "([":
            dep += 1
        elif x in ")]" and dep > 0:
            dep -= 1
        elif dep == 0:
            comma, last_p = (comma or x == ","), (j if x in ("*", "^") else last_p)
    return comma, last_p


def _param_head(ch: list[str], quals: frozenset[str], s_at: frozenset[str]) -> tuple[int, str, bool]:
    k0 = 0
    while k0 < len(ch) and ch[k0] in quals:
        if ch[k0] in s_at and k0 + 1 < len(ch) and ch[k0 + 1] == "(":
            return skip_balanced(ch, k0 + 1, "(", ")"), "", True
        k0 += 1
    return k0, (ch[k0] if k0 < len(ch) else ""), False


def failed_decl_names(toks: list[str], skip_toks: frozenset[str],
                      known: frozenset[str] = frozenset(), s_at: frozenset[str] = frozenset()) -> list[str]:
    """Collects candidate declarator identifiers from an unparsed C declarator."""
    out, i, saw_id, prev_ptr_g = [], 0, False, False
    while i < len(toks):
        t = toks[i]
        if t in ("[", "{"):
            i, prev_ptr_g = skip_balanced(toks, i, t, "]" if t == "[" else "}"), False
        elif t == "(":
            rp = skip_balanced(toks, i, "(", ")")
            inner = toks[i + 1:rp - 1]
            has_comma, last_p = top_group_ops(inner)
            chunks = split_delim(inner, ",") if inner else []
            bad_ch = any((not is_at and t0 != "..." and not t0.isidentifier())
                         for ch in chunks for _, t0, is_at in [_param_head(ch, skip_toks, s_at)])
            k0, t0, _ = _param_head(inner, skip_toks, s_at)
            bad_tail = (not has_comma and k0 + 1 < len(inner) and t0 not in known
                        and (inner[k0 + 1] == "[" or (inner[k0 + 1] == "("
                             and (k0 + 2 >= len(inner) or inner[k0 + 2] not in ("*", "^")))))
            tail_ok = (not prev_ptr_g and bool(inner) and not has_comma
                       and (last_p >= 0 or (t0.isidentifier() and t0 not in known) or bad_tail))
            if not saw_id or bad_ch or (rp < len(toks) and toks[rp] in ("(", "[")) or tail_ok:
                if bad_ch and has_comma:
                    sub = [nm for ch in chunks for _, ct, ia in [_param_head(ch, skip_toks, s_at)]
                           if not ia and ct not in known for nm in failed_decl_names(ch, skip_toks, known, s_at)]
                else:
                    src = (inner[last_p + 1:] if last_p + 1 < len(inner) else inner[:last_p]) if (
                        (tail_ok or bad_ch) and last_p >= 0 and inner[0] not in ("*", "^", "(")) else inner
                    sub = failed_decl_names(src, skip_toks, known, s_at)
                out.extend(sub)
                saw_id = saw_id or bool(sub)
            i, prev_ptr_g = rp, last_p >= 0
        else:
            if t.isidentifier() and t not in skip_toks:
                out.append(t)
                saw_id = True
            elif t in ("*", "^"):
                saw_id = False
            i, prev_ptr_g = i + 1, False
    return out


def _valid_fn_suf(suf: list[str], known_fn, quals: frozenset[str], is_fnptr: bool,
                  s_at: frozenset[str]) -> bool:
    if skip_balanced(suf, 0, "(", ")") != len(suf):
        return False
    inner = suf[1:-1]
    if not inner:
        return True
    chunks = split_delim(inner, ",")
    if sum(1 for x in inner if x == ",") >= len(chunks) and not any(x in "([{" for x in inner):
        return False
    for ci, ch in enumerate(chunks):
        if ci == len(chunks) - 1 and ch == ["..."]:
            continue
        k0, t0, is_at = _param_head(ch, quals, s_at)
        if is_at:
            continue
        if not t0.isidentifier():
            return False
        if k0 + 1 < len(ch) and ch[k0 + 1] == "(":
            if k0 + 2 >= len(ch) or ch[k0 + 2] not in ("*", "^") or (known_fn and not known_fn(t0)):
                return False
        if len(chunks) == 1 and not is_fnptr and known_fn is not None and not known_fn(t0):
            return False
    return True


def parse_c_declarator(toks: list[str], block_ops: frozenset[str], drop_quals: frozenset[str],
                       eval_fn, s_const: frozenset[str] = frozenset(),
                       forbid: frozenset[str] = frozenset(), bad_quals: frozenset[str] = frozenset(),
                       known_fn=None, s_at: frozenset[str] = frozenset()
                       ) -> tuple[str, int, str, int | None, bool, bool, bool] | None:
    """Recursively parses one C/ObjC declarator into `(name, ptrs, kind, arr_len, had_arr, ptr_const, top_const)`."""
    i, ptrs, is_blk, c_seen, p_const, has_bad = 0, 0, False, False, False, False
    while i < len(toks) and (toks[i] == "*" or toks[i] in block_ops or toks[i] in drop_quals or toks[i] in bad_quals):
        if toks[i] == "*" or toks[i] in block_ops:
            is_blk = is_blk or toks[i] in block_ops
            p_const, ptrs, c_seen = (p_const or c_seen), ptrs + 1, False
        elif toks[i] in bad_quals:
            has_bad = True
        elif toks[i] in s_const:
            c_seen = True
        i += 1
    core, quals = toks[i:], drop_quals | bad_quals | s_const
    if not core:
        return None
    if core[0] == "(":
        rp = skip_balanced(core, 0, "(", ")")
        sub = parse_c_declarator(core[1:rp - 1], block_ops, drop_quals, eval_fn, s_const, forbid, bad_quals,
                                 known_fn, s_at)
        if sub is None:
            return None
        name, sp, sk, sa, sh, spc, stc = sub
        pc, tc = (p_const or spc or (c_seen and sp > 0)), (stc if sp > 0 else (stc or c_seen))
        rk = "unbindable" if (has_bad or sk == "unbindable") else sk
        suf = core[rp:]
        if suf and suf[0] == "(":
            if not _valid_fn_suf(suf, known_fn, quals, sp > 0 or is_blk, s_at):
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
        if not _valid_fn_suf(suf, known_fn, quals, False, s_at):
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


def find_decl_end(toks: list[str], pos: int, tag_kws: frozenset[str],
                  attr_paren: frozenset[str] = frozenset(), stop_kws: frozenset[str] = frozenset()) -> int:
    """Finds the end index of a C/ObjC declaration statement starting at `pos`."""
    start, is_tag, saw_brace, dp, db = pos, toks[pos] in tag_kws, False, 0, 0
    while pos < len(toks):
        t = toks[pos]
        if pos > start and dp == 0 and db == 0 and t in stop_kws:
            return pos
        if dp == 0 and db == 0 and t in attr_paren and pos + 1 < len(toks) and toks[pos + 1] == "(":
            pos = skip_balanced(toks, pos + 1, "(", ")")
            continue
        if t == "(":
            if not saw_brace and db == 0:
                is_tag = False
            dp += 1
        elif t == ")" and dp > 0:
            dp -= 1
        elif t == "{":
            saw_brace = True
            db += 1
        elif t == "}" and db > 0:
            db -= 1
            nxt = toks[pos + 1] if pos + 1 < len(toks) else ";"
            if (db == 0 and dp == 0
                    and (not is_tag or (nxt not in (";", "*", ",", "(", "^") and not nxt.isidentifier()))):
                return pos + 1
        elif t == ";" and dp == 0 and db == 0:
            return pos
        pos += 1
    return pos


def split_fn_proto(stmt: list[str], attr_paren: frozenset[str]) -> tuple[list[str], list[str], list[str]] | None:
    """Splits a C prototype into `(head, param_toks, tail)` without stripping param attrs."""
    i, n = 0, len(stmt)
    while i < n:
        t = stmt[i]
        if t in ("{", "="):
            return None
        if t in attr_paren and i + 1 < n and stmt[i + 1] == "(":
            i = skip_balanced(stmt, i + 1, "(", ")")
            continue
        if t == "(":
            if i == 0 or not stmt[i - 1].isidentifier() or (i + 1 < n and stmt[i + 1] in ("*", "^")):
                return None
            rp = skip_balanced(stmt, i, "(", ")") - 1
            if rp + 1 < n and stmt[rp + 1] in ("(", "["):
                return None
            tail = stmt[rp + 1:]
            brace = next((k for k, tok in enumerate(tail) if tok == "{"), len(tail))
            return stmt[:i], stmt[i + 1:rp], tail[:brace]
        i += 1
    return None


def clean_attrs(toks: list[str], conv: Convention, s_ign: frozenset[str]) -> tuple[list[str], dict]:
    """Extracts nullability, ownership, SAL, and availability attrs while keeping pointee vs outer nullability."""
    out = []
    meta = {"nullable": None, "inner_null": None, "own": "", "sal_dir": "", "sal_count": "", "sal_bytes": False,
            "avail": ""}
    (s_in_r, s_out_w, s_in, s_out, s_opt, s_nl, s_nn, s_sbytes, s_avail, s_stor, s_rr, s_rnr, s_co) = (
        conv.syntax_set(r) for r in ("sal_in_reads", "sal_out_writes", "sal_in", "sal_out", "sal_opt", "nullable",
                                     "nonnull", "sal_bytes", "avail_macro", "storage", "returns_retained",
                                     "returns_not_retained", "consumed"))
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
        elif t in s_ign or t in s_stor:
            i = skip_balanced(toks, i + 1, "(", ")") if i + 1 < n and toks[i + 1] == "(" else i + 1
        else:
            out.append(t)
            i += 1
    return out, meta


def parse_c_params(reader, toks: list[str], assume_nonnull: bool) -> tuple[list[RawParam], bool]:
    """Parses a C function parameter list into `(params, is_variadic)`."""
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
            pname = cl[lp + 2] if lp + 2 < rp1 - 1 and cl[lp + 2].isidentifier() else ""
            rp2 = skip_balanced(cl, rp1, "(", ")") - 1 if rp1 < len(cl) and cl[rp1] == "(" else rp1
            fp_p, fp_v = parse_c_params(reader, cl[rp1 + 1:rp2], assume_nonnull) if rp2 > rp1 else ([], False)
            fn = RawFunc(pname, reader._parse_type_ref(cl[:lp], {}, assume_nonnull), fp_p, fp_v, "c_fn")
            tref = RawTypeRef(" ".join(cl), pname or "cb", 1, fn_ptr=fn, nullable=meta["nullable"])
            params.append(RawParam(pname, tref))
            continue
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
