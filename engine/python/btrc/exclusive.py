"""What one part of a program has alone (`@exclusive`, `E0148`): an object that was handed over to a function, and an
object that belongs to a guard. groups.py finds which variables lead to such an object, and `Handover` follows the
paths through the code, to find a use of one after the object is gone.
"""

from collections.abc import Iterable

from . import layout, releases, sharing
from .closes import ABSENT, CLOSED, STORED, ClosesFlow
from .flow_analysis import declared, every, operands, variable
from .inference import Core
from .loader import VALUE
from .symbol_table import CheckError, Local, Type, UserType, Word, named

CODE = "E0148"
MARK = "'@exclusive'"
# How C can still change an object by a callback: while a thread uses it, once it's handed over, and beside a guard.
USED = ("C can call a callback that changes {} while another thread uses it: pass it to a function that starts and "
        "joins the thread, give the thread a copy, or let both lock a Mutex that has it")
HANDED = ("C can call a callback that changes {} after this hands it over: hand over a copy, or let the callback lock "
          "the Mutex that gets it")
LOCKED = "C can call a callback that changes {} without this lock: let the callback lock the Mutex itself"


def functions(type: Type) -> list[dict]:
    return [each for all in type.functions.values() for each in all] if isinstance(type, UserType) else []


def hands_over(functions: Iterable[dict]) -> bool:
    """Whether any function says of the objects that it takes and gives which ones it hands over."""
    return any(each.get("exclusive") or each.get("exclusive_params") for each in functions)


def passed(type: Type, function: dict) -> list[str]:
    """The types of what a method takes and returns that both sides go on using."""
    *takes, gives = type.signature(function)
    alone = function.get("exclusive_params", ())
    return [each for at, each in enumerate(takes) if at not in alone] + ([] if function.get("exclusive") else [gives])


def has_shared(types, node: Core, shares) -> bool:
    """Whether what a function gives is new, but not all that is in it: a list and its clone have the same items. A `T`
    or `T?` is all that there is. An object that only hands over its items has them alone, like a queue's reader."""
    result, made = releases.called(node)["result"], types[node.type]
    if not made.heap or node.type == result or result[0] == "$":
        return False
    seen = named([each for each, access, *_ in made.fields.values() if access != "private"] + [
        each for one in functions(made) if one["object"] and one["access"] != "private" and not one.get("constructor")
        for each in passed(made, one)]) if hands_over(functions(made)) else None
    return any(shares(each) and (seen is None or seen & named([each])) for each in releases.arguments(made))


def stores(types, name: str) -> bool:
    """Whether code that is given a value of a type can store an object in what the value leads to. A range of numbers
    has one object, which keeps its memory, and only a native package can name the type of that."""
    return any(releases.counted(types, each) for each in releases.arguments(types[name])) or any(
        not isinstance(types[one], UserType) or not types[one].shape.get("native") or not types[one].shape["abstract"]
        or types[one].shape["access"] == "public" for one in releases.objects(types, name))


def joins(types, node: Core, given: list[str]) -> bool:
    """Whether what a node is given can lead to each other after it."""
    function = releases.called(node)
    return not (function or node.feature.callable == "statements") or bool(function.get("mutating")) or any(
        stores(types, each) for each in given)


def handed(node: Core) -> list[Core]:
    """The arguments that a node hands over to the function that it calls."""
    places = releases.called(node).get("exclusive_params", ())
    return [each for at, each in enumerate(releases.gets(node)) if at in places] if places else []


def taken(checker, nodes: list[Core]) -> list[Core]:
    """The reads that take the object out of a variable, if nothing reads it again on any way from there: an argument
    that a call takes over, and what stores a parameter that the function took over itself. What a postcondition reads
    stays, and what a closure has too, unless E0148 sees to it that the closure isn't used any more."""
    stay = {each for node in nodes if node.feature.contract == "postcondition" for one in every(node)
            for each in one.values if isinstance(each, Local)}
    held = {each.source or each for node in nodes for each in (node.closure or {}).get("captures", ())}
    given = [(each, True) for node in nodes for each in handed(node)] + [
        (node.values[at], False) for node in nodes for _, at in node.feature.assigns if at is not None]
    return [each for one, over in given if (local := variable(each := releases.itself(checker.language, one))) and (
        over or local in checker.owned) and local not in stay and (
            local not in held or over and sharing.shares(checker, local.type))]


def let_go(writer, core: Core, first: int) -> list[str] | None:
    """Empties the variables that a call takes over, once all that it needs is there, or the one that is stored. The
    result of another call needs no release then. The lines that do it, if the node has to be written before its
    statement for that."""
    given, after = writer.gave[first:], writer.statements[-1][1]
    if not given or writer.target.language.converts(core.feature):
        return None
    del writer.gave[first:]
    after[:] = [each for each in after if each not in given]
    after[:0] = lines = [writer.fill(writer.handler_emit().named["emptied"], expr=writer.local(each), value=writer.type(
        each.type, "empty"), ret=writer.type(each.type, None)) for each in given if isinstance(each, Local)]
    return lines if core.feature.kind == VALUE else None


def check_store(groups, node: Core, operands: list[tuple]) -> None:
    """A local can alias a parameter. Putting it in an object would let another thread keep it after the call."""
    for target, source in node.feature.assigns:
        stores = source is not None and layout.root(groups.types, node.values[target]) is None
        for value, has in operands if stores else ():
            if value is node.values[source] and (kept := groups.group(has) & groups.borrowed):
                raise CheckError(node.word, CODE, f"this keeps memory from {groups.named(kept)} that the caller can "
                                                  f"still use: mark the parameter with {MARK} or copy it")


class Handover(ClosesFlow):
    """Where a variable leads to an object that was handed over, or that belongs to a guard which was used for something
    else since, or has ended. A variable is CLOSED from there on until it is assigned again, and a guard is from where
    other code can have it: what it gives then lasts for one expression. With a `read` that takes the
    object out of its variable, `again` is whether something can read that later. It's None if no code gets there."""

    def __init__(self, groups, read: Core | None):
        super().__init__(groups.checker, [], lambda _, name: (
            read is not None or groups.shares(name) or self.is_guard(name), False), "")
        self.groups, self.handed, self.read, self.again = groups, set().union(*groups.handed.values()), read, None
        self.why: dict[Local, str] = {}
        self.lent: dict[Local, set[Local]] = {}  # what each guard gave
        self.brief: dict[Local, str] = {}  # what is over with the expression that runs, and why
        self.over: dict[Local, str] = {}  # the same for the expression before
        self.depth = 0

    def follow(self, code: Core | list, word: Word) -> None:
        if isinstance(code, list) or not self.run(code):
            self.stmts(code if isinstance(code, list) else [code], {}, word)
        if self.again is False:
            self.checker.taken.add(self.read)

    def is_guard(self, name: str | None) -> bool:
        return bool(name) and self.read is None and any(each.get("exclusive") == "self" for each in functions(
            self.checker.types[self.checker.language.present(name)]))

    def refuse(self, word: Word, text: str) -> None:
        pass  # nothing here has to be closed

    def closes(self, function: dict, receiver) -> bool:
        return False

    def check_alive(self, env: dict[Local, int], loc: Local, word: Word) -> None:
        if env.get(loc) == CLOSED and (loc in self.why or not self.is_guard(loc.type)):
            self.again = True
            if self.read is None:
                raise CheckError(word, CODE, f"{f"'{loc.text}'" if loc.token >= 0 else 'this'} {self.why[loc]}")

    def end(self, env: dict[Local, int], gone: set[Local], why: str) -> None:
        for each in self.groups.group(gone):
            if each in env and env[each] != CLOSED and not self.is_guard(each.type):
                env[each] = CLOSED
                self.why[each] = why

    def used(self, env: dict[Local, int], guard: Local, away: bool = False) -> None:
        """A guard is used for more than its object: other threads can have changed that since, or other code can have
        the guard, if it went `away`."""
        self.end(env, self.lent.get(guard, set()), f"belongs to '{guard.text}', which was used for something else "
                                                   f"since: get it from '{guard.text}' again")
        if away:
            env[guard] = CLOSED

    def ensure_closed(self, env: dict[Local, int], locs, word: Word, tail: str) -> None:
        for each in locs:  # a guard that ends takes what it gave with it
            if self.is_guard(each.type):
                self.end(env, self.lent.get(each, set()), f"belongs to '{each.text}', which has ended: use it while "
                                                          f"'{each.text}' lives, or copy it")

    def did(self, node: Core, env: dict[Local, int]) -> None:
        function = releases.called(node)
        for each in self.groups.leads.get(node, set()) & self.handed:  # a later operand can have taken it over
            self.check_alive(env, each, node.word)
        named = {self.root_local(each) for each in handed(node)} if node in self.groups.handed else ()
        for each in self.groups.handed.get(node, ()):
            env[each] = CLOSED
            self.why[each] = (f"{'was' if each in named else 'leads to what was'} handed over to "
                              f"'{function['name'].rpartition('.')[2]}' above, so it can't be used here")
        has = [value if isinstance(value, Local) else self.root_local(value) for value in (
            *(each for each in node.values if isinstance(each, Local)), *(each for _, each in operands(node)))]
        gives = function.get("exclusive") == "self"
        if gives:
            guard, fresh = next(iter(has), None), self.groups.fresh[node]
            if guard is not None and self.is_guard(guard.type) and env.get(guard) != CLOSED:
                self.lent.setdefault(guard, set()).add(fresh)
            else:
                self.brief[fresh] = ("belongs to a guard that has ended: give the guard a name, and use it while the "
                                     "guard lives" if guard is None else
                                     f"belongs to '{guard.text}', which other code can have too: get it from "
                                     f"'{guard.text}' each time")
        if gives or function.get("accessor") == "set" or not (
                function or node.feature.callable == "apply"
                or node.type and self.checker.types[node.type].reference_counted):
            return
        for guard in has:
            if guard is not None and self.is_guard(guard.type):
                own = self.checker.types[self.checker.language.present(guard.type)].module
                self.used(env, guard, function.get("module") != own)

    def expr(self, node: Core, env: dict[Local, int], consume) -> int:
        if node.closure and "captures" in node.closure:
            for each in node.closure["captures"]:
                self.check_alive(env, each.source or each, node.word)
                if self.is_guard(each.type):
                    self.used(env, each.source or each, True)
            return STORED
        if not self.depth:
            self.over = {}
        self.depth += 1
        absent = super().expr(node, env, consume) == ABSENT
        self.depth -= 1
        env.update(dict.fromkeys(declared(node), STORED))  # by a pattern, each time that it matches
        if not self.depth:
            for each, why in self.brief.items():
                self.end(env, {each}, why)
            self.over, self.brief = self.brief, {}
        if node is self.read:
            env[variable(node)], self.again = CLOSED, bool(self.again)
        return ABSENT if absent else STORED

    def eval_init(self, init: Core, env: dict[Local, int]) -> int:
        self.expr(init, env, "transfer")
        guard = self.root_local(init)
        if guard is not None and self.is_guard(guard.type):
            self.used(env, guard, True)
            return CLOSED
        return STORED

    def stmts(self, items: list, env: dict[Local, int] | None, word: Word) -> dict[Local, int] | None:
        """What the caller gives, or a pattern or a handler before a block, is there from the start of the block."""
        inside = every(items)
        new = {each for node in inside for each in node.values if isinstance(each, Local)} - {
            *(env or ()), *(each for node in inside for each in declared(node))}
        after = None if env is None else super().stmts(items, env | dict.fromkeys(new, STORED), word)
        return after and self.within(after, env)

    def stmt(self, node: Core, env: dict[Local, int], owned: list[Local]) -> dict[Local, int] | None:
        self.over = {}
        after = super().stmt(node, env, owned)
        for each, why in self.over.items() if after and declared(node) else ():
            self.end(after, {each}, why)
        owned += [each for each in declared(node) if each not in owned]
        return after
