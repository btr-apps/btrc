"""Which nodes of some code have something that other threads could change, or that a thread uses which it started."""

from collections.abc import Callable, Iterable

from . import layout
from .closes import UNCLOSED, ClosesFlow
from .flow_analysis import every, in_order, marked, variable
from .inference import Core
from .loader import Language, split
from .releases import called, changed, source
from .symbol_table import CheckError, Local, Word

OUTSIDE = Local("", "", True)  # stands for all that a static field, or the caller, can lead to


def present(language: Language, type: str | None) -> str:
    """The type of an optional's value where there is one, or the type itself."""
    head, arguments = split(type or "")
    return arguments[0] if head in language.flattens else type or ""


class Tasks(ClosesFlow):
    """Where a variable can have a task that nothing has joined yet. A method of a task that has an effect joins it,
    and so does its destructor, so nothing here is an error."""

    def __init__(self, checker):
        super().__init__(checker, [], lambda checker, type: (self.has(type), type not in self.names), "")
        self.names = checker.language.tasks
        self.open: dict[Core, set[Local]] = {}  # the variables with such a task after each node

    def has(self, type: str | None) -> bool:
        """Whether a value of a type is a task, or can be one."""
        return split(present(self.checker.language, type))[0] in self.names

    def refuse(self, word: Word, text: str) -> None:
        pass

    def closes(self, function: dict, receiver) -> bool:
        return isinstance(receiver, Core | Local) and self.has(receiver.type) and bool(function.get("effects"))

    def saw(self, node: Core, env: dict[Local, int] | None) -> None:
        open = self.open.setdefault(node, set())
        open.update(each for each, state in (env or {}).items() if state in UNCLOSED)

    def expr(self, node: Core, env: dict[Local, int], consume) -> int | None:
        state = None if node.closure and "captures" in node.closure else super().expr(node, env, consume)
        self.saw(node, env)
        return state

    def assign_expr(self, node: Core, env: dict[Local, int]) -> int:
        state = super().assign_expr(node, env)
        self.saw(node.values[node.feature.assigns[0][0]], env)  # the place is written to after the value is there
        return state

    def stmt(self, node: Core, env: dict[Local, int], owned: list[Local]) -> dict[Local, int] | None:
        after = super().stmt(node, env, owned)
        self.saw(node, after)
        return after


class Groups:
    """Values that can reach each other are in one group: a variable and what it gets, everything that one call gets,
    and an object and what is stored in it. What the code didn't make is at risk, and so is all that is in a group with
    it, from there on in the order that the code runs. `shares` is whether code that has a value of a type can reach
    something with it that other threads could change, and `unsafe` whether it can do so without a method that hands
    out such a thing.

    A closure for another thread uses the groups of what it captured, until the variable with its task has joined it or
    ends. A task that anything else has isn't joined here, and unless that ends with the code too, the code must have
    made all that the thread uses, because other code could change it later. Where the closure only calls methods that
    any thread can call on an object, that doesn't count: their author answers for what they do with it."""

    def __init__(self, checker, shares: Callable[[str], bool], unsafe: Callable[[str], bool]):
        self.types, self.language, self.tasks = checker.types, checker.language, Tasks(checker)
        self.send = self.language.spell_forbids(self.language.box_effects)
        self.shares, self.unsafe = lambda type: shares(type) or self.tasks.has(type), unsafe
        self.groups: dict[Local, set[Local]] = {}
        self.own: set[Local] = set()
        self.at_risk: dict[Core, str] = {}  # the nodes with something at risk, each with a text that says so
        self.busy: dict[Core, str] = {}  # the same for those with something in use
        self.used: dict[Local, set[Local]] = {}  # by what a closure for another thread that a variable has, or a thread
        self.threads: dict[Core, Local] = {}  # one for each node that starts one
        self.kept: dict[Local, Word] = {}  # those with a task that something else than a variable has, and where

    def check(self, code: Core | list) -> None:
        nodes = every(code)
        if any(self.tasks.has(each.type) for each in nodes):
            self.tasks.run(code)
            if not self.tasks.open:  # the code of a closure, which declares nothing
                self.tasks.stmts(code if isinstance(code, list) else [code], {}, nodes[0].word)
        self.reach(code)
        for thread, word in self.kept.items():
            if not self.group([thread]) <= self.own and any(each is OUTSIDE or self.unsafe(each.type)
                                                            for each in self.group(self.used[thread]) - self.own):
                raise CheckError(word, "E0136", f"another thread still uses '{thread.text}' when this function has "
                                                f"ended, and other code could change it then: join the thread here, or "
                                                f"leave what it does with that to {self.send}code")

    def named(self, locals: Iterable[Local]) -> str:
        """The first of some variables that the program itself declares, for a message."""
        text = min(locals, key=lambda each: (each.token < 0, each.token, each.text)).text
        return f"'{text}'" if text else "this"

    def group(self, locals: Iterable[Local]) -> set[Local]:
        return set().union(*(self.groups.get(each, {each}) for each in locals))

    def sent(self, value: Core | Local) -> bool:
        """Whether a value is a closure for another thread, or can be one."""
        type = present(self.language, value.type)
        return bool(type) and self.language.box_effects <= self.types[type].forbids

    def vouched(self, closure: Core) -> set[Local]:
        """The variables that a closure has only to call methods on them that any thread can call."""
        nodes = every(closure)
        sends = [each for each in nodes if called(each).get("object")
                 and self.language.box_effects <= set(called(each).get("forbids", ()))]
        fine = {each for node in sends for each in (node, node.values[0]) if isinstance(each, Core)}
        uses = [(value, node in fine) for node in nodes for value in node.values if isinstance(value, Local)]
        return {each for each, good in uses if good} - {each for each, good in uses if not good}

    def reach(self, node, matched: Iterable[Local] = ()) -> set[Local]:
        """The variables with an object that a value can have in it or belong to. `matched` are those of the value
        that a pattern takes apart."""
        if isinstance(node, list):
            return set().union(*[self.reach(each, matched) for each in node])
        if isinstance(node, Local):
            return {node} if self.shares(node.type) else self.used.get(node, set())
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return set()
        given = [each for _, each in in_order(node)]
        if node.feature.callable == "statements" and node.closure is not None:  # its code is checked by itself
            values, inner, made = [*node.closure["captures"]], [], set()  # its parameters are new in each call
        else:
            pairs = [*zip(node.feature.parameters, node.values)]
            values = [value for parameter, value in pairs if isinstance(value, Local) or parameter.has("binds")]
            inner = [(value, parameter.has("matches")) for parameter, value in pairs
                     if parameter.takes == "code" and not parameter.has("binds")]
            made = {value for each in [node, *every([value for parameter, value in pairs if parameter.has("binds")])]
                    if all(parameter.subtype is None for parameter in each.feature.parameters)  # not a caught error
                    for parameter, value in zip(each.feature.parameters, each.values)
                    if isinstance(value, Local) and not value.borrowed and (
                        parameter.has("declares") or each.feature.generated == "temporary")}
        self.own.update(made)
        for each in made:  # a new one in each round of a loop
            self.groups.pop(each, set()).discard(each)
        for _ in range(1 + node.feature.loops):  # what the end of a loop's body does counts at its start
            operands = [(each, self.reach(each)) for each in given]
            reached = {each for each in made if self.shares(each.type)}.union(
                matched, self.reach(values), *(has for _, has in operands))
            if (field := layout.static_field(self.types, node)) and not field[2] and self.shares(node.type) or (
                    node.feature.exits and reached and not any(self.tasks.has(each.type) for each in given)):
                reached.add(OUTSIDE)
            reached = self.follow(node, [(each, self.reach(each)) for each in values if isinstance(each, Local)
                                         and each not in made] + operands, reached)
            self.mark(node, reached)
            for each, matches in inner:
                self.reach(each, reached if matches else ())
        if node.type is not None and self.sent(node):
            if node.feature.callable in ("statements", "bound"):
                reached -= self.vouched(node)
            else:  # an object gives only closures that were checked when it got them
                reached = self.reach([each for each in (*values, *given) if not self.shares(each.type)])
            return {each for each in reached if self.unsafe(each.type)}
        return reached if node.type is not None and self.shares(node.type) else set()

    def follow(self, node: Core, operands: list[tuple], reached: set[Local]) -> set[Local]:
        """What a node does with threads: it starts one, or passes a task on. Returns what it reaches with them."""
        feature, function, shorthand = node.feature, called(node), node.word.expansion.feature
        if variable(node) is not None or source(self.types, node) is not node or self.sent(node) or (
                feature in (*self.language.implicit, *self.language.narrowed)):
            return reached
        place = next((node.values[to] for to, _ in feature.assigns), marked(node, "declares"))
        to = place if isinstance(place, Local) else variable(place)
        bound = to is not None and to.module is None and self.tasks.has(to.type)
        receiver = operands[0][0] if operands and function.get("object") and not function.get("constructor") else None
        kept = feature.exits or function or place is not None or feature.callable == "statements" or (
            node.type is not None and self.types[node.type].reference_counted)
        for value, has in operands:
            if self.sent(value) and not (feature.callable == "apply" and value is operands[0][0]):
                reached = reached - has
                if to is not None:
                    self.used[to] = has
                elif has and (shorthand is None or shorthand.kind != self.language.statement_kind):  # it's a part of it
                    thread = self.threads.setdefault(node, Local(self.named(has).strip("'"), "", False))
                    self.used[thread] = self.used.get(thread, set()) | self.group(has)
                    if self.tasks.has(node.type):
                        self.own.add(thread)
                        reached = reached | {thread}
                    else:
                        self.kept[thread] = node.word
            elif self.tasks.has(value.type):
                if feature is self.language.expr_stmt or value is receiver and function.get("effects"):
                    for thread in has - self.kept.keys():
                        self.used.pop(thread, None)
                elif kept and value is not receiver and not bound:
                    threads = [each for each in self.threads.values() if each in self.group(has)]
                    self.kept.update((each, node.word) for each in threads)
                    self.own.difference_update(threads if feature.exits else ())
        return reached

    def mark(self, node: Core, reached: set[Local]) -> None:
        """Puts what a node has in one group, and says what that means for the node."""
        group = self.group(reached)
        self.groups.update(dict.fromkeys(group, group))
        places = [each for at, each in enumerate(node.values) if isinstance(each, Core) and (
            node.feature.annotation("lvalue") or at in changed(node))]
        for found in (self.at_risk, self.busy):
            found.update((node, found[each]) for each in places if each in found)
        if not group <= self.own:
            self.at_risk[node] = (f": another thread can use {self.named(group - self.own)} too, so leave that to "
                                      f"an Atomic, or to {self.send}code")
        for thread in self.threads.values():
            holders = {each for each in self.group([thread]) if self.tasks.has(each.type) and thread not in self.kept}
            open = holders & self.tasks.open.get(node, holders)
            used = self.group(self.used.get(thread, ()))
            both, given = used & group, used - self.own if group - self.own else ()  # they may be the same object
            if (both or given) and (open or not holders):
                self.busy[node] = f": another thread uses {self.named(both or given)}" + (
                    "" if both else ", which this could change too,") + (
                    f" until {self.named(open)} is joined or ends" if open else ", and no variable has its task")
