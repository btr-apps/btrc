"""Foreign-header locator, preprocessor scanner (`#if`/`#include`/`#define`), and token utilities.

Handles comment/continuation stripping, balanced bracket skipping, top-level delimiter splitting,
preprocessor conditional filtering, source-ordered `#include`/`#define` extraction, and header
graph walking. All directive and SDK search-path rules come declaratively from `Convention`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .bind_eval import cast_spec, eval_int, eval_int_typed, eval_pp_cond  # noqa: F401
from .conventions import Convention

C_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.DOTALL)
C_TOKEN = re.compile(r'@[A-Za-z_]\w*|[A-Za-z_]\w*|0[xX][0-9A-Fa-f]+[uUlL]*|0[bB][01]+[uUlL]*|[0-9]+[uUlL]*|'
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


def skip_balanced(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Advances past a balanced bracket group starting at `pos`."""
    depth = 0
    while pos < len(toks):
        depth, pos = depth + (1 if toks[pos] == open_ch else (-1 if toks[pos] == close_ch else 0)), pos + 1
        if depth == 0:
            return pos
    return pos


def split_delim(toks: list[str], delim: str, opens: str = "([{", closes: str = ")]}") -> list[list[str]]:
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


def scan_c_source(text: str, conv: Convention,
                  collect_includes: bool) -> tuple[list[str], list[tuple[int, str, object]]]:
    """Strips comments and inactive `#if` blocks, returning `(tokens, source_ordered_directives)`."""
    toks, dirs = [], []
    s_inc, s_def = conv.syntax_set("pp_include"), conv.syntax_set("pp_define")
    for kw, rest in _iter_c11_lines(text, conv):
        if not kw:
            toks.extend(C_TOKEN.findall(rest))
        elif kw in s_inc and collect_includes:
            if im := INC_ARG.match(rest):
                dirs.append((len(toks), "inc", (im.group(1), rest.startswith("<"))))
        elif kw in s_def:
            if (dm := DEF_ARG.match(rest)) and rest[len(dm.group(1)):len(dm.group(1)) + 1] != "(":
                dirs.append((len(toks), "def", (dm.group(1), dm.group(2).strip())))
    return toks, dirs
