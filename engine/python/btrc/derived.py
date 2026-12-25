"""What a type gets from the values in it: the categories that the spec declares with `@derives`, whether it can be
a key, which takes an operator and a method that go together (`key` and `hash` of `@overload`), and which properties
of its interfaces its public fields answer for (`@fieldAccessor`)."""

from .reader import LENGTH, qualifiers

PROMISED = ("forbids", "promises")  # what a function says that it doesn't do


def value_parts(t) -> list[str]:
    """Field and variant payload type names embedded directly by value inside `t`."""
    if t.shape is None:
        return []
    skip = t.shape.get("variants") or ()
    parts = ([ft for _, ft in t.layout_fields] if not t.heap and t.layout_fields
             else [ft for fn, (ft, *_) in t.fields.items() if fn not in skip])
    if t.heap:
        return parts
    return parts + [t.of(p) for fns in t.functions.values() for fn in fns if "tag" in fn for p in fn["parameters"]]


def derivation(types, found) -> tuple[tuple, list[str]]:
    """What a type can derive, and the types of the values in it, which decide whether it does."""
    if found.shape is not None and found.instance_of is None:
        feat, around = types.language.by_name.get(found.feature), found.shape.get("layout")
        return (*(feat.derives if feat else ()), *(types.language.by_name[around].derives if around else ())
                ), value_parts(found)
    if found.instance_of is not None and (gen := types.generic.get(found.instance_of)):
        return gen.derives, [e for n, a in found.arguments.items() for e in (a if isinstance(a, tuple) else (a,))
                             if gen.generics.get(n) != LENGTH]
    return (), []


def own(type, operator: str) -> list[dict]:
    """The operators of a name that a type writes itself, rather than gets from its fields."""
    return [each for each in type.functions.get(operator, ()) if not each.get("derived")]


def defined(types, name: str, operator: str) -> list[dict]:
    """Those of a type and of the ones that it extends."""
    return [each for type in types.chain(name) for each in own(type, operator)]


def resolved(type, function: dict) -> dict | None:
    """A member that a type could have got, with what it promises there, or None if the type did without it."""
    return next((function | {key: each[key] for key in PROMISED if key in each} for each in type.functions.get(
        function["name"].rpartition(".")[2], ()) if function["n"] == each["n"]), None)


def answering(types, found, function: dict) -> dict | None:
    """The accessor of a public field, with the restrictions of the property that it answers for, or None if what the
    type inherits from has none. A field that can change has no @send: its author would have to say that it's safe."""
    name, box = function["name"].rpartition(".")[2], types.language.box_effects
    asked = [other for type in types.inherited(found.name) for other in type.functions.get(name, ())
             if function["accessor"] == other.get("accessor")]
    said = {key: sorted({one for each in asked for one in each.get(key, ())}) for key in PROMISED}
    if name not in found.shape.get("consts", ()):
        said["promises"] = [each for each in said["promises"] if {*types.language.by_name[each].forbids} != box]
    return function | {key: all for key, all in said.items() if all} if asked else None


def key_parts(types, found, operator: str) -> list[str] | None:
    """The types in a type that have to be keys for it to be one, or None if it is none whatever they are: a type that
    writes the operator itself has to say its hash too, and one that gets it from its fields has the hash of those."""
    category, written = types.language.operator_categories[operator], defined(types, found.name, operator)
    if types.subtype(found.name, types.language.keys[operator][1]):
        return [found.arguments[g] for each in written for g, needed in each.get("constraints", ())
                if needed == category and g in found.arguments]
    derives, parts = derivation(types, found)
    return None if written or all(granted != category for _, granted, *_ in derives) else parts


def lacks(types, name: str, category: str | None) -> str:
    """Why a type is no key, as the end of an error message: whether it is the operator or the method that is missing,
    and in which of the types in it. Nothing for any other category."""
    for operator, (key, _, method) in types.language.keys.items():
        if key == category:
            found, sign = types[name], operator.rpartition(" ")[2]
            for part in key_parts(types, found, operator) or ():
                if key not in types[part].categories:
                    return lacks(types, part, category)
            if defined(types, name, operator):
                return f": '{types.language.spell(name)}' has an '{sign}' of its own, but no '{method}'"
            if types.language.operator_categories[operator] not in found.categories:
                return f": '{types.language.spell(name)}' has no '{sign}'"
    return ""


def holds(types, found, category: str) -> bool:
    """Whether a type's const fields keep the ranges that they promise if it has a category: memory could make a value
    of it from any bytes, or from zeros. An enum has the same limits."""
    limits, (kept, zero) = (found.shape or {}).get("limits", ()), types.language.limited
    return not limits or category in kept or category == zero and all(low <= 0 <= (high or 0) for low, high in limits)


def resolve_derived(types, found) -> None:
    """Adds the categories that a type gets from its operators and from the values in it. That can ask for those of any
    other type first, which are worked out then. A type that is asked for its own while that goes on has none yet."""
    if found.name in types.deriving:
        return
    types.deriving.add(found.name)

    def has_cat(p: str, c: str) -> bool:
        if (t := types.get(p)) is None:
            return False
        if c not in t.categories and (t.shape is not None or t.instance_of is not None):
            resolve_derived(types, t)
        return c in t.categories

    if found.shape is not None:
        found.categories |= {category for op, category in types.language.operator_categories.items() if any(
            fn["object"] and fn["access"] != "private" and len(fn["generics"]) == len(owner.shape["generics"])
            and [qualifiers(owner.of(each))[1] for each in fn["parameters"]] == [qualifiers(owner.name)[1]]
            and all(has_cat(owner.arguments[of], c) for of, c in fn.get("constraints", ()) if of in owner.arguments)
            for owner in (found, *types.inherited(found.name)) for fn in own(owner, op))}
        found.functions = {name: left for name, each in found.functions.items() if (left := [
            kept for fn in each if (kept := answering(types, found, fn) if fn.get("derived") and fn.get("accessor")
                                    else fn)])}
    derives, parts = derivation(types, found)
    operators = types.language.operator_categories
    custom_ops = {cat for op, cat in operators.items() if defined(types, found.name, op)}

    for reqs, gr, mf, makes in derives:
        if gr not in custom_ops and len(parts) >= mf and holds(types, found, gr) and all(
                has_cat(p, r) for p in parts for r in reqs):
            found.categories |= {gr}
        elif makes:
            found.functions = {op: each for op, each in found.functions.items()
                               if operators.get(op) != gr or not each[0].get("derived")}
    for op, (key, *_) in types.language.keys.items():
        needed = key_parts(types, found, op) if operators[op] in found.categories else None
        if needed is not None and all(has_cat(each, key) for each in needed):
            found.categories |= {key}
    types.deriving.discard(found.name)
