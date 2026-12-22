"""Shared foreign-header scanner, declarative SDK header resolver, recursive include collector,
and integer constant-expression parser.

Handles comment/continuation stripping, balanced bracket skipping, top-level delimiter splitting,
preprocessor directive extraction (`#include`, `#define`, `#ifdef __OBJC__` skipping), recursive
include dependency walking, and precedence-aware C integer constant evaluation. All directive and
SDK search-path rules come declaratively from `Convention`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .bind_eval import cast_spec, eval_int, eval_int_typed, eval_pp_cond  # noqa: F401
from .conventions import Convention, RawTypeRef

C_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.DOTALL)
C_TOKEN = re.compile(r'@[A-Za-z_]\w*|[A-Za-z_]\w*|0[xX][0-9A-Fa-f]+[uUlL]*|0[bB][01]+[uUlL]*|\d+[uUlL]*|'
                     r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\.\.\.|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
PP_LINE = re.compile(r'^[ \t]*#[ \t]*([A-Za-z_]\w*)[ \t]*(.*)$')
INC_ARG = re.compile(r'^[<"]([^>"]+)[>"]')
DEF_ARG = re.compile(r'^([A-Za-z_]\w*)[ \t]+(.*)$')


def strip_comments(text: str) -> str:
    """Strips C/C++ comments and line continuations while preserving string literals."""
    joined = text.replace("\\\r\n", "").replace("\\\n", "")
    return C_COMMENT.sub(lambda m: m.group() if m.group()[0] in ('"', "'") else " ", joined)


def _local_candidates(name: str, is_sdk: bool, search_dirs: list[Path],
                      current_dir: Path | None = None, quote_dirs: list[Path] = ()) -> list[Path]:
    cands: list[Path] = []
    if not is_sdk:
        if current_dir is not None:
            cands.append(current_dir / name)
        cands.extend(qd / name for qd in quote_dirs if qd != current_dir)
    cands.extend(base / name for base in search_dirs)
    return cands


def _sdk_candidates(name: str, conv: Convention | None) -> list[Path]:
    sdk, out = os.environ.get("SDKROOT", ""), []
    for r in (conv.rules_of("sdk_path") if conv else ()):
        rk, pat, sp = r.get("root", ""), r.get("pattern", ""), r.get("split", "")
        if not pat or (sp and sp not in name):
            continue
        head, _, rest = name.partition(sp) if sp else ("", "", "")
        rel = pat.format(name=name, head=head, rest=rest)
        if rk == "sdk" and sdk:
            out.append(Path(sdk) / rel)
        elif rk == "abs":
            out.append(Path(rel))
    return out


def header_candidates(name: str, is_sdk: bool, search_dirs: list[Path], current_dir: Path | None = None,
                      conv: Convention | None = None, quote_dirs: list[Path] = ()) -> list[Path]:
    """Candidate paths for a local or SDK header using declarative `sdk_path` convention rules."""
    cands = _local_candidates(name, is_sdk, search_dirs, current_dir, quote_dirs)
    if is_sdk:
        cands.extend(_sdk_candidates(name, conv))
    return cands


def resolve_header_traced(name: str, is_sdk: bool, search_dirs: list[Path], current_dir: Path | None = None,
                          conv: Convention | None = None, sdk_fallback: bool = False,
                          quote_dirs: list[Path] = ()) -> tuple[Path | None, list[Path], bool]:
    """Resolves a header, returning `(resolved_or_None, missing_local_candidates, resolved_as_sdk)`."""
    missed: list[Path] = []
    for c in _local_candidates(name, is_sdk, search_dirs, current_dir, quote_dirs):
        if c.is_file():
            return c.resolve(), missed, is_sdk
        missed.append(c)
    if is_sdk or sdk_fallback:
        for c in _sdk_candidates(name, conv):
            if c.is_file():
                return c.resolve(), missed, True
    return None, missed, is_sdk


def resolve_header(name: str, is_sdk: bool, search_dirs: list[Path], current_dir: Path | None = None,
                   conv: Convention | None = None, quote_dirs: list[Path] = ()) -> Path | None:
    """Resolves a system SDK or local header using `header_candidates`."""
    return resolve_header_traced(name, is_sdk, search_dirs, current_dir, conv, quote_dirs=quote_dirs)[0]


def walk_graph(seeds, edges: dict[Path, set[Path]], stop: set[Path]) -> set[Path]:
    """Computes reachable nodes in a directed header graph starting from `seeds` without crossing `stop`."""
    seen, stack = set(), [p for p in seeds if p not in stop]
    while stack:
        if (rp := stack.pop()) not in seen and rp not in stop:
            seen.add(rp)
            stack.extend(edges.get(rp, ()))
    return seen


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


def skip_balanced(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Advances past a balanced bracket group starting at `pos`."""
    depth = 0
    while pos < len(toks):
        depth, pos = depth + (1 if toks[pos] == open_ch else (-1 if toks[pos] == close_ch else 0)), pos + 1
        if depth == 0:
            return pos
    return pos


def split_delim(toks: list[str], delim: str, opens: str = "([", closes: str = ")]") -> list[list[str]]:
    """Splits `toks` on top-level occurrences of `delim`."""
    chunks, cur, depth = [], [], 0
    for t in [*toks, delim]:
        depth += 1 if t in opens else (-1 if t in closes and depth > 0 else 0)
        if t == delim and depth == 0:
            if cur:
                chunks.append(cur)
            cur = []
        else:
            cur.append(t)
    return chunks


def _iter_c11_lines(text: str, conv: Convention):
    """Yields `(pp_kw_or_empty, rest_or_line)` skipping inactive C11/ABI preprocessor branches."""
    s_if, s_ifdef, s_ifndef, s_elif, s_else, s_endif, s_t, s_f, s_def = (
        conv.syntax_set(r) for r in ("pp_if", "pp_ifdef", "pp_ifndef", "pp_elif", "pp_else", "pp_endif",
                                     "pp_true", "pp_false", "pp_defined"))
    stack: list[list[int]] = []
    for line in strip_comments(text).splitlines():
        m = PP_LINE.match(line)
        if not m:
            if all(st[0] for st in stack):
                yield "", line
            continue
        kw, rest = m.group(1), m.group(2).strip()
        if kw in s_ifdef or kw in s_ifndef:
            sym = (rest.split() or [""])[0]
            v = (1 if sym in s_t else (-1 if sym in s_f else 0)) * (1 if kw in s_ifdef else -1)
            stack.append([0 if v == -1 else 1, 1 if v == 1 else 0])
        elif kw in s_if:
            v = eval_pp_cond(C_TOKEN.findall(rest), s_t, s_f, s_def)
            stack.append([0 if v == -1 else 1, 1 if v == 1 else 0])
        elif kw in s_else and stack:
            stack[-1][0] = 0 if stack[-1][1] else 1
        elif kw in s_elif and stack:
            v = -1 if stack[-1][1] else eval_pp_cond(C_TOKEN.findall(rest), s_t, s_f, s_def)
            stack[-1][0], stack[-1][1] = (0 if v == -1 else 1), (1 if (stack[-1][1] or v == 1) else 0)
        elif kw in s_endif and stack:
            stack.pop()
        elif all(st[0] for st in stack):
            yield kw, rest


def scan_c_source(text: str, conv: Convention, collect_includes: bool) -> tuple[list[str], list[tuple[str, bool]],
                                                                               list[tuple[int, str, str]]]:
    """Strips comments and `#ifdef __OBJC__` blocks, extracts `#include`/source-ordered `#define`, and tokenizes."""
    toks, includes, defines = [], [], []
    s_inc, s_def = conv.syntax_set("pp_include"), conv.syntax_set("pp_define")
    for kw, rest in _iter_c11_lines(text, conv):
        if not kw:
            toks.extend(C_TOKEN.findall(rest))
        elif kw in s_inc and collect_includes:
            if im := INC_ARG.match(rest):
                includes.append((im.group(1), rest.startswith("<")))
        elif kw in s_def:
            if (dm := DEF_ARG.match(rest)) and rest[len(dm.group(1)):len(dm.group(1)) + 1] != "(":
                defines.append((len(toks), dm.group(1), dm.group(2).strip()))
    return toks, includes, defines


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


def failed_decl_names(toks: list[str], skip_toks: frozenset[str],
                      known: frozenset[str] = frozenset()) -> list[str]:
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
            has_ptr = last_p >= 0
            k0 = next((idx for idx, x in enumerate(inner) if x not in skip_toks), len(inner))
            t0 = inner[k0] if k0 < len(inner) else ""
            bad_tail = (k0 + 1 < len(inner) and t0 not in known
                        and (inner[k0 + 1] == "[" or (inner[k0 + 1] == "("
                             and (k0 + 2 >= len(inner) or inner[k0 + 2] not in ("*", "^")))))
            tail_ok = (rp == len(toks) and not prev_ptr_g and bool(inner) and not has_comma
                       and (has_ptr or (t0.isidentifier() and t0 not in known) or bad_tail))
            if (not saw_id or (inner and inner[0] in ("*", "^", "("))
                    or (rp < len(toks) and toks[rp] in ("(", "[")) or tail_ok):
                src = inner[last_p + 1:] if (tail_ok and has_ptr and inner[0] not in ("*", "^", "(")) else inner
                sub = failed_decl_names(src, skip_toks, known)
                out.extend(sub)
                saw_id = saw_id or bool(sub)
            i, prev_ptr_g = rp, has_ptr
        else:
            if t.isidentifier() and t not in skip_toks:
                out.append(t)
                saw_id = True
            elif t in ("*", "^"):
                saw_id = False
            i, prev_ptr_g = i + 1, False
    return out


def _valid_fn_suf(suf: list[str], known_fn, quals: frozenset[str], is_fnptr: bool) -> bool:
    if skip_balanced(suf, 0, "(", ")") != len(suf):
        return False
    inner = suf[1:-1]
    if not inner:
        return True
    if inner[0] in ("*", "^", "("):
        return False
    k0 = next((idx for idx, x in enumerate(inner) if x not in quals), len(inner))
    t0 = inner[k0] if k0 < len(inner) else ""
    if k0 + 1 < len(inner) and t0.isidentifier() and inner[k0 + 1] == "(":
        if k0 + 2 >= len(inner) or inner[k0 + 2] not in ("*", "^") or (known_fn and not known_fn(t0)):
            return False
    if is_fnptr or top_group_ops(inner)[0]:
        return True
    return not (t0.isidentifier() and known_fn is not None and not known_fn(t0))


def parse_c_declarator(toks: list[str], block_ops: frozenset[str], drop_quals: frozenset[str],
                       eval_fn, s_const: frozenset[str] = frozenset(),
                       forbid: frozenset[str] = frozenset(), bad_quals: frozenset[str] = frozenset(),
                       known_fn=None) -> tuple[str, int, str, int | None, bool, bool, bool] | None:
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
        sub = parse_c_declarator(core[1:rp - 1], block_ops, drop_quals, eval_fn, s_const, forbid, bad_quals, known_fn)
        if sub is None:
            return None
        name, sp, sk, sa, sh, spc, stc = sub
        pc, tc = (p_const or spc or (c_seen and sp > 0)), (stc if sp > 0 else (stc or c_seen))
        rk = "unbindable" if (has_bad or sk == "unbindable") else sk
        suf = core[rp:]
        if suf and suf[0] == "(":
            if not _valid_fn_suf(suf, known_fn, quals, sp > 0 or is_blk):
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
        if not _valid_fn_suf(suf, known_fn, quals, False):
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
