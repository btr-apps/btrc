"""The search for what a function with a restriction reaches that breaks it, across the whole program, and
for what a function reaches in its file that makes it throw."""

import json
import re
from collections.abc import Callable, Iterable
from functools import cache

from . import sharing
from .restrictions import CLASS, CLOSED, FACTS, HAS, ITSELF, KEPT, OWN, SELF, STATIC, VALUE, WRITE
from .restrictions import CALLED_BY_C, advice, covers, ends_later, matching_forbid, plain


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


LEFT = ("", "what was left#", 0)  # the release of any object that waits for a place where objects end
UNDER = 8  # in place of what a call has: from a method or a type to one that replaces, extends or implements it
SAME = 64  # the same, for a method that a call of it can run


def graph(modules: list[tuple[str, str, dict]]):
    """Each function, closure and release of the program with its summary, every call, and what finds one by a call."""
    nodes: dict[tuple, dict] = {VALUE: {}}
    rows: list[tuple] = []  # each node, with something that it calls
    pairs: list[tuple] = []  # each type and method, with one that it can be
    ways: list[tuple] = []  # the same for what a call or a release runs
    for _, mod, summary in modules:
        for lbl, n, ctypes, info in summary["items"]:
            for label, i, one in ((lbl, n, info), *info.get("nodes", ())):
                key = (mod, label, i, *ctypes)
                nodes[key] = one
                rows += [(key, row) for row in one.get("calls", ())]
            pairs += [*info.get("under", ()), *info.get("kinds", ())]
            ways += [*info.get("under", ()), *info.get("held", ())]

    def known(row: list) -> tuple[tuple, bool, bool, int, int | tuple]:
        """The node that a call reaches, whether what it throws is caught, whether the code that calls it made all that
        it gets, whether that code closes what it gives, and what is known of the objects that it gets: UNDER or SAME,
        or each place there with the object's class or the place where the code itself has it. A generic declaration's
        own node stands for an instance that the program has no code of, which only a generic declaration that nothing
        uses can call."""
        key = plainly(row, 1)
        if key not in nodes and key[1].endswith("'"):  # a function that is made a closure
            nodes[key] = {}
            rows.append((key, [key[0], key[1][:-1], key[2], False, 0, *key[3:]]))
        elif key not in nodes and "#" in key[1]:  # a method itself, or the instances of a class without one
            nodes[key] = {}
            rows.append((key, [key[0], key[1].replace("#", ""), key[2], SAME, 0, *key[3:]] if "." in key[1]
                         else [*key[:3], False, 0]))
        elif key not in nodes and key[3:] and key[:3] in nodes:
            own = nodes[key[:3]]  # but for what it does with a value of a type parameter's type, which nobody knows
            nodes[key] = {**own, "vcalls": [each for each in own.get("vcalls", ()) if each[0].endswith("'")]}
            rows.extend((key, [*each[:5], *(plainly(each, 1)[3:] or key[3:]), *signs(each)])
                        for each in own.get("calls", ()))
        return key if key in nodes else key[:3], bool(row[3] & 1), bool(row[3] & OWN), row[3] & CLOSED, (
            row[3] & (UNDER | SAME) or (*[(ITSELF, ITSELF)] * bool(row[3] & SELF), *(
                (int(place), int(what) if what.isdigit() else next(sharing.keys([what])))
                for _, place, what in (each.split(CLASS, 2) for each in signs(row)))))

    rows += [(known(base)[0], [*end[:3], UNDER, *end[4:]]) for base, end in ways]
    return nodes, rows, pairs, known


def called_modules(summary: dict) -> set[str]:
    """The modules of all that the code of a module calls."""
    return {row[0] for *_, info in summary["items"] for calls in (
        info.get("calls", ()), *(one.get("calls", ()) for *_, one in info.get("nodes", ())),
        *(calls for _, calls, *_ in info.get("inner", ())), *(
            pair for name in ("under", "kinds", "held") for pair in info.get(name, ()))) for row in calls}


def run(nodes: dict[tuple, dict], rows: list[tuple], known: Callable) -> None:
    """Adds what each closure that a call gives does to the code that gives it, if the function runs the closure: calls
    it, or gives it to another function that runs it. That is all that a call of it does, so it counts nothing by
    itself. A closure of a type with a restriction, or that other code made, can do all that its type allows."""
    inside: dict[tuple, list[tuple]] = {}  # what can run such a closure for its caller: the code of a method or a call
    asks: dict[tuple, list[tuple]] = {}  # each closure that a call gives, for the function and the place there
    found: dict[tuple, dict[int, bool]] = {}  # the places of what each runs, and whether all that they throw is caught

    def ran(key: tuple) -> tuple:
        """What a closure does where a function runs it, which counts for everything that runs the function."""
        return key[0], key[1].replace("'", "$"), *key[2:]

    for key, row in rows:
        to, caught, *_ = known(row)
        if "given" in nodes.get(to, ()) or "#" in key[1] and not ends(key):
            inside.setdefault(to, []).append((ran(key), caught))
    todo = [(VALUE, 0, False)]
    for key, info in [*nodes.items()]:
        todo += [(ran(key), at, caught) for at, caught in info.get("runs", ())]
        if "given" in info:
            asks.setdefault((known(info["given"][0])[0], info["given"][1]), []).append(key)
    for key, at, caught in todo:
        if found.get(key, {}).get(at, True) <= caught and at in found.get(key, {}):
            continue
        found.setdefault(key, {})[at] = caught
        todo += [(one, at, caught or each) for one, each in inside.get(key, ())]
        for one in asks.get((key, at), ()):
            what = nodes[one]["given"][2]
            if isinstance(what, int):
                todo.append((one, what, caught))
            elif isinstance(what[1], list):
                nodes[one] = {**nodes[one], "vcalls": [[*what, False]]}
            else:
                made = known(what)[0]
                if (to := ran(made)) not in nodes:
                    nodes[to] = nodes.get(made, {})
                    rows += [(to, row) for row in nodes[to].get("calls", ())]
                rows.append((one, [*to[:3], caught, 0, *to[3:]]))
                if to != made:  # it can run what the function around it gets
                    inside.setdefault(to, []).append((one, caught))
                    todo += [(one, place, caught or each) for place, each in found.get(to, {}).items()]


def users(modules: list[tuple[str, str, dict]], wanted: Iterable[tuple]) -> dict[tuple, tuple[tuple, tuple]]:
    """A function without type parameters that calls each of some instances, or something that calls it, and what it
    calls for that. Where only a method of another type is called, that is the one that makes an object of the type."""
    _, rows, _, known = graph(modules)
    for _, row in rows:
        known(row)  # which adds what the release of an object runs

    def type(key: tuple) -> str:
        return re.split("[.#]", key[1])[0]

    calls = [(to, key) for key, row in rows for to in [plainly(row, 1)] if "#" not in key[1] or type(key) == type(to)]
    calling, makes = sharing.ways(calls), sharing.ways(
        ((to[0], type(to), to[3:]), to) for to, _ in calls if {*to[1].split(".")} == {type(to)})
    return {key: next((
        (caller, each) for each in sharing.reached([key, *makes((key[0], type(key), key[3:]))], calling)
        for caller in calling(each) if len(caller) == 3 and "#" not in caller[1]), None) for key in wanted}


def ends(key: tuple) -> bool:
    """Whether a node is the release of an object, and not the methods that a call can run."""
    return key[1].endswith("#") and not (key[0] and "." in key[1])


def keeps(modules: list[tuple[str, str, dict]], asked: Iterable[str], language) -> list[str]:
    """Which of the questions that replaced.asking wrote have the answer yes: nothing that the calls reach assigns one
    of the fields, in any object, and nothing in the program takes the address of one. What code with @endsLater lets
    go of, on any thread, can end wherever an object ends."""
    nodes, rows, pairs, known = graph(modules)
    others = {tuple(base[:3]) for base, _ in pairs}  # the methods that a class has another one for
    asks = {text: json.loads(text) for text in asked}
    bits = {name: 1 << at for at, name in enumerate(sorted({name for names, _ in asks.values() for name in names}))}
    starts = {text: (sum(bits[name] for name in {*names}), [known([*call[:3], 0, 0, *call[3:]])[0] for call in calls])
              for text, (names, calls) in asks.items()}
    late = {known(row)[0]: None for *_, summary in modules for *_, info in summary["items"] for calls in (
        info.get("calls", ()) if info.get("late") else (),
        *(calls for forbids, calls, *_ in info.get("inner", ()) if ends_later(language, forbids))) for row in calls}
    calls = sharing.ways((key, known(row)[0]) for key, row in rows)
    callers = sharing.ways([*((known(row)[0], key) for key, row in rows), *((LEFT, key) for key in nodes if ends(key)),
                            *((key, LEFT) for key in sharing.reached(late, calls) if ends(key))])
    found = {key: -1 if "" in (named := info.get("sets", ())) else sum(bits.get(name, 0) for name in named)
             for key, info in nodes.items()}
    taken = sum(bits.get(name[1:], 0) for name in {name for info in nodes.values() for name in info.get("sets", ())
                                                   if name.startswith("&")})
    todo = sorted((key for key, mask in found.items() if mask), key=lambda key: found[key] > 0)
    for key in todo:  # what can assign any field comes first, so that no caller of it is looked at again
        for caller in callers(key):
            if (more := found.get(caller, 0) | found[key]) != found.get(caller, 0):
                found[caller] = more
                todo.append(caller)
    return sorted(text for text, (mask, calls) in starts.items() if not mask & taken and not any(
        found.get(each, 0) & mask if mask else each[:3] in others for each in calls))


def signs(row: list) -> list[str]:
    """What the row of a call says of the objects that it gives, after its type arguments."""
    return [each for each in row[5:] if each[0] == CLASS] if len(row) > 5 and row[-1][0] == CLASS else []


def plainly(row: list, token: int = 0) -> tuple:
    """The key of a type or a function, as it is, from a row of a summary, which can have a `token` before the types."""
    types = row[4 + token:]
    return *row[:3], *([each for each in types if each[0] != CLASS] if types and types[-1][0] == CLASS else types)


def owners(key: tuple) -> list[tuple]:
    """The class that has a method, by the method's key: its last types can be the method's own."""
    return [(key[0], f"{key[1].partition('.')[0]}#", 0, *key[3:at]) for at in range(3, len(key) + 1)]


PLAIN, OWNED, GIVEN, SENT, LATER = range(5)  # what a search knows of the objects that some code has: see verify()


def verify(modules: list[tuple[str, str, dict]], language, package: set[str]) -> list[tuple]:
    """Finds each restriction that something it reaches breaks (`E0136`), across the whole program. Where a call breaks
    several in the same way, the first of them is the error. Where code of another package reaches a function in the
    files of this `package` on the way, such as a destructor, the error is there, once.

    The search goes backwards from the code that breaks a restriction, once for each effect that is
    forbidden, so it finds the shortest way there from everything that reaches it. A method that another
    can replace or implement stands for all of them.

    For a `shared` effect it matters whether other threads can have the objects that some code has. Where
    the code that starts the search made them all (OWNED), only a closure that was made on the way can be
    called, so its code counts where it's made. Where a closure was given one that other threads can change
    (GIVEN), nothing on the way may write to an object, unless a function's own declaration allows it. In such
    a function (SENT) the same goes for every method that it calls and that others can call too: what the
    function writes itself is its author's word.

    Where a method calls one that a class replaces, of its own object or of one that it's given, the search goes on
    with that class, and reaches only code whose object can be of it, or that gives such an object.

    In code of an effect with @endsLater (LATER) no object ends. What such a function lets go of counts for the code
    that calls it, and for code that calls any function value of the kind, all such values together (VALUE)."""
    err_eff, shared = language.error_effect, language.box_effects
    nodes, rows, pairs, known = graph(modules)
    run(nodes, rows, known)
    roots: list[tuple] = []
    entry: set[str] = set()
    facts: list[list] = []
    found: dict[tuple, tuple] = {}  # an error in a generic declaration is one error, not one for each instance
    makers: dict[tuple, tuple] = {}  # each constructor, with the type that it makes an object of
    places: dict[tuple, tuple] = {}  # where a type replaces a method, or says which one it extends
    statics: list[tuple] = []  # each static field whose object some code can change, and the call that does it
    later: list[tuple] = []  # what is an error only if something is so of a type or a call
    constants: dict[tuple, tuple] = {}  # where each one is, and those that its value reads
    for path, mod, summary in modules:
        for lbl, n, ctypes, info in summary["items"]:
            facts += info.get("fields", ())
            constants.update(((mod, name), ((path, lbl, n, token), [*map(tuple, reads)]))
                             for name, token, reads in info.get("needs", ()))
            statics += [((*row[:2], 0), lbl, row[2:]) for row in info.get("statics", ())]
            asked = [(what, row) for what, *row in info.get("when", ())]
            if len({*lbl.split(".")}) == 1:
                makers[mod, lbl, n, *ctypes] = (mod, f"{lbl.partition('.')[0]}#", 0, *ctypes)
            places.update((plainly(end, 1), (path, lbl, n)) for _, end in info.get("under", ()))
            later += [((path, lbl, n), what, *row) for what, row in asked if len(row) > 1]
            replaces = any(base[0] and "." in base[1] for base, _ in info.get("under", ()))
            own = info.get("forbids", ()) if replaces or not ctypes else ()
            for what, (forbids, calls, risk, closure) in (
                    ([], (own, info.get("calls", ()), None, False)), *(([], row) for row in info.get("inner", ())),
                    *((what, row[0]) for what, row in asked if len(row) == 1)):
                who = f"closure in '{lbl}'" if closure is True else f"'{closure or lbl}'"
                late = info.get("late") if risk is None else ends_later(language, forbids)
                rows += [(VALUE, row) for row in calls if late and risk is not None]
                for forbid in forbids:
                    opening = (f"{who} forbids '{plain(forbid)}', reached" if closure is True or risk is None
                               else f"{who} reaches")
                    state = LATER if late else PLAIN
                    if risk is None and forbid in info.get("entry", ()):
                        entry.add(forbid)
                        state = OWNED  # every closure the program can call is made on the way from its entry
                    elif forbid in shared:
                        state = GIVEN if risk else SENT if risk is None else PLAIN
                    reach = [*calls, *info.get("references", ())] if state is OWNED else calls
                    roots.append((what, forbid, state, (path, lbl, n), (opening, risk or "", forbids), (
                        mod, lbl, n, *ctypes), [row for row in reach if forbid in shared or not row[3] & HAS]))

    both = [(plainly(base, 1), plainly(end, 1)) for base, end in pairs]
    below, above = sharing.ways(both), sharing.ways((end, base) for base, end in both)  # what extends or replaces what
    starts = [(*root, [(*known(row), row[4]) for row in calls]) for *root, calls in roots]
    refs = [(key, row) for key, info in nodes.items() for row in info.get("references", ())]
    references = sharing.ways((to, (key, *how)) for key, row in refs for to, *how in [known(row)])
    callers = sharing.ways((to, (key, *how)) for key, row in rows for to, *how in [known(row)])
    suspects = [key for key, info in nodes.items() if info.get("direct") or info.get("vcalls")]

    def declared(key: tuple) -> dict:
        """What a function does, or the one that a method extends or that an instance is made of."""
        key = (key[0], key[1].removesuffix("#"), *key[2:])
        return nodes.get(key) or nodes.get(key[:3], {})

    def after(state: int, to: tuple, made: bool, forbid: str) -> int | None:
        """What is known in a function that some code calls. An object that is released is no other thread's any more,
        but its destructor can change what it was given. A function that says itself that any thread can call it is
        checked by itself."""
        if "given" in nodes.get(to, ()) and (forbid in shared or forbid in FACTS):  # it counts where it's made
            return None
        if to == VALUE and (state is not PLAIN or forbid in shared or not any(
                covers(each, (forbid,)) for each in language.ends_later)):
            return None
        if forbid not in shared or state is OWNED:
            return None if state is LATER and ends(to) else state
        if ends(to) and (made or state is not GIVEN) or nodes.get(to, {}).get("vouches"):
            return PLAIN
        if made or state is not SENT or not to[1].endswith("#"):
            return OWNED if made else state
        return state if forbid in declared(to).get("forbids", ()) else GIVEN

    forbidden = cache(lambda forbid, effect: matching_forbid((forbid,), effect))

    def broken(key: tuple, state: int, forbid: str, changed: bool = False) -> list[tuple[str, list[str]]]:
        """The ways in which a node by itself breaks a restriction, each with the call that does it. With `changed`, so
        does a static field whose object the program changes."""
        if changed and key in changes:
            return [(f"'{key[1]}', which '{changes[key]}' changes", [])]
        if state is not OWNED and "'" in key[1]:
            return []
        info = nodes.get(key, {})
        return [("a write to an object" if effect == WRITE else f"'{plain(effect)}'", []) for effect, _ in info.get(
            "direct", ()) if forbidden(forbid, effect) or state is GIVEN and effect == WRITE] + [
            ("unguaranteed call", [name.rstrip("'")]) for name, forbids, caught, _, lent in info.get("vcalls", ())
            if not (state is OWNED or covers(forbids, (forbid,)) or caught and forbid == err_eff
                    or forbid not in shared and lent)]

    changes: dict[tuple, str] = {}  # each static field whose object the program changes, and what does so

    @cache
    def family(type: tuple) -> set[tuple]:
        """A class with all that it extends and that extend it, also without their type arguments, for generic code."""
        kin = {*sharing.reached([type], below), *sharing.reached([type], above)}
        return kin | {(*each[:3], None) for each in kin}

    def back(needs: tuple | None, key: tuple, has: int | tuple, to: tuple | None = None) -> tuple | None | bool:
        """What the way on from some code needs, if a call in it needs an object of a class at a place: the place where
        the code has it, with that class, or None for any object, or False if the object can't be of the class."""
        if isinstance(has, int):
            return needs if has == SAME else None if ends(key) else needs or (ITSELF, owners(to)[-1])
        place, type = needs or (None, None)
        if (what := dict(has).get(place)) is None:
            return None
        its = [what, what[:3]] if isinstance(what, tuple) else [] if what != ITSELF else owners(key) if (
            key[3:]) else [(*owners(key)[0], None)]
        return False if its and family(type).isdisjoint(its) else None if isinstance(what, tuple) else (what, type)

    @cache
    def search(forbid: str, changed: bool = False) -> dict[tuple, dict[tuple | None, tuple]]:
        """Every node that reaches one that breaks a restriction, with what is known there. For each class that an
        object has to be of for that, with the object's place, or None for any: the place in the search, and the next
        node on the way."""
        states = (PLAIN, OWNED, GIVEN, SENT) if forbid in shared else (OWNED,) if forbid in FACTS else (PLAIN, LATER)
        if forbid in entry and OWNED not in states:
            states += (OWNED,)
        todo = [(key, state, None) for state in states for key in suspects if broken(key, state, forbid, changed)]
        ahead: dict[tuple, dict] = {at[:2]: {None: (place, None)} for place, at in enumerate(todo)}
        for at in todo:
            previous = callers(at[0])
            if forbid in entry and at[1] is OWNED:
                previous = (*previous, *references(at[0]))
            for key, caught, made, closed, has in previous if forbid[0] != WRITE or at[0][1][-1] != "#" else ():
                needs = back(at[2], key, has, at[0])
                if needs is False or closed and forbid == KEPT and broken(*at[:2], forbid):
                    continue  # C doesn't have it any more when the code returns
                for state in states:
                    if ({None, needs}.isdisjoint(ahead.get((key, state), ())) and after(
                            state, at[0], made, forbid) == at[1] and (state is OWNED or "'" not in key[1])
                            and not (caught and forbid == err_eff)):
                        ahead.setdefault((key, state), {})[needs] = len(todo), at
                        todo.append((key, state, needs))
        return ahead

    def writes(key: tuple) -> bool:
        """Whether a function can change an object that it's given."""
        return any((key, after(GIVEN, key, False, forbid)) in search(forbid) for forbid in shared)

    for field, who, call in statics:
        if field not in changes and (not call or writes(known(call[0])[0])):
            changes[field] = who

    unsafe = cache(lambda: sharing.unsafe([(plainly(type), name, kind if isinstance(kind, str) else plainly(kind), [
        *map(plainly, objects)]) for type, name, kind, objects in facts], below, above, writes))

    def keeps(key: tuple, place: int) -> bool:
        """Whether a function, or one that replaces it, can keep a closure that it's given and doesn't only call it."""
        todo = [(key, place)]
        for each, at in todo:
            for one in sharing.reached([each], below) if each[1][-1] == "#" else [each]:
                calls = dict(declared(one).get("lends", ())).get(at)
                if calls is None:
                    return True
                todo += [to for row, place in calls if (to := (plainly(row), place)) not in todo]
        return False

    def holds(what: list) -> bool:
        """Whether all that an error depends on is so: other code can change what any thread uses of a type or can run
        the closure in one of its fields, or a function changes what it's given or keeps a closure."""
        keys = [(plainly(key), field) for key, *field in what]
        return all(keeps(to, *field) if field and isinstance(field[0], int) else (to if to in nodes else to[:3], OWNED)
                   in search(*field, field == [STATIC]) if field and field[0] in FACTS else
                   unsafe()(to, *field) if ends(to) else writes(to) for to, field in keys)

    for place, what, token, code, text in later:
        if holds(what):
            found.setdefault((*place, token, code), (*place, token, code, text))
    told, blamed = set(), set()  # places already reported, and package functions already blamed by another package
    ways: dict[tuple, tuple] = {}  # each place with the way on from there: which restriction comes first, and the error
    homes = {(mod, lbl, n): path for path, mod, summary in modules for lbl, n, *_ in summary["items"]}
    ordered = sorted(starts, key=lambda each: each[3][0] in package)
    for forbid in dict.fromkeys(forbid for _, forbid, *_ in starts):
        ahead = search(forbid, forbid in shared and bool(changes))
        for what, own, given, (path, lbl, n), who, me, calls in ordered:
            if own != forbid or not holds(what):
                continue
            nexts = [(place, token, (*at, needs)) for key, caught, made, _, has, token in calls
                     if not (caught and forbid == err_eff) and (at := (key, after(given, key, made, forbid))) in ahead
                     for needs, (place, _) in ahead[at].items() if back(needs, me, has) is not False]
            if not nexts:
                continue
            _, token, at = min(nexts)
            chain, why = [lbl], who[1] if forbid in shared and at[1] is not OWNED else ""
            mine: list[tuple] = []  # the package's functions on the way, and where each part begins
            while at is not None:
                last, at = at, ahead[at[:2]][at[2]][1]
                key = last[0]
                step = re.split("[#$@']", key[1])[0] if key[0] else key[1][:-1]
                chain += [step] * (chain[-1] != step)
                if (home := homes.get((key[0], step, key[2]))) in package and not ends(key):
                    mine.append((home, step, key[2], len(chain) - 1))
                if ends(key) and last[1] is not GIVEN:
                    why = (f": this can drop the last reference to a '{step}', so hand it to code "
                           f"without this restriction and drop it there")
            what, call = broken(*last[:2], forbid, forbid in shared)[0]
            helps = advice(language, who[2], forbid)
            if covers((forbid,), language.waits) and [f"{WRITE}{key[0]}.{key[1]}", 0] in nodes.get(key, {}).get(
                    "direct", ()):  # a static field
                helps = (f": '{key[1]}' is made when it's first used, and another thread may be making it then: read "
                         f"it before, and give this code the object in a variable or a field")
            elif at := next((at for at, each in enumerate(chain) if each.startswith(CALLED_BY_C)), 0):
                name, call = chain[at].removeprefix(CALLED_BY_C), []
                chain = [*chain[:at - chain[at - 1].startswith(f"{name}.")], name]  # without the member that C gets
                helps = helps and (f": C can call the closure of '{name}' then. If C calls it on the main thread, say "
                                   f"thread = \"ui\" for that callback in btrc.toml")
            why = why or ("" if call else helps)
            itself = forbid[0] == WRITE and forbid not in shared
            text = (f"{who[0].removesuffix(' reaches')} needs itself: {' > '.join(chain[1:])}" if itself else
                    f"{who[0]} {what} via {' > '.join([*chain, *call])}")
            place, same, rank = (path, lbl, n, token), (*chain, *call), (not why, who[2].index(forbid))
            if path not in package and mine:
                (*place, at), same, rank = (*mine[0][:3], 0, min(mine[0][3], len(chain) - 1)), (), (False, 0)
                text, why = f"{me[0]} runs this: {who[0]} {what} via {' > '.join([*chain[at:], *call])}", ""
                blamed.add((*place[:3], forbid))
            elif (*place, forbid) in told or any((*each[:3], forbid) in blamed for each in mine):
                continue
            told.add((*place, forbid))
            if (*place, same) not in ways or rank < ways[*place, same][0]:
                ways[*place, same] = rank, (*place, "E0136", text + why)

    needed = sharing.ways((key, each) for key, (_, reads) in constants.items() for each in reads)
    for key, (place, reads) in constants.items():
        if key in (way := sharing.reached(reads, needed)):
            chain = [each[1] for each in way[:way.index(key) + 1] if key in sharing.reached([each], needed)]
            found[place] = *place, "E0136", f"'{key[1]}' needs itself: {' > '.join(chain)}"

    def used(key: tuple) -> list[tuple]:
        """The methods that some code calls on its own object, by itself or on another thread. What another closure
        calls is left out: the object keeps it for later, as it does with what a button calls."""
        info = declared(key)
        return [plainly(row, 1) for calls in (info.get("calls", ()), *(
            inner[1] for inner in info.get("inner", ()) if shared & {*inner[0]})) for row in calls if row[3] & SELF]

    for maker, type in makers.items():
        kinds = sharing.reached([type], below)[1:]
        for method in sharing.reached(used(maker), used) if kinds else ():
            for one in sharing.reached([method], below)[1:]:
                own = one[1].partition(".")[0]
                if (one[0], f"{own}#", *one[2:]) in kinds:
                    found.setdefault((*places[one], 0, "E0116"), (*places[one], 0, "E0116", (
                        f"'{one[1][:-1]}' can run before '{own}' has set its fields, because '{maker[1]}', which makes "
                        f"the object, uses '{method[1][:-1]}' on it: call it when the object is made, or let "
                        f"'{maker[1]}' use a private member function")))
    return [*found.values(), *(row for _, row in ways.values())]
