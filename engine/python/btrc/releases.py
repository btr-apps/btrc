"""What a release can run. An object's last release runs its destructor and releases what it owns.

A variable is released at the end of its scope, a place when it is overwritten, and a new object
that nothing stores at the end of its statement. bounds.py forgets there what it has proven about
objects, and code_generator.py leaves out what an object that owns nothing doesn't need.
"""

from __future__ import annotations

from collections.abc import Iterator

from .flow_analysis import every
from .inference import Core
from .loader import VALUE, Type
from .reader import Feature, Parameter
from .symbol_table import Local, Types, UserType, Word, value_parts


def calls(parameter: Parameter) -> bool:
    """Whether a parameter names a function that its feature calls."""
    return parameter.takes == "Function" and not parameter.has("declares")


def owns(feature: Feature) -> bool:
    """Whether the value of a feature has a reference of its own, as a new object has: the feature
    calls a function for it, has @retains, or keeps the reference that it retains in it."""
    return feature.owns_result or any(
        each.has("retains") or (calls(each) and each.of == feature.result) for each in feature.parameters)


def counted(types: Types, name: str | None) -> bool:
    return bool(name) and name in types and types[name].reference_counted


def source(types: Types, core: Core) -> Core:
    """The expression whose reference a value is, inside the features that only pass it on."""
    while (counted(types, core.type) and not owns(core.feature) and len(core.values) == 1
           and isinstance(core.values[0], Core) and counted(types, core.values[0].type)):
        core = core.values[0]
    return core


def is_weak_field(types: Types, obj_type: str | None, field_name: str) -> bool:
    """Whether `field_name` on `obj_type` (or an extended ancestor) is declared `@weak`."""
    info = next((each.fields[field_name] for each in types.chain(obj_type) if field_name in each.fields), ())
    return len(info) > 3 and bool(info[3])


def is_weak_expr(types: Types, core) -> bool:
    """Whether `core` directly addresses a `@weak` local variable or a `@weak` field."""
    if not isinstance(core, Core) or core.values is None or core.feature.annotation("lvalue") is None:
        return False
    if len(core.values) == 1 and isinstance(core.values[0], Local):
        return core.values[0].weak
    field_idx = next((i for i, p in enumerate(core.feature.parameters)
                      if p.takes == "Field" and p.has("memberOf")), None)
    if field_idx is None or not isinstance(core.values[field_idx], Word):
        return False
    recv_idx = next((i for i, p in enumerate(core.feature.parameters)
                     if p.takes == "value" and isinstance(core.values[i], Core) and core.values[i].type), None)
    return recv_idx is not None and is_weak_field(types, core.values[recv_idx].type, core.values[field_idx].text)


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


def runs_functions(node: Core) -> bool:
    """Whether a node calls a function that the program or a package has code for."""
    return node.feature.callable == "apply" or any(calls(parameter) and isinstance(value, dict) and "names" not in value
                                                   for parameter, value in zip(node.feature.parameters, node.values))


def may_release(types: Types, borrowed: frozenset[Local], body) -> bool:
    """Whether running `body` can release anything, in it or in what it calls."""
    def one(node: Core) -> bool:
        ends = any(map(calls, node.feature.parameters)) and (node.type is None or types[node.type].void) and any(
            counted(types, each) for each in node.types.values() if isinstance(each, str))
        return ends or runs_functions(node) or is_weak_expr(types, node) or any(
            counted(types, each.type) or (isinstance(each, Local) and each.boxed)
            for each in ended(types, node) if each not in borrowed)

    return any(one(node) for node in every(body))


def private_rc(language, shape_raw: dict, qualify) -> list[str]:
    """Qualified non-weak/traced private field types that may hold RC edges (for subclass cycle tracing)."""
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
                yield from ((one, False) for one in inside(types[name]) if counted(types, one))


def inside(type: Type) -> list[str]:
    """The types of the values that a value of a type has in it."""
    return value_parts(type) if isinstance(type, UserType) else [
        one for each in type.arguments.values() for one in (each if isinstance(each, tuple) else (each,))]


def quiet(types: Types, name: str, exact: bool = False, seen: frozenset[str] = frozenset()) -> bool:
    """Whether releasing a value of a type runs no code of the program's: the value has no
    references, or its objects are all of @native packages. An object of a class that the program
    can extend can have a destructor of the program's, unless it is `exact`: of that class itself."""
    type = types.get(name)
    if name in seen or type is None or not type.reference_counted:
        return type is not None
    if not type.heap:
        return not type.abstract and all(quiet(types, each, False, seen | {name}) for each in inside(type))
    return bool(isinstance(type, UserType) and type.shape.get("native") and not type.shape["abstract"]
                and (exact or all(each["access"] != "public" for each in type.shape["constructors"]))
                and all(quiet(types, *each, seen | {name}) for each in owned(types, name)))


def runs_code(types: Types, code) -> bool:
    """Whether what `code` ends when it has run can run code of the program's: what its nodes end,
    except a variable that `code` itself declares, which lives on after it."""
    for node in every(code):
        for each in ended(types, node):
            if isinstance(each, Local):
                if node is code:
                    continue
                made = next((source(types, value) for parameter, value in zip(node.feature.parameters, node.values)
                             if parameter.has("retains") and isinstance(value, Core)), None)
            else:
                made = each
            exact = made is not None and any(calls(parameter) and value.get("constructor") for parameter, value
                                             in zip(made.feature.parameters, made.values) if isinstance(value, dict))
            if not quiet(types, made.type if exact else each.type, exact):
                return True
    return False
