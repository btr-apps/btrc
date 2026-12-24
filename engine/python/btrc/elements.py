"""A change to a part of an element that an operator gives, as in `items[0].x = 5` and `items[0].scale(2)`:
the element is read once into a variable, changed there, and set again. What the change needs is evaluated
before the element is read, since it can change the element too. See @assignTarget."""

from . import layout
from .flow_analysis import every, variable
from .inference import Core
from .lowering import constant
from .parser import NODE, PARAMETER
from .symbol_table import CheckError, Expansion, Local


def patterns(language) -> frozenset[int]:
    """The patterns that assign to their first child, or that can call a method of it that changes it."""
    return frozenset(i for i, each in enumerate(language.grammar.patterns) if language.setter_operators and (
        language.method_call in each or (each[0].order and each[0].parameters[each[0].order[0]].has("lvalue"))))


def change(checker, node: list, expansion: Expansion) -> Core | None:
    """The node, checked, if what it assigns to or calls a method of is in an element, and None if it isn't."""
    language, path, kept, local = checker.language, [node], [], Local("element", "", False)
    while (child := path[-1][4][0])[0] == NODE and any(
            each.annotation("lvalue") for each in language.grammar.patterns[child[1]]):
        path.append(child)
    calls = language.method_call in language.grammar.patterns[node[1]]
    at = next((i for i, each in enumerate(path) if i > (not calls) and each[1] in language.pattern_operators and any(
        f.name in language.setters for f in language.grammar.patterns[each[1]])), None)
    if at is None:
        return None

    def keep(value: Core) -> Core:
        """A variable with this value."""
        kept.append((Local("element", value.type, False), value))
        return checker.added(language.reads, [kept[-1][0]], value.word)

    def settle(value):
        """Keeps each part of a value that has to be evaluated before the element is read. A constant, a
        lambda and a variable don't."""
        if isinstance(value, list):
            return [settle(each) for each in value]
        if not isinstance(value, Core) or constant(value) or value.feature.callable in ("expression", "statements") or (
                (found := variable(value)) is not None and not checker.is_closure_mutated(found)):
            return value
        if all(variable(each) is not local for each in every(value)):
            return keep(value)
        for index in value.feature.order:
            if value.feature.parameters[index].guard is None:
                value.values[index] = settle(value.values[index])
        return value

    made = checker.node(path[at], expansion)  # evaluated here, and then an argument of the rest
    slot, plugged = len(expansion.arguments), [PARAMETER, len(expansion.arguments)]
    expansion.arguments.append(made)
    for each in reversed(path[:at]):
        plugged = [*each[:4], [plugged, *each[4][1:]]]
    try:
        return checker.node(plugged, expansion)
    except CheckError as error:
        holder, element, unchanged = None, made, error
    while element.feature.name not in language.setters and (
            base := layout.projected(checker.types, element)) is not None:
        holder, element = element, base
    setter = language.setters.get(element.feature.name)
    if (unchanged.code not in ("E0108", "E0119", "E0121") or setter is None
            or setter.name not in language.setter_operators):
        raise unchanged
    element.values = [settle(each) for each in element.values]
    present = setter.missing and checker.fitted(Core(language.by_name[setter.missing], [element], element.word), None)
    read = checker.commit(present) if isinstance(present, Core) else element
    if checker.types[read.type].heap:
        raise unchanged
    local.type = read.type
    value = checker.added(language.reads, [local], element.word)
    if holder is None:
        expansion.arguments[slot] = value
    else:
        holder.values = [value if each is element else each for each in holder.values]
    made = checker.node(plugged, expansion)
    if calls and not layout.is_mutating(made):
        raise unchanged
    settle(made)
    kept.append((local, read))
    store = checker.setter_call(setter, [element, value], element.word)
    returns = made.type is not None and not checker.types[made.type].void
    rest = checker.added(language.sequence, [store, keep(made)] if returns else [made, store], element.word)
    for each in reversed(kept):
        rest = checker.added(language.temporary, [*each, rest], element.word)
    return rest
