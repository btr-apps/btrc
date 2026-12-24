"""Whole numbers that belong to a type or to a call: how many items a program wrote, and the index of a
value whose type has its length, which is proven to be in range or checked."""

from . import intervals
from .inference import Core
from .lexer import unescape
from .parser import MANY
from .reader import LENGTH, Parameter
from .symbol_table import CheckError, Word


def count_of(core: Core, parameter: Parameter) -> Word:
    """The number for a @count parameter: how many items repeated, how many UTF-8 bytes a `String`
    parameter has, or the length in an expression's type. One that is a type parameter takes that length."""
    other = next(i for i, each in enumerate(core.feature.parameters)
                 if each.name == str(parameter.annotation("count").values[0]))
    value = core.values[other]
    if isinstance(value, Core):
        text = core.types.get(parameter.of)
        if text is None:
            raise CheckError(value.word, "E0103", "the length of this isn't known: put it in a variable first", False)
    else:
        text = str(len(unescape(value.text).encode("utf-8")) if core.feature.parameters[other].takes == "String" else (
            len(value[0][1]) if value[0][0] == MANY else 1) if isinstance(value, tuple) else len(value))
    if core.generics.get(parameter.of) == LENGTH and core.types.setdefault(parameter.of, text) != text:
        raise CheckError(core.word, "E0103", f"{text} element{'s' * (text != '1')} given, {core.types[parameter.of]} "
                                             f"needed")
    return Word(text, core.word.token, core.word.expansion)


def check_index(checker, node: Core, env: intervals.Env) -> None:
    """Puts an index inside the feature that checks it, unless it is proven to be in range. A length that is
    a type parameter can be any from 1."""
    at = [i for i, p in enumerate(node.feature.parameters) if p.takes == "value"][1]
    index, length = node.values[at], next(value.text for value in node.values if isinstance(value, Word))
    size = int(length) if length.isdecimal() else 1
    (low, high), key = intervals.eval_iv(index, env, checker), intervals.expr_key(index)
    if high < 0 or (low >= size and length.isdecimal()):
        raise CheckError(index.word, "E0142", f"index {high if high < 0 else low} is out of range for length "
                                             f"{checker.language.spell(length)}")
    if low < 0 or (high >= size and not intervals.proves_lt(index, length, env, checker)):
        made = Core(checker.language.by_name[node.feature.otherwise], [
            index, Word(length, node.word.token, node.word.expansion)], node.word)
        made.type = made.types[made.feature.result] = index.type
        node.values[at] = checker.commit(made)
    if key is not None and length.isdecimal():  # the index is in range from here on
        intervals.tighten(env, key, 0, size - 1, checker)
    node.checked = True
