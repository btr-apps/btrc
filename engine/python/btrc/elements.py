"""A change to a part of an element, as in `items[0].x = 5` and `items[0].scale(2)`. Reading an element gives a copy, so
the element is replaced by the place where it is stored. See @assignTarget."""

from . import layout
from .flow_analysis import every, variable
from .inference import Core
from .intervals import may_mutate_props
from .lowering import constant
from .releases import called, runs_functions, taken
from .symbol_table import CheckError, Local


def change(checker, declaration: Core) -> None:
    """Replaces each element that checked code changes a part of."""
    for core in every(declaration):
        changed = [value for parameter, value in zip(core.feature.parameters, core.values) if isinstance(value, Core)
                   and (parameter.has("lvalue") or layout.is_mut_receiver(core, parameter))]
        for element in changed:
            while (base := layout.projected(checker.types, element)) is not None:
                element = base
            setter = checker.language.setters.get(element.feature.name)
            if setter is not None and setter.part:
                place(checker, core, element, setter)


def moves(checker, node: Core) -> bool:
    """Whether a node can run code that moves or ends an element: it is given an object, or it can make one, where the
    cycle collector can start."""
    forbidden = {*checker.table.own.get("forbids", ()), *called(node).get("forbids", ())}
    return may_mutate_props(node, checker) or bool(taken(node)) or (
        runs_functions(node) and not {*checker.language.cell.effects} <= forbidden)


def place(checker, core: Core, element: Core, setter) -> None:
    """Replaces the element that a node changes. What else the node needs is evaluated before the element is found if it
    can move that. If the node itself can, as a method can that gets the element's address, the element's object counts
    it while it runs."""
    language, kept, operands = checker.language, [], [element.values[index] for index in element.feature.order]

    def copy(node: Core) -> Core:
        same = Core(node.feature, node.values, node.word)
        same.become(node)
        return same

    def wrap(feature, *before) -> None:
        """Puts what changes the element inside a node of another feature."""
        core.become(checker.added(feature, [*before, copy(core)], core.word))

    def keep(value: Core) -> None:
        kept.append((Local("kept", value.type, False), copy(value)))
        value.become(checker.added(language.reads, [kept[-1][0]], value.word))

    def settle(value) -> None:
        """Keeps each part of a value in a variable. A constant, a lambda and a variable need none."""
        if isinstance(value, list) or isinstance(value, Core) and element in every(value):
            for each in value if isinstance(value, list) else [value.values[index] for index in value.feature.order]:
                settle(each)
        elif isinstance(value, Core) and not constant(value) and not value.feature.callable and (
                (found := variable(value)) is None or checker.is_closure_mutated(found)):
            keep(value)

    def others() -> list[Core]:
        inside = every(element)
        return [each for each in every(core) if each not in inside]

    if any(moves(checker, each) for each in others() if each is not core):
        settle(core)
    try:
        part = language.by_name[setter.part]
        element.become(checker.added(part, operands, element.word, **{part.result: element.type}))
    except CheckError:
        raise CheckError(element.word, "E0108", f"'{language.spell(operands[0].type)}' gives a copy of an element: "
                                                f"change a variable, and set the element to it") from None
    if held := any(moves(checker, each) for each in others()):
        settle(operands[0])
    keep(element.values[0])  # the address, which is found once
    if held:
        wrap(language.by_name[setter.part_call], operands[0])
    for local, value in reversed(kept):
        wrap(language.temporary, local, value)
