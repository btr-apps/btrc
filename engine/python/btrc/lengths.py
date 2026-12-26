"""Whole numbers that belong to a type or to a call: how many items a program wrote, and the index of a
value whose type has its length, which is proven to be in range or checked."""

from . import intervals
from .type_text import given
from .inequalities import Env, number, only
from .inference import Core
from .lexer import unescape
from .loader import split
from .parser import MANY
from .reader import LENGTH, Parameter
from .symbol_table import CheckError, Word


def count_of(core: Core, parameter: Parameter) -> Word:
    """The number for a @count parameter: how many items repeated, how many UTF-8 bytes a `String`
    parameter has, or the length in an expression's type, or the one that a name stands for. One that is a type
    parameter takes that length."""
    other = next(i for i, each in enumerate(core.feature.parameters)
                 if each.name == str(parameter.annotation("count").values[0]))
    value = core.values[other]
    if isinstance(value, Core) or core.feature.parameters[other].takes == "TypeName":
        text = core.types.get(parameter.of)
        if text is None:
            raise CheckError(value.word, "E0103", "the length of this isn't known: put it in a variable first", False)
    else:
        text = str(len(unescape(value.text).encode("utf-8")) if core.feature.parameters[other].takes == "String" else (
            len(value[0][1]) if value[0][0] == MANY else 1) if isinstance(value, tuple) else len(value))
    if core.generics.get(parameter.of) == LENGTH and core.types.setdefault(parameter.of, text) != text:
        raise CheckError(core.word, "E0103", given(text, core.types[parameter.of]))
    return Word(text, core.word.token, core.word.expansion)


def measure(checker, core: Core, wanted: str, value: Core) -> None:
    """Gives the type parameters of an array that is expected what a list has for them: the N of `sum` is 3 in
    `sum([1, 2, 3])`, and the T is the type of the elements, if they have one."""
    known, type = core.resolve(wanted)
    head = split(value.type or value.pending or "")[0]  # what it is already has nothing to measure
    for feature, order, parts in () if known or type is None or type in core.generics else value.others:
        made = Core(feature, [], value.word)
        if split(feature.result)[0] != head and checker.binds(made, feature.result, type, value.word):
            unknown = {own: each for own, each in made.types.items() if core.unbound(each)}
            made.types = {own: each for own, each in made.types.items() if own not in unknown}
            [found] = checker.fit(feature, order, parts, value.word, [], made.types)
            for own, each in unknown.items() if isinstance(found, Core) else ():
                if own in found.types and each in core.generics:
                    checker.bind(core, each, found.types[own], value.word)
                elif own not in found.types:  # an array of arrays: the first one has the length of all
                    for first in [item for items in found.values if isinstance(items, list) for item in items][:1]:
                        measure(checker, core, each, first)


def can_be(checker, value: Core, type: str) -> bool:
    """Whether an overload that wasn't chosen makes this type, for each side of a `flag ? [1, 2] : [3, 4]`."""
    sides = [each for wanted, each in value.deferred if wanted == value.pending and isinstance(each, Core)]
    return all(can_be(checker, each, type) for each in sides) if sides else checker.other(value, type) is not None


def unproven(checker, value: Core, text: str) -> None:
    """Refuses a value whose check could throw, for a target where nothing can."""
    if checker.target is not None and not any(checker.language.error_effect in each.effects and (
            each.name in checker.target.emits) for each in checker.language.features):
        raise CheckError(value.word, "E0136", f"this {text}")


def check_index(checker, node: Core, env: Env) -> None:
    """Puts an index inside the feature that checks it, unless it is proven to be in range. A length that is
    a type parameter can be any from 1. One that is never in range is an error where the code can run, but not in an
    instance of a generic function, whose length its author doesn't know: there it raises an error when it runs."""
    at = [i for i, p in enumerate(node.feature.parameters) if p.takes == "value"][1]
    settled, node.checked = node.checked or env.impossible, True
    if settled:
        return
    index, length = node.values[at], next(value.text for value in node.values if isinstance(value, Word))
    env.types[length] = 1, 2**63 - 1
    low, high, least, most = intervals.against(index, number(int(length)) if length.isdecimal() else only(length),
                                               intervals.settled(env, node.values, checker), checker)
    if (high < 0 or least >= 0) and not checker.table.own.get("types"):
        raise CheckError(index.word, "E0142", f"index {high if high < 0 else low} is out of range for length "
                                             f"{checker.language.spell(length)}")
    if low < 0 or most >= 0:
        unproven(checker, index, "index isn't proven to be in range: compare it with the length")
        made = Core(checker.language.by_name[node.feature.otherwise], [
            index, Word(length, node.word.token, node.word.expansion)], node.word)
        made.type = made.types[made.feature.result] = index.type
        try:
            node.values[at] = checker.commit(made)
        except CheckError as error:  # there is no prelude, and a GPU has none
            raise CheckError(index.word, error.code, f"this index isn't proven to be in range: compare it with the "
                                                     f"length (for a check, {error})") from None
