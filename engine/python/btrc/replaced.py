"""Whether a call can replace what it uses while it runs: the object in a field, or its own method by another class's.

The check of a function notes which fields each of its nodes assigns (`sets`), and the text of a call has a question
between two marks (`asking`). effect_graph.keeps answers the questions of a whole program at once, and `answered` puts
1 or 0 in the place of each when a file's text is put together. So an edit changes only the files that get another
answer.
"""

import json
import re
from collections.abc import Iterable

from . import changes, layout, releases
from .fields import fixed_fields
from .inference import Core
from .loader import split
from .symbol_table import CheckError, Local, Types

QUESTION = re.compile("\1([^\1]*)\1")


def asking(names: Iterable[str], calls: Iterable[tuple]) -> str:
    """The question whether some fields keep what they have while some calls run. Without a field, whether no class of
    the program has another method in the place of the one that is called."""
    return json.dumps([sorted(names), sorted(map(list, calls), key=str)], separators=(",", ":"))


def answered(text: str):
    """A file's text with the answers to its questions."""
    asked = sorted({*QUESTION.findall(text)})
    found = dict(zip(asked, (yield [("keeps", each) for each in asked]) if asked else ()))
    return QUESTION.sub(lambda each: str(int(found[each[1]])), text)


def path(types: Types, place: Core | None, through: bool = True) -> set[str]:
    """The fields that a place is read through, each with its type, and "[]" for an element of a list or an array, or
    only those of the object that has the place. A single number is left out, since what is asked about here is an
    object, what has one in it, or a value that is too large to copy."""
    names: set[str] = set()
    last = place
    while isinstance(place, Core) and place.values:
        value, name = releases.field(place)
        if name and (place is not last or not place.type or releases.inside(types[place.type])
                     or not changes.number(types, place.type)):
            owner = next((each.name for each in (types.chain(value.type) if isinstance(value, Core) else ())
                          if name in each.fields), "")
            names.add(f"{split(owner)[0]}.{name}")
        elif not name and layout.projected(types, place) is not None or place.feature.otherwise:
            names.add("[]")
        place = through and value or layout.projected(types, place)
    return names


def sets(checker, node: Core) -> set[str] | None:
    """The fields that a node itself assigns, gives the address of or asks about with @counted, as `path` names them,
    with "&" before the name too for an address. None if it runs code that its function's summary has no call for: C, a
    function value, or a function of the target that is given one."""
    types, feature, language, fn = checker.types, node.feature, node.feature.language, releases.called(node)
    makes = {*(language.cell.effects if language.cell else ()), language.error_effect}
    declares = {"Function", "TypeName"} & {*feature.declares}
    if feature.callable == "apply" or feature.annotation("extern") is not None or not (
            declares or feature.kind in language.effect_kinds or {*feature.effects} <= makes):
        return None
    names: set[str] = set()
    if "names" in fn:
        given = [types[each.type] for value in node.values for each in (value if isinstance(value, list) else [value])
                 if isinstance(each, (Core, Local)) and each.type]
        if not {*fn.get("effects", ())} <= makes or any(language.closure_category in each.categories for each in given):
            return None
        if any(each.native and not all(changes.number(types, one) for one in releases.arguments(each)) for each in given
               ) and (not node.type or types[node.type].void or not types[node.type].native and not releases.written(
                checker, node, "keep")):  # what it reads and leaves there is a new reference
            names.add("[]")
    if feature.counted is not None:
        names |= path(types, node.values[feature.counted], False)
    for parameter, value in zip(feature.parameters, node.values):
        if isinstance(value, Core) and not declares and (
                parameter.has("lvalue") or layout.is_mut_receiver(node, parameter)):
            root = layout.root(types, value)
            found = path(types, value, False) if root is None or root.by_ref else set()
            names |= found
            if node.type and types[node.type].native:  # what has the address can write there at any time
                names.update(f"&{name}" for name in found)
    return names


def check_counted(checker, place: Core, label: str) -> None:
    """Refuses (`E0123`) to ask how many have an object where a reader isn't counted: in a variable, and in a fixed
    field of another file's class, since `asked` of its type has only what its own file asks about."""
    value, name = releases.field(place)
    owner = next((each for each in checker.types.chain(value.type) if name in each.fields), None) if value else None
    if owner is None or not owner.heap or releases.called(place):
        raise CheckError(place.word, "E0123", f"'{label}' is for a field of an object: a variable can have an object "
                                              f"without being counted")
    if name in fixed_fields(checker.types, owner) and name not in owner.shape.get("asked", ()):
        raise CheckError(place.word, "E0123", f"'{name}' never changes, so only the file of '{owner.word}' can use "
                                              f"'{label}' on it")
