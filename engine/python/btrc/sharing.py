"""What code does with the objects in fields, for the rule of what a thread can keep without an end: an object of which
nothing that its `@send` code reads or hands out can be changed by other code. effects.py puts these facts into a
function's summary, and effect_graph.py asks `unsafe` about the types of a whole program."""

from collections.abc import Callable, Iterable, Iterator
from functools import cache
from typing import Any

from . import exclusive, releases
from .flow_analysis import declared, every, in_order, marked, variable, within
from .inference import Core
from .loader import VALUE, split
from .read_only import stored, writable
from .restrictions import STATIC
from .symbol_table import Local, TypeParameter, UserType

READ, CHANGED, OUT = "", "=", ">"  # code for any thread has the field, other code changes it, or hands its object out
LAST = "~"  # a destructor has the field, on the thread that has the object last
FILLED = "~="  # a constructor or destructor changes what is in its object's field
HELD = ">~"  # something else than the object can have what is in its field, as far as the code shows
SHOWN = ">="  # code hands out the range in the field as a read-only one, through which nothing can change
ITEM = ">."  # code hands out an item of the list in the field, and not the list
SENT = ("", "", 0, False)  # in place of a type, for a closure that any thread can run
GIVEN = ("", "", 1, False)  # the same for the type arguments of the type that has the field
READS = (("", "", 2, False),)  # in place of all the types in a field, for a range that is read-only from there on
ITEMS = ("", "", 3, False)  # before the types of an item, in place of those of the list that it was in


def vouches(language, function: dict) -> bool:
    """Whether a function says itself that any thread can call it, and not just something that includes that."""
    return any({*language.by_name[each].forbids} == language.box_effects for each in function.get("promises", ()))


def one_at_a_time(language, function: dict) -> bool:
    """Whether another thread can call a function, but only one thread at a time: the code that starts the thread has to
    give the object to no other one."""
    return language.box_effects <= {*function.get("forbids", ())} and not vouches(language, function)


def ways(pairs: Iterable[tuple]) -> Callable[[Any], Iterable]:
    """What some pairs lead to from the first thing of each."""
    found: dict[Any, list] = {}
    for one, other in pairs:
        found.setdefault(one, []).append(other)
    return lambda each: found.get(each, ())


def reached(start: Iterable, ahead: Callable[[Any], Iterable]) -> list:
    """Some things, and after them all that `ahead` leads to from there."""
    found = dict.fromkeys(start)
    todo = [*found]
    for each in todo:
        more = dict.fromkeys(other for other in ahead(each) if other not in found)
        found.update(more)
        todo += more
    return todo


def waits(language, function: dict) -> bool:
    """Whether a function has let every thread end that can run a closure it gets, when it returns: one in the package
    of the tasks, which says that it waits for threads."""
    return not language.waits.isdisjoint(function.get("effects", ())) and any(
        function["module"].startswith(task.rsplit(".", 2)[0] + ".") for task in language.tasks)


def alone(checker, declaration: Core) -> Local | None:
    """The object that a constructor makes, which no other thread has yet, or that a destructor ends, which none has any
    more. A destructor declares nothing."""
    body = within(declaration, lambda parameter: parameter.has("body"))
    return checker.object if checker.table.own.get("constructor") or body and not body.feature.declares else None


def shares(checker, name: str, seen: tuple[str, ...] = (), inside: bool = True) -> bool:
    """Whether code that is given a value of a type can reach something with it that other threads
    could change: an object, but for text and one that all it can do with is @send, or a closure
    that isn't. A const field is as safe as what is in it. `inside` asks for a type argument, and
    what such a function takes or returns, too."""
    types, wanted = checker.types, checker.language.box_effects
    if name in seen or name in checker.language.texts or name not in types or not types[name].reference_counted:
        return False
    seen = (*seen, name)
    given = [] if exclusive.hands_over(exclusive.functions(types[name])) else list(releases.arguments(types[name]))
    if isinstance(types[name], TypeParameter):
        return True
    for each in releases.objects(types, name):
        if each in checker.language.texts:
            continue
        if not isinstance(types[each], UserType):
            if not wanted <= types[each].forbids:
                return True
            given += releases.arguments(types[each])
            continue
        for type in [types[each], *types.inherited(each)]:
            members = [(field, info[1], None) for field, info in type.fields.items()]
            members += [(function["name"], function["access"], function) for all in type.functions.values()
                        for function in all if function["object"] and not function.get("constructor") or any(
                            type.name in releases.objects(types, one)
                            for one in function["parameters"] if one in types)]
            for member, access, function in members:
                if checker.table.hidden(checker.declared, member, access, type.shape["package"], type.name) or (
                        function and function.get("abstract") and not types[each].shape["abstract"]):
                    continue  # no one can use it, or the type has another function with the code for it
                if function is None:
                    if member not in type.shape.get("consts", ()) or shares(
                            checker, type.fields[member][0], seen, inside):
                        return True
                elif vouches(checker.language, function):
                    given += exclusive.passed(type, function)
                else:
                    return True
    return inside and any(shares(checker, each, seen) for each in given)


def risk_of(checker, item: Core, given: Iterable[str]) -> str:
    """Why a closure could change what other threads use: the type of the first such thing that it takes. What gives
    it a range lets it write to that."""
    types = checker.types
    taken = [*releases.taken(item), *(each for each in given if not writable(types, each))]
    if shared := next((each for each in taken if shares(checker, each)), None):
        return f": the closure has a '{checker.language.spell(shared)}', which another thread can change"
    errors = any(types[each].reference_counted for each in taken) and any(each.feature.handles for each in every(item))
    return ": another thread can get the same error" * errors


def gives_closure(checker, node: Core) -> bool:
    """Whether a node gives C a closure that can change what other threads use, or declares a function with which C
    calls such a closure."""
    types, language = checker.types, checker.language
    names = [name for each in node.values for name in (each.get("parameters", ()) if isinstance(each, dict) else [
        each.type] if isinstance(each, Core) and variable(each) is not checker.object else ())]
    return node.feature.annotation("extern") is not None and any(
        language.closure_category in types[each].categories and not language.box_effects <= types[each].forbids
        for name in names if name and name in types for each in releases.kept(types, name))


def changing(checker, call: Core, ends: dict, conditions: Callable) -> list[tuple]:
    """How a closure that a call gets can change something, as what has to be so for that: nothing for one that is
    written elsewhere. `ends` has the nodes that end objects, and `conditions` says what a call can be."""
    types, language = checker.types, checker.language
    known = [each for each in (releases.itself(language, one) for one in releases.gets(call))
             if any(language.closure_category in types[one].categories for one in releases.objects(types, each.type))]
    if not known or any(each.feature.callable != "statements" for each in known):
        return [()]
    nodes = [one for each in known for one in every(marked(each, "body"))]
    if any(releases.writes(types, one, None) or filled(types, one) or ends.get(one)
           or one.feature.callable == "apply" for one in nodes):
        return [()]
    return [[[*way, *fact]] for one in nodes if releases.called(one).get("module") for way in conditions(one)
            for fact in ((), (STATIC,))]


def variables(code: list[Core | Local]) -> set[Local]:
    """The variables that some code has in it."""
    return {local.source or local for each in (code, *(node.values for node in every(code))) for local in each
            if isinstance(local, Local)}


def uncovers(node: Core, shares: Callable[[str], bool]) -> bool:
    """Whether a node is a cast that gives what other threads can change, from a value that any thread can use."""
    cast = node.feature.owns_result and any(each.takes == "Type" for each in node.feature.parameters)
    return cast and shares(node.type) and not ((of := receiver(node)) and shares(of.type))


def receiver(node) -> Core | None:
    """The value that a node reads a part of."""
    return next((value for parameter, value in zip(node.feature.parameters, node.values)
                 if parameter.takes == "value" and isinstance(value, Core)), None) if isinstance(node, Core) else None


def filled(types, node: Core) -> list[Core | Local]:
    """The ranges that a call can write to: the one that has the method, if that says so, and what each parameter gets
    that isn't read-only, also one of a closure. What only makes a struct of its fields writes nothing."""
    function, wanted = releases.called(node), ()
    on = [each for each in node.values if isinstance(each, Core | Local)][:1] if (
        types.language.restrictions & {*function.get("effects", ())}) else []
    if node.feature.callable == "apply":
        wanted = releases.arguments(types[releases.applied(node).type])[1:]
    elif node.feature.callable not in ("reference", "bound") and not function.get("memberwise"):
        wanted = function.get("parameters", ())
    return on + [each for type, each in zip(wanted, releases.gets(node)) if writable(types, type)]


def is_range(types, type: str | None) -> bool:
    """Whether the values of a type are ranges, read-only or not."""
    return bool(type) and writable(types, stored(types, type))


def passes_on(types, node: Core, value: Core | Local, shares: Callable[[str], bool]) -> bool:
    """Whether something that is no range itself can write to a range from there on, because a node gets it."""
    function = releases.called(node)
    first = next((each for each in node.values if isinstance(each, Core | Local)), None)
    if not writable(types, value.type) or any(value is each and stored(types, type) != type for type, each in zip(
            function.get("parameters", ()), releases.gets(node))):
        return False
    to = marked(node, "declares") or next((variable(node.values[at]) for at, _ in node.feature.assigns), None)
    return function and value is not first or not is_range(types, to.type if isinstance(to, Local) else node.type) and (
        bool(node.feature.assigns) or node.type is not None and shares(node.type))


def field_of(types, node: Core) -> tuple[str, str] | None:
    """The type that declares the field of an object that a node is, and the name of the field."""
    name, _, owner = releases.field_of(types, node)
    return (owner, name) if owner and types[receiver(node).type].heap else None


class Fields:
    """The facts of one declaration, each as a tuple of the type that declares a field, the name of the field, one of
    the kinds above or the function that gets the object, and the types of the objects in the field."""

    def __init__(self, checker, declaration: Core, release: Callable[[str], tuple],
                 callee: Callable[[Core, dict], tuple], given: Callable[[Core], bool]):
        self.checker, self.types, self.release, self.callee = checker, checker.types, release, callee
        self.given = given  # whether a value was made by other code than a constructor
        nodes, self.new = every(declaration), alone(checker, declaration)
        self.result = checker.table.own.get("result")  # the type of what the code itself returns
        self.destroys = self.new is not None and not checker.table.own.get("constructor")
        self.has: dict[Local, set[tuple]] = {}  # the fields that a variable's object can have come from
        self.found: set[tuple] = set()
        self.others: set[tuple] = set()  # the fields that this code reads of other objects than its own
        while self.learn(nodes):
            pass
        own = checker.table.own
        sent = checker.language.box_effects <= {*own.get("forbids", ())}
        self.note(declaration, sent, vouches(checker.language, own) and not self.destroys)
        kept = {each[:2] for has in self.has.values() for each in has}
        self.add(HELD, *(each for each in self.others if each[:2] in kept))

    def field(self, node: Core) -> tuple | None:
        """The type that declares the field of an object that a node is, its name, and the types of what is in it."""
        found = field_of(self.types, node)
        return found and self.named(*found, node.type)

    def named(self, owner: str, name: str, type: str) -> tuple:
        return self.release(owner), name, self.leads(type)

    def leads(self, type: str) -> tuple[tuple, ...]:
        """The types of the objects that a value of a type has."""
        return *[GIVEN] * self.open(type), *(
            SENT if self.sent(each) else self.release(each) for each in releases.objects(self.types, type)
            if each not in self.checker.language.texts)

    def open(self, type: str) -> bool:
        """Whether a value of a type has what a type parameter stands for in it."""
        return any(isinstance(self.types[each], TypeParameter) for each in reached([type], lambda each: (
            () if self.types[each].heap else releases.inside(self.types, self.types[each]))))

    def sent(self, type: str) -> bool:
        found = self.types[type]
        return not isinstance(found, UserType) and self.checker.language.box_effects <= found.forbids

    def seen(self, fields: set[tuple], type: str | None, given: str = "") -> set[tuple]:
        """Some fields, for code that has what was in them as a type: only to read, if that is a read-only range of
        what can't change either. `given` is the type that the value had before."""
        reads = is_range(self.types, type) and not writable(self.types, type) and not any(
            releases.counted(self.types, each) for each in releases.arguments(self.types[given or type]))
        return {(*each[:2], READS) for each in fields} if reads else fields

    def source(self, node) -> set[tuple]:
        """The fields that a value's object can have come from, or belong to: none for what a guard gives, which is
        under its lock."""
        if isinstance(node, list):
            return set().union(*map(self.source, node))
        if isinstance(node, Local):
            return self.seen(self.has.get(node.source or node, set()), node.type)
        if not isinstance(node, Core) or node.values is None or not releases.counted(self.types, node.type) or (
                releases.called(node).get("exclusive")):
            return set()
        leads = set(releases.objects(self.types, node.type))
        if leads and leads <= {*self.checker.language.texts} and not self.open(node.type):
            return set()  # nothing changes a text, and nothing gets from there to what it was in
        own, taken = self.field(node), (node.closure or {}).get("captures", ())
        found = self.seen({each for each in [own] if each and each[2]}.union(*map(self.source, taken), *(
            self.gets(node, node.values))), node.type)
        return {each if each[2] == READS else (*each[:2], (ITEMS, *self.leads(node.type))) for each in found} if (
            self.item(node)) else found

    def item(self, node: Core) -> bool:
        """Whether a node gives an item of a list or a map: a method that gets no object but texts returns a `T`."""
        function = releases.called(node)
        return bool(function.get("object")) and (function.get("result") or "")[:1] == "$" and all(
            each in self.checker.language.texts for one in releases.gets(node) if releases.counted(
                self.types, one.type) for each in releases.objects(self.types, one.type))

    def gets(self, node: Core, values: Iterable) -> list[set[tuple]]:
        """What the values of a node come from, as the function that it calls gets them."""
        types = dict(zip(releases.gets(node), releases.called(node).get("parameters", ())))
        return [set().union(*(self.seen(self.source(one), types[one], one.type) if isinstance(
            one, Core) and one in types else self.source(one) for one in (
                each if isinstance(each, list) else [each]))) for each in values]

    def learn(self, nodes: Iterable[Core]) -> bool:
        """Follows the objects into variables once, and says whether that found anything new."""
        before = sum(map(len, self.has.values()))
        for node in nodes:
            to = [value for parameter, value in zip(node.feature.parameters, node.values) if isinstance(value, Local)
                  and (parameter.has("declares") or node.feature.generated == "temporary")]
            places = [node.values[place] for place, _ in node.feature.assigns]
            to += filter(None, (each if isinstance(each, Local) else variable(each) for each in places))
            if node.feature.scrutinee is not None:
                to += [each for arm in every(marked(node, "matches", "code")) for each in declared(arm)]
            for each in to:
                if releases.counted(self.types, each.type) and (has := self.source([*node.values])):
                    self.has.setdefault(each.source or each, set()).update(has)
        return sum(map(len, self.has.values())) > before

    def add(self, kind, *fields: tuple) -> None:
        for type, name, objects in fields:
            if objects[:1] == (ITEMS,):
                self.found.add((type, name, ITEM if kind == OUT else kind, objects[1:]))
            elif objects != READS or kind == OUT:
                self.found.add((type, name, SHOWN if objects == READS else kind, objects))

    def note(self, node, sent: bool, vouched: bool) -> None:
        """Adds what some code does. `sent` is whether another thread can run it, and `vouched` whether its author
        says that any number of them can."""
        if isinstance(node, list):
            for each in node:
                self.note(each, sent, vouched)
            return
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return
        feature, function = node.feature, releases.called(node)
        if feature.callable == "statements" and node.closure is not None:
            other = self.checker.language.box_effects <= {*node.closure["forbids"]}
            new, self.new = self.new, None  # it can run after the constructor
            result, self.result = self.result, None
            self.note(marked(node, "body"), sent or other, vouched or other)
            self.new, self.result = new, result
            return
        if own := self.field(node):
            last = self.destroys and (self.new is not None or not sent)  # but for a thread that a destructor starts
            self.add(LAST if last else READ, *[own] * (sent or self.destroys))
            if variable(receiver(node)) is not self.checker.object:
                self.others.add(own)
        for index in releases.changed(node):
            self.change(node.values[index], vouched)
        sets = [(self.field(node.values[place]), node.values[value], node.values[place].type)
                for place, value in feature.assigns if value is not None and isinstance(node.values[place], Core)]
        if "Field" in feature.declares and isinstance(first := marked(node, "retains"), Core) and first.type:
            sets.append((self.named(self.checker.owner, marked(node, "declares").text, first.type), first, first.type))
        for own, value, type in sets:
            if own:
                given = own[2] != (SENT,) and self.given(value)  # groups.py checks what such a closure has
                self.add(OUT, *self.seen(self.source(value), type), *[own] * given)
                self.add(HELD, *[own] * (not self.makes(value)))
        has = set().union(*self.gets(node, [each for _, each in in_order(node)]))
        if (feature.exits or feature.callable == "apply" or marked(node, "result") is not None) and not (
                self.checker.table.own.get("exclusive")):  # only the caller has the result, and groups.py checks that
            gives = self.source([*node.values]) if feature.exits else has
            if marked(node, "result") is not None:
                gives = self.seen(gives, self.result)
            self.add(OUT, *(each for each in gives if sent or feature.callable != "apply" or each[2] != (SENT,)))
        elif function and not waits(self.checker.language, function):
            self.add(OUT, *(each for each in has if SENT in each[2]))
        if feature.callable != "apply" and feature.kind == VALUE and not vouched and function.get("module") and not (
                {"names", "tag"} & {*function} or vouches(self.checker.language, function)):
            on = next((each for each in node.values if isinstance(each, Core | Local)), None)
            own = self.owned(on) & has if function.get("object") and not any(  # else what it gets can lead to it
                map(self.given, releases.gets(node))) else set()
            self.add(self.callee(node, function), *has - own)
            self.add(FILLED, *own)
        for each in () if vouched else filled(self.types, node):
            self.changes(each)
        for each in node.values:
            self.note(each, sent, vouched)

    def owned(self, node) -> set[tuple]:
        """The field that a node reads of the object that only this code has, if it does."""
        return {self.field(node)} if self.new is not None and variable(receiver(node)) is self.new else set()

    def makes(self, value) -> bool:
        """Whether a value is new, so that only what it was given can lead to it, or handed over by the caller."""
        if isinstance(value, Core) and variable(releases.itself(self.checker.language, value)) in self.checker.owned:
            return True
        value = releases.source(self.types, value) if isinstance(value, Core) else None
        function = releases.called(value) if value is not None else {}
        return value is not None and value.feature.calls and bool(
            not function.get("module") or function.get("exclusive") or function.get("constructor"))

    def changes(self, value) -> None:
        """Code changes what a value leads to."""
        found, own = self.source(value), self.owned(value)
        self.add(CHANGED, *found - own)
        self.add(FILLED, *own & found)

    def change(self, place, vouched: bool) -> None:
        """Code writes to a place: to a field, and with that to the object that the field is in."""
        while not vouched and isinstance(value := receiver(place), Core):
            if self.types[value.type].heap:
                if self.new is None or variable(value) is not self.new:
                    self.add(CHANGED, *filter(None, [self.field(place)]))
                    self.changes(value)
                return
            place = value


def keys(names: Iterable[str]) -> Iterator[tuple]:
    """The keys of some types and of their type arguments, for those that a module has."""
    for head, arguments in map(split, names):
        module, _, word = head.rpartition(".")
        yield from [(module, f"{word}#", 0, *arguments)] * bool(module)
        yield from keys(arguments)


def unsafe(facts: Iterable[tuple], below: Callable, above: Callable, writes: Callable[[tuple], bool]) -> Callable:
    """Whether other code can change what the `@send` code of a type reads or hands out, or what its destructor uses of
    an object that other code has too, for the types of a program, or, with the name of one of its fields, whether
    anything gets the closure in that and can run it later. `below` has what extends or implements each type, and
    `writes` is whether a function can change what it's given."""
    fields: dict[tuple, dict[str, list[tuple]]] = {}  # a generic type's own, by its key without arguments, too
    for type, name, kind, objects in facts:
        fields.setdefault(type, {}).setdefault(name, []).append((kind, objects))

    def ask(type: tuple, field: str = "") -> bool:
        if field:
            return any(kind in (OUT, ITEM) for key in (type, type[:3])
                       for kind, _ in fields.get(key, {}).get(field, ()))
        todo = [(type, False)]  # and whether other code has the object itself, so that all that any code does counts
        for each, had in todo:
            for other in reached(reached([each], below), above):
                for uses in [*fields.get(other, {}).values(), *fields.get(other[:3], {}).values()]:
                    kinds = {kind for kind, _ in uses}
                    if had or READ in kinds or LAST in kinds and (kinds & {OUT, SHOWN, ITEM} or each != type):
                        if CHANGED in kinds or FILLED in kinds and (
                                kinds & {HELD, OUT, ITEM} or kinds >= {LAST, SHOWN}) or any(
                                map(writes, kinds - {READ, LAST, FILLED, HELD, OUT, SHOWN, ITEM})):
                            return True
                        ahead = [(one, had or kind == ITEM) for kind, objects in uses if kind in (OUT, ITEM)
                                 for has in objects
                                 for one in ([has] if has[:3] != GIVEN[:3] else keys(other[3:] or each[3:]))]
                        todo += [one for one in ahead if one not in todo]
        return any(each[1] and not each[0] for each, _ in todo)  # a closure that isn't `@send`

    return cache(ask)
