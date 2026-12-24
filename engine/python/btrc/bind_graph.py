"""Incremental dependency graphs for foreign header reading.

Maintains O(log N) amortized typedef cycle/modifier queries (`AliasForest` Link-Cut Tree),
O(changed) scalar cast-range propagation (`sync_cast_graph`), and header graph reachability (`walk_graph`).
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
                    cast_state: dict[str, str]) -> None:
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
            if cur_ranges.get(cur) != old_r or new_s != old_s:
                q.extend(alias_deps.get(cur, ()))
