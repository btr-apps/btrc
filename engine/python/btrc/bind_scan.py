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
              ) -> tuple[frozenset[str], dict[str, tuple[int, int]]]:
    """Builds known C scalar cast token words and target `(lo, hi)` ranges from `conv`."""
    words = {w for k in conv.type_maps for w in k.split()} | set(conv.syntax_set("qualifiers"))
    ranges: dict[str, tuple[int, int]] = {}
    if type_ranges:
        for k, entry in conv.type_maps.items():
            if (rng := type_ranges.get(entry.get("to", ""))) is not None:
                ranges[k] = rng
    return frozenset(words), ranges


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
    if not vals or len(vals) > 4:
        return None
    out = 0
    for b in vals:
        out = (out << 8) | (b & 0xFF)
    return out


def _parse_int_lit(tok: str) -> int | None:
    if tok.startswith("'"):
        return _parse_char_lit(tok)
    if not INT_LIT.match(tok):
        return None
    digits = tok.rstrip("uUlL")
    try:
        if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
            return int(digits, 8)
        return int(digits, 0)
    except ValueError:
        return None


def eval_int(expr: str, known: dict[str, int], cast_types: frozenset[str] = frozenset(),
             cast_ranges: dict[str, tuple[int, int]] | None = None) -> int | None:
    """Evaluates C integer constant expressions with proper precedence, parens, and validated casts."""
    toks = C_TOKEN.findall(expr.strip())
    if not toks or len(toks) > 48:
        return None
    pos = 0

    def parse_bin(ops: tuple[str, ...], sub):
        nonlocal pos
        lv = sub()
        while lv is not None and pos < len(toks) and toks[pos] in ops:
            op = toks[pos]
            pos += 1
            rv = sub()
            if rv is None:
                return None
            if op in ("<<", ">>") and (rv < 0 or rv > 128):
                return None
            lv = {"|": lv | rv, "^": lv ^ rv, "&": lv & rv, "<<": lv << rv if op == "<<" else 0,
                  ">>": lv >> rv if op == ">>" else 0, "+": lv + rv, "-": lv - rv, "*": lv * rv}[op]
        return lv

    def atom() -> int | None:
        nonlocal pos
        if pos >= len(toks):
            return None
        t = toks[pos]
        if t in ("-", "+", "~"):
            pos += 1
            v = atom()
            return None if v is None else (-v if t == "-" else (~v if t == "~" else v))
        if t == "(":
            end = skip_balanced(toks, pos, "(", ")")
            inner = toks[pos + 1:end - 1]
            # Accept C casts ONLY when every token in `(T)` is a declared scalar type/qualifier word.
            if (inner and end < len(toks) and cast_types and all(w in cast_types for w in inner)
                    and not any(w in known for w in inner)):
                pos = end
                v = atom()
                if v is None:
                    return None
                rng = cast_ranges.get(" ".join(inner)) if cast_ranges else None
                if rng is not None:
                    lo, hi = rng
                    if lo == 0 and hi > 0:
                        return v & hi
                    return v if lo <= v <= hi else None
                return None if v < 0 else v
            pos += 1
            v = expr_or()
            if v is None or pos >= len(toks) or toks[pos] != ")":
                return None
            pos += 1
            return v
        pos += 1
        if (lit := _parse_int_lit(t)) is not None:
            return lit
        return known.get(t)

    def expr_mul():
        return parse_bin(("*",), atom)

    def expr_add():
        return parse_bin(("+", "-"), expr_mul)

    def expr_shift():
        return parse_bin(("<<", ">>"), expr_add)

    def expr_and():
        return parse_bin(("&",), expr_shift)

    def expr_xor():
        return parse_bin(("^",), expr_and)

    def expr_or():
        return parse_bin(("|",), expr_xor)

    val = expr_or()
    return val if val is not None and pos == len(toks) else None


def skip_balanced(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Advances past a balanced bracket group starting at `pos`."""
    depth = 0
    while pos < len(toks):
        if toks[pos] == open_ch:
            depth += 1
        elif toks[pos] == close_ch:
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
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


def _iter_c11_lines(text: str, conv: Convention):
    """Yields `(pp_kw_or_empty, rest_or_line)` skipping `#ifdef __OBJC__` blocks inactive under C11."""
    s_if, s_ifdef, s_ifndef = conv.syntax_set("pp_if"), conv.syntax_set("pp_ifdef"), conv.syntax_set("pp_ifndef")
    s_elif, s_else, s_endif = conv.syntax_set("pp_elif"), conv.syntax_set("pp_else"), conv.syntax_set("pp_endif")
    s_objc = conv.syntax_set("objc_macro")
    stack: list[int] = []
    for line in strip_comments(text).splitlines():
        m = PP_LINE.match(line)
        if not m:
            if 1 not in stack:
                yield "", line
            continue
        kw, rest = m.group(1), m.group(2).strip()
        if kw in s_ifdef:
            head = rest.split()[:1]
            stack.append(1 if (head and head[0] in s_objc) else 0)
        elif kw in s_ifndef:
            head = rest.split()[:1]
            stack.append(-1 if (head and head[0] in s_objc) else 0)
        elif kw in s_if:
            rtoks = C_TOKEN.findall(rest)
            is_objc = bool(s_objc) and any(t in s_objc for t in rtoks) and "!" not in rtoks and "||" not in rtoks
            stack.append(1 if is_objc else 0)
        elif kw in s_else:
            if stack:
                stack[-1] = -stack[-1]
        elif kw in s_elif:
            if stack:
                rtoks = C_TOKEN.findall(rest)
                is_objc = bool(s_objc) and any(t in s_objc for t in rtoks) and "!" not in rtoks and "||" not in rtoks
                stack[-1] = 1 if is_objc else (0 if stack[-1] == 1 else stack[-1])
        elif kw in s_endif:
            if stack:
                stack.pop()
        elif 1 not in stack:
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
                     local_depth: int = 8, sdk_depth: int = 2) -> list[Path]:
    """Recursively collects transitive `#include` targets in deterministic source-traversal order."""
    s_inc = conv.syntax_set("pp_include")
    visited: set[Path] = {p.resolve() for _, p in roots}
    extras: list[Path] = []
    stack: list[tuple[Path, bool, int]] = [
        (p.resolve(), is_sdk, sdk_depth if is_sdk else local_depth) for is_sdk, p in reversed(roots)
    ]
    while stack:
        cur, cur_sdk, depth = stack.pop()
        if depth <= 0 or not cur.is_file():
            continue
        found: list[tuple[Path, bool, int]] = []
        for kw, rest in _iter_c11_lines(cur.read_text(errors="replace"), conv):
            if kw not in s_inc:
                continue
            if not (im := INC_ARG.match(rest)):
                continue
            inc_sdk = rest.startswith("<") or cur_sdk
            target = resolve_header(im.group(1), inc_sdk, search_dirs, None if inc_sdk else cur.parent, conv)
            if target is not None and target not in visited:
                visited.add(target)
                extras.append(target)
                nxt_depth = min(depth - 1, sdk_depth - 1) if inc_sdk and not cur_sdk else depth - 1
                found.append((target, inc_sdk, nxt_depth))
        stack.extend(reversed(found))
    return extras


def find_decl_end(toks: list[str], pos: int, tag_kws: frozenset[str]) -> int:
    """Finds the end index of a C/ObjC declaration statement starting at `pos`."""
    is_tag = toks[pos] in tag_kws
    dp, db = 0, 0
    while pos < len(toks):
        t = toks[pos]
        if t == "(":
            dp += 1
        elif t == ")" and dp > 0:
            dp -= 1
        elif t == "{":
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


def safe_ident(raw: str, reserved: frozenset[str], fallback: str = "item") -> str:
    """Sanitizes a foreign symbol/parameter name into a safe, non-reserved btrc identifier."""
    clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", raw)).strip("_")
    if clean and clean[0].isdigit():
        clean = f"v_{clean}"
    cand = clean if clean and clean.isidentifier() else fallback
    return f"{cand}_p" if cand in reserved else cand


def safe_name(name: str, idx: int, used: set[str], reserved: frozenset[str]) -> str:
    """Produces a unique safe identifier for a parameter or enum variant."""
    cand = safe_ident(name, reserved, f"arg{idx}")
    while cand in used:
        cand = f"{cand}_{idx}"
    used.add(cand)
    return cand
