"""Foreign-header locator, preprocessor scanner (`#if`/`#include`/`#define`), and token utilities.

Handles comment/continuation stripping, balanced bracket skipping, top-level delimiter splitting,
preprocessor conditional filtering, source-ordered `#include`/`#define` extraction, and header
graph walking. All directive and SDK search-path rules come declaratively from `Convention`.
"""

from __future__ import annotations

import heapq
import os
import re
from pathlib import Path

from .bind_eval import cast_spec, eval_int, eval_int_typed, eval_pp_cond  # noqa: F401
from .conventions import Convention

C_COMMENT = re.compile(
    r'//[^\n]*|/\*[^*]*(?:\*(?!/)[^*]*)*(?:\*/|$)|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.DOTALL)
C_TOKEN = re.compile(r'@[A-Za-z_]\w*|[A-Za-z_]\w*|0[xX][0-9A-Fa-f]+[uUlL]*|0[bB][01]+[uUlL]*|[0-9]+[uUlL]*|'
                     r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\.\.\.|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
PP_LINE = re.compile(r'^[ \t]*#[ \t]*([A-Za-z_]\w*)[ \t]*(.*)$')
INC_ARG = re.compile(r'^[<"]([^>"]+)[>"]')
DEF_NAME = re.compile(r'^([A-Za-z_]\w*)(.*)$')


def strip_comments(text: str) -> str:
    """Strips C/C++ comments and line continuations while preserving string literals."""
    joined = text.replace("\\\r\n", "").replace("\\\n", "")
    return C_COMMENT.sub(lambda m: m.group() if m.group()[0] in ('"', "'") else " ", joined)


def _local_candidates(name: str, is_sdk: bool, search_dirs: list[Path],
                      current_dir: Path | None = None, quote_dirs: list[Path] = ()) -> list[Path]:
    cands = ([] if is_sdk else (([current_dir / name] if current_dir is not None else [])
                                + [qd / name for qd in quote_dirs if qd != current_dir]))
    return cands + [base / name for base in search_dirs]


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


def walk_graph(seeds, edges: dict[Path, set[Path]], stop: set[Path]) -> set[Path]:
    """Computes reachable nodes in a directed header graph starting from `seeds` without crossing `stop`."""
    seen, stack = set(), [p for p in seeds if p not in stop]
    while stack:
        if (rp := stack.pop()) not in seen and rp not in stop:
            seen.add(rp)
            stack.extend(edges.get(rp, ()))
    return seen


class AliasForest:
    """Link-cut forest for O(log N) amortized typedef cycle and ptr/array-modifier checks."""

    def __init__(self) -> None:
        self.lc, self.rc, self.p, self.w, self.sw, self.edge = {}, {}, {}, {}, {}, {}

    def _is_root(self, x: str) -> bool:
        return not (px := self.p.get(x, "")) or (self.lc.get(px, "") != x and self.rc.get(px, "") != x)

    def _pull(self, x: str) -> None:
        self.sw[x] = bool(self.w.get(x) or self.sw.get(self.lc.get(x, "")) or self.sw.get(self.rc.get(x, "")))

    def _rot(self, x: str) -> None:
        y, z = self.p[x], self.p.get(self.p[x], "")
        if not self._is_root(y):
            (self.lc if self.lc.get(z, "") == y else self.rc)[z] = x
        self.p[x], side = z, (self.lc.get(y, "") == x)
        b = (self.rc if side else self.lc).get(x, "")
        (self.lc if side else self.rc)[y], (self.rc if side else self.lc)[x] = b, y
        if b:
            self.p[b] = y
        self.p[y] = x
        self._pull(y)
        self._pull(x)

    def _splay(self, x: str) -> None:
        while not self._is_root(x):
            y = self.p[x]
            if not self._is_root(y):
                z = self.p[y]
                self._rot(y if (self.lc.get(z, "") == y) == (self.lc.get(y, "") == x) else x)
            self._rot(x)

    def _access(self, x: str) -> None:
        last, y = "", x
        while y:
            self._splay(y)
            self.rc[y] = last
            self._pull(y)
            last, y = y, self.p.get(y, "")
        self._splay(x)

    def cut(self, x: str) -> None:
        if x in self.edge:
            del self.edge[x]
            self._access(x)
            if l := self.lc.get(x, ""):
                self.p[l], self.lc[x] = "", ""
            self.w[x] = False
            self._pull(x)

    def check(self, dname: str, base: str) -> int:
        """Returns `0` (acyclic), `1` (pure 0-ptr/0-arr cycle), or `2` (cycle with ptr/array edge)."""
        if dname == base:
            return 1
        self._access(base)
        self._splay(dname)
        return 0 if self._is_root(base) else (2 if self.sw.get(self.rc.get(dname, ""), False) else 1)

    def sync(self, name: str, td) -> None:
        """Synchronizes `name`'s outgoing non-tag alias edge with `unit.types[name]`."""
        t = td.target if td is not None and td.kind == "type_alias" else None
        if t is None or t.c_tag or not t.base or t.base == name:
            return self.cut(name)
        mod = t.pointers > 0 or t.array_len is not None or t.fn_ptr is not None
        if self.edge.get(name) != (t.base, mod):
            self.cut(name)
            self._access(name)
            self.p[name], self.w[name], self.edge[name] = t.base, mod, (t.base, mod)
            self._pull(name)


def topo_order_defs(seeds: set[str], sym_defs: dict[str, set[str]],
                    active_defs: dict[str, tuple]) -> tuple[set[str], list[tuple]]:
    """Computes reachable active macros from `seeds` in Kahn topological order (cycles omitted from ordered list)."""
    q, dirty = list(seeds), set()
    while q:
        for dn in sym_defs.get(q.pop(), ()):
            if dn not in dirty:
                dirty.add(dn)
                q.append(dn)
    if not dirty:
        return dirty, []
    indeg = {dn: sum(1 for tk in active_defs[dn][4] if tk in dirty) for dn in dirty}
    ready = [(active_defs[dn][0], dn) for dn, deg in indeg.items() if deg == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        _, dn = heapq.heappop(ready)
        ordered.append((dn, *active_defs[dn][1:4]))
        for dep in sym_defs.get(dn, ()):
            if dep in indeg:
                indeg[dep] -= 1
                if indeg[dep] == 0:
                    heapq.heappush(ready, (active_defs[dep][0], dep))
    return dirty, ordered


def skip_balanced(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Advances past a balanced bracket group starting at `pos`."""
    if pos < len(toks) and toks[pos] != open_ch:
        return pos + 1
    return len(toks) if (end := matched_close(toks, pos, open_ch, close_ch)) < 0 else end


def matched_close(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Returns index after a matched `open_ch..close_ch` group at `pos`, or `-1` if unbalanced."""
    if pos >= len(toks) or toks[pos] != open_ch:
        return -1
    depth = 0
    while pos < len(toks):
        depth, pos = depth + (1 if toks[pos] == open_ch else (-1 if toks[pos] == close_ch else 0)), pos + 1
        if depth == 0:
            return pos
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
    """Splits `toks` on top-level commas in O(N), rejecting empty segments or unbalanced delimiters."""
    chunks, cur, dep, adep = [], [], 0, 0
    for t in [*toks, ","] if toks else ():
        if t in "([{":
            dep += 1
        elif t in ")]}" and dep > 0:
            dep -= 1
        elif allow_angle and dep == 0 and t == "<":
            adep += 1
        elif allow_angle and dep == 0 and t == ">" and adep > 0:
            adep -= 1
        elif allow_angle and dep == 0 and t == ">>":
            if adep < 2:
                return None
            adep -= 2
        if t == "," and dep == 0 and adep == 0:
            if not cur:
                return None
            chunks.append(cur)
            cur = []
        else:
            cur.append(t)
    return None if (dep or adep) else chunks


def skip_angle(toks: list[str], pos: int) -> tuple[int, list[str]] | None:
    """Parses a balanced `<...>` ObjC generic/protocol list at `pos`, splitting `>>` tokens."""
    if pos >= len(toks) or toks[pos] != "<":
        return None
    adep, inner = 1, []
    for i in range(pos + 1, len(toks)):
        t = toks[i]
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
    """Strips balanced ObjC `<...>` generic/protocol clauses from a token list."""
    if "<" not in toks:
        return toks
    flat, i = [], 0
    while i < len(toks):
        if toks[i] == "<" and (ang := skip_angle(toks, i)) is not None:
            i = ang[0]
        else:
            flat.append(toks[i])
            i += 1
    return flat


def strip_array_dims(toks: list[str], eval_fn) -> tuple[list[str], int | None, bool]:
    """Strips trailing `[...]` array dimensions from a C declarator, returning `(head, len, had_arr)`."""
    dims, cur = [], toks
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


def is_ptr_group(inner: list[str], ptr_ops: frozenset[str], allow_angle: bool,
                 skip_toks: frozenset[str] = frozenset(), known_fn=None) -> int:
    """Returns `2` for leading-ptr group `(*f)`, `1` for calling-conv ptr group `(CC *f)`, else `0`."""
    cur = inner
    while cur and cur[0] == "(" and matched_close(cur, 0, "(", ")") == len(cur):
        cur = cur[1:-1]
    if not cur or has_top_tok(cur, (",",), allow_angle):
        return 0
    if cur[0] in ptr_ops:
        return 2
    j = 0
    while (j < len(cur) and cur[j].isidentifier() and cur[j] not in skip_toks
           and (known_fn is None or not known_fn(cur[j]))):
        j += 1
    if 0 < j < len(cur) - 1 and cur[j] in ptr_ops and (
            cur[j + 1] in ptr_ops or cur[j + 1] == "("
            or (cur[j + 1].isidentifier() and (cur[j + 1] not in skip_toks or j + 2 < len(cur)))):
        return 1
    return 0


def has_top_tok(toks: list[str], targets: frozenset[str] | tuple[str, ...], allow_angle: bool = False) -> bool:
    """True iff `toks` contains any token in `targets` at delimiter depth 0."""
    dep, adep = 0, 0
    for x in toks:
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
        elif dep == 0 and adep == 0 and x in targets:
            return True
    return False


def compile_objc_patterns(conv: Convention, objc_types: set[str]) -> tuple[re.Pattern, ...]:
    """Compiles handle regexes whose foreign C type is an Objective-C object type (`id`)."""
    return tuple(re.compile(h["pattern"]) for h in conv.handles if h.get("cType") in objc_types and h.get("pattern"))


def collect_failed_ids(toks: list[str], skip_toks: frozenset[str]) -> list[str]:
    """Iteratively collects non-keyword identifiers in `toks`, skipping `[...]` and `{...}`."""
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        if t in ("[", "{"):
            i = skip_balanced(toks, i, t, "]" if t == "[" else "}")
        else:
            if t.isidentifier() and t not in skip_toks:
                out.append(t)
            i += 1
    return out


def find_decl_end(toks: list[str], pos: int, tag_kws: frozenset[str],
                  attr_paren: frozenset[str] = frozenset(), stop_kws: frozenset[str] = frozenset(),
                  ptr_ops: frozenset[str] = frozenset({"*"})) -> int:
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
            brace = next((k for k, tok in enumerate(tail) if tok == "{"), len(tail))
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
    """Strips comments and inactive `#if` blocks, returning `(tokens, source_ordered_directives)`."""
    toks, dirs = [], []
    s_inc, s_def, s_undef = (conv.syntax_set(r) for r in ("pp_include", "pp_define", "pp_undef"))
    for kw, rest in _iter_c11_lines(text, conv):
        if not kw:
            toks.extend(C_TOKEN.findall(rest))
        elif kw in s_inc and collect_includes and (im := INC_ARG.match(rest)):
            dirs.append((len(toks), "inc", (im.group(1), rest.startswith("<"))))
        elif kw in s_def and (dm := DEF_NAME.match(rest)):
            dn, tail = dm.group(1), dm.group(2)
            if tail.startswith("("):
                dirs.append((len(toks), "undef", dn))
            elif not tail.strip() or tail[0] in (" ", "\t"):
                dirs.append((len(toks), "def", (dn, tail.strip())))
        elif kw in s_undef and (dm := DEF_NAME.match(rest)):
            dirs.append((len(toks), "undef", dm.group(1)))
    return toks, dirs
