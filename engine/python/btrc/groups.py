"""Which nodes of some code have something that other threads could change, or that a thread uses which it started."""

from collections.abc import Callable, Iterable, Iterator
from functools import cache

from . import exclusive, layout, releases, sharing
from .closes import Tasks
from .flow_analysis import every, in_order, marked, variable
from .inference import Core
from .loader import split
from .read_only import writable
from .releases import called, changed, itself, quiet, source, throws
from .restrictions import KEPT, STATIC
from .symbol_table import CheckError, Local, Word

OUTSIDE = Local("", "", True)  # stands for all that a static field, or the caller, can lead to
HIDDEN = Local("", "", True)  # the same for what a cast finds in an object that any thread can use


class Groups:
    """Values that can reach each other are in one group: a variable and what it gets, everything that one call gets,
    and an object and what is stored in it. What the code didn't make is at risk, and so is all that is in a group with
    it, from there on in the order that the code runs. `shares` is whether code that has a value of a type can reach
    something with it that other threads could change, and `unsafe` whether it can do so without a method that hands
    out such a thing.

    A closure for another thread uses the groups of what it captured, until the variable with its task has joined it. A
    task that anything else has isn't joined here, nor is one that is dropped, so the code must have made all that the
    thread uses, because other code could change it later. Where the closure only calls methods that any thread can call
    on an object, that doesn't count, unless other code can change what those methods use. A method that can run on
    another thread, but on one at a time, is one like @dsp, which doesn't say @send itself. If it changes its object,
    nothing else can use that until the thread is joined.

    What other code and such a method do is known only for the whole program, and so is whether anything gets a closure
    from a field to run it later. So this says which types, calls and fields it `asked` that of, and with some of them
    in `suppose` it finds what is an error if they do.

    What a function gives with `@exclusive` is in a group of its own, and so is what it takes with it, as `alone`."""

    def __init__(self, checker, shares: Callable[[str], bool], unsafe: Callable[[str], bool],
                 alone: Iterable[Local] = (), gives: bool = False, suppose: Iterable[Core | str] = ()):
        self.types, self.language, self.tasks = checker.types, checker.language, Tasks(checker)
        self.send = self.language.spell_forbids(self.language.box_effects)
        self.shares = cache(lambda type: shares(type) or self.tasks.has(type) or type and (
            self.language.present(type) in self.suppose))
        self.hides = cache(lambda type: any(map(shares, releases.kept(self.types, type))))
        self.unsafe = lambda type: unsafe(type) or self.language.present(type) in self.suppose
        self.groups: dict[Local, set[Local]] = {}
        self.own: set[Local] = {*alone}
        self.borrowed: set[Local] = set()  # memory the caller still has after a call that any thread can make
        self.fixed: dict[tuple[str, str], Local] = {}  # one for each static field that is made at its first use
        self.statics: dict[Core, set[tuple[str, str]]] = {}  # the nodes with something that such a field leads to
        self.changed: set[tuple[str, str]] = set()  # those of them of which something leaves this code
        self.calls: dict[Core, set[Local]] = {}  # what each call got and gave, if the code starts a thread
        self.beside: dict[Core, list[tuple[list[Core], str]]] = {}  # the nodes that run while a thread uses something
        self.later: dict[tuple[Core, str, str], Word] = {}  # the calls with what a thread uses, and an error
        self.starts = self.passes = False  # whether the code has a closure for another thread, or hands something over
        self.fresh: dict[Core, Local] = {}  # what each call gives with @exclusive
        self.new: set[Core] = set()  # those of these calls whose value nothing else leads to, whatever they were given
        self.lent: set[Local] = set()  # those of them that belong to a guard
        self.handed: dict[Core, set[Local]] = {}  # what each call takes with it, and all that leads there
        self.leads: dict[Core, set[Local]] = {}  # by node, what its other operands lead to
        self.results: list[tuple[Word, set[Local]]] | None = [] if gives else None  # of a function that says it
        self.checker, self.suppose = checker, suppose
        self.asked: dict[Core | str, None] = {}
        self.single: dict[Local, set[Local]] = {}  # the part of `used` that such a method changes
        self.at_risk: dict[Core, str] = {}  # the nodes with something at risk, each with a text that says so
        self.busy: dict[Core, str] = {}  # the same for those with something in use
        self.filled: dict[Core, tuple[str, str, str]] = {}  # both for the ranges that a call can write to, and the
        # first without those parameters of the function whose type says that it writes to them
        self.ending: dict[Local, Local] = {}  # by variable, what stands for it where only the end of a value gets to it
        self.lasts: dict[Local, set[Local]] = {}  # by variable, those of `ending` that the end of its value gets to
        self.ends: dict[Core, tuple[str, str]] = {}  # both for what only the end of a node's value gets to
        self.written: set[Local] = set()  # the ranges that something other than another range has, and can write to
        self.used: dict[Local, set[Local]] = {}  # by what a closure for another thread that a variable has, or a thread
        self.threads: dict[Core, Local] = {}  # one for each node that starts one
        self.kept: dict[Local, Word] = {}  # those with a task that something else than a variable has, and where
        self.dropped: dict[Local, Word] = {}  # those with a task that nothing has any more, and where it was dropped
        self.shown: dict[Local, set[Local]] = {}  # what a thread's code gives as its value, though it didn't make it
        self.thrown: dict[Local, set[Local]] = {}  # what the errors that it throws can have, even when it was joined

    def check(self, code: Core | list) -> None:
        nodes = every(code)
        types = {each.type for node in nodes for each in (node, *node.values) if isinstance(each, Core | Local)}
        self.starts = any(map(self.sent, types))
        self.passes = self.results is not None or exclusive.hands_over(map(called, nodes))
        if any(self.tasks.has(each.type) for each in nodes):
            self.tasks.run(code)
            if not self.tasks.open:  # the code of a closure, which declares nothing
                self.tasks.stmts(code if isinstance(code, list) else [code], {}, nodes[0].word)
        self.reach(code)
        for local, word in self.tasks.words.items():
            for thread in self.group([local]).intersection(self.threads.values()) - self.kept.keys():
                self.dropped.setdefault(thread, word)
        for thread, word in (self.kept | self.dropped).items():
            if thread in self.kept and (shown := self.shown.get(thread)):
                raise CheckError(word, exclusive.CODE, f"this task's value isn't its own, because this function has "
                                                       f"{self.named(shown)} too: join the task here, or have it make "
                                                       f"the value")
            used = self.group(self.used.get(thread, ()))
            self.meet(used, word, exclusive.USED)
            self.meet(used, word, "another thread still uses {} when this function has ended, and a field that all "
                                  "threads share can lead to it", STATIC)
            if any(each is OUTSIDE or self.unsafe(each.type) for each in used - self.own) or (
                    self.group(self.single.get(thread, ())) - self.own):
                way = ("join the task on every way out of the function, as a 'finally' does" if thread in self.dropped
                       else "start the threads with 'parallel for', which waits for them")
                raise CheckError(word, "E0136", f"another thread still uses '{thread.text}' when this function has "
                                                f"ended, and other code could change it then: {way}, or leave what it "
                                                f"does with that to {self.send}code")
        for word, has in self.results or ():
            self.meet(self.group(has), word, exclusive.HANDED)
            if other := self.group(has) - self.own:
                raise CheckError(word, exclusive.CODE, f"{exclusive.MARK} says that only the caller has the result, "
                                                       f"and {self.named(other)} leads to it too")
        for read in [None] * bool(self.handed or self.lent) + exclusive.taken(self.checker, nodes):
            exclusive.Handover(self, read).follow(code, nodes[0].word)

    def named(self, locals: Iterable[Local]) -> str:
        """The first of some variables that the program itself declares, for a message."""
        text = min(locals, key=lambda each: (not each.text, each.token < 0, each.token, each.text)).text
        return f"'{text}'" if text else "this"

    def group(self, locals: Iterable[Local]) -> set[Local]:
        found = set().union(*(self.groups.get(each, {each}) for each in locals))
        return found.union(*(self.lasts.get(each, ()) for each in found))

    def sent(self, value: Core | Local | str | None) -> bool:
        """Whether a value is a closure for another thread, or can be one, or whether that is so of a type's values."""
        type = self.language.present(value.type if isinstance(value, Core | Local) else value)
        return bool(type) and self.language.box_effects <= self.types[type].forbids

    def supposed(self, what: Core | str) -> bool:
        self.asked[what] = None
        return what in self.suppose

    def alone(self, closure: Core | Local) -> set[Local]:
        """The variables with an object that a closure for another thread changes by a method for one at a time, or with
        memory that it writes to."""
        if (held := closure if isinstance(closure, Local) else variable(closure)) is not None:
            return self.single.get(held, set())
        made = itself(self.language, closure)
        found = self.fills(made) if made.closure else set()
        for each in every(closure):
            if sharing.one_at_a_time(self.language, called(each)) and self.supposed(each):
                has = sharing.variables([each])
                taken = {local.source or local for local in (closure.closure or {}).get("captures", ())} or has
                found |= {local for local in has & taken or taken if self.shares(local.type)}
        return found

    def inside(self, closure: Core) -> Groups:
        """The groups of a closure's own code. What calls it gives it the ranges that it can write to."""
        own = [each for each in closure.closure.get("param_locals", ()) if writable(self.types, each.type)]
        found = Groups(self.checker, self.shares, self.unsafe, own, True)
        found.reach(marked(closure, "body"))
        return found

    def fills(self, closure: Core) -> set[Local]:
        """The variables with memory that a closure writes to, though its own code didn't make it."""
        if "captures" not in closure.closure:  # a method of an object
            return sharing.variables(sharing.filled(self.types, closure))
        nodes, inside = every(marked(closure, "body")), self.inside(closure)
        found = sharing.variables([each for node in nodes for each in sharing.filled(self.types, node)]).union(
            *(self.fills(each) for each in nodes if "captures" in (each.closure or ())))
        return (inside.group(found) - inside.own).intersection(
            [*closure.closure["captures"], *closure.closure["param_locals"]])

    def vouched(self, closure: Core) -> set[Local]:
        """The variables that a closure has only to call methods on them that any thread can call."""
        nodes = every(closure)
        sends = [each for each in nodes if called(each).get("object")
                 and self.language.box_effects <= set(called(each).get("forbids", ()))]
        fine = {each for node in sends for each in (node, node.values[0]) if isinstance(each, Core)}
        uses = [(value, node in fine) for node in nodes for value in node.values if isinstance(value, Local)]
        return {each for each, good in uses if good and not self.supposed(self.language.present(each.type))} - {
            each for each, good in uses if not good}

    def reach(self, node, matched: Iterable[Local] = ()) -> set[Local]:
        """The variables with an object that a value can have in it or belong to. `matched` are those of the value
        that a pattern takes apart."""
        if isinstance(node, list):
            return set().union(*[self.reach(each, matched) for each in node])
        if isinstance(node, Local):
            return {node} if self.shares(node.type) or node in self.groups else self.used.get(node, set())
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return set()
        given, function = [each for _, each in in_order(node)], called(node)
        if node.feature.callable == "statements" and node.closure is not None:  # its code is checked by itself
            values, inner, made = [*node.closure["captures"]], [], set()  # its parameters are new in each call
        else:
            pairs = [*zip(node.feature.parameters, node.values)]
            values = [value for parameter, value in pairs if isinstance(value, Local) or parameter.has("binds")]
            inner = [(value, parameter.has("matches")) for parameter, value in pairs
                     if parameter.takes == "code" and not parameter.has("binds")]
            made = {value for each in [node, *every([value for parameter, value in pairs if parameter.has("binds")])]
                    for parameter, value in zip(each.feature.parameters, each.values)
                    if isinstance(value, Local) and not value.borrowed and (
                        parameter.has("declares") or each.feature.generated == "temporary")}
        for each in made:
            self.renew(each)
        for _ in range(1 + node.feature.loops):  # what the end of a loop's body does counts at its start
            operands = [(each, self.reach(each)) for each in given]
            for each in exclusive.handed(node) if function.get("exclusive_params") else ():
                self.hand(node, each, next(has for other, has in operands if other is each))
                operands = [(other, has) for other, has in operands if other is not each]
            self.leads[node] = self.reach(values).union(*(has for each, has in operands if self.shares(each.type)))
            reached = {*matched}.union(self.reach(values), *(has for _, has in operands))
            reached |= {each for each in made if self.shares(each.type) or reached and (
                self.runs(each.type) or self.keeps(each.type, reached))}
            shared = (field := layout.static_field(self.types, node)) and self.shares(node.type)
            if shared and field.made:
                at = field.owner.module, f"{field.owner.word}.{field.name}"
                reached.add(self.fixed.setdefault(at, Local(field.name, "", False)))
            elif shared and not field.constant or (
                    node.feature.exits and reached and not any(self.tasks.has(each.type) for each in given)):
                if self.results is not None and marked(node, "result") is not None:
                    self.results.append((node.word, reached))
                else:
                    reached.add(OUTSIDE)
            if sharing.uncovers(node, self.shares):
                reached.add(HIDDEN)
            operands = [(each, self.reach(each)) for each in values if isinstance(each, Local)
                        and each not in made] + operands
            self.written.update(*(self.group(has) for each, has in operands if sharing.passes_on(
                self.types, node, each, self.shares)))
            reached = self.follow(node, operands, reached)
            self.mark(node, reached, bool(made))
            if filled := sharing.filled(self.types, node):
                filled = self.group([one for each, has in operands if each in filled for one in has])
                said = {each for each in filled if each.borrowed and writable(self.types, each.type)
                        and each.type not in self.checker.table.own["types"]}  # what calls this function sees that
                self.filled[node] = self.risk(filled), self.in_use(node, filled), self.risk(filled - said)
            if (self.starts or self.passes) and function.get("module"):
                got = self.calls.setdefault(node, set())
                if not function.get("exclusive"):
                    type = "" if node.type is None or self.tasks.has(node.type) else node.type
                    result = self.fresh.setdefault(node, Local("", type, True))
                    self.renew(result)
                    reached = reached | {result}
                got |= self.group(reached)
                self.meet(got if got & self.lent else set(), node.word, exclusive.LOCKED)
            for each, matches in inner:
                self.reach(each, reached if matches else self.fails(node, each))
            if function.get("exclusive") and node.feature.callable not in ("reference", "bound"):
                reached = {self.give(node, function)}.union(
                    reached if exclusive.has_shared(self.types, node, self.shares) else (),
                    *(self.shown.get(each, ()) for each in self.group(reached)))
                self.new |= {node} if self.group(reached) <= self.own else set()
        if node.type is not None and self.sent(node):
            if node.feature.callable in ("statements", "bound"):
                reached -= self.vouched(node) - self.alone(node)
            else:  # an object gives only closures that were checked when it got them
                reached = self.reach([each for each in (*values, *given) if not self.shares(each.type)])
            return {each for each in reached if self.unsafe(each.type)} | reached & self.alone(node)
        if node.type is None or self.shares(node.type) or self.keeps(node.type, reached):
            return reached if node.type is not None else set()
        if not reached or not self.runs(node.type):
            return set()
        found = set().union(*(self.lasts.get(each, ()) for each in reached))
        for each in reached:
            if not each.type and each in self.own:  # a thread, or what stands for a variable already
                found.add(each)
            elif not each.type or self.shares(each.type):
                found.add(self.ending.setdefault(each, Local(each.text, "", False)))
        self.own |= found
        return found

    def keeps(self, type: str, reached: set[Local]) -> bool:
        """Whether a value that any thread can use may have in it what it was given, and its methods read what other
        code can change."""
        return (self.starts or self.passes) and not reached <= {*self.ending.values()} and (
            self.hides(type) and self.supposed(self.language.present(type)))

    def given(self, value: Core | Local) -> bool:
        """Whether other code than this can have what a value leads to."""
        return value not in self.new and (value in self.at_risk or value in self.statics)

    def runs(self, type: str) -> bool:
        """Whether the end of a value of a type can run code of the program's, which can change what the value was given
        even if nothing else can get to that through the value."""
        type = self.language.present(type)
        return not (self.language.box_effects <= self.types[type].forbids or quiet(self.types, type, True))

    def fails(self, node: Core, handlers: Core | list) -> set[Local]:
        """The variables that can lead to the errors that some handlers of a node get."""
        _, guarded, caught, _ = node.feature.handles or (None, 0, 0, 0)
        found: set[Local] = set()
        for each in every(node.values[guarded]) if caught and node.values[caught] is handlers else ():
            if throws(self.types, each):
                found.update(local for one in every(each) for local in one.values if isinstance(local, Local)
                             and local.type not in self.language.texts and self.types[local.type].reference_counted)
        return found.union(*(self.thrown.get(each, ()) for each in self.group(found)))

    def give(self, node: Core, function: dict) -> Local:
        """A variable for what a call gives with @exclusive, a new one in each round of a loop."""
        first = next((each for each in node.values if isinstance(each, Core | Local)), None)
        on = first if isinstance(first, Local) else variable(source(self.types, first)) if first else None
        name = (f"{on.text}." if on else "") + function["name"].rpartition(".")[2]
        fresh = self.fresh.setdefault(node, Local(name, node.type, True))
        self.renew(fresh)
        if function["exclusive"] == "self":
            self.lent.add(fresh)
        return fresh

    def renew(self, local: Local) -> None:
        """Takes a variable out of its group, since each round of a loop makes a new one."""
        rest = self.groups.pop(local, set())
        rest.discard(local)
        self.lasts.pop(local, None)
        for got in self.calls.values():
            if local in got:
                got.discard(local)
                got |= rest
        self.own.add(local)

    def hand(self, node: Core, value: Core, has: set[Local]) -> None:
        """Hands a value over to the function that a node calls, or refuses it if other code can go on using it."""
        group, to = self.group(has), f"handed over to '{called(node)['name'].rpartition('.')[2]}'"
        self.keep(group, value.word, f"it can't be {to}")
        if other := group - self.own:
            why = (f"{self.named(other)} came from the caller, which can go on using it: mark the parameter with "
                   f"{exclusive.MARK}, or hand over a copy" if all(each.borrowed and each.text for each in other) and (
                       self.checker.object not in other) else
                   f"{self.named(other)} leads to it too: hand over an object that was made here, or a copy")
            raise CheckError(value.word, exclusive.CODE, f"this can't be {to}, because {why}")
        if why := self.in_use(node, group):
            raise CheckError(value.word, exclusive.CODE, f"this can't be {to}{why}")
        self.meet(group, value.word, exclusive.HANDED)
        self.handed.setdefault(node, set()).update(group)

    def keep(self, group: set[Local], word: Word, why: str) -> None:
        """Refuses code that lets something out of its guard."""
        if lent := group & self.lent:
            raise CheckError(word, exclusive.CODE, f"{self.named(lent)} belongs to a guard, so {why}: copy it")

    def shows(self, closure: Core | Local) -> set[Local]:
        """What a closure for another thread has as its value, or in it, though its own code didn't make it."""
        if (held := closure if isinstance(closure, Local) else variable(closure)) is not None:
            return self.shown.get(held, set())
        result = next(iter(split(self.language.present(closure.type))[1]), None)
        if not closure.closure or not result or not self.shares(result):
            return set()
        inside = self.inside(closure)
        return {each.source or each for _, has in inside.results for each in inside.group(has) - inside.own}

    def follow(self, node: Core, operands: list[tuple], reached: set[Local]) -> set[Local]:
        """What a node does with threads: it starts one, or passes a task on. Returns what it reaches with them."""
        feature, function = node.feature, called(node)
        if variable(node) is not None or source(self.types, node) is not node or self.sent(node) or (
                feature in (*self.language.implicit, *self.language.narrowed)):
            return reached
        if self.borrowed and feature.assigns:
            exclusive.check_store(self, node, operands)
        place = next((node.values[to] for to, _ in feature.assigns), marked(node, "declares"))
        to = place if isinstance(place, Local) else variable(place)
        if to is not None and not (to.borrowed or to in self.own) and self.tasks.has(to.type):
            to = None  # a closure's code gives a task to a variable from outside, and can't join it
        bound = to is not None and to.module is None and self.tasks.has(to.type)
        receiver = operands[0][0] if operands and function.get("object") and not function.get("constructor") else None
        kept = feature.exits or function or place is not None or feature.callable == "statements" or (
            node.type is not None and self.types[node.type].reference_counted)
        for value, has in operands:
            if self.sent(value) and not (feature.callable == "apply" and value is operands[0][0]):
                reached = reached - has.difference(*(other for each, other in operands if not self.sent(each)))
                kind = self.types[self.language.present(value.type)]
                if to is None and not self.tasks.has(node.type) and kind.forbids == self.language.box_effects and (
                        one := self.alone(value)):
                    raise CheckError(node.word, "E0136", f"this function can run it on several threads at once, and "
                                                         f"{self.change()} {self.named(one)}")
                waits = sharing.waits(self.language, function)
                if to or not waits:
                    self.keep(self.group(has), node.word, "another thread can't have it")
                if to is not None:
                    self.used[to], self.shown[to], self.single[to] = has, self.shows(value), self.alone(value)
                    self.thrown[to] = has
                elif has and not waits and (not isinstance(place, Core) or not sharing.field_of(self.types, place)
                                            or self.supposed(place)):  # a part of it, or a field that something reads
                    thread = self.threads.setdefault(node, Local(self.named(has).strip("'"), "", False))
                    self.thrown[thread] = self.used[thread] = self.used.get(thread, set()) | self.group(has)
                    self.shown[thread] = self.shown.get(thread, set()) | self.shows(value)
                    self.single[thread] = self.single.get(thread, set()) | self.alone(value)
                    if self.tasks.has(node.type):
                        self.own.add(thread)
                        reached = reached | {thread}
                    else:
                        self.kept[thread] = node.word
            elif self.tasks.has(value.type):
                if value is receiver and function.get("effects"):
                    reached = reached.union(*(self.shown.get(each, ()) for each in self.group(has)))
                    for thread in has - self.kept.keys():
                        self.used.pop(thread, None)
                elif feature is self.language.expr_stmt:
                    self.dropped.update((each, node.word) for each in self.group(has) if each in self.used and not any(
                        self.tasks.has(other.type) for other in self.group([each])))
                elif kept and value is not receiver and not bound:
                    threads = [each for each in self.threads.values() if each in self.group(has)]
                    self.kept.update((each, node.word) for each in threads)
                    self.own.difference_update(threads if feature.exits else ())
        return reached

    def mark(self, node: Core, reached: set[Local], declares: bool) -> None:
        """Puts what a node has in one group, and says what that means for the node."""
        group = self.group(reached)
        names = {each for each in (node.closure or {}).get("captures", node.values) if isinstance(each, Local)}
        given = {each.type for each in (*names, *(each for _, each in in_order(node))) if each.type}
        shared = [*filter(self.shares, given)]
        if declares or exclusive.joins(self.types, node, shared):
            lasts = group.intersection(self.ending.values())  # not the same objects: two values can end with one
            has = self.group({each for each in reached if not each.type or exclusive.stores(self.types, each.type)} if (
                sharing.vouches(self.language, called(node))) else reached) - lasts  # it says so if it keeps memory
            self.groups.update(dict.fromkeys(has, has))
            self.lasts.update((each, self.lasts.get(each, set()) | lasts) for each in has if lasts)
        places = [each for at, each in enumerate(node.values) if isinstance(each, Core) and (
            node.feature.annotation("lvalue") or at in changed(node))]
        for found in (self.at_risk, self.busy, self.statics):
            found.update((node, found[each]) for each in places if each in found)
        lasts = self.group(each for each, last in self.ending.items() if last in group)
        if lasts:
            self.ends[node] = self.in_use(node, lasts), self.risk(lasts)
        held = {field: each for field, each in self.fixed.items() if each in group}
        if held:
            self.statics[node] = self.statics.get(node, set()) | held.keys()
            if node.feature.exits or node.feature.callable in ("statements", "bound") and not self.sent(node) or any(
                    variable(node.values[at]) not in {None, *self.own} for at, _ in node.feature.assigns):
                self.changed.update(held)
        if not group <= self.own.union(held.values()):
            self.keep(group, node.word, "it can't be stored or returned, and nothing else can lead to it")
            self.at_risk[node] = self.risk(group if self.checker.table.native else {
                each for each in group if each in self.written or not sharing.is_range(self.types, each.type)
                or exclusive.stores(self.types, each.type)})  # nothing writes to a range that is only read
        if why := self.in_use(node, group):
            self.busy[node] = why
        self.meet(group if group & self.lent else set(), node.word, exclusive.LOCKED)
        for used, until in self.running(node):  # a static field can lead to what the caller or a call has given
            self.meet(used, node.word, exclusive.USED)
            calls = [] if used - self.own else [call for call, got in self.calls.items() if got & used]
            if used - self.own or calls:
                self.beside.setdefault(node, []).append((calls, f"another thread uses {self.named(used)}{until}, and "))
        if one := self.group({each for each in names if self.shares(each.type) and not self.tasks.has(each.type)}) & {
                each for thread in self.threads.values() for each in self.group(self.single.get(thread, ()))}:
            if not node.feature.declares and (why := self.in_use(node, one)):
                raise CheckError(node.word, "E0136", f"this can't be used here{why}, and {self.change()} it")

    def meet(self, used: set[Local], word: Word, why: str, fact: str = KEPT) -> None:
        """Notes what is an error if a call that got something of a group has given C a closure, which C can call
        whenever this thread runs code of C, or if another `fact` is so."""
        for call in [call for call, got in self.calls.items() if got & used]:
            self.later.setdefault((call, fact, why.format(self.named(used))), word)

    def risk(self, group: set[Local]) -> str:
        """Why other threads can change something in a group, or "" if none can."""
        return f": another thread can use {self.named(group - self.own)} too, so leave that to an Atomic, or to " \
               f"{self.send}code" if group - self.own else ""

    def change(self) -> str:
        """What a method for one thread at a time does, for a message."""
        name = next((fn["name"] for each in self.suppose if isinstance(each, Core) and (fn := called(each))), "")
        return f"'{name}', which doesn't say {self.send.strip()}, changes" if name else "it writes to"

    def in_use(self, node: Core, group: set[Local]) -> str:
        """Why something in a group is in use by a thread when a node runs, or could be."""
        why = ""
        for used, until in self.running(node):
            both = {each for each in used & group if each.text or each not in self.fresh.values()}
            given = used if HIDDEN in group else used - self.own if group - self.own else ()  # maybe the same object
            if both or given:
                why = f": another thread uses {self.named(both or given)}" + (
                    "" if both else ", which this could change too,") + until
        return why

    def running(self, node: Core) -> Iterator[tuple[set[Local], str]]:
        """What each thread uses that can run while a node does, with a text that says for how long."""
        left, now = self.tasks.left, self.tasks.open.get(node)
        for thread in self.threads.values():
            holders = {each for each in self.group([thread]) if self.tasks.has(each.type) and thread not in self.kept}
            open = {each for each in holders if now is None or each in now or left.get(each) in now}
            if open or not holders:
                yield self.group(self.used.get(thread, ())), ", and no variable has its task" if not open or (
                    now is not None and not open & now) else f" until {self.named(open)} is joined"
