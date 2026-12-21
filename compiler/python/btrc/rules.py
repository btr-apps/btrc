"""The rules that need a whole declaration. Each is worked out from annotations on core features.

A function that returns a value returns one on every path: a core feature with @ends always
leaves the function, and one with @ends(parameters) leaves it when the code in each of those
parameters does, where exactly one of them runs. A @constructor sets every field that has no
initial value before it uses the object for anything else, and uses the object for nothing before
the constructor of the type that its type extends has run.

A type inherits from the type that it @extends and from the ones that it @implements. It doesn't
inherit from itself, a member of it has a name that no type it extends has, unless it is a
function that @overrides that one and takes and returns the same, and a type with objects of its
own has code for every virtual function. This file also works out the virtual table of a type,
since the same facts say what is in it: see @virtual and @virtualTable.
"""

from __future__ import annotations

from collections.abc import Callable

from .flow_analysis import ends, every
from .inference import Core
from .loader import TYPE
from .reader import Parameter
from .symbol_table import CheckError, Local, Word
from .types import Checker


def check(checker: Checker, declaration: Core) -> None:
    if checker.owner is not None:
        inherits(checker, within(declaration, lambda parameter: parameter.takes == "TypeName"))
    elif checker.declared is not None:
        overload_signature(checker)
        default_parameters(checker, declaration)
        if checker.table.owner is not None:
            replaces(checker, declaration)
    function = within(declaration, lambda parameter: parameter.has("body"))
    if function is None:
        declared = within(declaration, lambda parameter: parameter.has("declares") and parameter.takes == "Variable")
        if declared is not None and declared.feature.kind == checker.language.top:
            for value in declared.values:
                if isinstance(value, Core):
                    constant(value)
        return
    parameters = function.feature.parameters
    body = next(value for parameter, value in zip(parameters, function.values) if parameter.has("body"))
    if checker.result is not None and not ends(body):
        raise CheckError(checker.declared, "E0109", f"'{checker.declared.text}' returns "
                                                    f"{checker.language.spell(checker.result)}, but it can reach its "
                                                    f"end without returning")
    if function.feature.annotation("constructor") is None:
        return
    object = next(value for parameter, value in zip(parameters, function.values) if parameter.has("self"))
    before = [each for parameter, value in zip(parameters, function.values) if parameter.takes == "code"
              and not parameter.has("body") for each in value]
    for node in every(before):  # what runs before the body: the constructor of the type that this one extends
        if any(value is object and not parameter.has("self")
               for parameter, value in zip(node.feature.parameters, node.values)):
            raise CheckError(node.word, "E0116", f"'{object.text}' can't be used before the constructor of the type "
                                                 f"that its type extends has run")
    # Until every field with no initial value is set, a statement of the constructor may assign to
    # a field of the object, and may not use the object for anything else.
    own_type = checker.types[object.type]
    unset = ([field for field, (type, _, uninitialized) in own_type.fields.items()
              if uninitialized and type in checker.types and not checker.types[type].void]
             + [name for name, prop in own_type.properties.items()
                if prop.get("uninitialized") and prop["result"] in checker.types
                and not checker.types[prop["result"]].void])
    for statement in body if unset else []:
        nodes = every(statement)
        used = [each for each in nodes if object in each.values]
        field = len(used) == 1 and assigned_field(nodes, used[0], own_type)
        if field:
            unset = [each for each in unset if each != field]
        elif used:
            raise CheckError(used[0].word, "E0116", f"'{object.text}' can't be used until the constructor sets "
                                                    f"'{unset[0]}'")
        returned = next((each for each in nodes if returns(each)), None)
        if returned is not None and unset:
            raise CheckError(returned.word, "E0116", f"the constructor returns before it sets '{unset[0]}'")
    if unset:
        raise CheckError(checker.declared, "E0116", f"the constructor must set '{unset[0]}'")


def within(core: Core, wanted: Callable[[Parameter], bool]) -> Core | None:
    """The node that this node is, or wraps, which has a parameter that `wanted` holds for."""
    if core.values is None:
        return None
    if any(wanted(parameter) for parameter in core.feature.parameters):
        return core
    for value in core.values:
        for each in value if isinstance(value, list) else [value]:
            found = isinstance(each, Core) and within(each, wanted)
            if found:
                return found
    return None


def assigned_field(nodes: list[Core], read: Core, own_type) -> str | None:
    """The field or own storage property that a statement assigns to, if `read` is the object that
    it belongs to: the object itself, or the object as a type that it inherits from."""
    def matches(value) -> bool:
        return value is read or (isinstance(value, Core) and value.feature.cast and value.values[0] is read)

    for node in nodes:
        if node.feature.setter_for is not None and matches(node.values[0]):
            prop = next((value for each, value in zip(node.feature.parameters, node.values)
                         if each.takes == "Property" and isinstance(value, dict)), None)
            if prop is not None:
                name = prop["name"].rpartition(".")[2]
                return name if own_type.properties.get(name, {}).get("storage") else None
        for parameter, target in zip(node.feature.parameters, node.values):
            if parameter.has("assignable") and isinstance(target, Core) and any(matches(v) for v in target.values):
                return next((value.text for each, value in zip(target.feature.parameters, target.values)
                             if each.takes == "Field"), None)
    return None


def constant(core: Core) -> None:
    """The value of a module's variable is worked out wherever the variable is read, so it calls
    nothing and reads only other such variables."""
    for parameter, value in zip(core.feature.parameters, core.values):
        if parameter.takes in ("Function", "Field") or (isinstance(value, Local) and value.module is None):
            raise CheckError(core.word, "E0118", "the value of a module's constant is made of numbers, operators and "
                                                 "other constants")
        for each in value if isinstance(value, list) else [value]:
            if isinstance(each, Core):
                constant(each)


def returns(core: Core) -> bool:
    """Whether a node always leaves the function."""
    annotation = core.feature.annotation("ends")
    return annotation is not None and not annotation.values


def default_parameters(checker: Checker, declaration: Core) -> None:
    """Checks that defaulted parameters come last, don't appear on overrides, and don't read locals."""
    own, word = checker.table.own, checker.declared
    defaults, labels = own.get("defaults", []), own.get("labels", [])
    if not defaults:
        return
    all_nodes = every(declaration)
    native = next((node for node in all_nodes if node.feature.annotation("native") is not None), None)
    if native is not None:
        raise CheckError(word, "E0103", f"'{word.text}' can't declare default values with '{native.feature.label}'")
    if any(node.feature.annotation("overrides") is not None for node in all_nodes):
        raise CheckError(word, "E0103", f"'{word.text}' can't declare default values when overriding")
    missing = next((labels[i] for i in range(defaults[0], len(labels)) if i not in defaults), None)
    if missing is not None:
        raise CheckError(word, "E0103", f"parameter '{missing}' needs a default value because an earlier parameter "
                                        f"has one")
    for inner in (i for n in all_nodes if n.feature.default_value for p, v in zip(n.feature.parameters, n.values)
                  if p.takes == "value" and isinstance(v, Core) for i in every(v)):
        bad = next((e for e in inner.values if isinstance(e, Local) and e.module is None and e.borrowed), None)
        if bad is not None:
            raise CheckError(inner.word, "E0101", f"a default value can't use '{bad.text}'")


def overload_signature(checker: Checker) -> None:
    """Checks that an @overload operator declaration is a non-generic instance member of a type,
    has one of its declared parameter counts, and returns its fixed result type if any."""
    word = checker.declared
    op = checker.language.operators.get(word.text)
    if op is None:
        return
    if checker.table.owner is None or checker.object is None:
        raise CheckError(word, "E0101", f"'{word.text}' is for an object member of a type"
                         if checker.table.owner is not None else f"'{word.text}' is for a member of a type")
    if len(checker.table.own["generics"]) > len(checker.types[checker.table.owner].shape["generics"]):
        raise CheckError(word, "E0103", f"'{word.text}' can't have type parameters of its own")
    nargs = len(checker.table.own["parameters"])
    if nargs not in op.arities:
        allowed = " or ".join(map(str, sorted(op.arities)))
        raise CheckError(word, "E0103", f"'{word.text}' takes {allowed} parameter{'s' * (op.arities != {1})}, "
                                        f"not {nargs}")
    fixed = None if op.of is None or op.of in op.generics else op.of
    if fixed is not None and (checker.result is not None if checker.types[fixed].void else checker.result != fixed):
        actual = checker.language.spell(checker.result or checker.table.own["result"])
        raise CheckError(word, "E0103", f"'{word.text}' must give {checker.language.spell(fixed)}, found {actual}")


def check_override(checker: Checker, type, word: Word, own: dict, inherited, replaced: dict | None,
                   is_prop: bool, same: bool) -> None:
    """Checks abstract, collision, visibility, and signature rules for a member function or property."""
    overrides = own.get("overrides")
    if own.get("abstract") and not type.shape["abstract"]:
        raise CheckError(word, "E0126", f"'{word.text}' needs code, since '{type.word}' has objects of its own")
    if not overrides and inherited is not None:
        said = next((feature.label for feature in checker.language.features if feature.annotation("overrides")), "")
        who = "a member" if is_prop else "a function"
        raise CheckError(word, "E0127", f"'{word.text}' is already a member of '{inherited.word}'" + (
            f": {who} that replaces it says '{said}'" if replaced and replaced.get("virtual") and said else ""))
    if overrides and (replaced is None or replaced.get("inline")
                      or not (replaced.get("virtual") or replaced.get("overrides"))):
        what = "a property" if is_prop else "a function"
        raise CheckError(word, "E0128", f"'{word.text}' replaces nothing: no type that '{type.word}' extends has "
                                        f"{what} '{word.text}' that can be replaced")
    hidden = replaced and checker.table.hidden(word, word.text, replaced["access"], inherited.shape["package"],
                                               inherited.name)
    if overrides and hidden:
        raise hidden
    if overrides and not same:
        detail = ("the same type and the same access" if is_prop
                  else "the same parameters, the same result and the same access")
        raise CheckError(word, "E0128", f"'{word.text}' must match '{word.text}' of '{inherited.word}': {detail}")


def set_virtual(node: Core, word: Word, place: Callable[[Parameter], int]) -> None:
    """Fills every @virtual Number parameter on `node` using `place(parameter)`."""
    for index, parameter in enumerate(node.feature.parameters):
        if parameter.has("virtual"):
            node.values[index] = Word(str(place(parameter)), word.token, word.expansion)


def property_slots(checker: Checker, node: Core, type, extended: list, word: Word, own: dict) -> None:
    """Fills @virtual slot numbers on a property declaration and checks its override and collision
    rules against extended types."""
    *before, (_, last) = checker.types.virtual(type.name)[:len(extended) + 1]
    base, slots = sum(len(functions) for _, functions in before), [(name, bool(fn.get("write"))) for name, fn in last]
    set_virtual(node, word, lambda p: base + (slots.index(k) if (k := (word.text, p.has("property"))) in slots else 0))
    inherited = next((e for e in extended if any(word.text in m for m in (e.fields, e.functions, e.properties))), None)
    replaced = inherited.properties.get(word.text) if inherited else None
    has_set = bool(replaced and (replaced["set_virtual"] or (replaced["overrides"] and replaced["setter"])))
    same = bool(replaced) and (own["access"], type.of(own["result"]), own["setter"]) == (
        replaced["access"], inherited.of(replaced["result"]), has_set) and (
        not own["setter"] or own["set_access"] == replaced["set_access"])
    check_override(checker, type, word, own, inherited, replaced, True, same)


def replaces(checker: Checker, declaration: Core) -> None:
    """A member function or property among the members of the types that its type extends. It has
    the name of one of them only if it @overrides that one, and then it takes and returns what that
    one does. A virtual member gets its place among the virtual entries of its type."""
    types, word = checker.types, checker.declared
    type, *extended = types.chain(checker.table.owner)
    prop_node = within(declaration, lambda p: p.has("declares") and p.takes == "Property")
    if prop_node is not None:
        own = type.properties.get(word.text)
        if own is not None and own["n"] == checker.table.own["n"] and own["decl"] == checker.table.own["name"]:
            property_slots(checker, prop_node, type, extended, word, own)
        else:
            set_virtual(prop_node, word, lambda _: 0)
        return
    nargs, fns = len(checker.table.own["parameters"]), type.functions.get(word.text, [])
    own = next((fn for fn in fns if fn["n"] == checker.table.own["n"]), fns[0] if fns else None)
    virtual = within(declaration, lambda parameter: parameter.has("virtual"))
    if own is None or own["name"] != checker.table.own["name"]:  # a constructor or duplicate member
        return virtual and set_virtual(virtual, word, lambda _: 0)
    if virtual is not None:
        *before, (_, last) = types.virtual(type.name)[:len(extended) + 1]
        slots, key = [(name, fn["n"], "write" in fn) for name, fn in last], (word.text, own["n"], False)
        set_virtual(virtual, word, lambda _: sum(len(f) for _, f in before) + (slots.index(key) if key in slots else 0))
    is_op = word.text in checker.language.operators

    def match(each, exact: bool = False):
        found = each.functions.get(word.text, [])
        same = next((fn for fn in found if len(fn["parameters"]) == nargs), None)
        return same or (found[0] if not exact and len(found) == 1 and (not is_op or own.get("overrides")) else None)

    inherited = (next((e for e in extended if match(e, True) is not None), None) if is_op else None) or next(
        (e for e in extended if word.text in e.fields or word.text in e.properties or match(e) is not None), None)
    replaced = match(inherited, is_op and match(inherited, True) is not None) if inherited else None
    same = bool(replaced) and (own["access"], type.signature(own)) == (
        replaced["access"], inherited.signature(replaced))
    check_override(checker, type, word, own, inherited, replaced, False, same)


def inherits(checker: Checker, core: Core) -> None:
    """A new type among the types that it inherits from. It doesn't inherit from itself, no field
    of it has the name of a member of a type that it extends, and unless it is @abstract it has
    code for every virtual function of the types that it inherits from.

    The type's declaration gets its virtual table, as nodes of the @virtualTable features in the
    kind of code that they are: one for each type that the type is, with where that type's virtual
    functions start, and one for each virtual function, in the table's order."""
    language, types, parameters = checker.language, checker.types, core.feature.parameters
    name = next(value for parameter, value in zip(parameters, core.values) if parameter.takes == "TypeName")
    type, *extended = chain = types.chain(checker.owner)
    for each in filter(None, [type.extends, *type.implements]):
        if type in [*types.chain(each)[:1], *types.inherited(each)]:
            raise CheckError(name, "E0129", f"'{type.word}' can't inherit from itself")
    for node in every(core):
        for parameter, value in zip(node.feature.parameters, node.values):
            if parameter.takes == "Field" and parameter.has("declares") and extended:
                inherited = next((each for each in extended if value.text in each.fields or value.text in each.functions
                                  or value.text in each.properties), None)
                if inherited is not None:
                    raise CheckError(value, "E0127", f"'{value.text}' is already a member of '{inherited.word}'")
            elif parameter.takes == "Property" and parameter.has("declares") and isinstance(value, dict):
                prop_name = value["name"].rpartition(".")[2]
                if prop_name in type.properties:
                    property_slots(checker, node, type, extended,
                                   Word(prop_name, value["token"], node.word.expansion), type.properties[prop_name])
    entry, slot = language.tables.get(TYPE), language.tables.get("Function")
    entries, slots, first = [], [], 0
    for declaring, functions in types.virtual(type.name):
        if entry is not None:
            entries.append(Core(entry, [Word(declaring.name, name.token, name.expansion),
                                        Word(str(first), name.token, name.expansion)], name))
            entries[-1].types = {entry.parameters[0].of: declaring.name}
        for word, function in functions:
            is_prop = "write" in function
            used = types.used(type.name, word, len(function["parameters"]) if word in language.operators else None,
                              is_prop, bool(function.get("write")))
            if used is None or not (used[1].get("virtual") or used[1].get("overrides") or used[1].get("inline")):
                used = (declaring, function)
            if not type.shape["abstract"] and used[1].get("abstract") and used[0] is not type:
                raise CheckError(name, "E0130", f"'{type.word}' needs code for '{word}' of '{declaring.word}'")
            if declaring not in chain and (used[1]["access"], used[0].signature(used[1])) != (
                    function["access"], declaring.signature(function)):
                raise CheckError(name, "E0131", f"'{word}' of '{used[0].word}' must match '{word}' of "
                                                f"'{declaring.word}': the same parameters, the same result and the "
                                                f"same access")
            if slot is not None:
                slots.append(Core(slot, [used[1]], name))
                slots[-1].types, slots[-1].generics = dict(used[0].arguments), used[1]["generics"]
                # The function as the type that declares it has it: a call of that one can reach this entry.
                slots[-1].use = (function["module"], function.get("decl", function["name"]), function["n"],
                                 *(declaring.arguments[each] for each in function["generics"]))
        first += len(functions)
    for parameter, value in zip(parameters, core.values):
        if slot is not None and parameter.kind == slot.kind:  # what a call looks for comes first: see @implements
            value += [*entries[len(chain):], *entries[:len(chain)], *slots]
