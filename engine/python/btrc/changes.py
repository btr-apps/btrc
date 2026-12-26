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
  ends nothing. If it throws, the statement ends there, and nothing is known where the error is caught. A division and
  a remainder are the same: all that has a form without its check, which @proven names.
- A function that forbids allocation, has no effect and is given only numbers, if it is of a @native package's
  type, such as Math.min, since such a package calls no library of the program's.
- A function that calls nothing but such functions of a @native type, has no effect and is given only numbers, if it
  has no object, or a structure of numbers, and names nothing else of the program's than that one's fields, and it
  forbids allocation or can make no object: fields.py. A @mut one changes the fields of those names, in every structure.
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

from collections.abc import Callable

from . import layout, releases
from .flow_analysis import ends, escapes, every, steps, variable
from .inference import Core
from .releases import field
from .symbol_table import Local, Types, UserType, Word, value_parts


def call_parts(node: Core) -> tuple[int, dict, Core | Local | None, list] | None:
    """Where a call has its function, the function, the object that it is a method of, and its arguments."""
    index = next((i for i in node.feature.calls if isinstance(node.values[i], dict)), None)
    if index is None:
        return None
    pairs = [*zip(node.feature.parameters, node.values)]
    given = [v for p, v in pairs if p.takes == "value" or p.takes == "Variable" and not p.has("declares")]
    method = bool(node.values[index].get("object") and given)
    return index, node.values[index], given[0] if method else None, next(
        (v for p, v in pairs if p.takes == "Arguments"), given[method:])


def known(fact: Callable) -> Callable:
    """Works out a fact about a node, such as what it changes, only once. bounds.py starts that when the types of a
    function are checked, and whatever rewrites a node after that clears `types.facts`."""
    def asked(types: Types, node: Core, *more):
        if types.facts is None:
            return fact(types, node, *more)
        if (key := (fact, node, *more)) not in types.facts:
            types.facts[key] = fact(types, node, *more)
        return types.facts[key]

    return asked


def owner(types: Types, fn: dict) -> UserType | None:
    """The type that a function is a member of."""
    name = f"{fn['module']}.{fn['name'].rpartition('.')[0]}" if fn.get("module") else ""
    return types.generic.get(name) or types.get(name)


@known
def runs_other_code(types: Types, node: Core) -> bool:
    """Whether a node can run code of the program's that isn't in it, by the rules above."""
    feature, language = node.feature, node.feature.language
    makes = {*language.cell.effects} if language.cell else set()
    if feature.default_argument:
        return int(node.values[1].text) not in node.values[0].get("settled", ())
    if (feature.callable == "apply" or {*feature.effects} - {language.error_effect} - makes
            or releases.methods(types, node)):
        return True
    if feature.callable in ("reference", "bound", "statements") or (parts := call_parts(node)) is None:
        return False
    _, fn, recv, args = parts
    kind, name, forbids = owner(types, fn), fn["name"].rpartition(".")[2], {*fn.get("forbids", ())}
    native = kind is not None and kind.shape and kind.shape.get("native")
    given = [each.type for each in args if isinstance(each, (Core, Local))]
    if not fn.get("virtual") and (
            fn.get("object") and fn.get("accessor") == "get" and not args and makes and makes <= forbids and (
                fn.get("gives") or native and fn.get("result_range"))
            or native and not any(types[each].reference_counted for each in given) and any(
                name in (proof[2], each["name"].rpartition(".")[2])
                for functions in kind.functions.values() for each in functions for proof in each.get("proven", ()))):
        return False
    if "tag" in fn or fn.get("memberwise"):
        return False
    if "names" in fn:
        return bool(fn.get("effects")) or any(
            releases.counted(types, each) for each in (*given, *releases.flat(node.types.values())))
    own = types[recv.type] if isinstance(recv, (Core, Local)) else None
    alone = fn.get("alone")
    return not native and alone is None or bool(fn.get("mutating") and native or fn.get("effects")) or (
        not (alone or makes and makes <= forbids) or own is not None and own.heap or not all(
            number(types, each) for each in (*given, *(releases.inside(own) if own is not None else ()))))


def makes_error(types: Types, node: Core) -> bool:
    """Whether a node gives only numbers to a function of a @native package that can throw."""
    parts = call_parts(node)
    kind = parts and owner(types, parts[1])
    return bool(kind and kind.shape and kind.shape.get("native") and releases.throws(types, node) and all(
        number(types, each.type) for each in parts[3] if isinstance(each, (Core, Local))))


def number(types: Types, name: str) -> bool:
    """Whether a value of this type is a number, or some of them, with no methods of the program's: an enum that is
    stored as a number has none."""
    type = types[name]
    return not (type.reference_counted or type.heap or type.native or type.abstract or isinstance(
        type, UserType) and not type.shape.get("underlying")) and all(
            number(types, each) for each in releases.inside(type))


def replaces(types: Types, code: Core | list) -> bool:
    """Whether what `code` runs can replace an object in the place that it was read from."""
    return any(each.feature.assigns or runs_other_code(types, each) for each in every(code))


def holder(types: Types, core: Core) -> tuple[str, Core] | None:
    """The object that an assignment writes to, if finding the value could end it."""
    if core.feature.setter_for is not None:
        return releases.owner(types, core, 0) if replaces(types, core.values[1:]) else None
    return next((releases.owner(types, core, place, False) for place, value in core.feature.assigns
                 if value is not None and replaces(types, core.values[value])), None)


def staying(code: Core | list) -> list[Core]:
    """`every` node of some code that other code of the function can run after: without the statements that leave the
    function. All of a closure is with them, and all of a statement that catches errors."""
    found = []
    for each in code if isinstance(code, list) else [code]:
        if isinstance(each, list):
            found += staying(each)
        elif isinstance(each, Core) and each.values is not None:
            if each.feature.handles is not None or each.feature.callable == "statements":
                found += every(each)
                continue
            found.append(each)
            own = steps(each)
            left = own and ends(own) and not escapes(own)
            found += staying([value for value in each.values if not (left and value is own)])
    return found


def ends_objects(types: Types, code) -> bool:
    """Whether what `code` ends when it has run, and other code of the function runs after it, can run code of the
    program's. A variable that `code` itself declares lives on after it."""
    return any(ends_one(types, each, each is code) for each in staying(code))


@known
def ends_one(types: Types, node: Core, declares: bool = False) -> bool:
    """Whether what a node itself ends can run code of the program's: what it releases, and an object that it kept
    for a call or read from a variable that a closure shares, since that can have another one by then. With
    `declares`, without the variable that it declares."""
    calls = node.feature.callable == "apply" or bool(node.feature.calls)
    for each in (one for value in node.values for one in (value if isinstance(value, list) else [value])):
        if isinstance(each, (Core, Local)) and each.type and not releases.quiet(types, each.type):
            local = each if isinstance(each, Local) else variable(each)
            if local.boxed if local is not None else calls and replaces(types, node):
                return True
    if (held := holder(types, node)) is not None and not releases.quiet(types, held[1].type):
        return True
    for each in releases.ended(types, node):
        # An implicit conversion such as putting an object in an optional can keep a copy of a
        # variable's reference. Ending the copy can't end what the variable still has.
        if (isinstance(each, Core) and each.feature.annotation("coercion") and not each.feature.owns_result
                and each.feature.parameters[0].has("retains")):
            kept = variable(releases.source(types, each.values[0]))
            if kept is not None and not (kept.boxed or kept.by_ref or kept.module):
                continue
        made = each if isinstance(each, Core) else next(
            (releases.source(types, value) for parameter, value in zip(node.feature.parameters, node.values)
             if parameter.has("retains") and isinstance(value, Core)), None)
        exact = made is not None and bool(releases.called(made).get("constructor"))
        if not (declares and isinstance(each, Local)) and not releases.quiet(
                types, made.type if exact else each.type, exact):
            return True
    return False


def named(types: Types, name: str) -> set[str]:
    """The names of the fields of a structure, and of those in it. What an address leads to is not in it."""
    type = types[name]
    return set() if type.heap or type.native else {*(type.fields if isinstance(type, UserType) else ())}.union(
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


@known
def assigned_fields(types: Types, node: Core) -> set[str] | None:
    """The names of the fields that a node assigns, or None where that may change more: what a getter of a
    @native package gives, a structure, which a method can have by another name, or all that the
    destructor of an object changes. A @mut method that is alone changes those of its structure, by any name, and
    what its getters give, since a file doesn't see another one's private fields. A method can have an element of a
    list as `self`, so a list that is given a structure changes the fields of one."""
    _, fn, own, given = call_parts(node) or (0, {}, None, ())
    changed = [each for each in (*given, *([own] if fn.get("mutating") else ())) if isinstance(each, (Core, Local))]
    names = ({""} if fn.get("mutating") else set()).union(*(
        named(types, each.type) | (isinstance(each, Core) and element(types, each) or set()) for each in changed))
    if node.feature.counted is not None:  # who read the field has to be counted by now: see intervals.place_key
        names.add(field(node.values[node.feature.counted])[1])
    for p_i, _ in node.feature.assigns:
        if isinstance(place := node.values[p_i], Core):
            root = layout.root(types, place)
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
    `assigned_fields`. So is the default value of a parameter, which the caller works out. A function that is alone only
    because it forbids allocation can still call one of a @native package that makes an error, as `a / b` does: that
    breaks its promise, and effects.py reports it."""
    own, owner, nodes = checker.table.own, checker.table.owner, every(declaration)
    found = (checker.types[owner] if owner else checker.table).functions.get(own["name"].rpartition(".")[2], ())
    known = next((each for each in found if (each["module"], each["n"]) == (own["module"], own["n"])), {})
    values = [node for node in nodes if node.feature.default_value]
    if known.get("settled") and any(runs_other_code(checker.types, each) for node in values for each in every(
            node.values) if {int(word.text) for word in node.values if isinstance(word, Word)
                             and word.text.isdecimal()} <= {*known["settled"]}):
        raise RuntimeError(f"a default value of '{own['name']}' runs code, and it was found to run none")
    alone, makes = known.get("alone"), checker.language.cell and {*checker.language.cell.effects}
    if alone or alone is False and makes and makes <= {*own.get("forbids", ())}:
        given = {id(each) for node in values for each in every(node)}
        if any(id(node) not in given and (runs_other_code(checker.types, node) and (
                alone or not makes_error(checker.types, node)) or ends_one(checker.types, node, node is declaration))
               for node in nodes):
            raise RuntimeError(f"'{own['name']}' runs other code, and it was found to run none")


def changes(types: Types, code, leaving: bool = True) -> set[str] | None:
    """The names of the fields that running `code`, or releasing what it leaves behind, may change,
    or None where that may be any field. Without `leaving`, only what other code of the function can see."""
    names: set[str] = set()
    for node in every(code) if leaving else staying(code):
        if (runs_other_code(types, node) or (made := assigned_fields(types, node)) is None
                or ends_one(types, node, node is code)):
            return None
        names |= made
    return names
