"""A change to a part of an element, as in `items[0].x = 5` and `items[0].scale(2)`. Reading an element gives a copy, so
the element is replaced by the place where it is stored. See @assignTarget."""

from . import layout
from .flow_analysis import every, variable
from .inference import Core
from .lowering import constant
from .releases import may_end
from .symbol_table import CheckError, Local


def change(checker, declaration: Core) -> None:
    """Replaces each element that checked code changes a part of."""
    for core in every(declaration):
        parameters = core.feature.parameters
        changed = [value for parameter, value in zip(parameters, core.values) if isinstance(value, Core)
                   and (parameter.has("lvalue") or layout.is_mut_receiver(core, parameter))]
        for element in changed:
            while (base := layout.projected(checker.types, element)) is not None:
                element = base
            setter = checker.language.setters.get(element.feature.name)
            if setter is not None and setter.part:
                place(checker, core, element, setter)


def place(checker, core: Core, element: Core, setter) -> None:
    """Replaces the element that a node changes. Code can move the element, so what the node needs is evaluated before
    the element is found, and the element's object is held for a method, which gets the element's address."""
    language, kept = checker.language, []

    def settle(value):
        """Keeps each part of a value in a variable. A constant, a lambda and a variable need none."""
        if isinstance(value, list):
            return [settle(each) for each in value]
        if not isinstance(value, Core) or constant(value) or value.feature.callable in ("expression", "statements") or (
                (found := variable(value)) is not None and not checker.is_closure_mutated(found)):
            return value
        if element not in every(value):
            kept.append((Local("kept", value.type, False), value))
            return checker.added(language.reads, [kept[-1][0]], value.word)
        for index in value.feature.order:
            if value.feature.parameters[index].guard is None:
                value.values[index] = settle(value.values[index])
        return value

    def runs() -> bool:
        saved, element.values = element.values, []  # what the element itself runs, it runs first
        try:
            return may_end(core)
        finally:
            element.values = saved

    if runs():
        settle(core)
    held, operands = runs(), [element.values[index] for index in element.feature.order]
    try:
        part = language.by_name[setter.part]
        element.become(checker.added(part, operands, element.word, **{part.result: element.type}))
    except CheckError:
        raise CheckError(element.word, "E0108", f"'{language.spell(operands[0].type)}' gives a copy of an element: "
                                                f"change a variable, and set the element to it") from None
    if held:
        same = Core(core.feature, core.values, core.word)
        same.become(core)
        core.become(checker.added(language.by_name[setter.part_call], [operands[0], same], core.word))
    for local, value in reversed(kept):
        same = Core(core.feature, core.values, core.word)
        same.become(core)
        core.become(checker.added(language.temporary, [local, value, same], core.word))
