"""Incremental dependency graphs for foreign header reading.

Maintains O(log N) amortized typedef cycle/modifier queries (`AliasForest` Link-Cut Tree),
O(changed) scalar cast-range propagation (`sync_cast_graph`), demand-driven lazy 3-color DFS
macro evaluation with amortized O(1) invalidation (`Macros`), and
header graph reachability (`walk_graph`).
"""

from __future__ import annotations

from pathlib import Path

from .bind_eval import MAX_TOKENS
from .bind_scan import C_TOKEN, matched_close, split_delim
from .conventions import Convention, RawUnit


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


class Macros:
    """The macros that the headers read so far define, and what each one is worth.

    A macro is evaluated when something first needs it, after the macros that it names, by one depth-first walk in
    O(V + E). `state` is 1 while a macro is being evaluated, 2 once it is, and 3 when it names itself. Every name
    that was read is kept in `users`, so a macro that changes takes only the values worked out from it with it.
    """

    def __init__(self, values: dict, unit: RawUnit, record):
        self.values, self.unit, self.record = values, unit, record
        self.bodies, self.calls, self.raw, self.pending = {}, {}, {}, set()
        self.state, self.deps, self.users = {}, {}, {}

    def define(self, name: str, body: str, header: str, real: Path | None, params: tuple | None = None) -> None:
        """Adds one `#define`. A macro with `params` is only ever called: it has no value of its own."""
        if params is None and body.strip() == name:
            self.drop(name, bool((known := self.unit.consts.get(name)) and known.is_macro))
            self.bodies[name] = body
            return
        call = None if params is None else (params, C_TOKEN.findall(body))
        entry = (body if call is None else " ".join(t for t in call[1] if t not in params), header, real)
        if self.raw.get(name) == entry and self.calls.get(name) == call:
            return
        had_value = name in self.raw and name not in self.calls
        for table in (self.bodies, self.calls, self.unit.macro_aliases):
            table.pop(name, None)
        self.raw[name] = entry
        if call is None:
            self.bodies[name] = body
            if (alias := body.strip()).isidentifier():
                self.unit.macro_aliases[name] = alias
        else:
            self.calls[name] = call
        self.invalidate(name, call is None or had_value)  # `enum { F }` stays 0 after `#define F(x)`
        self.pending.add(name)

    def drop(self, name: str, clear: bool = True) -> None:
        """Takes one macro away, as `#undef` does. Without `clear`, a value it shares its name with stays."""
        had = self.raw.pop(name, None) is not None
        for table in (self.bodies, self.calls, self.unit.macro_aliases):
            table.pop(name, None)
        self.pending.discard(name)
        if had or not clear:
            self.invalidate(name, clear)

    def clear(self, name: str) -> None:
        self.values.pop(name, None)
        self.unit.consts.pop(name, None)
        self.unit.sized.pop(name, None)

    def invalidate(self, name: str, clear: bool = True) -> None:
        """Forgets what `name` is worth, and every value that was worked out from it."""
        if clear:
            self.clear(name)
        queue = [name]
        while queue:
            cur = queue.pop()
            if cur in self.state:
                del self.state[cur]
                if cur not in self.calls and (cur != name or cur in self.raw):
                    self.clear(cur)
                if cur in self.raw:
                    self.pending.add(cur)
                for dep in self.deps.pop(cur, ()):
                    if users := self.users.get(dep):
                        users.discard(cur)
                        if not users:
                            del self.users[dep]
            elif cur != name:
                continue
            queue.extend(self.users.pop(cur, ()))

    def evaluate(self, roots) -> None:
        """Evaluates each macro of `roots` that hasn't been yet, and the macros that it names before it."""
        stack = [(r, None, 0) for r in roots if r in self.raw and r not in self.state]
        while stack:
            cur, deps, at = stack.pop()
            if deps is None:
                if cur in self.state:
                    continue
                self.state[cur], body = 1, self.raw[cur][0]
                deps = (tuple(dict.fromkeys(t for t in C_TOKEN.findall(body) if t.isidentifier()))
                        if any(ch.isalpha() or ch == "_" for ch in body) else ())
            while at < len(deps) and (deps[at] not in self.raw or deps[at] in self.state):
                at += 1
            if at < len(deps):
                stack += [(cur, deps, at + 1), (deps[at], None, 0)]
                continue
            loops = cur not in self.calls and any(self.state.get(d) in (1, 3) for d in deps if d in self.bodies)
            self.state[cur] = 3 if loops else 2
            self.pending.discard(cur)
            self.deps[cur] = deps
            for dep in deps:
                self.users.setdefault(dep, set()).add(cur)
            if cur not in self.calls:
                self.record(cur, *self.raw[cur]) if self.state[cur] == 2 else self.clear(cur)

    def expand(self, toks: list[str], hidden: frozenset[str] = frozenset()) -> list[str]:
        """`toks` with each call of a macro replaced by its body and arguments (C11 6.10.3).

        A macro inside its own expansion stays as it is. An expansion of more than MAX_TOKENS isn't finished.
        """
        if self.calls.keys().isdisjoint(toks) or len(hidden) > 64:
            return toks
        out, at = [], 0
        while at < len(toks) and len(out) <= MAX_TOKENS:
            name, args, end = toks[at], None, -1
            if name in self.calls and name not in hidden and toks[at + 1:at + 2] == ["("]:
                end = matched_close(toks, at + 1, "(", ")")
                args = [self.expand(arg, hidden) for arg in split_delim(toks[at + 2:end - 1], ",")]
            params, body = self.calls.get(name, ((), ()))
            if end > 0 and len(args) == len(params):
                given = dict(zip(params, args))
                out += self.expand([word for tok in body for word in given.get(tok, (tok,))], hidden | {name})
                at = end
            else:
                out.append(name)
                at += 1
        return out
