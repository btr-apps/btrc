"""Incremental dependency graphs for foreign header reading.

Maintains O(log N) amortized typedef cycle/modifier queries (`AliasForest` Link-Cut Tree),
O(changed) scalar cast-range propagation (`sync_cast_graph`), demand-driven lazy 3-color DFS
macro evaluation with amortized O(1) invalidation (`eval_macros`, `invalidate_macro`), and
header graph reachability (`walk_graph`).
"""

from __future__ import annotations

from pathlib import Path

from .conventions import Convention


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


def _scalar_alias_base(td) -> str:
    return (td.target.raw if td is not None and td.kind == "type_alias" and td.target and td.target.pointers == 0
            and not td.target.c_tag and td.target.array_len is None and td.target.fn_ptr is None else "")


def sync_cast_graph(name: str, unit_types: dict, conv: Convention, base_ranges: dict[str, tuple[int, int]],
                    cur_ranges: dict[str, tuple[int, int]], non_int: set[str], cur_words: set[str],
                    bad_toks: frozenset[str], alias_deps: dict[str, set[str]], alias_base: dict[str, str],
                    cast_state: dict[str, str], dirty_casts: set[str]) -> None:
    """Updates scalar-alias dependency edges and propagates cast-range state transitions in O(changed)."""
    if (old_b := alias_base.pop(name, "")) and old_b in alias_deps:
        alias_deps[old_b].discard(name)
    if base := _scalar_alias_base(unit_types.get(name)):
        alias_base[name] = base
        alias_deps.setdefault(base, set()).add(name)
    q, seen = [name], set()
    while q:
        if (cur := q.pop()) not in seen:
            seen.add(cur)
            old_r, old_s = cur_ranges.get(cur), cast_state.get(cur, "unk")
            if (td := unit_types.get(cur)) is None:
                new_s = "int" if cur in cur_ranges else ("non" if cur in non_int else "unk")
            else:
                b = _scalar_alias_base(td)
                if b and b not in non_int and b in cur_ranges:
                    non_int.discard(cur)
                    cur_ranges[cur] = cur_ranges[b]
                    cur_words.add(cur)
                    new_s = "int"
                elif (not b or b in non_int or b in conv.type_maps
                      or any(p in bad_toks or not p.isidentifier() for p in b.split())):
                    cur_ranges.pop(cur, None)
                    non_int.add(cur)
                    new_s = "non"
                else:
                    non_int.discard(cur)
                    if old_s == "int" or cur not in base_ranges or cur_ranges.get(cur) != base_ranges[cur]:
                        cur_ranges.pop(cur, None)
                    new_s = "unk"
            cast_state[cur] = new_s
            if (new_r := cur_ranges.get(cur)) != old_r:
                dirty_casts.add(cur)
            if new_r != old_r or new_s != old_s:
                q.extend(alias_deps.get(cur, ()))


def invalidate_macro(root: str, raw_macros: dict, ev_state: dict[str, int],
                     ev_deps: dict[str, tuple[str, ...]], ev_out: dict[str, set[str]],
                     pending: set[str], enum_vals: dict, consts: dict,
                     clear_root: bool = True) -> None:
    """Invalidates `root` (if evaluated) and all currently-evaluated macros transitively depending on it."""
    if clear_root:
        enum_vals.pop(root, None)
        consts.pop(root, None)
    if root in ev_state:
        del ev_state[root]
        if root in raw_macros:
            pending.add(root)
            enum_vals.pop(root, None)
            consts.pop(root, None)
        for d in ev_deps.pop(root, ()):
            if (s := ev_out.get(d)):
                s.discard(root)
                if not s:
                    del ev_out[d]
    q = list(ev_out.pop(root, ()))
    while q:
        v = q.pop()
        if v in ev_state:
            del ev_state[v]
            enum_vals.pop(v, None)
            consts.pop(v, None)
            if v in raw_macros:
                pending.add(v)
            for d in ev_deps.pop(v, ()):
                if (s := ev_out.get(d)):
                    s.discard(v)
                    if not s:
                        del ev_out[d]
            q.extend(ev_out.pop(v, ()))


def eval_macros(roots, raw_macros: dict, ev_state: dict[str, int],
                ev_deps: dict[str, tuple[str, ...]], ev_out: dict[str, set[str]],
                pending: set[str], tok_re, eval_fn, clear_fn) -> None:
    """Evaluates un-evaluated macros reachable from `roots` via iterative 3-color DFS in strict O(V + E).

    `ev_state[u]` stores 1 (visiting), 2 (acyclic/evaluated), or 3 (cyclic or depends on a cycle).
    Every dependency edge of each evaluated node is recorded in `ev_out` so later mutations only
    invalidate the currently-evaluated cone and delete traversed edges in amortized O(1).
    """
    stack: list[tuple[str, tuple[str, ...] | None, int, bool]] = []
    for r in roots:
        if r in raw_macros and r not in ev_state:
            stack.append((r, None, 0, False))
    while stack:
        u, deps, idx, cyc = stack[-1]
        if deps is None:
            if u in ev_state:
                stack.pop()
                continue
            ev_state[u] = 1
            body = raw_macros[u][0]
            deps = (tuple(dict.fromkeys(tk for tk in tok_re.findall(body) if tk.isidentifier()))
                    if any(ch.isalpha() or ch == "_" for ch in body) else ())
            stack[-1] = (u, deps, 0, False)
        if idx < len(deps):
            d = deps[idx]
            stack[-1] = (u, deps, idx + 1, cyc)
            if d in raw_macros:
                st = ev_state.get(d, 0)
                if st == 0:
                    stack.append((d, None, 0, False))
                elif st != 2:
                    stack[-1] = (u, deps, idx + 1, True)
        else:
            stack.pop()
            if not cyc:
                cyc = any(ev_state.get(d) in (1, 3) for d in deps if d in raw_macros)
            ev_state[u] = 3 if cyc else 2
            pending.discard(u)
            ev_deps[u] = deps
            for d in deps:
                ev_out.setdefault(d, set()).add(u)
            if cyc:
                clear_fn(u)
            else:
                eval_fn(u, *raw_macros[u])
