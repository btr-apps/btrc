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

from .conventions import Convention

C_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.DOTALL)
C_TOKEN = re.compile(r'@[A-Za-z_]\w*|[A-Za-z_]\w*|0[xX][0-9A-Fa-f]+[uUlL]*|0[bB][01]+[uUlL]*|\d+[uUlL]*|'
                     r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\.\.\.|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
PP_LINE = re.compile(r'^[ \t]*#[ \t]*([A-Za-z_]\w*)[ \t]*(.*)$')
INC_ARG = re.compile(r'^[<"]([^>"]+)[>"]')
DEF_ARG = re.compile(r'^([A-Za-z_]\w*)[ \t]+(.*)$')
INT_LIT = re.compile(r'^(?:0[xX][0-9A-Fa-f]+|0[bB][01]+|\d+)[uUlL]*$')
CHAR_ESC = {"n": 10, "r": 13, "t": 9, "\\": 92, "'": 39, '"': 34, "a": 7, "b": 8, "f": 12, "v": 11}


def strip_comments(text: str) -> str:
    """Strips C/C++ comments and line continuations while preserving string literals."""
    joined = text.replace("\\\r\n", "").replace("\\\n", "")
    return C_COMMENT.sub(lambda m: m.group() if m.group()[0] in ('"', "'") else " ", joined)


def header_candidates(name: str, is_sdk: bool, search_dirs: list[Path], current_dir: Path | None = None,
                      conv: Convention | None = None) -> list[Path]:
    """Candidate paths for a local or SDK header using declarative `sdk_path` convention rules."""
    candidates: list[Path] = ([] if is_sdk or current_dir is None else [current_dir / name])
    candidates.extend(base / name for base in search_dirs)
    if is_sdk and conv is not None:
        sdk = os.environ.get("SDKROOT", "")
        for r in conv.rules_of("sdk_path"):
            root_kind, pat, sp = r.get("root", ""), r.get("pattern", ""), r.get("split", "")
            if not pat:
                continue
            if sp:
                if sp not in name:
                    continue
                head, _, rest = name.partition(sp)
                rel = pat.format(name=name, head=head, rest=rest)
            else:
                rel = pat.format(name=name)
            if root_kind == "sdk" and sdk:
                candidates.append(Path(sdk) / rel)
            elif root_kind == "abs":
                candidates.append(Path(rel))
    return candidates


def resolve_header(name: str, is_sdk: bool, search_dirs: list[Path], current_dir: Path | None = None,
                   conv: Convention | None = None) -> Path | None:
    """Resolves a system SDK or local header using `header_candidates`."""
    return next((c.resolve() for c in header_candidates(name, is_sdk, search_dirs, current_dir, conv) if c.is_file()),
                None)


def cast_spec(conv: Convention, type_ranges: dict[str, tuple[int, int]] | None = None
              ) -> tuple[frozenset[str], dict[str, tuple[int, int]], frozenset[str]]:
    """Builds known C scalar cast token words, target `(lo, hi)` ranges, and droppable qualifiers."""
    words = {w for k in conv.type_maps for w in k.split()} | set(conv.syntax_set("qualifiers"))
    drop = conv.syntax_union("const_tok", "const_kw", "ptr_drop_qual")
    ranges: dict[str, tuple[int, int]] = {}
    if type_ranges:
        for k, entry in conv.type_maps.items():
            if (rng := type_ranges.get(entry.get("to", ""))) is not None:
                ranges[k] = rng
        if (ul_k := conv.first_token("ulong_type")) and ul_k in ranges:
            ranges["__ul__"] = ranges[ul_k]
    return frozenset(words), ranges, drop


def _parse_char_lit(tok: str) -> int | None:
    if len(tok) < 3 or tok[0] != "'" or tok[-1] != "'":
        return None
    s, i, vals = tok[1:-1], 0, []
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            ch = s[i + 1]
            if ch in CHAR_ESC:
                vals.append(CHAR_ESC[ch])
                i += 2
            elif "0" <= ch <= "7":
                end = i + 1
                while end < len(s) and end - (i + 1) < 3 and "0" <= s[end] <= "7":
                    end += 1
                ov = int(s[i + 1:end], 8)
                if ov > 255:
                    return None
                vals.append(ov)
                i = end
            elif ch == "x" and i + 3 <= len(s):
                try:
                    vals.append(int(s[i + 2:i + 4], 16))
                except ValueError:
                    return None
                i += 4
            else:
                return None
        else:
            vals.append(ord(s[i]))
            i += 1
    return int.from_bytes(vals, "big") if 1 <= len(vals) <= 4 else None


def _parse_int_lit(tok: str, ul_w: int = -1) -> tuple[int, int] | None:
    if tok.startswith("'"):
        return None if (cv := _parse_char_lit(tok)) is None else (cv, 0)
    if not INT_LIT.match(tok):
        return None
    digits = tok.rstrip("uUlL")
    suf = tok[len(digits):].lower()
    is_oct = len(digits) > 1 and digits[0] == "0" and digits[1].isdigit()
    is_nondec = is_oct or digits.startswith(("0x", "0X", "0b", "0B"))
    try:
        v = int(digits, 8) if is_oct else int(digits, 0)
    except ValueError:
        return None
    if v > 0xFFFFFFFFFFFFFFFF:
        return None if ("u" in suf or is_nondec) else (v, 0)
    if "u" in suf:
        return v, (64 if ("ll" in suf or v > 0xFFFFFFFF) else (ul_w if "l" in suf else 32))
    if is_nondec and v > 0x7FFFFFFFFFFFFFFF:
        return v, 64
    if is_nondec and 0x7FFFFFFF < v <= 0xFFFFFFFF:
        return v, (32 if not suf else (ul_w if suf == "l" and ul_w != 64 else 0))
    return v, 0


def _wrap_u(val: int, uw: int, strict: bool = False) -> tuple[int, int] | None:
    if uw < 0:
        return None if (strict or val < 0 or val > 0xFFFFFFFF) else (val, -1)
    if uw == 32:
        return val & 0xFFFFFFFF, 32
    if uw == 64:
        return val & 0xFFFFFFFFFFFFFFFF, 64
    return val, 0


def eval_int(expr: str, known: dict[str, int], cast_types: frozenset[str] = frozenset(),
             cast_ranges: dict[str, tuple[int, int]] | None = None,
             drop_quals: frozenset[str] = frozenset()) -> int | None:
    """Evaluates C integer constant expressions with proper precedence, parens, and validated casts."""
    toks = C_TOKEN.findall(expr.strip())
    if not toks or len(toks) > 48:
        return None
    ul_rng = cast_ranges.get("__ul__") if cast_ranges else None
    ul_w = (-1 if not ul_rng else (64 if ul_rng[1] == 0xFFFFFFFFFFFFFFFF else (32 if ul_rng[1] == 0xFFFFFFFF else -1)))
    pos, prec = 0, (("|",), ("^",), ("&",), ("<<", ">>"), ("+", "-"), ("*",))

    def parse_level(lvl: int) -> tuple[int, int] | None:
        nonlocal pos
        if lvl == len(prec):
            return atom()
        lv = parse_level(lvl + 1)
        while lv is not None and pos < len(toks) and toks[pos] in prec[lvl]:
            op, pos = toks[pos], pos + 1
            rv = parse_level(lvl + 1)
            if rv is None or (op in ("<<", ">>") and (rv[0] < 0 or rv[0] > 128)):
                return None
            if op in ("<<", ">>"):
                uw = lv[1]
                if (uw == 32 and rv[0] >= 32) or (uw == 64 and rv[0] >= 64) or (uw < 0 and rv[0] >= 32):
                    return None
            else:
                uw = -1 if (lv[1] < 0 or rv[1] < 0) else max(lv[1], rv[1])
            l, r = lv[0], rv[0]
            raw = {"|": l | r, "^": l ^ r, "&": l & r, "<<": l << r if op == "<<" else 0,
                   ">>": l >> r if op == ">>" else 0, "+": l + r, "-": l - r, "*": l * r}[op]
            lv = _wrap_u(raw, uw) if uw else (raw, 0)
        return lv

    def atom() -> tuple[int, int] | None:
        nonlocal pos
        if pos >= len(toks):
            return None
        t = toks[pos]
        if t in ("-", "+", "~"):
            pos += 1
            if (v := atom()) is None:
                return None
            if t == "+":
                return v
            raw = -v[0] if t == "-" else ~v[0]
            return _wrap_u(raw, v[1], True) if v[1] else (raw, 0)
        if t == "(":
            end = skip_balanced(toks, pos, "(", ")")
            inner = toks[pos + 1:end - 1]
            if (inner and end < len(toks) and cast_types and all(w in cast_types for w in inner)
                    and not any(w in known for w in inner)):
                pos = end
                if (v := atom()) is None:
                    return None
                core = " ".join(w for w in inner if w not in drop_quals)
                if not cast_ranges or (rng := cast_ranges.get(core)) is None:
                    return None
                lo, hi = rng
                if lo == 0 and hi > 0:
                    uw = 32 if hi == 0xFFFFFFFF else (64 if hi == 0xFFFFFFFFFFFFFFFF else 0)
                    return v[0] & hi, uw
                return (v[0], 0) if lo <= v[0] <= hi else None
            pos += 1
            v = parse_level(0)
            if v is None or pos >= len(toks) or toks[pos] != ")":
                return None
            pos += 1
            return v
        pos += 1
        if (lit := _parse_int_lit(t, ul_w)) is not None:
            return lit
        return (known[t], 0) if t in known else None

    res = parse_level(0)
    return res[0] if res is not None and pos == len(toks) else None


def skip_balanced(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Advances past a balanced bracket group starting at `pos`."""
    depth = 0
    while pos < len(toks):
        depth += 1 if toks[pos] == open_ch else (-1 if toks[pos] == close_ch else 0)
        pos += 1
        if depth == 0:
            return pos
    return pos


def split_delim(toks: list[str], delim: str, opens: str = "([", closes: str = ")]") -> list[list[str]]:
    """Splits `toks` on top-level occurrences of `delim`."""
    chunks, cur, depth = [], [], 0
    for t in [*toks, delim]:
        if t in opens:
            depth += 1
        elif t in closes and depth > 0:
            depth -= 1
        if t == delim and depth == 0:
            if cur:
                chunks.append(cur)
            cur = []
        else:
            cur.append(t)
    return chunks


def _objc_cond(rtoks: list[str], s_objc: frozenset[str]) -> int:
    while len(rtoks) >= 2 and rtoks[0] == "(" and skip_balanced(rtoks, 0, "(", ")") == len(rtoks):
        rtoks = rtoks[1:-1]
    if not s_objc or "||" in rtoks or not any(t in s_objc for t in rtoks):
        return 0
    parts = split_delim(rtoks, "&&")
    for part in parts:
        if any(t in s_objc for t in part) and not ({"!", "==", "!="} & set(part)):
            return 1
    return -1 if (len(parts) == 1 and not ({"&&", "==", "!="} & set(rtoks))) else 0


def _iter_c11_lines(text: str, conv: Convention):
    """Yields `(pp_kw_or_empty, rest_or_line)` skipping `#ifdef __OBJC__` blocks inactive under C11."""
    s_if, s_ifdef, s_ifndef = conv.syntax_set("pp_if"), conv.syntax_set("pp_ifdef"), conv.syntax_set("pp_ifndef")
    s_elif, s_else, s_endif = conv.syntax_set("pp_elif"), conv.syntax_set("pp_else"), conv.syntax_set("pp_endif")
    s_objc = conv.syntax_set("objc_macro")
    stack: list[int] = []
    for line in strip_comments(text).splitlines():
        m = PP_LINE.match(line)
        if not m:
            if not any(s in (1, 2) for s in stack):
                yield "", line
            continue
        kw, rest = m.group(1), m.group(2).strip()
        if kw in s_ifdef or kw in s_ifndef:
            head = rest.split()[:1]
            stack.append((1 if kw in s_ifdef else -1) if (head and head[0] in s_objc) else 0)
        elif kw in s_if:
            stack.append(_objc_cond(C_TOKEN.findall(rest), s_objc))
        elif kw in s_else:
            if stack:
                stack[-1] = 2 if stack[-1] in (-1, 2) else (0 if stack[-1] == 1 else 0)
        elif kw in s_elif:
            if stack:
                stack[-1] = 2 if stack[-1] in (-1, 2) else _objc_cond(C_TOKEN.findall(rest), s_objc)
        elif kw in s_endif:
            if stack:
                stack.pop()
        elif not any(s in (1, 2) for s in stack):
            yield kw, rest


def scan_c_source(text: str, conv: Convention, collect_includes: bool) -> tuple[list[str], list[tuple[str, bool]],
                                                                               list[tuple[str, str]]]:
    """Strips comments and `#ifdef __OBJC__` blocks, extracts `#include`/`#define`, and tokenizes."""
    code_lines: list[str] = []
    includes: list[tuple[str, bool]] = []
    defines: list[tuple[str, str]] = []
    s_inc, s_def = conv.syntax_set("pp_include"), conv.syntax_set("pp_define")
    for kw, rest in _iter_c11_lines(text, conv):
        if not kw:
            code_lines.append(rest)
        elif kw in s_inc and collect_includes:
            if im := INC_ARG.match(rest):
                includes.append((im.group(1), rest.startswith("<")))
        elif kw in s_def:
            if (dm := DEF_ARG.match(rest)) and rest[len(dm.group(1)):len(dm.group(1)) + 1] != "(":
                defines.append((dm.group(1), dm.group(2).strip()))
    return C_TOKEN.findall("\n".join(code_lines)), includes, defines


def collect_includes(roots: list[tuple[bool, Path]], conv: Convention, search_dirs: list[Path],
                     local_depth: int = 8, sdk_depth: int = 2) -> tuple[list[Path], list[Path]]:
    """Recursively collects transitive `#include` targets and missing local include candidates."""
    s_inc = conv.syntax_set("pp_include")
    visited: dict[tuple[Path, bool], int] = {}
    recorded, miss_seen = {p.resolve() for _, p in roots}, set()
    extras, missing = [], []
    stack: list[tuple[Path, bool, int]] = [
        (p.resolve(), is_sdk, sdk_depth if is_sdk else local_depth) for is_sdk, p in reversed(roots)
    ]
    while stack:
        cur, cur_sdk, depth = stack.pop()
        if visited.get((cur, cur_sdk), -1) >= depth:
            continue
        visited[(cur, cur_sdk)] = depth
        if depth <= 0 or not cur.is_file():
            continue
        found: list[tuple[Path, bool, int]] = []
        for kw, rest in _iter_c11_lines(cur.read_text(errors="replace"), conv):
            if kw not in s_inc or not (im := INC_ARG.match(rest)):
                continue
            inc_sdk = rest.startswith("<") or cur_sdk
            target = resolve_header(im.group(1), inc_sdk, search_dirs, None if inc_sdk else cur.parent, conv)
            if target is not None:
                if target not in recorded:
                    recorded.add(target)
                    extras.append(target)
                nxt_depth = min(depth - 1, sdk_depth - 1) if inc_sdk and not cur_sdk else depth - 1
                if visited.get((target, inc_sdk), -1) < nxt_depth:
                    found.append((target, inc_sdk, nxt_depth))
            elif not inc_sdk:
                new_m = [c for c in header_candidates(im.group(1), False, search_dirs, cur.parent, conv)
                         if c not in miss_seen]
                miss_seen.update(new_m)
                missing.extend(new_m)
        stack.extend(reversed(found))
    return extras, missing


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
            if db == 0 and dp == 0 and (not is_tag or (nxt not in (";", "*", ",") and not nxt.isidentifier())):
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
            if i == 0 or not stmt[i - 1].isidentifier():
                return None
            rp = skip_balanced(stmt, i, "(", ")") - 1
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
    s_in_r, s_out_w = conv.syntax_set("sal_in_reads"), conv.syntax_set("sal_out_writes")
    s_in, s_out, s_opt = conv.syntax_set("sal_in"), conv.syntax_set("sal_out"), conv.syntax_set("sal_opt")
    s_nl, s_nn = conv.syntax_set("nullable"), conv.syntax_set("nonnull")
    s_sbytes, s_avail, s_stor = conv.syntax_set("sal_bytes"), conv.syntax_set("avail_macro"), conv.syntax_set("storage")
    last_star = max((idx for idx, tk in enumerate(toks) if tk == "*"), default=-1)
    i, n = 0, len(toks)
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
        elif t in conv.syntax_set("returns_retained"):
            meta["own"], i = "retained", i + 1
        elif t in conv.syntax_set("returns_not_retained"):
            meta["own"], i = "not_retained", i + 1
        elif t in conv.syntax_set("consumed"):
            meta["own"], i = "consumed", i + 1
        elif t in s_in_r or t in s_out_w or t in s_in or t in s_out:
            meta["sal_dir"] = "out" if (t in s_out_w or t in s_out) else "inp"
            if t in s_opt:
                meta["nullable"] = True
                if t in s_out:
                    meta["inner_null"] = True
            if t in s_sbytes:
                meta["sal_bytes"] = True
            i += 1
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
