"""C11/Objective-C declarator, parameter-list, and typedef-base soundness validator.

Deterministically validates C11 §6.7.2.4 `_Atomic(...)`, §6.7.6.2/§6.7.6.3 declarators and
parameter lists, and ObjC `<...>` generic/protocol clauses without backtracking, and collects
candidate declarator identifiers from failed/macro-mangled declarators for fail-closed poisoning.
"""

from __future__ import annotations

from .bind_scan import collect_failed_ids, has_top_tok, match_brackets, matched_close, skip_angle, split_commas_strict


def valid_c_decl(rest: list[str], ctx: tuple, allow_name: bool, known_spec: bool,
                 in_atomic: bool = False, had_qual: bool = False, depth: int = 0) -> str:
    """Validates a C11/ObjC declarator tail, returning `""` (invalid) or outer shape `plain`/`ptr`/`fn`/`arr`."""
    if depth > 64:
        return ""
    p_quals, type_kw, tag_kw, s_at, known_fn, allow_angle, _, ptr_ops, s_to = ctx
    bad_id = p_quals | type_kw | tag_kw | s_to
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
    if rest[i].isidentifier() and allow_name and rest[i] not in bad_id:
        if in_atomic and had_qual and not seen_ptr:
            return ""
        i += 1
    elif rest[i] == "(":
        if (rp := matched_close(rest, i, "(", ")")) < 0:
            return ""
        inner = rest[i + 1:rp - 1]
        if inner and inner[0] in ptr_ops:
            has_ptr_group = True
            if not (shape := valid_c_decl(inner, ctx, allow_name, known_spec, in_atomic, False, depth + 1)):
                return ""
        elif in_atomic or not known_spec:
            return ""
        elif not inner or inner[0] in (p_quals | type_kw | tag_kw) or (
                known_fn is not None and known_fn(inner[0])) or has_top_tok(inner, (",",), allow_angle):
            if not valid_param_list(inner, ctx, False, depth + 1):
                return ""
            shape = "fn"
        elif not (shape := valid_c_decl(inner, ctx, allow_name, known_spec, False, False, depth + 1)):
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
            if not valid_param_list(rest[i + 1:end - 1], ctx, shape == "ptr", depth + 1):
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
    p_quals, type_kw, tag_kw, s_at, known_fn, allow_angle, is_objc, _, s_to = ctx
    bad_id = p_quals | type_kw | tag_kw | s_to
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
            has_tag = k < n and ch[k].isidentifier() and ch[k] not in bad_id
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
        elif not seen_spec and t.isidentifier() and t not in (type_kw | tag_kw | s_to):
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
    return seen_spec and bool(valid_c_decl(ch[k:], ctx, allow_name, known_spec, in_atomic, had_qual, depth + 1))


def valid_param_list(inner: list[str], ctx: tuple, is_fnptr: bool, depth: int = 0) -> bool:
    """Validates a C11/ObjC parenthesized parameter list."""
    if depth > 64 or (chunks := split_commas_strict(inner, ctx[5])) is None:
        return False
    req_known = len(chunks) == 1 and not is_fnptr
    return all((ci == len(chunks) - 1 and ch == ["..."])
               or valid_c_param(ch, ctx, req_known, True, False, depth + 1) for ci, ch in enumerate(chunks))


def check_typedef_base(base_spec: list[str], p_ctx: tuple, s_at: frozenset[str], s_to: frozenset[str]) -> int:
    """Returns `0` (valid), `1` (empty/qual-only/`typeof` base), or `2` (malformed `_Atomic`/`<...>` base)."""
    if not base_spec or all(t in p_ctx[0] for t in base_spec):
        return 1
    if ("<" in base_spec or any(t in s_at for t in base_spec)) and not valid_c_param(base_spec, p_ctx, False, False):
        return 2
    return 1 if any(t in s_to for t in base_spec) else 0


def _peel_parens(cur: list[str]) -> list[str]:
    lo = 0
    while lo < len(cur) // 2 and cur[lo] == "(" and cur[len(cur) - 1 - lo] == ")":
        lo += 1
    if not lo:
        return cur
    d = min_d = lo
    for x in cur[lo:len(cur) - lo]:
        if x == "(":
            d += 1
        elif x == ")":
            d -= 1
            if d < min_d:
                min_d = d
                if min_d == 0:
                    break
    return cur[min_d:len(cur) - min_d] if (min_d > 0 and d == lo) else cur


def _has_decl_name(toks: list[str], p_quals: frozenset[str], ptr_ops: frozenset[str], skip: frozenset[str]) -> bool:
    cur = toks
    for _ in range(65):
        i = 0
        while i < len(cur) and (cur[i] in ptr_ops or (i > 0 and cur[i] in p_quals)):
            i += 1
        if i >= len(cur):
            return False
        if cur[i].isidentifier():
            return cur[i] not in skip
        if cur[i] != "(" or (rp := matched_close(cur, i, "(", ")")) < 0:
            return False
        cur = cur[i + 1:rp - 1]
    return False


def _ptr_group_kind(inner: list[str], ctx: tuple, skip_toks: frozenset[str]) -> int:
    """Returns `2` for valid named `(*f)` group, `1` for calling-conv `(CC *f)` group, else `0`."""
    p_quals, _, _, _, known_fn, allow_angle, _, ptr_ops, _ = ctx
    cur = _peel_parens(inner)
    if not cur or has_top_tok(cur, (",",), allow_angle):
        return 0
    if cur[0] in ptr_ops:
        ok = valid_c_decl(cur, ctx, True, True) == "ptr" and _has_decl_name(cur, p_quals, ptr_ops, skip_toks)
        return 2 if ok else 0
    j = 0
    while (j < len(cur) and cur[j].isidentifier() and cur[j] not in skip_toks
           and (known_fn is None or not known_fn(cur[j]))):
        j += 1
    if 0 < j < len(cur) - 1 and cur[j] in ptr_ops:
        tail = cur[j:]
        if valid_c_decl(tail, ctx, True, True) == "ptr" and _has_decl_name(tail, p_quals, ptr_ops, skip_toks):
            return 1
    return 0


def failed_decl_names(toks: list[str], ctx: tuple, depth: int = 0) -> list[str]:
    """Collects candidate declarator identifiers from an unparsed C declarator in O(N)."""
    p_quals, type_kw, tag_kw, _, _, allow_angle, _, ptr_ops, s_to = ctx
    skip_toks = p_quals | type_kw | tag_kw | s_to
    if depth > 64:
        return collect_failed_ids(toks, skip_toks)
    br, out, i, saw_id, prev_ptr_g, after_grp = match_brackets(toks), [], 0, False, False, False
    while i < len(toks):
        t = toks[i]
        if t in ("[", "{"):
            i, saw_id, prev_ptr_g, after_grp = (br[i] if i in br else i + 1), False, False, True
        elif t == "(":
            mc = br.get(i, -1)
            rp, inner = (mc, toks[i + 1:mc - 1]) if mc >= 0 else (len(toks), toks[i + 1:])
            has_suf = mc >= 0 and rp < len(toks) and toks[rp] in ("(", "[")
            if mc >= 0 and (saw_id or prev_ptr_g) and not has_suf:
                if not valid_param_list(inner, ctx, prev_ptr_g):
                    out.extend(collect_failed_ids(inner, skip_toks))
                i, saw_id, prev_ptr_g, after_grp = rp, False, False, True
            else:
                recurse = (mc >= 0 and not after_grp and bool(inner) and inner[0] not in p_quals
                           and not has_top_tok(inner, (",",), allow_angle) and (not has_suf or inner[0] in ptr_ops))
                sub = failed_decl_names(inner, ctx, depth + 1) if recurse else collect_failed_ids(inner, skip_toks)
                out.extend(sub)
                pg = _ptr_group_kind(inner, ctx, skip_toks) if mc >= 0 else 0
                i, saw_id, prev_ptr_g, after_grp = rp, (pg == 1 and not saw_id and not prev_ptr_g), (pg == 2), True
        else:
            if t.isidentifier() and t not in skip_toks:
                out.append(t)
                saw_id = True
            else:
                saw_id = False
            i, prev_ptr_g = i + 1, False
    return out
