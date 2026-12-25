"""What one part of a program has alone (`@exclusive`, `E0148`): an object that was handed over to a function, and an
object that belongs to a guard. groups.py finds which variables lead to such an object, and `Handover` follows the
paths through the code, to find a use of one after the object is gone.
"""

from . import releases
from .closes import ABSENT, CLOSED, STORED, ClosesFlow
from .flow_analysis import declared, operands
from .inference import Core
from .symbol_table import CheckError, Local, Type, UserType, Word

CODE = "E0148"
MARK = "'@exclusive'"


def check_override(word: Word, own: dict, base: dict, base_word: str) -> None:
    """A method that replaces another one gives what that one gives, and takes nothing over that it doesn't."""
    if (kept := base.get("exclusive")) and own.get("exclusive") != kept:
        raise CheckError(word, CODE, f"'{word.text}' must keep {MARK} on its result, from '{base_word}'")
    if not {*own.get("exclusive_params", ())} <= {*base.get("exclusive_params", ())}:
        raise CheckError(word, CODE, f"'{word.text}' takes an object over with {MARK}, and '{base_word}' doesn't")


def functions(type: Type) -> list[dict]:
    return [each for all in type.functions.values() for each in all] if isinstance(type, UserType) else []


def hands_over(type: Type) -> bool:
    """Whether a class says of its methods which objects they hand over."""
    return any(each.get("exclusive") or each.get("exclusive_params") for each in functions(type))


def passed(type: Type, function: dict) -> list[str]:
    """The types of what a method takes and returns that both sides go on using."""
    *takes, gives = type.signature(function)
    alone = function.get("exclusive_params", ())
    return [each for at, each in enumerate(takes) if at not in alone] + ([] if function.get("exclusive") else [gives])


def has_shared(types, node: Core, shares) -> bool:
    """Whether what a function gives is new, but not all that is in it: a list and its clone have the same items. A `T`
    or `T?` is all that there is."""
    result, made = releases.called(node)["result"], types[node.type]
    return made.heap and node.type != result and result[0] != "$" and any(map(shares, releases.arguments(made)))


def stores(types, name: str) -> bool:
    """Whether code that is given a value of a type can store an object in what the value leads to. A range of numbers has
    one object, which keeps its memory, and only a native package can name the type of that."""
    return any(releases.counted(types, each) for each in releases.arguments(types[name])) or any(
        not isinstance(types[each], UserType) or not types[each].shape.get("native") or not types[each].shape["abstract"]
        or types[each].shape["access"] == "public" for each in releases.objects(types, name))


def joins(types, node: Core, given: list[str]) -> bool:
    """Whether what a node is given can lead to each other after it."""
    function = releases.called(node)
    return not function or bool(function.get("mutating")) or any(stores(types, each) for each in given)


def handed(node: Core) -> list[Core]:
    """The arguments that a node hands over to the function that it calls."""
    places = releases.called(node).get("exclusive_params", ())
    given = [each for parameter, value in zip(node.feature.parameters, node.values) if parameter.takes == "Arguments"
             for each in value] or [value for _, value in operands(node)][-1:]  # a setter's
    return [given[at] for at in places]


class Handover(ClosesFlow):
    """Where a variable leads to an object that was handed over, or that belongs to a guard which was used for something
    else since, or has ended. A variable is CLOSED from there on until it is assigned again, and a guard is from where
    other code can have it: what it gives then lasts for one expression."""

    def __init__(self, checker, groups):
        super().__init__(checker, [], lambda _, name: (groups.shares(name) or self.is_guard(name), False), "")
        self.groups = groups
        self.why: dict[Local, str] = {}
        self.lent: dict[Local, set[Local]] = {}  # what each guard gave
        self.brief: dict[Local, str] = {}  # what is over with the expression that runs, and why
        self.over: dict[Local, str] = {}  # the same for the expression before
        self.depth = 0

    def is_guard(self, name: str | None) -> bool:
        return bool(name) and any(each.get("exclusive") == "self" for each in functions(
            self.checker.types[self.groups.present(name)]))

    def refuse(self, word: Word, text: str) -> None:
        pass  # nothing here has to be closed

    def closes(self, function: dict, receiver) -> bool:
        return False

    def check_alive(self, env: dict[Local, int], loc: Local, word: Word) -> None:
        if env.get(loc) == CLOSED and not self.is_guard(loc.type):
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

    def left(self, env: dict[Local, int], guards: list[Local]) -> None:
        for each in guards:
            if self.is_guard(each.type):
                self.end(env, self.lent.get(each, set()), f"belongs to '{each.text}', which has ended: use it while "
                                                          f"'{each.text}' lives, or copy it")

    def did(self, node: Core, env: dict[Local, int]) -> None:
        function = releases.called(node)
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
                own = self.checker.types[self.groups.present(guard.type)].module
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
        return ABSENT if absent else STORED

    def eval_init(self, init: Core, env: dict[Local, int]) -> int:
        self.expr(init, env, "transfer")
        guard = self.root_local(init)
        if guard is not None and self.is_guard(guard.type):
            self.used(env, guard, True)
            return CLOSED
        return STORED

    def assign_expr(self, node: Core, env: dict[Local, int]) -> int:
        state = super().assign_expr(node, env)
        guard = self.root_local(node.values[node.feature.assigns[0][0]])
        if guard is not None:
            self.left(env, [guard])
        return state

    def stmt(self, node: Core, env: dict[Local, int], owned: list[Local]) -> dict[Local, int] | None:
        self.over = {}
        after = super().stmt(node, env, owned)
        for each, why in self.over.items() if after and declared(node) else ():
            self.end(after, {each}, why)
        return after

    def stmts(self, items: list, env: dict[Local, int] | None, word: Word) -> dict[Local, int] | None:
        after = super().stmts(items, env, word)
        if after is not None:
            self.left(after, [each for item in items for each in declared(item)])
        return after

    def emit_exit(self, kind: str, env: dict[Local, int], word: Word) -> None:
        frames = self.handlers if kind in ("err", "ret") else [
            each for each in self.loops if each["loop"] or kind == "brk"]
        env, outer = dict(env), frames[-1]["outer"] if frames else ()
        self.left(env, [each for each in env if each not in outer])
        super().emit_exit(kind, env, word)
