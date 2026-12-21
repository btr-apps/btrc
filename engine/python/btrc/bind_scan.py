"""Shared foreign-header scanner, `$SDKROOT` header resolver, and constant-expression evaluator.

Handles comment/continuation stripping, balanced bracket skipping, top-level delimiter splitting,
preprocessor directive extraction (`#include`, `#define`), and integer constant evaluation for
`bind_c.py` and `bind_foreign.py`. Knows no language keywords (all directive names come from
`Convention.syntax`).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .conventions import Convention

C_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.DOTALL)
C_TOKEN = re.compile(r'@[A-Za-z_]\w*|[A-Za-z_]\w*|0[xX][0-9A-Fa-f]+[uUlL]*|\d+[uUlL]*|'
                     r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\.\.\.|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
PP_LINE = re.compile(r'^[ \t]*#[ \t]*([A-Za-z_]\w*)[ \t]*(.*)$')
INC_ARG = re.compile(r'^[<"]([^>"]+)[>"]')
DEF_ARG = re.compile(r'^([A-Za-z_]\w*)(?:\([^)]*\))?[ \t]+(.*)$')
INT_LIT = re.compile(r'^-?(?:0[xX][0-9A-Fa-f]+|\d+)[uUlL]*$')


def strip_comments(text: str) -> str:
    """Strips C/C++ comments and line continuations while preserving string literals."""
    joined = text.replace("\\\r\n", "").replace("\\\n", "")
    return C_COMMENT.sub(lambda m: m.group() if m.group()[0] in ('"', "'") else " ", joined)


def resolve_header(name: str, is_sdk: bool, search_dirs: list[Path], current_dir: Path | None = None) -> Path | None:
    """Resolves a system SDK header (including Apple `.framework/Headers/`) or local header."""
    candidates: list[Path] = ([] if is_sdk or current_dir is None else [current_dir / name])
    candidates.extend(base / name for base in search_dirs)
    if is_sdk:
        sdk = os.environ.get("SDKROOT", "")
        if sdk:
            sdk_p = Path(sdk)
            if "/" in name:
                fw, _, rest = name.partition("/")
                fw_dir = sdk_p / "System" / "Library" / "Frameworks" / f"{fw}.framework"
                candidates.extend([fw_dir / "Headers" / rest, fw_dir / "Versions" / "A" / "Headers" / rest])
            candidates.append(sdk_p / "usr" / "include" / name)
        candidates.append(Path("/usr/include") / name)
    return next((c.resolve() for c in candidates if c.is_file()), None)


def eval_int(expr: str, known: dict[str, int]) -> int | None:
    """Evaluates simple C integer constant expressions (hex/octal/decimal, shifts, masks, math)."""
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    if INT_LIT.match(s):
        raw = s.rstrip("uUlL")
        neg = raw.startswith("-")
        digits = raw[1:] if neg else raw
        try:
            val = int(digits, 8) if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit() else int(digits, 0)
            return -val if neg else val
        except ValueError:
            return None
    if s in known:
        return known[s]
    toks = C_TOKEN.findall(s)
    if not toks or len(toks) > 9:
        return None
    if len(toks) == 2 and toks[0] in ("-", "+", "~"):
        v = eval_int(toks[1], known)
        return None if v is None else (-v if toks[0] == "-" else (~v if toks[0] == "~" else v))
    if len(toks) == 3 and toks[1] in ("<<", ">>", "|", "&", "^", "+", "-", "*"):
        lv, rv = eval_int(toks[0], known), eval_int(toks[2], known)
        if lv is None or rv is None:
            return None
        return {"<<": lv << rv, ">>": lv >> rv, "|": lv | rv, "&": lv & rv, "^": lv ^ rv,
                "+": lv + rv, "-": lv - rv, "*": lv * rv}[toks[1]]
    return None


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


def scan_c_source(text: str, conv: Convention, collect_includes: bool) -> tuple[list[str], list[tuple[str, bool]],
                                                                               list[tuple[str, str]]]:
    """Strips comments, extracts `#include` and object-like `#define` directives, and tokenizes."""
    code_lines: list[str] = []
    includes: list[tuple[str, bool]] = []
    defines: list[tuple[str, str]] = []
    s_inc, s_def = conv.syntax_set("pp_include"), conv.syntax_set("pp_define")
    for line in strip_comments(text).splitlines():
        m = PP_LINE.match(line)
        if not m:
            code_lines.append(line)
            continue
        kw, rest = m.group(1), m.group(2).strip()
        if kw in s_inc and collect_includes:
            im = INC_ARG.match(rest)
            if im:
                includes.append((im.group(1), rest.startswith("<")))
        elif kw in s_def:
            dm = DEF_ARG.match(rest)
            if dm and "(" not in line.split(dm.group(1), 1)[1][:1]:
                defines.append((dm.group(1), dm.group(2).strip()))
    return C_TOKEN.findall("\n".join(code_lines)), includes, defines
