"""Declarative, comment-preserving source formatter driven by `.btrd` patterns.

Knows no language keywords or operators: derives inline spacing directly from each feature's
pattern string (`@irreducible`/`@reducible`) and block indentation from unseparated repeating
code parameters in the un-lowered parse tree. Keeps every token verbatim, except that a list ends
with its separator where its closing bracket starts a line, and nowhere else. Preserves all comments
(`//!`, `///`, `//`) and intentional single blank lines.
"""

import re
from pathlib import Path

from . import jobs
from .build import LANGUAGE
from .lexer import BRACKETS, NAME, STRING, SYMBOL, LexError, Listed, Tokens, lex, location
from .loader import LITERAL, ONE, Language
from .parser import LEAF, MANY, ParseError, Parser

class FormatError(RuntimeError):
    """Raised when source fails to lex or parse, so broken code is never rewritten."""


def build_pat_re(symbols: set[str] | frozenset[str]) -> re.Pattern:
    """Builds a pattern tokenizer preserving multi-character symbols from the loaded language."""
    alts = [r"\[\[", r"\]\]", r"\.\.\."]
    if symbols:
        alts.append("|".join(re.escape(s) for s in sorted(symbols, key=len, reverse=True)))
    alts += [r"[A-Za-z_]\w*", r"\S"]
    return re.compile("|".join(alts))


def pattern_info(feature, pat_re: re.Pattern) -> tuple[list[tuple[str, bool, bool]], bool]:
    """Extracts `(item_text, space_before, space_after)` tokens from a feature's pattern string."""
    ann = feature.annotation("irreducible") or feature.annotation("reducible")
    if ann is None:
        return [], False
    text = ann.text()
    hits = list(pat_re.finditer(text))
    meta = ("[[", "]]", "...")
    def gap_has_space(idx: int, step: int) -> bool:
        k = idx + step
        while 0 <= k < len(hits):
            lo, hi = (k, k + 1) if step < 0 else (k - 1, k)
            only_apart = (hits[lo].group(), hits[hi].group()) == ("]", "]]")  # `] ]]`, since `]]]` reads as `]] ]`
            if hits[hi].group() != "..." and hits[lo].end() < hits[hi].start() and not only_apart:
                return True
            if hits[k].group() not in meta:
                return False
            k += step
        return False

    items = [(m.group(), gap_has_space(i, -1), gap_has_space(i, 1))
             for i, m in enumerate(hits) if m.group() not in meta]
    return items, any(t.endswith('"') and len(t) > 1 for t, _, _ in items)


def find_lit(tokens: Tokens, text: str, start: int, taken: int, limit: int) -> tuple[int, int]:
    """Finds the next token matching literal `text` from `(start, taken)`, supporting split symbols."""
    for pos in range(start, limit):
        if tokens.kinds[pos] in (NAME, SYMBOL):
            tok = tokens.text(pos)
            rem = tok[taken:] if pos == start and taken else tok
            if rem == text:
                return pos, 0
            if tokens.kinds[pos] == SYMBOL and rem.startswith(text):
                return pos, (taken if pos == start else 0) + len(text)
    return -1, 0


def parse_gap_comments(raw: str, include_last: bool = False) -> tuple[str, list[tuple[bool, str]], bool]:
    """Splits an inter-token gap into `(trailing_comment, standalone_lines, had_blank)`."""
    if "//" not in raw:
        return "", [], raw.count("\n") >= 2
    lines = raw.split("\n")
    trailing = lines[0].strip() if lines[0].strip().startswith("//") else ""
    standalone: list[tuple[bool, str]] = []
    blank = False
    for line in (lines[1:] if include_last else lines[1:-1]):
        s = line.strip()
        if not s:
            blank = True
        elif s.startswith("//"):
            standalone.append((blank, s))
            blank = False
    return trailing, standalone, blank


def must_separate(tokens: Tokens, prev: int, cur: int, symbols: frozenset[str] | set[str]) -> bool:
    """True when omitting space between adjacent tokens would merge them into a different token."""
    pt, ct = tokens.text(prev), tokens.text(cur)
    if (pt[-1].isalnum() or pt[-1] == "_") and (ct[0].isalnum() or ct[0] == "_"):
        return True
    if tokens.kinds[prev] in (NAME, SYMBOL) and tokens.kinds[cur] == STRING and f'{pt}"' in symbols:
        return True
    if tokens.kinds[prev] == SYMBOL and tokens.kinds[cur] in (NAME, SYMBOL):
        joined = pt + ct
        ends = [k for k in range(len(pt) + 1, len(joined) + 1) if joined[:k] in symbols]
        # A symbol that ends in a letter is a whole word: `@ui` isn't one in `@uiThread`.
        if joined.startswith("//") or any(not f"_{joined[k - 1:k + 1]}".isidentifier() for k in ends):
            return True
    return False


def default_space(tokens: Tokens, prev: int, cur: int, symbols: frozenset[str] | set[str]) -> str:
    """Fallback spacing for adjacent tokens not pinned by an explicit pattern rule."""
    return " " if must_separate(tokens, prev, cur, symbols) else ""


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
    pat_re = build_pat_re(loaded.symbols)
    spacing_cache = {f: pattern_info(f, pat_re) for f in loaded.features}
    gap_space: dict[int, str] = {}
    breaks: dict[int, bool] = {}
    blank_before: set[int] = set()
    ind_after: dict[int, int] = {}
    ind_before: dict[int, int] = {}
    closers: dict[int, str] = {}  # the separator of the list that ends at each closing bracket
    raw_gaps = interp_ranges(tokens, loaded)
    decl_starts = [base for base, _ in decls]

    def set_space(idx: int, want: bool) -> None:
        if 0 < idx < n and idx not in raw_gaps and idx not in breaks:
            if not want and must_separate(tokens, idx - 1, idx, loaded.symbols):
                want = True
            gap_space[idx] = " " if want else ""

    def set_break(idx: int) -> None:
        if 0 < idx < n and idx not in raw_gaps:
            breaks[idx] = True

    def starts_line(idx: int) -> bool:
        return 0 < idx < n and "\n" in source[tokens.ends[idx - 1]:tokens.starts[idx]]

    def walk_node(node: list, base: int, bound_end: int, taken: int = 0) -> tuple[int, int]:
        """Annotates gaps inside `node`, returning `(token_index, taken)` immediately after `node`."""
        tag = node[0]
        if tag == LEAF:
            pos = base + node[1]
            # Multi-token leaf (e.g. dotted Module `Hello.Geometry` or `@overload` `operator []=`):
            if tokens.kinds[pos] in (NAME, SYMBOL) and tokens.text(pos) != node[2]:
                leaf_hits = list(pat_re.finditer(node[2]))
                if len(leaf_hits) > 1:
                    for j in range(1, len(leaf_hits)):
                        if pos + j < n:
                            set_space(pos + j, leaf_hits[j - 1].end() < leaf_hits[j].start())
                    return min(pos + len(leaf_hits), bound_end), 0
            return pos + 1, 0
        if tag == MANY:
            cur, cur_t = bound_end, taken
            for ch in node[1]:
                cur, cur_t = walk_node(ch, base, bound_end, cur_t)
            return cur, cur_t
        feat = loaded.grammar.patterns[node[1]][0]
        absent = set(loaded.grammar.absent[node[1]])
        pitems, is_interp = spacing_cache[feat]
        sp_by_tok: dict[str, list[tuple[bool, bool]]] = {}
        for tok_s, sp_b, sp_a in pitems:
            sp_by_tok.setdefault(tok_s, []).append((sp_b, sp_a))
        sp_used: dict[str, int] = {}

        def pat_sp(tok_s: str, default: bool = True) -> tuple[bool, bool]:
            vals = sp_by_tok.get(tok_s)
            if not vals:
                return default, default
            idx = sp_used.get(tok_s, 0)
            sp_used[tok_s] = idx + 1
            return vals[min(idx, len(vals) - 1)]

        pos = base + node[3]
        child_i = 0
        children = node[4]
        prev_sp: bool | None = None
        skipped_opt = False
        last_lit_tok = -1

        def apply_sp(target: int, sp_b: bool, mid: bool = False) -> None:
            nonlocal skipped_opt
            if not mid:
                if skipped_opt:
                    set_space(target, sp_b)
                elif prev_sp is not None:
                    set_space(target, prev_sp)
            skipped_opt = False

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
                    skipped_opt = True
                    continue
            if kind == LITERAL:
                lit = parts[p_idx][1]
                found, next_taken = find_lit(tokens, lit, pos, taken, bound_end)
                sp_b, sp_a = pat_sp(lit)
                if found < 0:
                    p_idx += 1
                    continue
                apply_sp(found, sp_b, (found == pos and taken > 0) or found < pos)
                prev_sp = sp_a
                last_lit_tok = found
                pos, taken = (found, next_taken) if next_taken > 0 else (found + 1, 0)
                p_idx += 1
                continue
            if kind == ONE:
                ch = children[child_i]
                child_i += 1
                sp_b, sp_a = pat_sp(feat.parameters[parts[p_idx][1]].name)
                apply_sp(pos, sp_b, taken > 0)
                pos, taken = walk_node(ch, base, bound_end, taken)
                prev_sp = sp_a
                p_idx += 1
                continue
            # REPEAT
            _, raw_steps, sep = parts[p_idx]
            steps = ((ONE, raw_steps),) if isinstance(raw_steps, int) else raw_steps
            param_steps = [s for s in steps if s[0] != LITERAL]
            count = len(children[child_i][1]) if param_steps else 0
            first_param = feat.parameters[param_steps[0][1]] if param_steps else None
            is_block = (not is_interp and sep is None and len(steps) == 1
                        and first_param is not None and first_param.takes == "code")
            back = p_idx
            while (prev_opt := next((g for g in feat.groups if g[1] == back), None)) is not None:
                back = prev_opt[0]
            indented_block = is_block and back > 0 and parts[back - 1][0] == LITERAL
            next_lit = parts[p_idx + 1][1] if p_idx + 1 < len(parts) and parts[p_idx + 1][0] == LITERAL else None
            open_tok = last_lit_tok if (indented_block and back < p_idx and last_lit_tok >= 0) else pos - 1
            has_prefix_item = indented_block and back < p_idx and open_tok >= 0 and open_tok + 1 < pos
            if indented_block and (count > 0 or has_prefix_item):
                if has_prefix_item:
                    set_break(open_tok + 1)
                    if count > 0:
                        set_break(pos)
                elif prev_sp is not None:
                    set_break(pos)
                if open_tok >= 0:
                    ind_after[open_tok] = ind_after.get(open_tok, 0) + 1
                for item_i in range(count):
                    if item_i > 0:
                        set_break(pos)
                    pos, taken = walk_node(children[child_i][1][item_i], base, bound_end, taken)
                if next_lit is not None:
                    close_tok, _ = find_lit(tokens, next_lit, pos, taken, bound_end)
                    if close_tok >= 0:
                        set_break(close_tok)
                        ind_before[close_tok] = ind_before.get(close_tok, 0) - 1
                else:
                    ind_after[pos - 1] = ind_after.get(pos - 1, 0) - 1
                child_i += 1
                prev_sp, skipped_opt = None, False
                p_idx += 1
                continue
            if indented_block and count == 0:
                # Empty block `{}`: keep inline unless a comment lives inside the braces.
                if next_lit is not None:
                    close_tok, _ = find_lit(tokens, next_lit, pos, taken, bound_end)
                    if close_tok >= 0 and "//" in source[tokens.ends[open_tok]:tokens.starts[close_tok]]:
                        ind_after[open_tok] = ind_after.get(open_tok, 0) + 1
                        set_break(close_tok)
                        ind_before[close_tok] = ind_before.get(close_tok, 0) - 1
                    else:
                        prev_sp = False
                child_i += 1
                skipped_opt = False
                p_idx += 1
                continue
            if is_block:
                # Unseparated repeating peer clauses (e.g. `try body catches ...`): same indent level.
                sp_b, sp_a = pat_sp(first_param.name)
                for item_i in range(count):
                    apply_sp(pos, sp_b, taken > 0)
                    pos, taken = walk_node(children[child_i][1][item_i], base, bound_end, taken)
                    prev_sp = sp_a
                child_i += 1
                p_idx += 1
                continue
            # Inline repeating sequence (possibly with separator or group literals). A list keeps the lines of
            # its items where the source has a line break after the bracket that opens it.
            rows = (sep is not None and count > 0 and starts_line(pos)
                    and tokens.kinds[pos - 1] == SYMBOL and tokens.text(pos - 1) != sep)
            if rows:
                ind_after[pos - 1] = ind_after.get(pos - 1, 0) + 1
            for item_i in range(count):
                if item_i > 0 and sep is not None:
                    s_tok, s_taken = find_lit(tokens, sep, pos, taken, bound_end)
                    if s_tok >= 0:
                        if not (s_tok == pos and taken > 0):
                            set_space(s_tok, False)
                        pos, taken = (s_tok, s_taken) if s_taken > 0 else (s_tok + 1, 0)
                        prev_sp, skipped_opt = True, False
                if rows and starts_line(pos):
                    set_break(pos)
                slot = 0
                for s_kind, s_val in steps:
                    if s_kind == LITERAL:
                        found, f_taken = find_lit(tokens, s_val, pos, taken, bound_end)
                        sp_b, sp_a = pat_sp(s_val)
                        if found >= 0:
                            apply_sp(found, sp_b, found == pos and taken > 0)
                            prev_sp = sp_a
                            pos, taken = (found, f_taken) if f_taken > 0 else (found + 1, 0)
                    else:
                        sp_b, sp_a = pat_sp(feat.parameters[s_val].name)
                        apply_sp(pos, sp_b, taken > 0)
                        pos, taken = walk_node(children[child_i + slot][1][item_i], base, bound_end, taken)
                        prev_sp = sp_a
                        slot += 1
            if count > 0 and sep is not None and not taken and pos < bound_end:
                if tokens.text(pos) == sep:
                    set_space(pos, False)
                    pos += 1
                if BRACKETS.get(tokens.text(pos), -1) < 0:
                    closers[pos] = sep
            if rows:
                set_break(pos)
                ind_before[pos] = ind_before.get(pos, 0) - 1
            child_i += len(param_steps)
            prev_sp, skipped_opt = None, True
            p_idx += 1
        return pos, taken

    for idx, (base, raw) in enumerate(decls):
        nxt = decl_starts[idx + 1] if idx + 1 < len(decl_starts) else n
        end_pos, _ = walk_node(raw, base, nxt)
        if idx > 0:
            set_break(base)
            prev_base = decl_starts[idx - 1]
            prev_multi = any(k in breaks for k in range(prev_base + 1, base))
            cur_multi = any(k in breaks for k in range(base + 1, min(end_pos, n)))
            if prev_multi or cur_multi:
                blank_before.add(base)

    if isinstance(tokens, Listed):  # each list is printed as the program has it
        places, tokens = tokens.places, tokens.written
        n = len(tokens.kinds) - 1
        for rule in (gap_space, breaks, ind_after, ind_before, closers):
            moved = {places[index]: value for index, value in rule.items() if places[index] not in places[:index][-1:]}
            rule.clear()
            rule.update(moved)
        blank_before, raw_gaps = {places[index] for index in blank_before}, {places[index] for index in raw_gaps}
        for place in sorted({*range(n)} - {*places}):
            if tokens.text(place) in (",", ")"):
                gap_space[place] = ""
                gap_space.update({place + 1: " "} if tokens.text(place) == "," else {})
                continue
            for rule in (gap_space, breaks, ind_before):  # what comes before a list's first item comes before the list
                rule.update({place: rule.pop(place + 1)} if place + 1 in rule else {})
            blank_before = {place if index == place + 1 else index for index in blank_before}
            gap_space[place + 1] = ""

    # Render tokens + comments + normalized indentation.
    out: list[str] = []
    _, lead_comments, lead_blank = parse_gap_comments("\n" + source[:tokens.starts[0]])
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
                if i in closers and want_break != (tokens.text(i - 1) == closers[i]):
                    if want_break:
                        out.append(closers[i])
                    elif not out[-2]:  # what's before it is on its line
                        out.pop()
                if trailing:
                    out.append(" " + trailing)
                if standalone:
                    for had_b, text in standalone:
                        out.append("\n\n" if had_b else "\n")
                        out.append("\t" * indent + text)
                indent = max(0, indent + ind_before.get(i, 0))
                if want_break:
                    want_blank = ((had_blank and (standalone or i in breaks or indent == 0))
                                  or (not standalone and i in blank_before and indent == 0))
                    out.append(("\n\n" if want_blank else "\n") + "\t" * indent)
                else:
                    out.append(gap_space.get(i, default_space(tokens, i - 1, i, loaded.symbols)))
        out.append(tokens.text(i))

    trail_raw = source[tokens.ends[n - 1]:]
    trailing, standalone, _ = parse_gap_comments(trail_raw, include_last=True)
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
