"""Incremental dependency graphs for foreign header reading.

Maintains O(log N) amortized typedef cycle/modifier queries (`AliasForest` Link-Cut Tree),
O(changed) scalar cast-range propagation (`sync_cast_graph`), O(1)/O(reordered) dynamic
topological macro ranks (`sync_def_ord`, `restore_def_ords`, `topo_order_defs`), and header
graph reachability (`walk_graph`).
"""

from __future__ import annotations

import heapq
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


def _unrank_cone(root: str, sym_defs: dict[str, set[str]], def_ord: dict[str, int]) -> None:
    def_ord.pop(root, None)
    q = [root]
    while q:
        for v in sym_defs.get(q.pop(), ()):
            if v in def_ord:
                del def_ord[v]
                q.append(v)


def drop_active_def(dn: str, active_defs: dict[str, tuple], sym_defs: dict[str, set[str]],
                    def_ord: dict[str, int]) -> tuple[int | None, bool]:
    """Removes `dn` from active deps (keeping its cached rank) and returns `(old_ord, was_unranked)`."""
    old = active_defs.pop(dn, None)
    for tk in (old or (0, "", "", None, ()))[4]:
        sym_defs[tk].discard(dn)
    return def_ord.get(dn), (old is not None and dn not in def_ord)


def set_active_def(dn: str, seq: int, db: str, hdr: str, real, deps: frozenset[str], old_ord: int | None,
                   active_defs: dict[str, tuple], sym_defs: dict[str, set[str]], def_ord: dict[str, int],
                   def_gap: dict[str, tuple[int, int, int]]) -> bool:
    """Registers `dn`'s dependencies and updates dynamic topological ranks; returns `True` if `dn` may close a cycle."""
    if not deps:
        return False
    active_defs[dn] = (seq, db, hdr, real, deps)
    for tk in deps:
        sym_defs.setdefault(tk, set()).add(dn)
    return sync_def_ord(dn, deps, old_ord, active_defs, sym_defs, def_ord, def_gap)


def sync_def_ord(dn: str, deps: frozenset[str], old_ord: int | None, active_defs: dict[str, tuple],
                 sym_defs: dict[str, set[str]], def_ord: dict[str, int],
                 def_gap: dict[str, tuple[int, int, int]]) -> bool:
    """Maintains dynamic topological ranks on active macros, returning `True` if `dn` may close a cycle."""
    if not deps:
        return False
    if dn in deps or any(tk in active_defs and tk not in def_ord for tk in deps):
        _unrank_cone(dn, sym_defs, def_ord)
        return True
    lo = max((def_ord[tk] for tk in deps if tk in def_ord), default=None)
    if not sym_defs.get(dn):
        def_ord[dn] = 0 if lo is None else lo + 1
        return False
    if old_ord is not None and (lo is None or old_ord > lo):
        def_ord[dn] = old_ord
        return False
    hi = min((def_ord[v] for v in sym_defs.get(dn, ()) if v in def_ord), default=None)
    if lo is None:
        def_ord[dn] = 0 if hi is None else hi - 1
        return False
    if hi is None or lo + 1 < hi:
        def_ord[dn] = lo + 1 if hi is None else (lo + hi) // 2
        return False
    known, g_cred = dn in def_gap, def_gap.get("", (0, 0, 0))[1]
    prev_gap, fwd_bud, bwd_used = def_gap[dn] if known else (1, 0, 0)
    if (rem := (fwd_bud - bwd_used) if known else g_cred) > 0:
        b_req, b_heap, b_edges, aborted = {dn: hi - 1}, [(-hi, dn)], 0, False
        while b_heap:
            _, w = heapq.heappop(b_heap)
            rw, ps = b_req[w], (deps if w == dn else (active_defs[w][4] if w in active_defs else ()))
            if b_edges + len(ps) > rem:
                aborted = True
                break
            b_edges += len(ps)
            for p in ps:
                if p == dn:
                    _unrank_cone(dn, sym_defs, def_ord)
                    return True
                if p in def_ord and def_ord[p] >= rw:
                    if p not in b_req:
                        b_req[p] = rw - 1
                        heapq.heappush(b_heap, (-def_ord[p], p))
                    elif rw - 1 < b_req[p]:
                        b_req[p] = rw - 1
        if not known:
            def_gap[""] = (0, max(0, g_cred - max(b_edges, 1)), 0)
        if not b_heap and not aborted:
            def_ord.update(b_req)
            if known:
                def_gap[dn] = (prev_gap, fwd_bud, bwd_used + max(b_edges, 1))
            return False
    gap = min(prev_gap * 2, max(2, len(active_defs)))
    req, f_heap, f_edges = {dn: lo + gap}, [(lo, dn)], 0
    while f_heap:
        _, u = heapq.heappop(f_heap)
        ru = req[u]
        for v in sym_defs.get(u, ()):
            f_edges += 1
            if v == dn:
                _unrank_cone(dn, sym_defs, def_ord)
                return True
            if v in def_ord and def_ord[v] <= ru:
                if v not in req:
                    req[v] = ru + 1
                    heapq.heappush(f_heap, (def_ord[v], v))
                elif ru + 1 > req[v]:
                    req[v] = ru + 1
    earned = max(f_edges, 1)
    def_gap[dn] = (gap, earned, 0)
    def_gap[""] = (0, def_gap.get("", (0, 0, 0))[1] + earned, 0)
    def_ord.update(req)
    return False


def restore_def_ords(ordered: list[tuple], seeds: set[str], active_defs: dict[str, tuple],
                     def_ord: dict[str, int]) -> None:
    """Restores topological ranks for unranked acyclic seeds and acyclic macros replayed in Kahn order."""
    for dn in (*(s for s in seeds if s not in def_ord), *(item[0] for item in ordered)):
        if dn in active_defs:
            deps = active_defs[dn][4]
            if all(tk not in active_defs or tk in def_ord for tk in deps):
                def_ord[dn] = max((def_ord[tk] for tk in deps if tk in def_ord), default=-1) + 1
