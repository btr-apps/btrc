"""What a release can run. An object's last release runs its destructor and releases what it owns.

A variable is released at the end of its scope, a place when it is overwritten, and a new object
that nothing stores at the end of its statement. bounds.py forgets there what it has proven about
objects, and code_generator.py leaves out what an object that owns nothing doesn't need.
"""

from collections.abc import Callable, Iterable, Iterator, Sequence

from . import layout
from .flow_analysis import every, marked, operands, variable
from .inference import Core
from .loader import TYPE, VALUE, Type
from .reader import PLACE, Feature
from .symbol_table import Local, TypeParameter, Types, UserType, Word, value_parts


def owns(feature: Feature) -> bool:
    """Whether the value of a feature has a reference of its own, as a new object has: the feature
    calls a function for it, has @retains, or keeps the reference that it retains in it."""
    return feature.owns_result or any(
        each.has("retains") or (at in feature.calls and each.of == feature.result)
        for at, each in enumerate(feature.parameters))


def counted(types: Types, name: str | None) -> bool:
    return bool(name) and name in types and types[name].reference_counted


def source(types: Types, core: Core) -> Core:
    """The expression whose reference a value is, inside the features that only pass it on."""
    while (counted(types, core.type) and not owns(core.feature) and len(core.values) == 1
           and isinstance(core.values[0], Core) and counted(types, core.values[0].type)):
        core = core.values[0]
    return core


def field(node: Core) -> tuple[Core | None, str]:
    """The object that a node reads a field of, and the field's name."""
    parameters = node.feature.parameters
    name = next((v.text for p, v in zip(parameters, node.values) if p.has("memberOf") and isinstance(v, Word)), "")
    return next((v for p, v in zip(parameters, node.values) if name and p.takes == "value"), None), name


def field_of(types: Types, place: Core) -> tuple[str, Sequence, str]:
    """The name of the field that a place is, what its type declares of it, and which type that is. Nothing if it is no
    field of a value."""
    value, name = field(place)
    owners = types.chain(value.type) if isinstance(value, Core) else ()
    return name, *next(((each.fields[name], each.name) for each in owners if name in each.fields), ((), ""))


def is_weak_expr(types: Types, core) -> bool:
    """Whether `core` directly addresses a `@weak` local variable or a `@weak` field."""
    if not isinstance(core, Core) or core.values is None or core.feature.annotation("lvalue") is None:
        return False
    if len(core.values) == 1 and isinstance(core.values[0], Local):
        return core.values[0].weak
    declared = field_of(types, core)[1]
    return len(declared) > 3 and bool(declared[3])


def object_of(types: Types, core: Core, index: int, itself: bool = True) -> tuple[str, Core] | None:
    """The expression for the object that one of a node's values is `itself`, or that it is a place in, with a name for
    it. None if it is in no object."""
    parameter, place = core.feature.parameters[index], core.values[index]
    while isinstance(place, Core) and place.values is not None:
        feature = place.feature
        if itself and types[place.type].heap:
            return parameter.name, place
        parameter, place = next((each for each in zip(feature.parameters, place.values)
                                 if each[0].takes == "value" and feature.annotation("lvalue")), (parameter, None))
        itself = True
    return None


def owner(types: Types, core: Core, index: int, itself: bool = True) -> tuple[str, Core] | None:
    """That object, unless a variable has it, which keeps it until the statement ends."""
    found = object_of(types, core, index, itself)
    values = source(types, found[1]).values if found else ()
    kept = len(values) == 1 and isinstance(values[0], Local) and not (
        values[0].weak or values[0].boxed or values[0].module)
    return None if kept else found


def simple(types: Types, core) -> bool:
    """Whether an object can be found a second time without running code: a variable has it, or a field of one."""
    if not isinstance(core, Core):
        return not isinstance(core, Local) or not core.weak
    return bool(core.feature.annotation("lvalue")) and not is_weak_expr(types, core) and all(
        simple(types, each) for each in core.values)


def changed(node: Core) -> list[int]:
    """The values of a node that are places which it changes itself: what it assigns to, and a struct whose method it
    calls to change it."""
    receiver = layout.receiver(node) if node.feature.kind == VALUE and layout.is_mutating(node) else None
    return [place for place, _ in node.feature.assigns] + [receiver] * (receiver is not None)


def writes(types: Types, node: Core, new: Local | None) -> bool:
    """Whether a node by itself changes an object, other than the `new` one that a constructor is for: it assigns to a
    place in it, calls a method that changes a struct in it, lends write access, or gives an address to a native
    function that returns nothing and doesn't say that any thread can call it."""
    function, feature = called(node), node.feature
    if feature.kind == VALUE and not types.language.restrictions.isdisjoint(feature.effects):
        return True
    if places := changed(node):
        found = [object_of(types, node, index, False) for index in places]
        return any(each is not None and (new is None or variable(each[1]) is not new) for each in found)
    return (feature.kind == VALUE and types[node.type].void and (not function or "names" in function)
            and not feature.language.box_effects <= set(function.get("forbids", ()))
            and any(isinstance(each, Core) and each.type is not None and types[each.type].native
                    for value in node.values for each in (value if isinstance(value, list) else [value])))


def is_place(types: Types, core: Core) -> bool:
    """Whether a node gives a place in memory itself, as a cell is, and no value that can be copied out of it."""
    return bool(core.type) and PLACE in types[core.type].categories


def called(core: Core) -> dict:
    """The function that a node calls, if it names one."""
    for index in core.feature.calls:
        if isinstance(function := core.values[index], dict):
            return function
    return {}


def applied(node: Core) -> Core:
    """The closure that a node calls, as it was before its type was widened."""
    closure = next(value for parameter, value in zip(node.feature.parameters, node.values)
                   if parameter.takes == "value" and parameter.kind != node.feature.variadic)
    while isinstance(closure, Core) and closure.feature.cast:
        closure = closure.values[0]
    return closure


def itself(language, value: Core) -> Core:
    """An expression without what gives its value another type."""
    while value.values and isinstance(value.values[0], Core) and language.converts(value.feature):
        value = value.values[0]
    return value


def unclosed(language, node: Core, tag: str, getter: dict, at: int) -> str:
    """What to do with a resource that a call gives and nothing closes, if a function gets it as its parameter `at`."""
    type = language.spell(node.type)
    if at >= len(getter.get("parameters", ())):
        return f"resource of type '{type}' must be closed, stored, or returned"
    also, then = ("and the field that keeps it ", "") if getter.get("constructor") else ("", " and close it there")
    return (f"'{getter["name"].rpartition(".")[2]}' doesn't close the '{type}' that it gets here: mark its parameter "
            f"{at + 1} {also}with '{tag}'{then}, or have the '{type}' in a variable and close it")


def gets(node: Core) -> list[Core]:
    """The arguments of a call, or what an operator or a setter gets."""
    for parameter, value in zip(node.feature.parameters, node.values):
        if parameter.takes == "Arguments" or parameter.kind == node.feature.variadic:
            return value or []
    count = len(called(node).get("parameters", ()))
    return [value for _, value in operands(node)][-count:] if count else []


def throws(types, node: Core) -> bool:
    """Whether a node calls a function or a closure that may have the language's error effect."""
    err = node.feature.language.error_effect
    if not err or node.feature.kind != VALUE or node.feature.callable in ("reference", "bound"):
        return False
    if node.feature.callable == "apply":
        return err not in types[applied(node).type].forbids
    if runs_methods(node.feature):
        return any(err not in function.get("forbids", ()) for _, function in methods(types, node))
    if (field := layout.static_field(types, node)) and field.made:
        return True
    function = called(node)
    if not function or "tag" in function and not node.feature.default_argument:
        return False
    return err not in function.get("forbids", ()) and ("names" not in function or err in function.get("effects", ()))


def fresh(types: Types, core) -> list[Core]:
    """The calls whose results a value can be, which may be objects that nothing else refers to. A
    new struct has the objects that its constructor was given, too."""
    if not isinstance(core, Core) or not counted(types, core.type):
        return []
    core = source(types, core)
    made = [core] if core.feature.callable == "apply" or core.feature.calls else []
    every_value = called(core).get("constructor") and not types[core.type].heap
    return made + [call for parameter, value in zip(core.feature.parameters, core.values)
                   if every_value or (not made and parameter.has("retains"))
                   for each in (value if isinstance(value, list) else [value]) for call in fresh(types, each)]


def objects(types: Types, name: str) -> list[str]:
    """The types of the objects that a value of a type refers to by itself: classes, interfaces
    and closures. None for a type parameter: each instance has its own."""
    type = types[name]
    if type.heap:
        return [] if isinstance(type, TypeParameter) else [name]
    return [one for each in inside(types, type) if counted(types, each) for one in objects(types, each)]


def ending(types: Types, name: str) -> list[str]:
    """The types of what ends with a value of a type: its objects. A struct counts itself for those that it has as an
    interface, because holds() finds which classes it was given."""
    type = types[name]
    if type.heap:
        return objects(types, name)
    found = [one for each in inside(types, type) if counted(types, each) for one in ending(types, each)]
    alone = isinstance(type, UserType) and not type.shape.get("variants")
    return [name if alone and is_abstract(types[one]) else one for one in found]


def is_abstract(type: Type) -> bool:
    """Whether an object of a type is always of another one: an interface or an abstract class."""
    return isinstance(type, UserType) and type.heap and bool(type.shape["abstract"])


def written(checker, node: Core, *kinds: str) -> set[str]:
    """The type parameters whose references the target's template of a node, or of the function that
    it calls, handles in one of these ways."""
    target, feature = checker.target or checker.language.target, node.feature
    if function := called(node):
        feature = target.supplied(function) if "names" in function and function.get("module") else None
    emits = target.emits.get(feature.name) or () if feature is not None else ()
    return {slot.name for emit in emits if emit.template is not None for slot in emit.template.slots
            if slot.named in kinds and slot.name in feature.generics}


def let_go(checker, node: Core) -> list[str]:
    """The types of the references that a node ends in memory: those that its template gives up."""
    if node.feature.assigns or node.feature.declares:
        return []
    return [one for each in sorted(written(checker, node, "drop", "store"))
            for one in ending(checker.types, node.resolve("$" * bool(called(node)) + each)[1])]


def taken(node: Core, kept: bool = False) -> list[str]:
    """The types of what a closure takes with it: its captures, or the object of a bound method. With `kept` only of
    what it keeps alive, so without what is @weak."""
    return [each.type for each in ((node.closure or {}).get("captures", ()) if node.feature.callable == "statements"
                                   else node.values if node.feature.callable == "bound" else ())
            if isinstance(each, (Core, Local)) and not (kept and isinstance(each, Local) and each.weak)]


def flows(types: Types, node: Core) -> list[tuple[str, str]]:
    """Each type whose places can have objects of another type because of a node, with that type:
    an interface that a class is given as, and a closure for what it captures. In every other node
    an object keeps its type, and what a node only reads for its value isn't in that value. A closure doesn't keep
    what it takes with @weak."""
    if not counted(types, node.type):
        return []
    given = [each.type for each in node.values if isinstance(each, Core)] if node.feature.cast else taken(node, True)
    wanted = objects(types, node.type)
    return [(to, each) for to in wanted for name in given if counted(types, name)
            for each in objects(types, name) if each not in wanted]


def holds(checker, nodes: Iterable[Core], given: Iterable[Local]) -> Iterator[tuple[str, str]]:
    """The same for the types of ending(). A struct has what it is given, which isn't in the interface that it's given
    as, and an interface has what the code reads of a struct as one. What a struct's constructor is `given` counts as
    the struct's, because whoever calls it says what that is."""
    types, put = checker.types, set()  # what goes into a struct and nowhere else
    makes = checker.table.owner if checker.table.own.get("constructor") else None

    def ends(value: Core | Local) -> list[str]:
        none = isinstance(value, Core) and not value.values  # `null` has no object
        return [] if none or not counted(types, value.type) else ending(types, value.type)

    def source(value: Core | Local) -> list[str]:
        """The structs that an abstract field or constructor argument can have been read of."""
        if not any(is_abstract(types[each]) for each in ends(value)):
            return []
        if makes and not types[makes].heap and (value if isinstance(value, Local) else variable(value)) in given:
            return [makes]
        of = field(value)[0] if isinstance(value, Core) else None
        found = [each for each in ends(of) if not types[each].heap] if of is not None else []
        return [of.type] if of is not None and of.type in found else found

    for node in nodes:  # what has a node comes before it
        for to, value in into(types, node, checker.owner):
            while isinstance(value, Core) and value.values and isinstance(value.values[0], Core) and (
                    checker.language.converts(value.feature)):
                put.add(value)
                value = value.values[0]
            put.add(value)
            yield from ((to, each) for each in source(value) or ends(value))
        wanted = [to for to in ends(node) if node not in put or not is_abstract(types[to])]
        yield from ((to, each) for each in source(node) for to in wanted if is_abstract(types[to]))
        has = [each.type for each in node.values if isinstance(each, Core)] if node.feature.cast else taken(node, True)
        yield from ((to, each) for to in wanted for name in has if counted(types, name)
                    for each in ending(types, name) if each not in wanted)


def into(types: Types, node: Core, owner: str | None) -> Iterator[tuple[str, Core | Local]]:
    """Each struct with an interface in it that a node puts a value in, with the value: what its constructor gets, or
    what one of its fields is set to."""
    puts = [(node.type, each) for each in gets(node)] if called(node).get("constructor") else []
    puts += [(each.type, node.values[value]) for place, value in node.feature.assigns if value is not None
             for each in every(node.values[place])]
    if "Field" in node.feature.declares and isinstance(first := marked(node, "retains"), Core):
        puts.append((owner, first))
    return ((to, value) for to, value in puts if counted(types, to) and not types[to].heap and to in ending(types, to))


def unset(types: Types, place: Core) -> str | None:
    """The field that a place is, if the field has no value until a constructor sets it."""
    name, declared, _ = field_of(types, place)
    return name if declared and declared[2] else None


def lasts(checker, declaration: Core, shares) -> tuple[dict[Core, list], list[Core], list[tuple[str, str]]]:
    """What can lose its last reference at each node, by the node's id: a call, whose result does, or
    the name of a type, of which any object can. And the calls whose results the declaration returns,
    and each type of an error with the one that a handler catches for it.

    A variable ends only what it got from a call, since whoever owns anything else still does, and
    nothing where every return after it returns it. What a call is given counts as kept by it."""
    types, setting, nodes = checker.types, checker.table.own.get("constructor"), every(declaration)
    got: dict[Local, list[Core]] = {}
    results: list[Core] = []
    moved: list[tuple[str, str]] = []
    returned: list[tuple[int, set]] = []
    for index, node in enumerate(nodes):
        for place, value in node.feature.assigns or ([(0, 1)] if node.feature.generated == "temporary" else ()):
            local = node.values[place] if isinstance(node.values[place], Local) else variable(node.values[place])
            if local is not None and value is not None:
                got.setdefault(local, []).extend(fresh(types, node.values[value]))
        for parameter, value in zip(node.feature.parameters, node.values):
            if parameter.has("result") and isinstance(value, Core) and counted(types, value.type):
                returned.append((index, {variable(each) for each in every(value)}))
                results += fresh(types, value)
        if setting and not types[checker.table.owner].heap:  # a constructor's struct has what it sets in it
            results += [call for _, value in node.feature.assigns if value is not None
                        for call in fresh(types, node.values[value])]
    results += [call for local in {each for _, names in returned for each in names} for call in got.get(local, ())]
    found: dict[Core, list] = {}
    fields: set[str | None] = {None}  # those that a constructor has set for the first time
    places = {node.values[place] for node in nodes for place, _ in node.feature.assigns}
    for index, node in enumerate(nodes):
        feature, ends = node.feature, let_go(checker, node)
        if node not in places and is_weak_expr(types, node) and not shares(checker, node.type):
            ends += objects(types, node.type)
        for parameter, value in zip(feature.parameters, node.values):
            if isinstance(value, Local):
                if catches := [each.subtype for each in feature.parameters if each.subtype is not None]:
                    ends.append(value.type)
                    moved.append((value.type, catches[0]))
                elif got.get(value) and (parameter.has("declares") or feature.generated == "temporary"):
                    after = [names for at, names in returned if at > index]
                    ends += [] if after and all(value in names for names in after) else got[value]
            elif parameter.has("lvalue") and feature.assigns:
                if (local := variable(value)) is not None:
                    ends += got.get(local, ())
                elif counted(types, value.type) and not is_weak_expr(types, value):
                    field = unset(types, value) if setting else None
                    ends += ending(types, value.type) if field in fields else []
                    fields.add(field)
            elif parameter.takes == "value" and isinstance(value, Core) and counted(types, value.type) and not (
                    parameter.has("retains") or parameter.has("result") or source(types, node) is not node):
                ends += fresh(types, value)
        if ends:
            found[node] = ends
    return found, results, moved


def ended(types: Types, node: Core) -> Iterator[Core | Local]:
    """Each reference that a node ends: a place it overwrites, a variable it declares, which its
    scope ends, and an object that it is given and doesn't keep, which its statement ends."""
    feature = node.feature
    if feature.kind == VALUE and source(types, node) is not node:
        return  # it only passes a reference on: what takes that keeps it or not
    for parameter, value in zip(feature.parameters, node.values):
        if isinstance(value, Local):
            if (parameter.has("declares") or feature.generated == "temporary") and not (value.borrowed or value.weak):
                yield value
            continue
        if parameter.has("lvalue") and feature.assigns:
            if not is_weak_expr(types, value):
                yield value
        elif not (parameter.has("retains") or parameter.has("result")):
            for each in value if isinstance(value, list) else [value]:
                if isinstance(each, Core) and each.values is not None and counted(types, each.type):
                    made = source(types, each)
                    if owns(made.feature) or is_weak_expr(types, made):
                        yield made


def runs_methods(feature: Feature) -> bool:
    """Whether an expression has the error effect because it runs methods that it doesn't name: those of an
    interface that it is given."""
    return feature.kind == VALUE and feature.language.error_effect in feature.effects and any(
        each.takes == TYPE for each in feature.parameters)


def methods(types: Types, node: Core) -> list[tuple[Type, dict]]:
    """The methods that a node runs without naming them, each with the type that has it: those that the interface it
    is given wants, of the value it is given and of the values in that. An object can be of a class that extends its
    own."""
    if not runs_methods(node.feature):
        return []
    wanted = next(node.resolve(each.of)[1] for each in node.feature.parameters if each.takes == TYPE)
    todo = [value.type for value in node.values if isinstance(value, Core)]
    found = []
    for name in todo:
        own = [types.used(name, method) for method in types[wanted].functions if types.subtype(name, wanted)]
        if own or types[name].heap or types[name].abstract and types[name].reference_counted:
            found += own or [(types[wanted], one) for each in types[wanted].functions.values() for one in each]
        else:
            todo += [each for each in inside(types, types[name]) if each not in todo]
    return found


def runs_functions(node: Core) -> bool:
    """Whether a node calls a function that the program or a package has code for."""
    function = called(node)
    return node.feature.callable == "apply" or runs_methods(node.feature) or bool(function) and "names" not in function


def may_release(types: Types, borrowed: frozenset[Local], body) -> bool:
    """Whether running `body` can release anything, in it or in what it calls."""
    def one(node: Core) -> bool:
        ends = node.feature.calls and (node.type is None or types[node.type].void) and any(
            counted(types, each) for each in node.types.values() if isinstance(each, str))
        return ends or runs_functions(node) or is_weak_expr(types, node) or any(
            counted(types, each.type) or (isinstance(each, Local) and each.boxed)
            for each in ended(types, node) if each not in borrowed)

    return any(one(node) for node in every(body))


def private_rc(language, shape_raw: dict, qualify) -> list[str]:
    """The types of a type's private fields that can hold references, those in memory that it owns (@trace) too: a
    type of another package that extends it ends them, and can't see the fields."""
    traced = set(shape_raw.get("traced", ()))
    ltypes = language.types
    return sorted({ft for name, written, acc, _, wk in shape_raw["fields"]
                   if acc == "private" and (not wk or name in traced)
                   for ft in (qualify(written),)
                   if name in traced or ft not in ltypes or ltypes[ft].reference_counted})


def owned(types: Types, owner: str | None) -> Iterator[tuple[str, bool]]:
    """The types of the references that an object of a type owns, in its fields, in those of the
    types that it extends and in the memory that it traces, each with whether only the package of
    the type can put an object there."""
    for each in types.chain(owner):
        traced, skip = each.shape.get("traced") or (), each.shape.get("variants") or ()
        fields = [(info[0], info[1] != "public", name in traced) for name, info in each.fields.items()
                  if name in traced or not (name in skip or (len(info) > 3 and info[3]))]
        fields += [(each.of(written), True, True) for written in each.shape.get("private_rc") or ()]
        for name, hidden, memory in fields:
            if counted(types, name):
                yield name, hidden
            elif memory and name in types:
                yield from ((one, False) for one in inside(types, types[name]) if counted(types, one))


def kept(types: Types, name: str) -> list[str]:
    """The types of the objects that a value of a type refers to, and of all that these own in their turn."""
    todo = objects(types, name)
    for each in todo:
        found = owned(types, each) if isinstance(types[each], UserType) else ()
        todo += {one: None for owns, _ in found for one in objects(types, owns) if one not in todo}
    return todo


def inside(types: Types, type: Type) -> list[str]:
    """The types of the values that a value of a type has in it. One that nobody has declared, or in a file with a
    syntax error, is left out: the declaration that names it, or that file, reports it."""
    return [each for each in value_parts(type) if each in types] if isinstance(type, UserType) else arguments(type)


def flat(types: Iterable) -> Iterator[str]:
    """Each type of a list in which one that stands for a pack of them is a tuple."""
    for each in types:
        yield from each if isinstance(each, tuple) else (each,)


def receivers(checker, declaration: Core) -> Callable[[Core | Local], list[tuple[Core, int]] | None]:
    """For a closure that a function makes or gets: the calls that it's given to, each with the place among the
    arguments, or None if anything else can keep it. Calling it keeps nothing."""
    around: dict[Core | Local, list[tuple]] = {}
    nodes = every(declaration)
    for node in nodes:
        for parameter, value in zip(node.feature.parameters, node.values):
            for at, each in enumerate(value if isinstance(value, list) else [value]):
                if isinstance(each, (Core, Local)) and not parameter.has("declares"):
                    around.setdefault(each, []).append((node, parameter, at))

    def find(closure: Core | Local) -> list[tuple[Core, int]] | None:
        found = []
        for node, parameter, at in around.get(closure, ()):
            if node.feature.callable == "apply" and parameter.takes == "value" and (
                    parameter.kind != node.feature.variadic):
                continue
            if checker.language.converts(node.feature) or variable(node, True) is closure:
                more = find(node)
            else:
                more = [(node, at)] if parameter.takes == "Arguments" and called(node) else None
            if more is None:
                return None
            found += more
        for node in nodes if isinstance(closure, Local) else ():  # what has the variable's closure in it
            if node.closure and closure in node.closure.get("captures", ()):
                if (more := find(node)) is None:
                    return None
                found += more
        return found

    return find


def arguments(type: Type) -> list[str]:
    return list(flat(type.arguments.values()))


def quiet(types: Types, name: str, exact: bool = False, seen: frozenset[str] = frozenset()) -> bool:
    """Whether releasing a value of a type runs no code of the program's: the value has no
    references, or its objects are all of @native packages. An object of a class that the program
    can extend can have a destructor of the program's, unless it is `exact`: of that class itself."""
    type = types.get(name)
    if name in seen or type is None or not type.reference_counted:
        return type is not None
    if not type.heap:
        return not type.abstract and all(quiet(types, each, False, seen | {name}) for each in inside(types, type))
    return bool(isinstance(type, UserType) and type.shape.get("native") and not type.shape["abstract"]
                and (exact or all(each["access"] != "public" for each in type.shape["constructors"]))
                and all(quiet(types, *each, seen | {name}) for each in owned(types, name)))
