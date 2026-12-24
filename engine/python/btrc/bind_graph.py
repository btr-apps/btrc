"""Incremental dependency graphs for foreign header reading.

Has O(changed) scalar cast-range propagation (`sync_cast_graph`), and what a header or a typedef leads to
(`walk_graph`, `names_itself`).
"""

from __future__ import annotations

from .conventions import RawType, RawTypeRef


def walk_graph(seeds, edges: dict, stop: set) -> set:
    """What `edges` lead to from `seeds`, headers or names, without crossing `stop`."""
    seen, stack = set(), [p for p in seeds if p not in stop]
    while stack:
        if (rp := stack.pop()) not in seen and rp not in stop:
            seen.add(rp)
            stack.extend(edges.get(rp, ()))
    return seen


def _scalar_alias_base(td) -> str:
    return (td.target.raw if td is not None and td.kind == "type_alias" and td.target and td.target.pointers == 0
            and not td.target.c_tag and td.target.array_len is None and td.target.fn_ptr is None else "")


def names_itself(name: str, ref: RawTypeRef, unit_types: dict, users: dict[str, set[str]]) -> int:
    """Whether a typedef of `ref` leads back to its own `name`.

    0 is no. 1 is yes, and C allows it, since `name` is that type already: `typedef int A; typedef A B; typedef B A;`.
    2 is a circle without a type, or with a pointer or an array on the way. Only a broken header has one.
    `users` has the typedefs of each name. A new name has none, so nothing is searched for it.
    """
    if ref.c_tag or ref.base not in walk_graph([name], users, set()):
        return 0
    known, base = name in unit_types and _scalar_alias_base(RawType(name, "type_alias", target=ref)), ref.base
    while known and base and base != name:
        base = _scalar_alias_base(unit_types.get(base))
    return 1 if known and base else 2


def sync_cast_graph(reader, name: str) -> None:
    """Updates what `name` is a typedef of, and the numbers that it and its own typedefs hold, in O(changed)."""
    types, users, bases, state = reader.unit.types, reader._alias_deps, reader._alias_base, reader._cast_state
    ranges, non_int = reader.cast_ranges, reader._non_int
    if old_b := bases.pop(name, ""):
        users[old_b].discard(name)
    if (td := types.get(name)) is not None and td.kind == "type_alias" and td.target and not td.target.c_tag:
        bases[name] = td.target.base
        users.setdefault(td.target.base, set()).add(name)
    q, seen = [name], set()
    while q:
        if (cur := q.pop()) not in seen:
            seen.add(cur)
            old_r, old_s = ranges.get(cur), state.get(cur, "unk")
            if (td := types.get(cur)) is None:
                new_s = "int" if cur in ranges else ("non" if cur in non_int else "unk")
            else:
                b = _scalar_alias_base(td)
                if b and b not in non_int and b in ranges:
                    non_int.discard(cur)
                    ranges[cur] = ranges[b]
                    reader.cast_words.add(cur)
                    new_s = "int"
                elif (not b or b in non_int or b in reader.conv.type_maps
                      or any(p in reader._bad_cast_toks or not p.isidentifier() for p in b.split())):
                    ranges.pop(cur, None)
                    non_int.add(cur)
                    new_s = "non"
                else:
                    non_int.discard(cur)
                    if old_s == "int" or ranges.get(cur) != reader._base_cast_ranges.get(cur, ()):
                        ranges.pop(cur, None)
                    new_s = "unk"
            state[cur] = new_s
            if ranges.get(cur) != old_r or new_s != old_s:
                q.extend(users.get(cur, ()))
