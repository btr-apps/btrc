"""Read-only types: a type that refuses some effects of its methods, as `const MemoryRange<u8>` refuses `writes`.

The language's definition says which effects those are (`restrictions`: what a feature that is a type forbids), and its
types' methods say which of them they have. The compiler knows neither by name. Only a type with such a method has a
read-only one. A value goes where the read-only type is expected, and never back. A function type keeps its own
restrictions, which are promises: one that promises more goes where less is asked for.
"""

from .loader import Language, Type, split
from .reader import a, qualifiers, qualify_type
from .restrictions import covers


def allows(language: Language, given: frozenset[str], wanted: frozenset[str]) -> bool:
    """Whether a value whose type has some restrictions can go where a type with others is expected. A function
    value promises its own, so it needs all that are wanted. A read-only one refuses something, and keeps to that."""
    limits = language.restrictions
    return covers(given, wanted - limits) and given & limits <= wanted


def writers(types, name: str) -> bool:
    """Whether a type has methods with an effect that a read-only one refuses, as @writes on those that write."""
    found = types.get(name) or types.generic.get(split(name)[0])
    return found is not None and found.shape is not None and not found.forbids and any(
        not types.language.restrictions.isdisjoint(each.get("effects", ()))
        for functions in found.functions.values() for each in functions)


def read_only(types, name: str) -> str:
    """The read-only type of a type that has such methods, also inside an optional. Any other type is as it is."""
    head, arguments = split(name)
    if writers(types, name):
        return qualify_type(types.language.restrictions, name)
    generic = types.generic.get(head)
    return name if generic is None or generic.shape or generic.heap else types.language.flat(
        f"{head}<{','.join(read_only(types, each) for each in arguments)}>")


def writable(types, name: str) -> bool:
    """Whether code can write to memory with a value of a type: it isn't read-only, though it could be."""
    return read_only(types, name) != name


def stored(types, name: str) -> str:
    """The type that a target has for a type: the type itself for a read-only one, also in a value like an optional."""
    forbids, base = qualifiers(name)
    head, arguments = split(base)
    generic = types.generic.get(head)
    if generic is not None and not generic.shape and not generic.heap:
        base = types.language.flat(f"{head}<{','.join(stored(types, each) for each in arguments)}>")
    return qualify_type(forbids - types.language.restrictions, base)


def restricted(types, name: str, inner: Type) -> Type | str:
    """The type that has the restrictions of `name`, or what is wrong with that."""
    language, forbids = types.language, qualifiers(name)[0]
    limits, category = forbids & language.restrictions, language.closure_category
    if limits and not (forbids == limits and writers(types, inner.name)):
        return (f"'{language.spell(name)}' is no type: {inner.described} has nothing that "
                f"{' or '.join(sorted(limits))}")
    if not limits and category and category not in inner.categories:
        return f"'{language.spell(name)}' is no type: effect qualifiers only go on {a(category)}"
    if limits:  # it has the members of the type itself
        made = type(inner)(name, inner.shape, inner.arguments or None, inner.flat)
        made.categories, made.functions = inner.categories, inner.functions
    else:
        made = Type(name, inner.categories)
    made.category, made.instance_of, made.native = inner.category, inner.instance_of, inner.native
    made.arguments, made.void = inner.arguments, inner.void
    made.reference_counted, made.heap = inner.reference_counted, inner.heap
    made.forbids, made.base_type = forbids, inner.base_type or inner.name
    made.word = made.described = language.spell(name)
    return made


def from_fields(types, constructor: dict) -> dict:
    """A constructor that takes a value for each field, which is read-only where the field is `const`. Where a
    private field is hidden, nothing can call it."""
    name = split(constructor["result"])[0]
    shape = (types.generic.get(name) or types[name]).shape
    if not constructor.get("memberwise") or len(shape["fields"]) != len(constructor["parameters"]):
        return constructor
    return {**constructor, "parameters": [
        read_only(types, type) if field in shape.get("consts", ()) else type
        for field, type in zip(shape["fields"], constructor["parameters"], strict=True)]}


def top_level(types, variables: dict, functions: dict[str, list]) -> None:
    """Gives a file's constants the types that code can use them as, and its constructors theirs."""
    for each in variables.values():
        each.type = read_only(types, each.type)
    for name, found in functions.items():
        functions[name] = [from_fields(types, each) if each.get("memberwise") else each for each in found]


def refused(types, type: Type, function: dict) -> str | None:
    """What a function does that this type refuses, as an error's text."""
    limits = types.language.restrictions & type.forbids
    return next((f"'{function['name'].rpartition('.')[2]}' {effect}, and a '{type.word}' refuses that"
                 for effect in sorted(limits.intersection(function.get("effects", ())))), None)


def field_type(types, type: Type, declaring: Type, name: str, found: list) -> str:
    """A field's type, as code can use it on a value of a type: read-only if that is, or if the field is `const`."""
    const = name in declaring.shape.get("consts", ()) or name in declaring.static_fields and found[2]
    return read_only(types, found[0]) if const or types.language.restrictions & type.forbids else found[0]


def given(types, type: Type, declaring: Type, function: dict) -> dict:
    """A function as code can call it on a value of a type. What it gives is read-only if that is, except what the
    caller has alone, such as a copy."""
    if not (types.language.restrictions & type.forbids and function["result"]) or function.get("exclusive") == "result":
        return function
    result = declaring.of(function["result"])
    kept = read_only(types, result)
    return function if kept == result else {**function, "result": kept}


def preserves(types, source: Type, target: Type) -> bool:
    """Whether a conversion keeps the source's restrictions on all members of the target. A method that only
    reads can still give back a writable view, depending on the type arguments of the declaring type."""
    if types.language.restrictions.isdisjoint(source.forbids):
        return True
    for base in [target, *types.inherited(target.name)]:
        if writers(types, base.name) or any(writable(types, field_type(types, target, base, name, field))
                                           for name, field in base.fields.items()):
            return False
        for methods in base.functions.values():
            if any(fn["object"] and given(types, source, base, fn) != fn for fn in methods):
                return False
    return True
