"""The rules that need a whole declaration. Each is worked out from annotations on core features.

A function that returns a value returns one on every path: a core feature with @terminates always
leaves the function, and one with @terminates(parameters) leaves it when the code in each of those
parameters does, where exactly one of them runs. A @constructor sets every field that has no
initial value before it uses the object for anything else, and uses the object for nothing before
the constructor of the type that its type extends has run.

A type inherits from the type that it @extends and from the ones that it @implements. It doesn't
inherit from itself, a member of it has a name that no type it extends has, unless it is a
function that @overrides that one and takes and returns the same, and a type with objects of its
own has code for every virtual function. This file also works out the virtual table of a type,
since the same facts say what is in it: see @virtual and @synthesized(virtualTable).
"""

from collections.abc import Callable

from . import captures, constant_rules, effects, elements, layout, ownership, workgroups
from .intervals import check_range_override, const_int, constant
from .flow_analysis import ends, every, marked, steps, within
from .inference import Core
from .loader import TYPE
from .reader import Parameter
from .releases import called
from .symbol_table import CheckError, Local, TypeParameter, Word
from .types import Checker


def check(checker: Checker, declaration: Core) -> tuple[bool, list[str]] | None:
    if checker.owner is not None:
        inherits(checker, within(declaration, lambda parameter: parameter.takes == "TypeName"))
    elif checker.declared is not None:
        overload_signature(checker)
        default_parameters(checker, declaration)
        if checker.table.owner is not None:
            replaces(checker, declaration)
    if checker.has_lambdas:
        taken = captures.Captures(checker, declaration)
        checker.mutated |= taken.changed
        checker.lasting = taken.lasting(declaration)
    elements.change(checker, declaration)
    elements.read_in_place(checker, declaration)
    if checker.has_places:
        elements.check_copied(checker, declaration)
    if checker.has_exhaustive:
        check_exhaustive(checker, declaration)
    if checker.has_handles:
        effects.check_handles(checker, declaration)
    for n in every(declaration):
        if (st := checker.language.setters.get(n.feature.name)) is not None and not any(
                p.takes == "Function" for p in st.parameters):
            raise CheckError(n.word, "E0108", f"'{n.feature.label}' is write-only and can't be read")
    function = within(declaration, lambda parameter: parameter.has("body"))
    if checker.has_workgroup:
        workgroups.check(checker.types, function, declaration)
    if function is None:
        declared = within(declaration, lambda parameter: parameter.has("declares") and parameter.takes == "Variable")
        if declared is not None and declared.feature.kind == checker.language.top:
            for value in declared.values:
                if isinstance(value, Core):
                    constant(value, types=checker.types, allow_ctor=True)
                    refs: list[str] = []
                    stored = checker.target.emit(declared, checker.types).template.slots  # it is defined as data
                    message = ("this constant is stored in the program, so its value is written out: numbers and other "
                               "constants, or structs and arrays of them")
                    try:
                        constant(value, message=message, types=checker.types, allow_ctor=True,
                                 req_cat=layout.static_init_cat(checker.language, checker.target),
                                 target=checker.target, refs=None if stored else refs)
                        return True, sorted(set(refs))
                    except CheckError:
                        if stored:
                            raise
                        return False, []
        return None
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
    # What runs before the body has the constructor of the type that this one extends in it.
    for code, why in ((checker.preconditions, "in a constructor's precondition"),
                      (before, "before the constructor of the type that its type extends has run")):
        for node in every(code):
            if any(value is object and not parameter.has("self")
                   for parameter, value in zip(node.feature.parameters, node.values)):
                raise CheckError(node.word, "E0116", f"'{object.text}' can't be used {why}")
    own_type, lacking = checker.types[object.type], {}
    unset = unset_after(body, [field for field, (type, _, uninitialized, *_) in own_type.fields.items()
                               if uninitialized and type in checker.types and not checker.types[type].void],
                        object, own_type, lacking)
    if unset:
        raise CheckError(lacking[unset[0]].word if unset[0] in lacking else checker.declared, "E0116",
                         f"the constructor must set {field_label(unset[0], lacking)}")


def unset_after(code: list, unset: list[str], object: Local, own_type, lacking: dict[str, Core]) -> list[str]:
    """Those of an object's unset fields that some way through this code of its constructor leaves unset and goes on.
    Until all are set, a statement may assign to a field of the object, and may not use the object for anything else.
    The ways are the parameters that @terminates names, or the guarded code and the handlers of @handles, where a
    handler can't tell what the guarded code has set. `lacking` gets the statement that sets a field on one way only."""
    for statement in code:
        if not unset:
            break
        values, last, ends_with = statement.values, [], statement.feature.annotation("terminates")
        ways = [value for parameter, value in zip(statement.feature.parameters, values)
                if ends_with is not None and parameter.name in ends_with.values]
        nodes = every([each for each in values if not any(each is way for way in ways)] if ways else statement)
        if statement.feature.handles is not None:
            _, guarded, handlers, cleanup = statement.feature.handles
            ways, last, nodes = [values[guarded], *values[handlers]], values[cleanup], []
        used = [each for each in nodes if object in each.values]
        direct = not any(p.takes == "code" for p in statement.feature.parameters)
        field = direct and len(used) == 1 and assigned_field(nodes, used[0], own_type)
        if used and not field:
            raise CheckError(used[0].word, "E0116", f"'{object.text}' can't be used until the constructor sets "
                                                    f"{field_label(unset[0], lacking)}")
        if ways:
            always, *left = [unset_after(way if isinstance(way, list) else [way], unset, object, own_type, lacking)
                             for way in [last, *ways]]
            left = [fields for way, fields in zip(ways, left) if not ends(way)]
            unset = [each for each in always if any(each in fields for fields in left)]
            lacking.update({each: statement for each in unset if not all(each in fields for fields in left)})
        unset = [each for each in unset if each != field]
        if unset and not ways and (returned := outer_return(statement)) is not None:
            raise CheckError(returned.word, "E0116",
                             f"the constructor returns before it sets {field_label(unset[0], lacking)}")
    return unset


def outer_return(code: Core | list) -> Core | None:
    """First normal return in `code` belonging to the enclosing function/constructor (not nested closures)."""
    for item in code if isinstance(code, list) else [code]:
        if not isinstance(item, Core) or item.values is None or item.feature.callable == "statements":
            continue
        if returns(item):
            return item
        for value in item.values:
            if isinstance(value, (Core, list)) and (found := outer_return(value)) is not None:
                return found
    return None


def field_label(name: str, lacking: dict[str, Core]) -> str:
    """The name of a field, or of the property that it is for (`Owner.prop.slot`), and on which ways it isn't set."""
    ways = f" on each way through this '{lacking[name].feature.label}' that goes on" if name in lacking else ""
    return f"'{name.split('.')[1] if '.' in name else name}'{ways}"


def assigned_field(nodes: list[Core], read: Core, own_type) -> str | None:
    """The field (or own backing field written via its @accessor(set)) that a statement assigns to,
    if `read` is the object that it belongs to: the object itself, or as a type it inherits from."""
    def matches(value) -> bool:
        return value is read or (isinstance(value, Core) and value.feature.cast and value.values[0] is read)

    for node in nodes:
        if node.feature.setter_for is not None and node.feature.accessor == "set" and matches(node.values[0]):
            if function := called(node):
                prefix = f"{own_type.word}.{function['name'].rpartition('.')[2]}."
                return next((f for f in own_type.fields if f.startswith(prefix)), None)
        for parameter, target in zip(node.feature.parameters, node.values):
            if parameter.has("lvalue") and isinstance(target, Core) and any(matches(v) for v in target.values):
                return next((value.text for each, value in zip(target.feature.parameters, target.values)
                             if each.takes == "Field"), None)
    return None


def check_exhaustive(checker: Checker, body) -> None:
    """Checks every @exhaustive branch for completeness, duplicates, and unreachable defaults."""
    for node in every(body):
        exh = node.feature.annotation("exhaustive")
        if exh is None or "wildcard" in exh.words():
            continue
        scrut = node.values[node.feature.scrutinee]
        scrut_type = checker.types[scrut.type]
        variants = (scrut_type.shape or {}).get("variants")
        seen_vars, seen_vals, wildcard = set(), set(), None
        arms = marked(node, "matches", "code")
        if not arms and isinstance(scrut_type, TypeParameter):  # it has no cases yet: see @parts
            continue
        for arm, following in zip(arms, [*arms[1:], None]):
            if following is not None and not steps(arm):
                leave = next(each.label for each in checker.language.features if (exits := each.annotation("exits"))
                             and "loop" not in exits.words())
                raise CheckError(arm.word, "E0135", f"this '{arm.feature.label}' has no code, and doesn't go on into "
                                 f"the next one: list its value with the next one's, or write '{leave}'")
            arm_exh = arm.feature.annotation("exhaustive")
            if arm_exh is not None and "wildcard" in arm_exh.words():
                if wildcard is not None:
                    raise CheckError(arm.word, "E0135", "duplicate default branch")
                wildcard = arm
                continue
            labels = [value for parameter, value in zip(arm.feature.parameters, arm.values)
                      if parameter.has("matches") and parameter.takes == "code"]
            for label in [each for value in labels for each in (value if isinstance(value, list) else [value])] or [arm]:
                if variants is not None:
                    vparam = marked(label, "memberOf")
                    if vparam is None:
                        raise CheckError(label.word, "E0135", f"expected a variant of '{scrut_type.word}'")
                    name = vparam["name"].rpartition(".")[2] if isinstance(vparam, dict) else vparam.text
                    if name in seen_vars:
                        raise CheckError(label.word, "E0135", f"duplicate '{scrut_type.word}.{name}'")
                    seen_vars.add(name)
                else:
                    val = marked(label, "matches")
                    cval = const_int(checker, val) if isinstance(val, Core) else None
                    if cval is None:
                        where = val.word if isinstance(val, Core) else label.word
                        raise CheckError(where, "E0135", "branch value must be an integer constant")
                    if cval in seen_vals:
                        raise CheckError(label.word, "E0135", f"duplicate value {cval}")
                    seen_vals.add(cval)
        if variants is not None:
            missing = [name for name in variants if name not in seen_vars]
            if missing and wildcard is None:
                listed = ", ".join(f"'{scrut_type.word}.{name}'" for name in missing)
                raise CheckError(node.word, "E0135", f"missing: {listed}")
            if not missing and wildcard is not None:
                raise CheckError(wildcard.word, "E0135",
                                 f"default branch is unreachable: all of '{scrut_type.word}' are handled")
        else:
            finite = not scrut_type.abstract and scrut_type.lowest is not None and scrut_type.highest is not None
            all_covered = finite and len(seen_vals) == scrut_type.highest - scrut_type.lowest + 1
            if not all_covered and wildcard is None:
                raise CheckError(node.word, "E0135", f"'{node.feature.label}' on {scrut_type.word} needs a default")
            if all_covered and wildcard is not None:
                raise CheckError(wildcard.word, "E0135",
                                 f"default branch is unreachable: all values of {scrut_type.word} are handled")
        if wildcard is None and checker.language.unreachable is not None:
            marked(node, "matches", "code").append(Core(checker.language.unreachable, [], node.word))


def returns(core: Core) -> bool:
    """Whether a node always leaves the function normally (excluding error raises)."""
    annotation = core.feature.annotation("terminates")
    err = core.feature.language.error_effect
    return annotation is not None and not annotation.values and not annotation.named and not (
        err and err in core.feature.effects)


def default_parameters(checker: Checker, declaration: Core, own: dict | None = None, word: Word | None = None) -> None:
    """Checks that defaulted parameters come last, don't appear on overrides, and don't read locals."""
    own, word = own or checker.table.own, word or checker.declared
    defaults, labels = own.get("defaults", []), own.get("labels", [])
    if not defaults:
        return
    all_nodes = every(declaration)
    native = next((node for node in all_nodes
                   if node.feature.annotation("native") is not None and "Function" in node.feature.declares), None)
    if native is not None:
        raise CheckError(word, "E0103", f"'{word.text}' can't declare default values with '{native.feature.label}'")
    if any(node.feature.annotation("overrides") is not None for node in all_nodes):
        raise CheckError(word, "E0103", f"'{word.text}' can't declare default values when overriding")
    missing = next((labels[i] for i in range(defaults[0], len(labels)) if i not in defaults), None)
    if missing is not None:
        raise CheckError(word, "E0103", f"parameter '{missing}' needs a default value because an earlier parameter "
                                        f"has one")
    for n in all_nodes:
        if not n.feature.default_value:
            continue
        for p, val in zip(n.feature.parameters, n.values):
            if p.takes != "value" or not isinstance(val, Core):
                continue
            nodes = every(val)
            lam_params = {loc for i in nodes if i.closure for loc in i.closure.get("param_locals", ())}
            for inner in nodes:
                bad = next((e for e in inner.values if isinstance(e, Local) and e.module is None
                            and e.borrowed and e not in lam_params), None)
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
        can_replace = replaced and (replaced.get("virtual") or replaced.get("stored")) and (
            replaced.get("accessor", "") == own.get("accessor", ""))
        raise CheckError(word, "E0127", f"'{word.text}' is already a member of '{inherited.word}'" + (
            f": {who} that replaces it says '{said}'" if can_replace and said else ""))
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
    if overrides and replaced is not None:
        keeps(checker, word, (type, own), (inherited, replaced))


def keeps(checker: Checker, word: Word, own: tuple, base: tuple) -> None:
    """Checks that a method promises what the one that it replaces does. Each has the type that declares it first."""
    checker.replaced.append((base, own))
    both = word, own[1], base[1], base[0].word
    effects.check_override(checker.language, *both)
    ownership.check_override(checker.language, *both)
    check_range_override(*both)


def set_virtual(node: Core, word: Word, place: Callable[[Parameter], int]) -> None:
    """Fills every @virtual Number parameter on `node` using `place(parameter)`."""
    for index, parameter in enumerate(node.feature.parameters):
        if parameter.has("virtual"):
            node.values[index] = Word(str(place(parameter)), word.token, word.expansion)


def replaces(checker: Checker, declaration: Core) -> None:
    """A member function (method, operator, or @accessor) among the members of the types that its
    type extends. It has the name of one of them only if it @overrides that one, and then it takes
    and returns what that one does. A virtual function gets its place in its type's table."""
    types, word = checker.types, checker.declared
    type, *extended = types.chain(checker.table.owner)
    nargs, fns = len(checker.table.own["parameters"]), type.functions.get(word.text, [])
    own = next((fn for fn in fns if fn["n"] == checker.table.own["n"]), fns[0] if fns else None)
    virtual = within(declaration, lambda parameter: parameter.has("virtual"))
    if own is None or own["name"] != checker.table.own["name"]:  # a constructor or duplicate member
        if checker.table.own.get("constructor") and checker.table.own.get("inline") and type.heap:
            inl = next((f.label for f in checker.language.features if f.annotation("inline")), word.text)
            raise CheckError(word, "E0122", f"'{inl}' is only for value type constructors, not '{type.word}'")
        return virtual and set_virtual(virtual, word, lambda _: 0)
    if own.get("mutating") and type.heap:
        lbl = checker.language.mutating_feat.label if checker.language.mutating_feat else own["name"]
        raise CheckError(word, "E0122", f"'{lbl}' is only for value types, not '{type.word}'")
    if virtual is not None:
        *before, (_, last) = types.virtual(type.name)[:len(extended) + 1]
        slots, key = [(name, fn["n"]) for name, fn in last], (word.text, own["n"])
        set_virtual(virtual, word, lambda _: sum(len(f) for _, f in before) + (slots.index(key) if key in slots else 0))
    is_op, acc = word.text in checker.language.operators, own.get("accessor", "")

    def match(each, exact: bool = False):
        found = each.functions.get(word.text, [])
        if acc:
            same = next((fn for fn in found if fn.get("accessor") == acc), None)
            return same or (found[0] if not exact and found else None)
        same = next((fn for fn in found if not fn.get("accessor") and len(fn["parameters"]) == nargs), None)
        return same or (found[0] if not exact and found and (not is_op or own.get("overrides")) else None)

    inherited = (next((e for e in extended if match(e, True) is not None), None) if (is_op or acc) else None) or next(
        (e for e in extended if word.text in e.fields or word.text in e.private_names or match(e) is not None), None)
    replaced = match(inherited, (is_op or bool(acc)) and match(inherited, True) is not None) if inherited else None
    same = bool(replaced) and replaced.get("accessor", "") == acc and (own["access"], type.signature(own)) == (
        replaced["access"], inherited.signature(replaced))
    if acc == "get" and own.get("overrides") and inherited and same:
        parent_set = next((fn for fn in inherited.functions.get(word.text, []) if fn.get("accessor") == "set"), None)
        if parent_set and (parent_set.get("virtual") or parent_set.get("overrides")) and not any(
                fn.get("accessor") == "set" for fn in fns):
            same = False
    check_override(checker, type, word, own, inherited, replaced, bool(acc), same)


def inherits(checker: Checker, core: Core) -> None:
    """A new type among the types that it inherits from. It doesn't inherit from itself, no field
    of it has the name of a member of a type that it extends, and unless it is @abstract it has
    code for every virtual function of the types that it inherits from.

    The type's declaration gets its virtual table, as nodes of the @synthesized(virtualTable) features
    in the kind of code that they are: one for each type that the type is, with where that type's
    virtual functions start, and one for each virtual function, in the table's order."""
    language, types, parameters = checker.language, checker.types, core.feature.parameters
    name = next(value for parameter, value in zip(parameters, core.values) if parameter.takes == "TypeName")
    type, *extended = chain = types.chain(checker.owner)
    for each in filter(None, [type.extends, *type.implements]):
        if type in [*types.chain(each)[:1], *types.inherited(each)]:
            raise CheckError(name, "E0129", f"'{type.word}' can't inherit from itself")
    layout.check_value_cycle(types, type, name)
    seen_vals, mem_kinds = {}, {p.kind for p in parameters if p.takes == "code"}
    static_cat = layout.static_init_cat(language, checker.target)
    for node in every(core):
        if node.feature.kind in mem_kinds and "Variable" in node.feature.declares:
            layout.check_static(type, node.word, marked(node, "declares").text)
            vp = next((p for p in node.feature.parameters if p.has("declares") and p.takes == "Variable"), None)
            for p, v in zip(node.feature.parameters, node.values):
                if p.takes == "value" and isinstance(v, Core) and not node.feature.effects:  # its value is code
                    vt = types.get(v.type) if v.type else None
                    strict = static_cat is not None and (
                        (vp is not None and not vp.has("immutable"))
                        or (checker.target is not None and "statics" in checker.target.emit(node, types).named)
                        or (vt is not None and static_cat in vt.categories))
                    constant(v, types=types, allow_ctor=True,
                             req_cat=static_cat if strict else node.feature.generics.get(p.kind),
                             target=checker.target if strict else None)
        if node.feature.annotation("variant") is not None:
            if type.shape.get("underlying") is not None:
                vword, vnum = marked(node, "declares"), int(marked(node, "variant", "Number").text)
                if vnum in seen_vals:
                    raise CheckError(vword, "E0111",
                                     f"'{vword.text}' has the same value ({vnum}) as '{seen_vals[vnum]}'")
                seen_vals[vnum] = vword.text
            elif "Function" in node.feature.declares:
                fn = marked(node, "declares")
                fn_word = Word(fn["name"].rpartition(".")[2], node.word.token, node.word.expansion)
                default_parameters(checker, node, fn, fn_word)
        for parameter, value in zip(node.feature.parameters, node.values):
            if parameter.takes == "Field" and parameter.has("declares") and extended and "." not in value.text:
                inherited = next((each for each in extended if value.text in each.fields
                                  or value.text in each.functions or value.text in each.private_names), None)
                if inherited is not None:
                    raise CheckError(value, "E0127", f"'{value.text}' is already a member of '{inherited.word}'")
    entry, slot = language.tables.get(TYPE), language.tables.get("Function")
    entries, slots, first = [], [], 0
    emit_vt = type.heap or bool(type.implements)
    for declaring, functions in types.virtual(type.name):
        if entry is not None and emit_vt:
            entries.append(Core(entry, [Word(declaring.name, name.token, name.expansion),
                                        Word(str(first), name.token, name.expansion)], name))
            entries[-1].types = {entry.parameters[0].of: declaring.name}
        for word, function in functions:
            used = types.used(type.name, word, len(function["parameters"]) if word in language.operators else None,
                              function.get("accessor", ""))
            if used is not None and not type.heap and used[1].get("mutating"):
                raise CheckError(
                    name, "E0131",
                    f"'{word}' of '{used[0].word}' mutates its receiver and can't implement '{declaring.word}'")
            if used is None or used[1].get("constraints") or (type.heap and not (
                    used[1].get("virtual") or used[1].get("overrides") or used[1].get("inline"))):
                used = (declaring, function)
            if not type.shape["abstract"] and used[1].get("abstract") and used[0] is not type:
                raise CheckError(name, "E0130", f"'{type.word}' needs code for '{word}' of '{declaring.word}'")
            if declaring not in chain and (used[1]["access"], used[0].signature(used[1])) != (
                    function["access"], declaring.signature(function)):
                raise CheckError(name, "E0131", f"'{word}' of '{used[0].word}' must match '{word}' of "
                                                f"'{declaring.word}': the same parameters, the same result and the "
                                                f"same access")
            if declaring not in chain:
                keeps(checker, Word(word, name.token, name.expansion), used, (declaring, function))
            if slot is not None and emit_vt:
                slots.append(Core(slot, [used[1]], name))
                slots[-1].types, slots[-1].generics = dict(used[0].arguments), used[1]["generics"]
                # The function as the type that declares it has it: a call of that one can reach this entry.
                slots[-1].use = (function["module"], function["name"], function["n"],
                                 *(declaring.arguments[each] for each in function["generics"]))
        first += len(functions)
    for parameter, value in zip(parameters, core.values):
        if slot is not None and parameter.kind == slot.kind:  # what a call looks for comes first: see @implements
            value += [*entries[len(chain):], *entries[:len(chain)], *slots]
