"""Shared foreign-header scanner, `$SDKROOT` header resolver, recursive include collector,
and integer constant-expression parser.

Handles comment/continuation stripping, balanced bracket skipping, top-level delimiter splitting,
preprocessor directive extraction (`#include`, `#define`), recursive include dependency walking,
and full precedence-aware C integer constant evaluation. All directive names come from
`Convention.syntax`.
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
DEF_ARG = re.compile(r'^([A-Za-z_]\w*)[ \t]+(.*)$')
INT_LIT = re.compile(r'^(?:0[xX][0-9A-Fa-f]+|\d+)[uUlL]*$')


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


def _parse_int_lit(tok: str) -> int | None:
    if not INT_LIT.match(tok):
        return None
    digits = tok.rstrip("uUlL")
    try:
        return int(digits, 8) if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit() else int(digits, 0)
    except ValueError:
        return None


def eval_int(expr: str, known: dict[str, int]) -> int | None:
    """Evaluates C integer constant expressions with proper precedence, parens, and simple casts."""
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
            # Simple C scalar cast like `(uint32_t)0x10` or `(unsigned long)1`.
            if inner and all(w.isidentifier() for w in inner) and end < len(toks) and not any(
                w in known for w in inner
            ):
                pos = end
                return atom()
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
            if im := INC_ARG.match(rest):
                includes.append((im.group(1), rest.startswith("<")))
        elif kw in s_def:
            # Only object-like macros (`#define NAME body`), never function-like `#define NAME(...)`.
            if (dm := DEF_ARG.match(rest)) and rest[len(dm.group(1)):len(dm.group(1)) + 1] != "(":
                defines.append((dm.group(1), dm.group(2).strip()))
    return C_TOKEN.findall("\n".join(code_lines)), includes, defines


def collect_includes(roots: list[tuple[bool, Path]], conv: Convention, search_dirs: list[Path],
                     local_depth: int = 8, sdk_depth: int = 2) -> list[Path]:
    """Recursively collects transitive `#include` targets read by C compilation & `CReader`."""
    s_inc = conv.syntax_set("pp_include")
    visited: set[Path] = {p.resolve() for _, p in roots}
    extras: list[Path] = []
    stack: list[tuple[Path, bool, int]] = [
        (p.resolve(), is_sdk, sdk_depth if is_sdk else local_depth) for is_sdk, p in roots
    ]
    while stack:
        cur, cur_sdk, depth = stack.pop()
        if depth <= 0 or not cur.is_file():
            continue
        for line in strip_comments(cur.read_text(errors="replace")).splitlines():
            m = PP_LINE.match(line)
            if not m or m.group(1) not in s_inc:
                continue
            rest = m.group(2).strip()
            if not (im := INC_ARG.match(rest)):
                continue
            inc_sdk = rest.startswith("<") or cur_sdk
            target = resolve_header(im.group(1), inc_sdk, search_dirs, None if inc_sdk else cur.parent)
            if target is not None and target not in visited:
                visited.add(target)
                extras.append(target)
                nxt_depth = min(depth - 1, sdk_depth - 1) if inc_sdk and not cur_sdk else depth - 1
                stack.append((target, inc_sdk, nxt_depth))
    return sorted(extras)
