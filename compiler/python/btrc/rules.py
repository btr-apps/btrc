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
since the same facts say what is in it: see @virtual and @generated(virtualTable).
"""

from __future__ import annotations

from collections.abc import Callable

from . import closures, effects
from .flow_analysis import ends, every
from .inference import Core
from .loader import TYPE, VALUE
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
    closures.analyze(declaration)
    if checker.has_exhaustive:
        check_exhaustive(checker, declaration)
    if checker.has_handles:
        check_handles(checker, declaration)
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
    for node in every(checker.preconditions):
        if any(value is object and not parameter.has("self")
               for parameter, value in zip(node.feature.parameters, node.values)):
            raise CheckError(node.word, "E0116", f"'{object.text}' can't be used in a constructor's precondition")
    for node in every(before):  # what runs before the body: the constructor of the type that this one extends
        if any(value is object and not parameter.has("self")
               for parameter, value in zip(node.feature.parameters, node.values)):
            raise CheckError(node.word, "E0116", f"'{object.text}' can't be used before the constructor of the type "
                                                 f"that its type extends has run")
    # Until every field with no initial value is set, a statement of the constructor may assign to
    # a field of the object, and may not use the object for anything else.
    own_type = checker.types[object.type]
    unset = [field for field, (type, _, uninitialized) in own_type.fields.items()
             if uninitialized and type in checker.types and not checker.types[type].void]
    for statement in body if unset else []:
        nodes = every(statement)
        used = [each for each in nodes if object in each.values]
        direct = not any(p.takes == "code" for p in statement.feature.parameters)
        field = direct and len(used) == 1 and assigned_field(nodes, used[0], own_type)
        if field:
            unset = [each for each in unset if each != field]
        elif used:
            raise CheckError(used[0].word, "E0116", f"'{object.text}' can't be used until the constructor sets "
                                                    f"'{field_label(unset[0])}'")
        returned = next((each for each in nodes if returns(each)), None)
        if returned is not None and unset:
            raise CheckError(returned.word, "E0116",
                             f"the constructor returns before it sets '{field_label(unset[0])}'")
    if unset:
        raise CheckError(checker.declared, "E0116", f"the constructor must set '{field_label(unset[0])}'")


def field_label(name: str) -> str:
    """The user-facing name of a field (or of a synthetic backing field `Owner.prop.slot`)."""
    return name.split(".")[1] if "." in name else name


def within(core: Core, wanted: Callable[[Parameter], bool]) -> Core | None:
    """The node that this node is, or wraps, which has a parameter that `wanted` holds for."""
    if core.values is None or core.feature.kind == VALUE:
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
    """The field (or own backing field written via its @accessor(set)) that a statement assigns to,
    if `read` is the object that it belongs to: the object itself, or as a type it inherits from."""
    def matches(value) -> bool:
        return value is read or (isinstance(value, Core) and value.feature.cast and value.values[0] is read)

    for node in nodes:
        if node.feature.setter_for is not None and node.feature.accessor == "set" and matches(node.values[0]):
            fn = next((v for p, v in zip(node.feature.parameters, node.values)
                       if p.takes == "Function" and isinstance(v, dict)), None)
            if fn is not None:
                prefix = f"{own_type.word}.{fn['name'].rpartition('.')[2]}."
                return next((f for f in own_type.fields if f.startswith(prefix)), None)
        for parameter, target in zip(node.feature.parameters, node.values):
            if parameter.has("assignable") and isinstance(target, Core) and any(matches(v) for v in target.values):
                return next((value.text for each, value in zip(target.feature.parameters, target.values)
                             if each.takes == "Field"), None)
    return None


def constant(core: Core, code: str = "E0118", message: str = "") -> None:
    """The value of a module's variable is worked out wherever the variable is read, so it calls
    nothing and reads only other such variables."""
    msg = message or "the value of a module's constant is made of numbers, operators and other constants"
    if core.feature.callable:
        raise CheckError(core.word, code, msg)
    has_type = any(p.takes == "TypeName" for p in core.feature.parameters)
    for parameter, value in zip(core.feature.parameters, core.values):
        is_field = parameter.takes == "Field" and not has_type
        if parameter.takes == "Function" or is_field or (isinstance(value, Local) and value.module is None):
            raise CheckError(core.word, code, msg)
        for each in value if isinstance(value, list) else [value]:
            if isinstance(each, Core):
                constant(each, code, msg)


def const_int(checker: Checker, core: Core) -> int | None:
    """Compile-time integer value of a branch constant (literal, character, lossless widening,
    same-type coercion, or literal module constant), or None if not statically foldable."""
    while (core.feature.annotation("implicit") is not None and len(core.values) == 1
           and isinstance(core.values[0], Core)):
        if "lossless" not in core.feature.annotation("implicit").words():
            return None
        core = core.values[0]
    if ([p.takes for p in core.feature.parameters] == ["TypeName", "value"]
            and isinstance(core.values[1], Core) and core.values[1].type == core.type):
        return const_int(checker, core.values[1])
    if len(core.feature.parameters) == 1:
        p, v = core.feature.parameters[0], core.values[0]
        if p.takes == "Number" and core.type and checker.types[core.type].mantissa is None:
            val = int(v.text)
            return -val if p.has("negative") else val
        if p.takes == "Character":
            return int(v.text)
    if len(core.values) == 1 and isinstance(core.values[0], Local) and core.values[0].module is not None:
        return core.values[0].const_value
    return None


def check_exhaustive(checker: Checker, body) -> None:
    """Checks every @exhaustive branch for completeness, duplicates, and unreachable defaults."""
    for node in every(body):
        exh = node.feature.annotation("exhaustive")
        if exh is None or "wildcard" in exh.words():
            continue
        scrut = node.values[node.feature.scrutinee]
        arms = next(v for p, v in zip(node.feature.parameters, node.values) if p.has("matches") and p.takes == "code")
        scrut_type = checker.types[scrut.type]
        variants = (scrut_type.shape or {}).get("variants")
        seen_vars, seen_vals, wildcard = set(), set(), None
        for arm in arms:
            arm_exh = arm.feature.annotation("exhaustive")
            if arm_exh is not None and "wildcard" in arm_exh.words():
                if wildcard is not None:
                    raise CheckError(arm.word, "E0135", "duplicate default branch")
                wildcard = arm
            elif variants is not None:
                vparam = next((v for p, v in zip(arm.feature.parameters, arm.values) if p.has("memberOf")), None)
                if vparam is None:
                    raise CheckError(arm.word, "E0135", f"expected a variant of '{scrut_type.word}'")
                vname = vparam["name"].rpartition(".")[2] if isinstance(vparam, dict) else vparam.text
                if vname in seen_vars:
                    raise CheckError(arm.word, "E0135", f"duplicate '{scrut_type.word}.{vname}'")
                seen_vars.add(vname)
            else:
                val = next((v for p, v in zip(arm.feature.parameters, arm.values) if p.has("matches")), None)
                cval = const_int(checker, val) if isinstance(val, Core) else None
                if cval is None:
                    where = val.word if isinstance(val, Core) else arm.word
                    raise CheckError(where, "E0135", "branch value must be an integer constant")
                if cval in seen_vals:
                    raise CheckError(arm.word, "E0135", f"duplicate value {cval}")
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
            arms.append(Core(checker.language.unreachable, [], node.word))


def check_handles(checker: Checker, body: list) -> None:
    """Checks every @handles statement for at least one handler/cleanup and non-shadowed handlers (`E0138`)."""
    for node in every(body):
        if node.feature.handles is None:
            continue
        _, _, h_idx, c_idx = node.feature.handles
        handlers, cleanup = node.values[h_idx], node.values[c_idx]
        if not handlers and not cleanup:
            raise CheckError(node.word, "E0138", f"'{node.feature.label}' needs at least one handler or cleanup block")
        seen: list[str] = []
        for handler in handlers:
            tp = next((p for p in handler.feature.parameters if p.subtype is not None), None)
            if tp is None:
                continue
            caught = handler.resolve(tp.of)[1]
            for prev in seen:
                if caught == prev or checker.types.subtype(caught, prev):
                    what = checker.language.spell(caught)
                    msg = (f"duplicate handler for '{what}'" if caught == prev
                           else f"handler for '{what}' is already covered by '{checker.language.spell(prev)}'")
                    raise CheckError(handler.word, "E0138", msg)
            seen.append(caught)


def returns(core: Core) -> bool:
    """Whether a node always leaves the function normally (excluding error raises)."""
    annotation = core.feature.annotation("ends")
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
    native = next((node for node in all_nodes if node.feature.annotation("native") is not None), None)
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
        can_replace = replaced and replaced.get("virtual") and replaced.get("accessor", "") == own.get("accessor", "")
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
        effects.check_override(word, own.get("forbids", ()), own.get("effects", ()),
                               replaced.get("forbids", ()), replaced.get("effects", ()), inherited.word)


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
        return virtual and set_virtual(virtual, word, lambda _: 0)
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

    The type's declaration gets its virtual table, as nodes of the @generated(virtualTable) features
    in the kind of code that they are: one for each type that the type is, with where that type's
    virtual functions start, and one for each virtual function, in the table's order."""
    language, types, parameters = checker.language, checker.types, core.feature.parameters
    name = next(value for parameter, value in zip(parameters, core.values) if parameter.takes == "TypeName")
    type, *extended = chain = types.chain(checker.owner)
    for each in filter(None, [type.extends, *type.implements]):
        if type in [*types.chain(each)[:1], *types.inherited(each)]:
            raise CheckError(name, "E0129", f"'{type.word}' can't inherit from itself")
    if not type.heap:
        seen_val: set[str] = set()

        def contains(target_name: str) -> bool:
            if target_name == type.name:
                return True
            if target_name in seen_val or (t := types.get(target_name)) is None or t.heap or t.native:
                return False
            seen_val.add(target_name)
            if t.instance_of is not None:
                args = [e for a in t.arguments.values() for e in (a if isinstance(a, tuple) else (a,))]
                return any(contains(e) for e in args)
            if t.shape is None:
                return False
            skip = t.shape.get("variants") or ()
            parts = [ft for fname, (ft, *_) in t.fields.items() if fname not in skip]
            parts += [t.of(p) for fns in t.functions.values() for fn in fns if "tag" in fn for p in fn["parameters"]]
            return any(contains(e) for e in parts)

        own_skip = type.shape.get("variants") or ()
        parts = [ft for fname, (ft, *_) in type.fields.items() if fname not in own_skip]
        parts += [type.of(p) for fns in type.functions.values() for fn in fns if "tag" in fn for p in fn["parameters"]]
        if any(contains(e) for e in parts):
            raise CheckError(name, "E0134", f"'{type.word}' contains itself by value")
    seen_vals: dict[int, str] = {}
    for node in every(core):
        if node.feature.annotation("variant") is not None:
            if type.shape.get("underlying") is not None:
                vword = next(v for p, v in zip(node.feature.parameters, node.values) if p.has("declares"))
                vnum = int(next(v for p, v in zip(node.feature.parameters, node.values)
                                if p.has("variant") and p.takes == "Number").text)
                if vnum in seen_vals:
                    raise CheckError(vword, "E0111",
                                     f"'{vword.text}' has the same value ({vnum}) as '{seen_vals[vnum]}'")
                seen_vals[vnum] = vword.text
            elif "Function" in node.feature.declares:
                fn = next(v for p, v in zip(node.feature.parameters, node.values) if p.has("declares"))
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
    for declaring, functions in types.virtual(type.name):
        if entry is not None:
            entries.append(Core(entry, [Word(declaring.name, name.token, name.expansion),
                                        Word(str(first), name.token, name.expansion)], name))
            entries[-1].types = {entry.parameters[0].of: declaring.name}
        for word, function in functions:
            used = types.used(type.name, word, len(function["parameters"]) if word in language.operators else None,
                              function.get("accessor", ""))
            if used is None or not (used[1].get("virtual") or used[1].get("overrides") or used[1].get("inline")):
                used = (declaring, function)
            if not type.shape["abstract"] and used[1].get("abstract") and used[0] is not type:
                raise CheckError(name, "E0130", f"'{type.word}' needs code for '{word}' of '{declaring.word}'")
            if declaring not in chain and (used[1]["access"], used[0].signature(used[1])) != (
                    function["access"], declaring.signature(function)):
                raise CheckError(name, "E0131", f"'{word}' of '{used[0].word}' must match '{word}' of "
                                                f"'{declaring.word}': the same parameters, the same result and the "
                                                f"same access")
            if declaring not in chain:
                effects.check_override(Word(word, name.token, name.expansion),
                                       used[1].get("forbids", ()), used[1].get("effects", ()),
                                       function.get("forbids", ()), function.get("effects", ()), declaring.word)
            if slot is not None:
                slots.append(Core(slot, [used[1]], name))
                slots[-1].types, slots[-1].generics = dict(used[0].arguments), used[1]["generics"]
                # The function as the type that declares it has it: a call of that one can reach this entry.
                slots[-1].use = (function["module"], function["name"], function["n"],
                                 *(declaring.arguments[each] for each in function["generics"]))
        first += len(functions)
    for parameter, value in zip(parameters, core.values):
        if slot is not None and parameter.kind == slot.kind:  # what a call looks for comes first: see @implements
            value += [*entries[len(chain):], *entries[:len(chain)], *slots]
