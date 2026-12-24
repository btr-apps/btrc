"""The search for what a function with a restriction reaches that breaks it, across the whole program, and
for what a function reaches in its file that makes it throw."""

import re
from collections.abc import Iterable

from .effects import OWN, WRITE, matching_forbid, plain
from .reader import covers


def forward(path: str, made: dict):
    """The forward declarations from a declaration's check, with the text that says whether its code can
    throw: it can where a function of its file that it calls can. So what other files read of a function
    stays the same when it calls a new private one that can't."""
    seen, fails = set(), {tuple(each) for each in made.get("fails", ())}
    while fails and ("", 0) not in fails:
        seen |= fails
        found = yield [("check", path, *each) for each in sorted(fails)]
        fails = {tuple(each) for one in found if one for each in one.get("fails", ())} - seen
    return {**made["forward"], "sections": {name: re.sub("\0(.*?)\0(.*?)\0", r"\1" if fails else r"\2", text)
                                            for name, text in made["forward"]["sections"].items()}}


def verify(modules: list[tuple[str, str, dict]], err_eff: str,
           shared: Iterable[str]) -> list[tuple[str, str, int, int, str, str]]:
    """Finds each restriction that something it reaches breaks (`E0136`), across the whole program.

    The search goes backwards from the code that breaks a restriction, once for each restriction, so
    it finds the shortest way there from everything that reaches it. A method that another can replace
    or implement keeps the restrictions that all of them keep, except that one of the `shared` effects
    is refused where the object can be another thread's, unless the method's declaration rules it out.
    Where it can't be, only a closure that was made on the way can be called, so its code counts where
    it is made."""
    nodes: dict[tuple, dict] = {}
    rows: list[tuple] = []  # each node, with something that it calls
    pairs: list[tuple] = []
    roots: list[tuple] = []
    for path, mod, summary in modules:
        for lbl, n, ctypes, info in summary["items"]:
            for label, i, one in ((lbl, n, info), *info.get("nodes", ())):
                key = (mod, label, i, *ctypes)
                nodes[key] = one
                rows += [(key, row) for row in one.get("calls", ())]
            pairs += info.get("under", ())
            replaces = any(base[0] and "." in base[1] for base, _ in info.get("under", ()))
            own = info.get("forbids", ()) if replaces or not ctypes else ()
            for forbids, calls, risk, closure in ((own, info.get("calls", ()), None, False), *info.get("inner", ())):
                who = f"closure in '{lbl}'" if closure else f"'{lbl}'"
                own_and_others = ((False, True, False), (True, False, bool(risk)))[:1 + (risk != "")]
                for forbid in forbids:
                    opening = (f"{who} forbids '{plain(forbid)}', reached" if closure or risk is None
                               else f"{who} reaches")
                    roots += [((forbid, *rule), (path, lbl, n), (opening, risk or ""), calls)
                              for rule in (own_and_others if forbid in shared else ((False, False, False),))]

    def known(row: list) -> tuple[tuple, bool]:
        """The node that a call reaches, and whether what it throws is caught. A generic declaration's
        own node stands for an instance that the program has no code of."""
        key = (*row[:3], *row[5:])
        if key not in nodes and key[1].endswith("'"):  # a function that is made a closure
            nodes[key] = {}
            rows.append((key, [key[0], key[1][:-1], key[2], False, 0, *key[3:]]))
        elif key not in nodes and "#" in key[1]:  # a method itself, or the instances of a class without one
            nodes[key] = {}
            rows.append((key, [key[0], key[1].replace("#", ""), key[2], False, 0, *key[3:]] if "." in key[1]
                         else [*key[:3], False, 0]))
        return key if key in nodes else key[:3], row[3] & 1

    rows += [(known(base)[0], end) for base, end in pairs]
    starts = [(limits, place, who, [(*known(row), row[4], row[3] >= OWN) for row in calls])
              for limits, place, who, calls in roots]
    back: dict[tuple, list[tuple]] = {}
    for key, row in rows:
        to, caught = known(row)
        back.setdefault(to, []).append((key, caught))

    def ends(key: tuple) -> bool:
        """Whether a node is the release of an object, and not the methods that a call can run."""
        return key[1].endswith("#") and not (key[0] and "." in key[1])

    suspects = [key for key, info in nodes.items() if info.get("direct") or info.get("vcalls") or key[1].endswith("#")]

    def itself(key: tuple, forbid: str) -> bool:
        """Whether a function has a restriction, so that it's checked by itself."""
        return forbid in nodes.get(key, {}).get("forbids", ())

    def broken(key: tuple, forbid: str, strict: bool, made: bool, given: bool) -> list[tuple[str, list[str]]]:
        """The ways in which a node by itself breaks a restriction, each with the call that does it."""
        info = nodes.get(key, {})
        own = (key[0], key[1][:-1], *key[2:])
        if strict and key[1].endswith("#") and not ends(key) and forbid not in (
                nodes.get(own) or nodes.get(own[:3], {})).get("forbids", ()):
            return [("unguaranteed call", [])]
        return [("a write to an object" if effect == WRITE else f"'{plain(effect)}'", []) for effect, _ in info.get(
            "direct", ()) if matching_forbid((forbid,), effect) or given and effect == WRITE] + [
            ("unguaranteed call", [name.rstrip("'#")]) for name, forbids, caught, _ in info.get("vcalls", ())
            if not (covers(forbids, (forbid,)) or caught and forbid == err_eff or made and name[-1] in "'#")]

    def search(forbid: str, strict: bool, made: bool, given: bool) -> dict[tuple, tuple | None]:
        """Every node that reaches one that breaks a restriction, each with the next one on its way
        there. An object that is released is no other thread's any more, so what its release runs
        isn't searched by the `strict` rule. Where a closure was `given` an object that other threads
        can change, only a function that has the restriction itself can write to one."""
        ahead = search(forbid, False, False, False) if strict else {}
        todo = [key for key in suspects if key not in ahead and (made or "'" not in key[1]) and not (
            strict and itself(key, forbid)) and broken(key, forbid, strict, made, given)]
        ahead.update(dict.fromkeys(todo))
        for key in todo:
            for each, caught in back.get(key, ()):
                if (each not in ahead and (made or "'" not in each[1]) and not (caught and forbid == err_eff)
                        and not (strict and (ends(each) or itself(each, forbid)))):
                    ahead[each] = key
                    todo.append(each)
        return ahead

    found: dict[tuple, tuple] = {}  # an error in a generic declaration is one error, not one for each instance
    for limits in dict.fromkeys(limits for limits, *_ in starts):
        forbid, ahead = limits[0], search(*limits)
        far = {key: place for place, key in enumerate(ahead)}
        for own, (path, lbl, n), who, calls in starts:
            ways = [(far[key], token, key) for key, caught, token, made in calls if key in far and not (
                caught and forbid == err_eff) and (forbid not in shared or made == limits[2])]
            if not ways or own != limits:
                continue
            _, token, key = min(ways)
            chain, why = [lbl], who[1] * limits[1]
            while key is not None:
                last, step, key = key, re.split("[#$@']", key[1])[0] if key[0] else key[1][:-1], ahead[key]
                chain += [step] * (chain[-1] != step)
                if ends(last):
                    why = (f": this can drop the last reference to a '{step}', so hand it to code "
                           f"without this restriction and drop it there")
            what, call = broken(last, *limits)[0]
            text = f"{who[0]} {what} via {' > '.join([*chain, *call])}"
            found.setdefault((path, lbl, n, token, forbid), (path, lbl, n, token, "E0136", text + why))
    return list(found.values())
