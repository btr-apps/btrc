"""What uses an array or an element where it is stored, though reading either gives a copy.

A change to a part of an element, as in `items[0].x = 5` and `items[0].scale(2)`, or of what a guard has: the element
is replaced by the place where it is stored. See @assignTarget. So is one that a single value is read from, as in
`rows[0][5]`, where nothing else runs. And a constant that is set to an array, which a loop over the array has: where
nothing changes the array while the constant exists, the array itself is read. And a cell for atomic numbers, which
nothing can copy.
"""

from . import layout, releases
from .changes import changes, runs_other_code
from .flow_analysis import declared, every, operands as operands_of, variable
from .inference import Core
from .lowering import constant
from .symbol_table import CheckError, Local, Word


def change(checker, declaration: Core) -> None:
    """Replaces each element that checked code changes a part of."""
    nodes = every(declaration)
    for core, read in [(core, False) for core in nodes] + [(core, True) for core in nodes if core.feature.otherwise]:
        changed = [core] if read else [
            value for parameter, value in zip(core.feature.parameters, core.values) if isinstance(value, Core)
            and (parameter.has("lvalue") or layout.is_mut_receiver(core, parameter))]
        for element in changed:
            while (base := layout.projected(checker.types, element)) is not None:
                element = base
            setter = checker.language.setters.get(element.feature.name)
            if setter is not None and setter.part:
                place(checker, core, element, setter, read)


def place(checker, core: Core, element: Core, setter, read: bool) -> None:
    """Replaces the element that a node changes. What else the node needs is evaluated before the element is found if it
    can move that. If the node itself can, as a method can that gets the element's address, the element's object counts
    it while it runs. A structure such as a MemoryRange needs no count: the variable that has it keeps the elements. The
    value of a property takes and gives no object, which a mutex's guard lends for as long as it lives only."""
    language, kept = checker.language, []
    checker.narrowed = frozenset(  # what a test has narrowed where the program has the node is so in what replaces it
        checker.tested(each.values[0]) for each in every(core) if each.feature in language.narrowed) - {None}
    operands = [value for index in element.feature.order if not isinstance(value := element.values[index], dict)]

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

    def runs(*without) -> bool:
        return any(runs_other_code(checker.types, each) for each in every(core) if each not in (
            *without, *every(element)))

    if runs(core):
        if read:
            return
        settle(core)
    try:
        if not setter.part_call and any(each in checker.types and checker.types[each].reference_counted for each in [
                core.type, *(value.type for _, value in operands_of(core) if value is not element)]):
            raise CheckError(element.word, "E0108", "")
        part = language.by_name[setter.part]
        element.become(checker.added(part, operands, element.word, **{part.result: element.type}))
    except CheckError:
        if read:
            return
        raise CheckError(element.word, "E0108", f"'{language.spell(operands[0].type)}' gives a copy here: "
                                                f"change a variable, and store that") from None
    if read:
        return
    if held := runs():
        settle(operands[0])
    keep(element.values[0])  # the address, which is found once
    if held and setter.part_call and checker.types[operands[0].type].heap:
        wrap(language.by_name[setter.part_call], operands[0])
    for local, value in reversed(kept):
        wrap(language.temporary, local, value)


def read_in_place(checker, declaration: Core) -> None:
    """Drops the constants of a function that are only another name for an array. Refuses a copy that is too large."""
    types, nodes = checker.types, every(declaration)
    captured = {each for node in nodes if node.closure for each in node.closure.get("captures") or ()}
    for statements in [value for node in nodes for value in node.values if isinstance(value, list)]:
        for node in [each for each in statements if isinstance(each, Core) and each.values]:
            local, value = next(iter(declared(node)), None), node.values[-1]
            if local is None or local.borrowed or not isinstance(value, Core):
                continue
            generic, rest = types.generic.get(types[local.type].instance_of), statements[statements.index(node) + 1:]
            if generic is None or not generic.layout or not local.immutable or local in captured or (
                    changed(checker, value, rest)):
                layout.check_size(checker, value.word, local.type, False,
                                  "it is copied here. Use an index, or a MemoryRange")
                continue
            for each in every(rest):
                if variable(each) is local:
                    each.become(value)
            statements.remove(node)


def check_copied(checker, declaration: Core) -> None:
    """Refuses a copy of a cell. The copy would be another cell, which no other thread writes to or wakes. A feature
    that has the type of a cell itself for its parameter gets the cell, and no copy."""
    for node in every(declaration):  # a native function gets the cell itself
        for parameter, value in operands_of(node) if "names" not in releases.called(node) else ():
            if (not parameter.has("lvalue") and "<" not in parameter.kind and releases.is_place(checker.types, value)
                    and (releases.called(value) or value.feature.annotation("lvalue") is not None)):
                raise CheckError(value.word, "E0108", f"'{checker.language.spell(value.type)}' can't be copied, "
                                                      "because the copy would be another cell: use it where it is")


def changed(checker, value: Core, code: list) -> bool:
    """Whether an array is more than a variable or a field, or running `code` can change it."""
    types, inside = checker.types, every(value)
    if any(node.feature.annotation("lvalue") is None or node.feature.otherwise
           or any(isinstance(each, dict) for each in node.values) for node in inside):
        return True
    locals = {variable(node) for node in inside} - {None}
    if not locals.isdisjoint(layout.mutated_locals(types, every(code))):
        return True
    root = layout.root(types, value)
    if root is not None and not (root.boxed or root.by_ref) or (
            named := layout.static_field(types, value)) and named.constant:
        return False
    fields, setters = changes(types, code), checker.language.setters.values()
    given = [types[node.values[0].type] for node in every(code) if node.feature in setters]
    return fields is None or any(isinstance(each, Word) and each.text in fields for node in inside
                                 for each in node.values) or any(
        each.native or each.shape and each.shape.get("native") for each in given)  # it can be a range over the array
