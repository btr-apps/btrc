"""What other code of the program can change, and where such code runs without being named.

bounds.py keeps a proof about a field or a length until something can change it, and code_generator.py
gives a function an object straight from its field until something can replace it there. Both ask here. A
node changes everything, unless one of these rules says that it doesn't. tests/test_changes.py has a
program against each.

What never changes, whatever runs:
- A number in a variable. Only its function assigns it. One that a closure shares, or that another
  function gets the address of, isn't tracked.
- A fixed field, which only its type's constructors assign, and they give `self` to nobody: fields.py. Its
  address counts as an assignment, and so does each form such as `+=`. One of a structure lasts until the variable
  or the place of the structure is assigned, and `self` of a @mut method is a place of the caller's: `expr_key` in
  intervals.py. A structure in a field counts as fixed only if no method can change it in place: `steady`.

What runs no other code, so that everything stays as it is:
- An operator, a comparison, a cast, and a read of a variable or a field: the target writes them, unless
  they are given a type with a value and run its methods, as a hash does.
- A getter that forbids allocation and gives a fixed field, or a number of a @native type: it reads fields. That
  the number is the same at the next read is known only of a length: `getter_key` in intervals.py.
- An index of a @native type that is read, or written with a value that has no object: what it overwrites
  ends nothing. If it throws, the statement ends there, and nothing is known where the error is caught.
- A function that forbids allocation, has no effect and is given only numbers, if it is of a @native package's
  type, such as Math.min, since such a package calls no library of the program's.
- A function that calls nothing but such functions, or others of its file that are like it, has no effect and is given
  only numbers, if it has no object, or a structure of numbers, and names nothing else of the program's than that
  one's fields: fields.py. A @mut one changes the fields of those names, in every structure.
- The same function if it is given a structure of a @native package with elements that are numbers, as a MemoryRange is,
  and only reads and writes those. So the caller's own reference to the memory is enough while it runs.
- An object of a @native package's class that is made from numbers and texts, such as the error of an index. And what
  throws an error: the error's report runs only if nothing catches it, when the program ends.
- A function of the target without an effect, whose types have no objects: its template is all of it.
- A structure or a case of an enum that is made from its parts, and a function value, a shared variable or a weak
  reference that is made: memory is all that they need.

So all of these change everything, and a proof ends there:
- A call of any other function, method, operator, getter, interface or function value. A function that is
  given nothing, and that forbids every effect, can still call a library that runs a closure it has kept.
- The end of a statement, of an operand and of a condition that lets go of an object whose destructor the
  program can have: a new one that nothing keeps, one in a variable of a block, one that is overwritten,
  and one that the statement kept for a call, since the call can have taken it out of its field.
- A default argument, unless it is a number, a text or a case of an enum that is stored as a number, and an earlier
  or later condition of a contract that calls something.
- For an operand, those written after it in the same expression: C can run them first.
- An error that is caught: all that the guarded code can have done has happened.

An object with two names has one field: a proof ends where a field of its name is assigned in any object.
Another thread changes no object that this one can read: @send refuses that, and what two threads do share
is read by a call, or by a getter whose number isn't kept. The rules say nothing about two cases. A native
library that runs a closure on a thread of its own has to keep to this by itself (externCbNew in
bindings.btrd). And live reload puts new code beside old code that still runs, so live.py starts the program
again after an edit that these rules rest on.
"""

from . import layout, releases
from .flow_analysis import every, variable
from .inference import Core
from .symbol_table import Local, Types, UserType, Word, value_parts


def call_parts(node: Core) -> tuple[int, dict, Core | Local | None, list] | None:
    """Where a call has its function, the function, the object that it is a method of, and its arguments."""
    pairs = [*zip(node.feature.parameters, node.values)]
    index = next((i for i, (p, v) in enumerate(pairs) if releases.calls(p) and isinstance(v, dict)), None)
    if index is None:
        return None
    given = [v for p, v in pairs if p.takes == "value" or p.takes == "Variable" and not p.has("declares")]
    method = bool(node.values[index].get("object") and given)
    return index, node.values[index], given[0] if method else None, next(
        (v for p, v in pairs if p.takes == "Arguments"), given[method:])


def owner(types: Types, fn: dict) -> UserType | None:
    """The type that a function is a member of."""
    name = f"{fn['module']}.{fn['name'].rpartition('.')[0]}" if fn.get("module") else ""
    return types.generic.get(name) or types.get(name)


def field(node: Core) -> tuple[Core | None, str]:
    """The object that a node reads a field of, and the field's name."""
    parameters = node.feature.parameters
    name = next((v.text for p, v in zip(parameters, node.values) if p.has("memberOf") and isinstance(v, Word)), "")
    return next((v for p, v in zip(parameters, node.values) if name and p.takes == "value"), None), name


def runs_other_code(types: Types, node: Core) -> bool:
    """Whether a node can run code of the program's that isn't in it, by the rules above."""
    feature, language = node.feature, node.feature.language
    makes = {*language.cell.effects} if language.cell else set()
    if feature.default_argument:
        return int(node.values[1].text) not in node.values[0].get("settled", ())
    if (feature.callable == "apply" or {*feature.effects} - {language.error_effect} - makes
            or releases.methods(types, node)):
        return True
    if feature.callable in ("reference", "bound", "statements") or (parts := call_parts(node)) is None or (
            language.error_effect in feature.effects and feature.annotation("terminates") is not None):
        return False
    _, fn, recv, args = parts
    kind, name, forbids = owner(types, fn), fn["name"].rpartition(".")[2], {*fn.get("forbids", ())}
    native = kind is not None and kind.shape and kind.shape.get("native")
    given = [each.type for each in args if isinstance(each, (Core, Local))]
    if fn.get("object") and not fn.get("virtual") and (
            fn.get("accessor") == "get" and not args and makes and makes <= forbids and (
                fn.get("gives") or native and fn.get("result_range"))
            or native and not any(types[each].reference_counted for each in given) and any(
                proof[0] == "index" and name in (proof[2], each["name"].rpartition(".")[2])
                for functions in kind.functions.values() for each in functions for proof in each.get("proven", ()))):
        return False
    if "tag" in fn or fn.get("memberwise"):
        return False
    if "names" in fn:
        return bool(fn.get("effects")) or any(
            releases.counted(types, each) for each in (*given, *releases.flat(node.types.values()))
            if kind is None or each != kind.name)  # a static function's own class
    if native and fn.get("constructor") and kind.heap:
        return not all(each in language.texts or number(types, each) for each in (
            *given, *(releases.arguments(types[node.type]) if node.type else ())))
    own = types[recv.type] if isinstance(recv, (Core, Local)) else None
    if fn.get("effects") or native and fn.get("mutating") or own is not None and own.heap:
        return True
    parts = [*given, *([] if own is None else [recv.type] if elements(types, recv.type) else releases.inside(own))]
    return not (fn.get("alone") and all(number(types, each) or elements(types, each) for each in parts)
                or native and makes and makes <= forbids and all(number(types, each) for each in parts))


def number(types: Types, name: str) -> bool:
    """Whether a value of this type is a number, some of them or their address, with no methods of the program's: an
    enum that is stored as a number has none."""
    type = types[name]
    return not (type.reference_counted or type.heap or type.native and not type.arguments or type.abstract
                or isinstance(type, UserType) and not type.shape.get("underlying")) and all(
                    number(types, each) for each in releases.inside(type))


def elements(types: Types, name: str) -> bool:
    """Whether a value of this type is a structure of a @native package whose elements are numbers."""
    type = types[types[name].base_type or name]
    return isinstance(type, UserType) and not type.heap and bool(type.shape.get("native") and type.arguments) and all(
        number(types, each) for each in releases.arguments(type))


def lends(types: Types, node: Core) -> bool:
    """Whether a node gives a function memory that the function can write numbers to: elements, or an address."""
    _, fn, _, given = call_parts(node) or (0, {"names": ()}, None, ())
    return not ("names" in fn or "tag" in fn or fn.get("memberwise")) and any(
        elements(types, each.type) or types[each.type].native for each in given if isinstance(each, (Core, Local)))


def replaces(types: Types, code: Core | list) -> bool:
    """Whether what `code` runs can replace an object in the place that it was read from."""
    return any(each.feature.assigns or runs_other_code(types, each) for each in every(code))


def holder(types: Types, core: Core) -> tuple[str, Core] | None:
    """The object that an assignment writes to, if finding the value could end it."""
    if core.feature.setter_for is not None:
        return releases.owner(types, core, 0) if replaces(types, core.values[1:]) else None
    return next((releases.owner(types, core, place, False) for place, value in core.feature.assigns
                 if value is not None and replaces(types, core.values[value])), None)


def ends_objects(types: Types, code, known: dict[int, tuple] | None = None) -> bool:
    """Whether what `code` ends when it has run can run code of the program's. A variable that `code` itself
    declares lives on after it. `known` keeps the answer for each node inside, with the node, for the next call."""
    known = {} if known is None else known

    def inside(value) -> bool:
        if isinstance(value, list):
            return any(map(inside, value))
        if not isinstance(value, Core) or value.values is None:
            return False
        if id(value) not in known:
            known[id(value)] = value, ends_one(types, value) or inside(value.values)
        return known[id(value)][1]

    if isinstance(code, Core) and code.values is not None:
        return ends_one(types, code, True) or inside(code.values)
    return inside(code)


def ends_one(types: Types, node: Core, declares: bool = False) -> bool:
    """Whether what a node itself ends can run code of the program's: what it releases, and an object that it kept
    for a call or read from a variable that a closure shares, since that can have another one by then. With
    `declares`, without the variable that it declares."""
    calls = node.feature.callable == "apply" or any(map(releases.calls, node.feature.parameters))
    for each in (one for value in node.values for one in (value if isinstance(value, list) else [value])):
        if isinstance(each, (Core, Local)) and each.type and not releases.quiet(types, each.type):
            local = each if isinstance(each, Local) else variable(each)
            if local.boxed if local is not None else calls and replaces(types, node):
                return True
    if (held := holder(types, node)) is not None and not releases.quiet(types, held[1].type):
        return True
    for each in releases.ended(types, node):
        made = each if isinstance(each, Core) else next(
            (releases.source(types, value) for parameter, value in zip(node.feature.parameters, node.values)
             if parameter.has("retains") and isinstance(value, Core)), None)
        exact = made is not None and bool(releases.called(made).get("constructor"))
        if not (declares and isinstance(each, Local)) and not releases.quiet(
                types, made.type if exact else each.type, exact):
            return True
    return False


def named(types: Types, name: str) -> set[str]:
    """The names of the fields of a structure, and of those in it."""
    type = types[name]
    return set() if type.heap else {*(type.fields if isinstance(type, UserType) else ())}.union(
        *(named(types, each) for each in releases.inside(type)))


def element(types: Types, place: Core | None) -> set[str] | None:
    """The names of the fields around an element of an array or a list that has this place, or None for a place that is
    in no element. Nothing is known about an element by the name that it has here."""
    names, found = set(), False
    while place is not None and place.values:
        first = place.values[0]
        if place.feature.otherwise or isinstance(first, Core) and first.type and types[first.type].native:
            found = True
        else:
            names.add(field(place)[1])
        place = layout.projected(types, place)
    return names if found else None


def assigned_fields(types: Types, node: Core) -> set[str] | None:
    """The names of the fields that a node assigns, or None where that may change more: what a getter of a
    @native package gives, a structure, which a method can have by another name, or all that the
    destructor of an object changes. A @mut method that is alone changes those of its structure, by any name, and
    what its getters give, since a file doesn't see another one's private fields. A method can have an element of a
    list as `self`, so a list that is given a structure changes the fields of one."""
    _, fn, own, given = call_parts(node) or (0, {}, None, ())
    changed = [each for each in (*given, *([own] if fn.get("mutating") else ())) if isinstance(each, (Core, Local))]
    if lends(types, node) and any(types[each.type].native for each in changed):
        return None  # it can write to a field at the address
    names = ({""} if fn.get("mutating") else set()).union(*(
        named(types, each.type) | (isinstance(each, Core) and element(types, each) or set()) for each in changed))
    for p_i, _ in node.feature.assigns:
        if isinstance(place := node.values[p_i], Core):
            root = variable(place, True) or layout.root_value_local(types, place)
            if (root is None or root.by_ref) and (parts := element(types, place)) is not None:
                names |= parts | named(types, place.type)
            elif root is None or root.by_ref:
                (found, name), kind = field(place), types[place.type]
                if found is None or not types[found.type].heap or not kind.heap and (
                        kind.instance_of is not None or value_parts(kind)) or any(
                        each.shape.get("native") for each in types.chain(found.type)):
                    return None
                names.add(name)
            if not releases.quiet(types, place.type):
                return None
    return names


def confirm(checker, declaration: Core) -> None:
    """Asks these rules about a function that fields.py found alone by its text, and about the default values that it
    found to run no code, so that a mistake there ends the build. What a function assigns is its caller's to know:
    `assigned_fields`. So is the default value of a parameter, which the caller works out."""
    own, owner, nodes = checker.table.own, checker.table.owner, every(declaration)
    found = (checker.types[owner] if owner else checker.table).functions.get(own["name"].rpartition(".")[2], ())
    known = next((each for each in found if (each["module"], each["n"]) == (own["module"], own["n"])), {})
    values = [node for node in nodes if node.feature.default_value]
    if known.get("settled") and any(runs_other_code(checker.types, each) for node in values for each in every(
            node.values) if {int(word.text) for word in node.values if isinstance(word, Word)
                             and word.text.isdecimal()} <= {*known["settled"]}):
        raise RuntimeError(f"a default value of '{own['name']}' runs code, and it was found to run none")
    if known.get("alone"):
        given = {id(each) for node in values for each in every(node)}
        if any(id(node) not in given and (runs_other_code(checker.types, node) or ends_one(
                checker.types, node, node is declaration)) for node in nodes):
            raise RuntimeError(f"'{own['name']}' runs other code, and it was found to run none")


def changes(types: Types, code) -> set[str] | None:
    """The names of the fields that running `code`, or releasing what it leaves behind, may change,
    or None where that may be any field."""
    names: set[str] = set()
    for node in every(code):
        if runs_other_code(types, node) or (made := assigned_fields(types, node)) is None:
            return None
        names |= made
    return None if ends_objects(types, code) else names
