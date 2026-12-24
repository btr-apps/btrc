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

BRACKET_PAIR = {"(": ")", "[": "]", "{": "}"}
BRACKET_CLOSE = frozenset(")]}")

C_COMMENT = re.compile(
    r'//[^\n]*|/\*[^*]*(?:\*(?!/)[^*]*)*(?:\*/|$)|"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))|'
    r"'(?:\\[^\n]|[^'\\\n])*(?:'|\\?(?:\n|$))", re.DOTALL)
C_TOKEN = re.compile(
    r'@[A-Za-z_]\w*|[A-Za-z_]\w*|0[xX][0-9A-Fa-f]+[uUlL]*|0[bB][01]+[uUlL]*|[0-9]+[uUlL]*|'
    r'"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))|\'(?:\\[^\n]|[^\'\\\n])*(?:\'|\\?(?:\n|$))|'
    r'\.\.\.|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
PP_LINE = re.compile(r'^[ \t]*#[ \t]*([A-Za-z_]\w*)[ \t]*(.*)$')
INC_ARG = re.compile(r'^[<"]([^>"]+)[>"]')
DEF_NAME = re.compile(r'^([A-Za-z_]\w*)(.*)$')
DEF_PARAMS = re.compile(r'^\(([\w\s,]*)\)([^#]*)$')


def strip_comments(text: str) -> str:
    """Strips C/C++ comments and line continuations while preserving string literals."""
    joined = text.replace("\\\r\n", "").replace("\\\n", "")
    return C_COMMENT.sub(lambda m: m.group() if m.group()[0] in ('"', "'") else " ", joined)


def _local_candidates(name: str, is_sdk: bool, search_dirs: list[Path],
                      current_dir: Path | None = None, quote_dirs: list[Path] = ()) -> list[Path]:
    cands = ([] if is_sdk else (([current_dir / name] if current_dir is not None else [])
                                + [qd / name for qd in quote_dirs if qd != current_dir]))
    return cands + [base / name for base in search_dirs]


def sdk_depth(conv: Convention) -> int:
    """Declarative transitive `#include` depth for SDK headers (child rules override parent)."""
    for r in conv.rules_of("sdk_depth"):
        if (d := r.get("depth", "")).isdigit():
            return max(1, min(8, int(d)))
    return 2


def _sdk_candidates(name: str, conv: Convention | None) -> list[Path]:
    sdk, out = os.environ.get("SDKROOT", ""), []
    for r in (conv.rules_of("sdk_path") if conv else ()):
        rk, pat, sp = r.get("root", ""), r.get("pattern", ""), r.get("split", "")
        if pat and (not sp or sp in name):
            head, _, rest = name.partition(sp) if sp else ("", "", "")
            rel = pat.format(name=name, head=head, rest=rest)
            if (rk == "sdk" and sdk) or rk == "abs":
                out.append(Path(sdk) / rel if rk == "sdk" else Path(rel))
    return out


def header_candidates(name: str, is_sdk: bool, search_dirs: list[Path], current_dir: Path | None = None,
                      conv: Convention | None = None, quote_dirs: list[Path] = ()) -> list[Path]:
    """Candidate paths for a local or SDK header using declarative `sdk_path` convention rules."""
    cands = _local_candidates(name, is_sdk, search_dirs, current_dir, quote_dirs)
    return cands + _sdk_candidates(name, conv) if is_sdk else cands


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


def skip_balanced(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Advances past a balanced bracket group starting at `pos`."""
    if pos < len(toks) and toks[pos] != open_ch:
        return pos + 1
    return len(toks) if (end := matched_close(toks, pos, open_ch, close_ch)) < 0 else end


def match_brackets(toks: list[str]) -> dict[int, int]:
    """Maps every matched, properly nested `(`, `[`, `{` open index to its exclusive end index in O(N)."""
    out, stack = {}, []
    for i, t in enumerate(toks):
        if t in BRACKET_PAIR:
            stack.append((i, BRACKET_PAIR[t]))
        elif t in BRACKET_CLOSE:
            if stack and stack[-1][1] == t:
                out[stack.pop()[0]] = i + 1
            else:
                stack.clear()
    return out


def matched_close(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Returns index after a matched, properly nested `open_ch..close_ch` group at `pos`, or `-1`."""
    if pos >= len(toks) or toks[pos] != open_ch:
        return -1
    stack, pos = [close_ch], pos + 1
    while pos < len(toks):
        t = toks[pos]
        if t in BRACKET_PAIR:
            stack.append(BRACKET_PAIR[t])
        elif t in BRACKET_CLOSE:
            if not stack or stack[-1] != t:
                return -1
            stack.pop()
            if not stack:
                return pos + 1
        pos += 1
    return -1


def split_delim(toks: list[str], delim: str, opens: str = "([{", closes: str = ")]}",
                allow_angle: bool = False) -> list[list[str]]:
    """Splits `toks` on top-level occurrences of `delim`, optionally balancing ObjC `<...>`."""
    chunks, cur, depth, adep = [], [], 0, 0
    for t in [*toks, delim]:
        if t in opens:
            depth += 1
        elif t in closes and depth > 0:
            depth -= 1
        elif allow_angle and depth == 0 and t == "<":
            adep += 1
        elif allow_angle and depth == 0 and t == ">" and adep > 0:
            adep -= 1
        elif allow_angle and depth == 0 and t == ">>" and adep > 0:
            adep = max(0, adep - 2)
        if t == delim and depth == 0 and adep == 0:
            if cur:
                chunks.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        chunks.append(cur[:-1] if cur[-1] == delim else cur)
    return chunks


def split_commas_strict(toks: list[str], allow_angle: bool = False) -> list[list[str]] | None:
    """Splits `toks` on top-level commas in O(N), rejecting empty segments or unbalanced/mismatched delimiters."""
    chunks, cur, stack, adep = [], [], [], 0
    for t in [*toks, ","] if toks else ():
        if t in BRACKET_PAIR:
            stack.append(BRACKET_PAIR[t])
        elif t in BRACKET_CLOSE:
            if not stack or stack[-1] != t:
                return None
            stack.pop()
        elif allow_angle and not stack and t == "<":
            adep += 1
        elif allow_angle and not stack and t == ">" and adep > 0:
            adep -= 1
        elif allow_angle and not stack and t == ">>":
            if adep < 2:
                return None
            adep -= 2
        if t == "," and not stack and adep == 0:
            if not cur:
                return None
            chunks.append(cur)
            cur = []
        else:
            cur.append(t)
    return None if (stack or adep) else chunks


def match_angles(toks: list[str]) -> dict[int, int]:
    """Maps matched non-empty depth-0 `<...>` open indices to exclusive end indices in O(N)."""
    angles, stack, bdep = {}, [], 0
    for i, t in enumerate(toks):
        if t in BRACKET_PAIR:
            bdep += 1
        elif t in BRACKET_CLOSE:
            if bdep > 0:
                bdep -= 1
            else:
                stack.clear()
        elif bdep == 0:
            if t == "<":
                stack.append(i)
            elif t == ">":
                if stack and i > (o := stack.pop()) + 1:
                    angles[o] = i + 1
            elif t == ">>":
                if len(stack) >= 2:
                    stack.pop()
                    angles[stack.pop()] = i + 1
                else:
                    stack.clear()
    return angles


def skip_angle(toks: list[str], pos: int) -> tuple[int, list[str]] | None:
    """Parses a balanced `<...>` ObjC generic/protocol list at `pos`, ignoring `<`/`>` inside brackets."""
    if pos >= len(toks) or toks[pos] != "<":
        return None
    adep, bdep, inner = 1, 0, []
    for i in range(pos + 1, len(toks)):
        t = toks[i]
        if t in BRACKET_PAIR:
            bdep += 1
        elif t in BRACKET_CLOSE:
            if bdep == 0:
                return None
            bdep -= 1
        elif bdep == 0:
            if t == "<":
                adep += 1
            elif t == ">":
                adep -= 1
                if adep == 0:
                    return (i + 1, inner) if inner else None
            elif t == ">>":
                if adep < 2:
                    return None
                if adep == 2:
                    return i + 1, [*inner, ">"]
                adep -= 2
                inner.extend((">", ">"))
                continue
        inner.append(t)
    return None


def strip_angles(toks: list[str]) -> list[str]:
    """Strips balanced ObjC `<...>` generic/protocol clauses from a token list in O(N)."""
    if "<" not in toks or not (ang := match_angles(toks)):
        return toks
    flat, i = [], 0
    while i < len(toks):
        if i in ang:
            i = ang[i]
        else:
            flat.append(toks[i])
            i += 1
    return flat


def strip_array_dims(toks: list[str], eval_fn) -> tuple[list[str], int | None, bool]:
    """Strips trailing balanced `[...]` array dimensions from a C declarator in O(N)."""
    dims, end = [], len(toks)
    while end > 0 and toks[end - 1] == "]":
        depth, bi = 0, end - 1
        while bi >= 0:
            depth += 1 if toks[bi] == "]" else (-1 if toks[bi] == "[" else 0)
            if depth == 0:
                break
            bi -= 1
        if bi < 0 or matched_close(toks, bi, "[", "]") != end:
            return toks, None, False
        dims.append((bi + 1, end - 1))
        end = bi
    if not dims:
        return toks, None, False
    head = toks[:end]
    if len(dims) == 1 and dims[0][0] < dims[0][1]:
        if (ev := eval_fn(" ".join(toks[dims[0][0]:dims[0][1]]))) is not None and ev > 0:
            return head, ev, True
    return head, 0, True


def find_top_tok(toks: list[str], targets: frozenset[str] | tuple[str, ...], allow_angle: bool = False) -> int:
    """Returns the index of the first token in `targets` at delimiter depth 0, or `-1`."""
    dep, adep = 0, 0
    for i, x in enumerate(toks):
        if dep == 0 and adep == 0 and x in targets:
            return i
        if x in "([{":
            dep += 1
        elif x in ")]}" and dep > 0:
            dep -= 1
        elif allow_angle and dep == 0 and x == "<":
            adep += 1
        elif allow_angle and dep == 0 and x == ">" and adep > 0:
            adep -= 1
        elif allow_angle and dep == 0 and x == ">>" and adep > 0:
            adep = max(0, adep - 2)
    return -1


def has_top_tok(toks: list[str], targets: frozenset[str] | tuple[str, ...], allow_angle: bool = False) -> bool:
    """True iff `toks` contains any token in `targets` at delimiter depth 0."""
    return find_top_tok(toks, targets, allow_angle) >= 0


def expand_type_macros(toks: list[str], macros: dict[str, str], words: frozenset[str], tag_kws: frozenset[str],
                       known) -> list[str]:
    """`toks` with each object-like macro that stands for C type words replaced by them, as glibc's
    `__STD_TYPE __OFF_T_TYPE __off_t;` and musl's `typedef _Int64 off_t;` need, or taken out where it stands for
    nothing, as Linux's `__bitwise` does. A macro that is in `known`, or that stands for anything else, stays."""
    def type_words(name: str, depth: int = 0) -> list[str] | None:
        if name not in macros or name in known or depth > 16:
            return None
        out = []
        for tok in C_TOKEN.findall(macros[name]):
            part = [tok] if tok in words or (out and out[-1] in tag_kws) else type_words(tok, depth + 1)
            if part is None:
                return None
            out += part
        return out

    if macros.keys().isdisjoint(toks):
        return toks
    out = []
    for tok in toks:
        out += [tok] if (found := type_words(tok)) is None else found
    return out


def compile_objc_patterns(conv: Convention, objc_types: set[str]) -> tuple[re.Pattern, ...]:
    """Compiles handle regexes whose foreign C type is an Objective-C object type (`id`)."""
    return tuple(re.compile(h["pattern"]) for h in conv.handles if h.get("cType") in objc_types and h.get("pattern"))


def collect_failed_ids(toks: list[str], skip_toks: frozenset[str]) -> list[str]:
    """Iteratively collects non-keyword identifiers in `toks` in O(N), skipping balanced `[...]` and `{...}`."""
    br, out, i = match_brackets(toks), [], 0
    while i < len(toks):
        t = toks[i]
        if t in ("[", "{") and i in br:
            i = br[i]
        else:
            if t.isidentifier() and t not in skip_toks:
                out.append(t)
            i += 1
    return out


def find_decl_end(toks: list[str], pos: int, tag_kws: frozenset[str],
                  attr_paren: frozenset[str] = frozenset(), stop_kws: frozenset[str] = frozenset(),
                  ptr_ops: frozenset[str] = frozenset({"*"}), not_macros=None) -> int:
    """Finds the end index of a C/ObjC declaration statement starting at `pos`.

    With `not_macros`, a call of any other name that a word follows ends there: it is a macro with no `;`.
    """
    if (not_macros is not None and toks[pos].isidentifier() and toks[pos] not in not_macros
            and toks[pos + 1:pos + 2] == ["("]
            and 0 < (end := matched_close(toks, pos + 1, "(", ")")) < len(toks) and toks[end].isidentifier()):
        return end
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
                    and (not is_tag or (nxt not in (";", ",", "(") and nxt not in ptr_ops and not nxt.isidentifier()))):
                return pos + 1
        elif t == ";" and dp == 0 and db == 0:
            return pos
        pos += 1
    return pos


def split_fn_proto(stmt: list[str], attr_paren: frozenset[str],
                   ptr_ops: frozenset[str] = frozenset({"*"}),
                   non_fn_names: frozenset[str] = frozenset()) -> tuple[list[str], list[str], list[str]] | None:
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
            if (i == 0 or not stmt[i - 1].isidentifier() or stmt[i - 1] in non_fn_names
                    or (i + 1 < n and stmt[i + 1] in ptr_ops)):
                return None
            if (rp := matched_close(stmt, i, "(", ")") - 1) < i or (rp + 1 < n and stmt[rp + 1] in ("(", "[")):
                return None
            tail = stmt[rp + 1:]
            brace = len(tail) if (bi := find_top_tok(tail, ("{",))) < 0 else bi
            return None if has_top_tok(tail[:brace], ("=",)) else (stmt[:i], stmt[i + 1:rp], tail[:brace])
        i += 1
    return None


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
    """Strips comments and inactive `#if` blocks, returning `(tokens, source_ordered_directives)`.

    A `def` is `(name, body, parameters or None)`. Its body is None after `#undef`, and for a macro that makes
    tokens with `#` or takes any number of arguments, which has no body to put in the place of a call.
    """
    toks, dirs = [], []
    s_inc, s_def, s_undef = (conv.syntax_set(r) for r in ("pp_include", "pp_define", "pp_undef"))
    for kw, rest in _iter_c11_lines(text, conv):
        if not kw:
            toks.extend(C_TOKEN.findall(rest))
        elif kw in s_inc and collect_includes and (im := INC_ARG.match(rest)):
            dirs.append((len(toks), "inc", (im.group(1), rest.startswith("<"))))
        elif kw in s_def and (dm := DEF_NAME.match(rest)):
            dn, tail, params = dm.group(1), dm.group(2), None
            if tail.startswith("("):
                call = DEF_PARAMS.match(tail)
                params = tuple(call.group(1).replace(",", " ").split()) if call else ()
                dirs.append((len(toks), "def", (dn, call and call.group(2), params)))
            elif not tail.strip() or tail[0] in (" ", "\t"):
                dirs.append((len(toks), "def", (dn, tail.strip(), None)))
        elif kw in s_undef and (dm := DEF_NAME.match(rest)):
            dirs.append((len(toks), "def", (dm.group(1), None, None)))
    return toks, dirs
