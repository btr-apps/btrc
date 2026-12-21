"""Declarative, comment-preserving source formatter driven by `.btrd` patterns.

Knows no language keywords or operators: derives inline spacing directly from each feature's
pattern string (`@irreducible`/`@reducible`) and block indentation from unseparated repeating
code parameters in the un-lowered parse tree. Keeps every token verbatim and preserves all
comments (`//!`, `///`, `//`) and intentional single blank lines.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import jobs
from .build import LANGUAGE
from .lexer import END, NAME, NUMBER, SYMBOL, LexError, Tokens, lex, location
from .loader import LITERAL, ONE, REPEAT, Language
from .parser import LEAF, MANY, NODE, ParseError, Parser

PAT_TOKEN = re.compile(r"\[\[|\]\]|\.\.\.|@[A-Za-z_]\w*|[A-Za-z_]\w*\"?|\S")


class FormatError(RuntimeError):
    """Raised when source fails to lex or parse, so broken code is never rewritten."""


def pattern_info(feature) -> tuple[list[tuple[str, bool]], bool]:
    """Extracts `(item_text, space_after)` tokens from a feature's pattern string."""
    ann = feature.annotation("irreducible") or feature.annotation("reducible")
    if ann is None:
        return [], False
    text = ann.text()
    hits = list(PAT_TOKEN.finditer(text))
    items = []
    for i, m in enumerate(hits):
        tok = m.group()
        if tok in ("[[", "]]", "..."):
            continue
        sp = False
        j = i + 1
        while j < len(hits) and hits[j].group() in ("[[", "]]", "..."):
            if text[hits[j - 1].end():hits[j].start()].strip() == "" and hits[j - 1].end() < hits[j].start():
                sp = True
            j += 1
        if j < len(hits) and text[hits[j - 1].end():hits[j].start()]:
            sp = True
        items.append((tok, sp))
    return items, any(t.endswith('"') and len(t) > 1 for t, _ in items)


def find_lit(tokens: Tokens, text: str, start: int, limit: int) -> int:
    """Finds the next token index >= `start` matching literal `text` (including split symbols)."""
    for pos in range(start, limit):
        if tokens.kinds[pos] in (NAME, SYMBOL):
            tok = tokens.text(pos)
            if tok == text or (tokens.kinds[pos] == SYMBOL and text in tok):
                return pos
    return -1


def parse_gap_comments(raw: str) -> tuple[str, list[tuple[bool, str]], bool]:
    """Splits an inter-token gap into `(trailing_comment, standalone_lines, had_blank)`."""
    if "//" not in raw:
        return "", [], raw.count("\n") >= 2
    lines = raw.split("\n")
    trailing = lines[0].strip() if lines[0].strip().startswith("//") else ""
    standalone: list[tuple[bool, str]] = []
    blank = False
    for line in lines[1:-1]:
        s = line.strip()
        if not s:
            blank = True
        elif s.startswith("//"):
            standalone.append((blank, s))
            blank = False
    return trailing, standalone, blank


def default_space(tokens: Tokens, prev: int, cur: int) -> str:
    """Fallback spacing for adjacent tokens not pinned by an explicit pattern rule."""
    pk, ck = tokens.kinds[prev], tokens.kinds[cur]
    if pk in (NAME, NUMBER) and ck in (NAME, NUMBER):
        return " "
    return ""


def interp_ranges(tokens: Tokens, loaded: Language) -> set[int]:
    """Token indices whose leading gap lies inside an interpolated-string literal."""
    openers = {sym for sym in loaded.symbols if len(sym) > 1 and sym.endswith('"')}
    raw_gaps: set[int] = set()
    if not openers:
        return raw_gaps
    stack: list[int] = []
    n = len(tokens.kinds) - 1
    for i in range(n):
        k, txt = tokens.kinds[i], tokens.text(i)
        if stack:
            if stack[-1] == 0:
                raw_gaps.add(i)
                if k == SYMBOL and txt == '"':
                    stack.pop()
                elif k == SYMBOL and txt == "{":
                    stack[-1] = 1
                continue
            if k == SYMBOL and txt == "{":
                stack[-1] += 1
            elif k == SYMBOL and txt == "}":
                stack[-1] -= 1
                if stack[-1] == 0:
                    raw_gaps.add(i)
            continue
        if k == SYMBOL and txt in openers:
            stack.append(0)
    return raw_gaps


def format_source(source: str, loaded: Language) -> str:
    """Formats `source` according to `loaded`'s `.btrd` patterns while preserving comments."""
    try:
        tokens = lex(source, loaded.symbols)
    except LexError as err:
        ln, col = location(source, err.offset)
        raise FormatError(f"{ln}:{col}: {err}") from None
    n = len(tokens.kinds) - 1
    if n == 0:
        lead = [line.strip() for line in source.splitlines() if line.strip().startswith("//")]
        return ("\n".join(lead) + "\n") if lead else ""
    parser = Parser(tokens, loaded.grammar)
    try:
        decls = parser.declarations(loaded.top)
    except ParseError:
        err = parser.furthest
        ln, col = location(source, tokens.starts[err.token])
        raise FormatError(f"{ln}:{col}: {err.message(tokens)}") from None
    spacing_cache = {id(f): pattern_info(f) for f in loaded.features}
    gap_space: dict[int, str] = {}
    breaks: dict[int, bool] = {}
    blank_before: set[int] = set()
    ind_after: dict[int, int] = {}
    ind_before: dict[int, int] = {}
    raw_gaps = interp_ranges(tokens, loaded)
    decl_starts = [base for base, _ in decls]

    def set_space(idx: int, want: bool) -> None:
        if 0 < idx < n and idx not in raw_gaps and idx not in breaks:
            pt, ct = tokens.text(idx - 1), tokens.text(idx)
            if not want and (pt[-1].isalnum() or pt[-1] == "_") and (ct[0].isalnum() or ct[0] == "_"):
                want = True
            gap_space[idx] = " " if want else ""

    def set_break(idx: int) -> None:
        if 0 < idx < n and idx not in raw_gaps:
            breaks[idx] = True

    def walk_node(node: list, base: int, bound_end: int) -> int:
        """Annotates gaps inside `node`, returning the token index immediately after `node`."""
        tag = node[0]
        if tag == LEAF:
            pos = base + node[1]
            # Multi-segment Module path (e.g. `Hello.Geometry`): step across dotted segments.
            if "." in node[2]:
                parts = node[2].split(".")
                end = pos + 2 * len(parts) - 1
                for k in range(pos + 1, min(end, n)):
                    set_space(k, False)
                return min(end, bound_end)
            return pos + 1
        if tag == MANY:
            cur = bound_end
            for ch in node[1]:
                cur = walk_node(ch, base, bound_end)
            return cur
        feat = loaded.grammar.patterns[node[1]][0]
        absent = set(loaded.grammar.absent[node[1]])
        pitems, is_interp = spacing_cache[id(feat)]
        sp_by_tok: dict[str, list[bool]] = {}
        for tok_s, sp in pitems:
            sp_by_tok.setdefault(tok_s, []).append(sp)
        sp_used: dict[str, int] = {}

        def pat_sp(tok_s: str, default: bool = True) -> bool:
            vals = sp_by_tok.get(tok_s)
            if not vals:
                return default
            idx = sp_used.get(tok_s, 0)
            sp_used[tok_s] = idx + 1
            return vals[min(idx, len(vals) - 1)]

        pos = base + node[3]
        child_i = 0
        children = node[4]
        prev_sp: bool | None = None
        parts = feat.parts
        # Track active parts for this chosen pattern (omitting optional groups whose children are absent).
        p_idx = 0
        while p_idx < len(parts):
            kind = parts[p_idx][0]
            # Skip optional groups whose child is in `absent`.
            opt_grp = next((g for g in feat.groups if g[0] == p_idx), None)
            if opt_grp is not None:
                grp_children = sum(1 for k in range(opt_grp[0], opt_grp[1]) if parts[k][0] != LITERAL)
                if grp_children and all((child_i + k) in absent for k in range(grp_children)):
                    child_i += grp_children
                    p_idx = opt_grp[1]
                    continue
            if kind == LITERAL:
                lit = parts[p_idx][1]
                found = find_lit(tokens, lit, pos, bound_end)
                if found < 0:
                    p_idx += 1
                    continue
                if prev_sp is not None and found > pos - 1:
                    set_space(found, prev_sp)
                prev_sp = pat_sp(lit)
                pos = found + (0 if (tokens.kinds[found] == SYMBOL and tokens.text(found) != lit
                                     and tokens.text(found).endswith(lit) is False) else 1)
                p_idx += 1
                continue
            if kind == ONE:
                ch = children[child_i]
                child_i += 1
                pname = feat.parameters[parts[p_idx][1]].name
                if prev_sp is not None:
                    set_space(pos, prev_sp)
                pos = walk_node(ch, base, bound_end)
                prev_sp = pat_sp(pname)
                p_idx += 1
                continue
            # REPEAT
            _, raw_steps, sep = parts[p_idx]
            steps = ((ONE, raw_steps),) if isinstance(raw_steps, int) else raw_steps
            param_steps = [s for s in steps if s[0] != LITERAL]
            count = len(children[child_i][1]) if param_steps else 0
            first_param = feat.parameters[param_steps[0][1]] if param_steps else None
            is_block = (not is_interp and sep is None and len(param_steps) == 1
                        and first_param is not None and first_param.takes == "code")
            next_lit = parts[p_idx + 1][1] if p_idx + 1 < len(parts) and parts[p_idx + 1][0] == LITERAL else None
            open_tok = pos - 1
            if is_block and count > 0:
                if prev_sp is not None:
                    set_break(pos)
                if open_tok >= 0:
                    ind_after[open_tok] = ind_after.get(open_tok, 0) + 1
                for item_i in range(count):
                    if item_i > 0:
                        set_break(pos)
                    pos = walk_node(children[child_i][1][item_i], base, bound_end)
                if next_lit is not None:
                    close_tok = find_lit(tokens, next_lit, pos, bound_end)
                    if close_tok >= 0:
                        set_break(close_tok)
                        ind_before[close_tok] = ind_before.get(close_tok, 0) - 1
                else:
                    ind_after[pos - 1] = ind_after.get(pos - 1, 0) - 1
                child_i += 1
                prev_sp = None
                p_idx += 1
                continue
            if is_block and count == 0:
                # Empty block `{}`: keep inline unless a comment lives inside the braces.
                if next_lit is not None:
                    close_tok = find_lit(tokens, next_lit, pos, bound_end)
                    if close_tok >= 0 and "//" in source[tokens.ends[open_tok]:tokens.starts[close_tok]]:
                        ind_after[open_tok] = ind_after.get(open_tok, 0) + 1
                        set_break(close_tok)
                        ind_before[close_tok] = ind_before.get(close_tok, 0) - 1
                    else:
                        prev_sp = False
                child_i += 1
                p_idx += 1
                continue
            # Inline repeating sequence (possibly with separator or group literals).
            for item_i in range(count):
                if item_i > 0 and sep is not None:
                    s_tok = find_lit(tokens, sep, pos, bound_end)
                    if s_tok >= 0:
                        set_space(s_tok, False)
                        pos = s_tok + 1
                        prev_sp = True
                slot = 0
                for s_kind, s_val in steps:
                    if s_kind == LITERAL:
                        found = find_lit(tokens, s_val, pos, bound_end)
                        if found >= 0:
                            if prev_sp is not None:
                                set_space(found, prev_sp)
                            prev_sp = pat_sp(s_val, s_val != ":")
                            pos = found + 1
                    else:
                        if prev_sp is not None:
                            set_space(pos, prev_sp)
                        pos = walk_node(children[child_i + slot][1][item_i], base, bound_end)
                        prev_sp = pat_sp(feat.parameters[s_val].name)
                        slot += 1
            child_i += len(param_steps)
            if count == 0:
                prev_sp = False if next_lit is not None else prev_sp
            else:
                prev_sp = False if (next_lit is not None and not pat_sp(
                    feat.parameters[param_steps[-1][1]].name, False)) else prev_sp
            p_idx += 1
        return pos

    for idx, (base, raw) in enumerate(decls):
        nxt = decl_starts[idx + 1] if idx + 1 < len(decl_starts) else n
        end_pos = walk_node(raw, base, nxt)
        if idx > 0:
            set_break(base)
            prev_base = decl_starts[idx - 1]
            prev_multi = "\n" in source[tokens.starts[prev_base]:tokens.ends[base - 1]]
            cur_multi = "\n" in source[tokens.starts[base]:tokens.ends[min(end_pos - 1, n - 1)]]
            if prev_multi or cur_multi:
                blank_before.add(base)

    # Render tokens + comments + normalized indentation.
    out: list[str] = []
    lead_raw = source[:tokens.starts[0]]
    _, lead_comments, lead_blank = parse_gap_comments(lead_raw)
    if lead_raw.lstrip().startswith("//"):
        first_line = lead_raw.split("\n", 1)[0].strip()
        lead_comments = [(False, first_line), *lead_comments]
    for ci, (had_b, text) in enumerate(lead_comments):
        if ci > 0 and had_b:
            out.append("\n")
        out.append(text + "\n")
    if lead_comments and lead_blank:
        out.append("\n")

    indent = 0
    for i in range(n):
        if i > 0:
            indent = max(0, indent + ind_after.get(i - 1, 0))
            raw = source[tokens.ends[i - 1]:tokens.starts[i]]
            if i in raw_gaps:
                out.append(raw)
            else:
                trailing, standalone, had_blank = parse_gap_comments(raw)
                want_break = i in breaks or bool(trailing) or bool(standalone)
                if trailing:
                    out.append(" " + trailing)
                if standalone:
                    for had_b, text in standalone:
                        out.append("\n\n" if had_b else "\n")
                        out.append("\t" * indent + text)
                indent = max(0, indent + ind_before.get(i, 0))
                if want_break:
                    if not standalone and (had_blank or i in blank_before) and indent == 0:
                        out.append("\n\n")
                    elif not standalone and had_blank and i in breaks:
                        out.append("\n\n")
                    elif standalone and had_blank:
                        out.append("\n\n")
                    else:
                        out.append("\n")
                    out.append("\t" * indent)
                else:
                    out.append(gap_space.get(i, default_space(tokens, i - 1, i)))
        out.append(tokens.text(i))

    trail_raw = source[tokens.ends[n - 1]:]
    trailing, standalone, _ = parse_gap_comments(trail_raw)
    if trailing:
        out.append(" " + trailing)
    for had_b, text in standalone:
        out.append("\n\n" if had_b else "\n")
        out.append(text)
    out.append("\n")
    return "".join(out)


def format_file(path: str | Path, language: str | Path = LANGUAGE, write: bool = False) -> tuple[str, bool]:
    """Formats one source file, returning `(formatted_text, changed)`."""
    p = Path(path)
    loaded = jobs.language({"language": str(Path(language).resolve()), "identity": "fmt"})
    original = p.read_text()
    formatted = format_source(original, loaded)
    changed = formatted != original
    if write and changed:
        p.write_text(formatted)
    return formatted, changed
