"""Foreign-header locator and token utilities.

Handles comment/continuation stripping, balanced bracket skipping and top-level delimiter splitting. All SDK
search-path rules come declaratively from `Convention`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .bind_eval import C_TOKEN, cast_spec, eval_int, eval_int_typed  # noqa: F401
from .conventions import Convention

BRACKET_PAIR = {"(": ")", "[": "]", "{": "}"}
BRACKET_CLOSE = frozenset(")]}")

C_COMMENT = re.compile(
    r'//[^\n]*|/\*[^*]*(?:\*(?!/)[^*]*)*(?:\*/|$)|"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))|'
    r"'(?:\\[^\n]|[^'\\\n])*(?:'|\\?(?:\n|$))", re.DOTALL)


def strip_comments(text: str) -> str:
    """Strips C/C++ comments and line continuations while preserving string literals."""
    joined = text.replace("\\\r\n", "").replace("\\\n", "")
    return C_COMMENT.sub(lambda m: m.group() if m.group()[0] in ('"', "'") else " ", joined)


def header_places(name: str, angled: bool, search_dirs: list[Path], near: Path | None = None,
                  conv: Convention | None = None, quote_dirs: list[Path] = (),
                  is_sdk: bool = False, by: Path | None = None) -> list[tuple[Path, bool]]:
    """Where a header can be, the first place first, and whether each is in the SDK. `by` is the header that includes
    it: a rule can start at the folder around that one whose name ends with `within`."""
    own = [] if angled else [base for base in dict.fromkeys((near, *quote_dirs)) if base is not None]
    places, sdk = [(base / name, False) for base in (*own, *search_dirs)], os.environ.get("SDKROOT", "")
    for rule in conv.rules_of("sdk_path") if conv and is_sdk else ():
        around = (str(each) for each in reversed(by.parents if by else ()) if each.suffix == rule.get("within"))
        root = {"sdk": sdk, "abs": "" if sdk else "/"}.get(rule["root"]) or next(around, "")
        split = rule.get("split", "")
        if root and split in name:
            head, _, rest = name.partition(split) if split else ("", "", "")
            places.append((Path(root) / rule["pattern"].format(name=name, head=head, rest=rest), True))
    return places


def system_of_sdk(conv: Convention, target: str) -> str:
    """The system whose headers are there: `target`, unless there's none of its own and a header that only another has."""
    found = [each for rule in conv.rules_of("sdk_of") for each in [rule["systems"].split(",")]
             if any(path.is_file() for path, _ in header_places(rule["header"], True, (), None, conv, (), True))]
    return target if not found or any(target in each for each in found) else found[0][0]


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

    With `not_macros`, a call of any other name that a word follows ends there: it is a macro whose header isn't here.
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
            if i and stmt[i + 2:i + 4] == [")", "("] and stmt[i + 1].isidentifier() and stmt[i + 1] not in non_fn_names:
                stmt, n = [*stmt[:i], stmt[i + 1], *stmt[i + 3:]], n - 2  # `void (free)(void *)`: no macro replaces it
                continue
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
