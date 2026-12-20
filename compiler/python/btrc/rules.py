"""The rules that need a whole function. Each is worked out from annotations on core features.

There are two. A function that returns a value returns one on every path: a core feature with
@ends always leaves the function, and one with @ends(parameters) leaves it when the code in each
of those parameters does, where exactly one of them runs. And a @constructor sets every field that
has no initial value before it uses the object for anything else.
"""

from __future__ import annotations

from .inference import Core
from .symbol_table import CheckError
from .types import Checker


def check(checker: Checker, declaration: Core) -> None:
    function = with_body(declaration)
    if function is None:
        return
    parameters = function.feature.parameters
    body = next(value for parameter, value in zip(parameters, function.values) if parameter.has("body"))
    if checker.result is not None and not ends(body):
        raise CheckError(checker.declared, "E0109", f"'{checker.declared.text}' returns {checker.result}, but it can "
                                                    f"reach its end without returning")
    if function.feature.annotation("constructor") is None:
        return
    # Until every field with no initial value is set, a statement of the constructor may assign to
    # a field of the object, and may not use the object for anything else.
    object = next(value for parameter, value in zip(parameters, function.values) if parameter.has("self"))
    fields = checker.types[object.type].fields
    unset = [field for field, (type, _, uninitialized) in fields.items() if uninitialized and type in checker.types]
    for statement in body if unset else []:
        nodes = every(statement)
        used = [each for each in nodes if object in each.values]
        field = len(used) == 1 and assigned_field(nodes, used[0])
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


def with_body(core: Core) -> Core | None:
    """The node with a @body that this node is, or wraps."""
    if core.values is None:
        return None
    if any(parameter.has("body") for parameter in core.feature.parameters):
        return core
    for value in core.values:
        for each in value if isinstance(value, list) else [value]:
            found = isinstance(each, Core) and with_body(each)
            if found:
                return found
    return None


def every(core: Core) -> list[Core]:
    """A node and every node inside it."""
    found = [core]
    for value in core.values:
        for each in value if isinstance(value, list) else [value]:
            found += every(each) if isinstance(each, Core) else []
    return found


def assigned_field(nodes: list[Core], read: Core) -> str | None:
    """The field that a statement assigns to, if `read` is the object that the field belongs to."""
    for node in nodes:
        for parameter, target in zip(node.feature.parameters, node.values):
            if parameter.has("assignable") and isinstance(target, Core) and read in target.values:
                return next((value.text for each, value in zip(target.feature.parameters, target.values)
                             if each.takes == "Field"), None)
    return None


def returns(core: Core) -> bool:
    """Whether a node always leaves the function."""
    annotation = core.feature.annotation("ends")
    return annotation is not None and not annotation.values


def ends(code: Core | list, leaves: bool = False) -> bool:
    """Whether no code runs after this code, because every path through it leaves the function,
    or with `leaves`, the function or the body of the loop the code is in."""
    if isinstance(code, list):
        return any(ends(each, leaves) for each in code)
    if leaves and code.feature.annotation("leaves") is not None:
        return True
    annotation = code.feature.annotation("ends")
    if annotation is None:
        return False
    parameters = [parameter.name for parameter in code.feature.parameters]
    return all(ends(code.values[parameters.index(name)], leaves) for name in annotation.values)
