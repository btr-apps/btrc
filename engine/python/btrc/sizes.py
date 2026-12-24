"""How many bytes a value takes, and which are too many for the place it is in: a type can have so many
bytes, and a variable on a thread's stack far fewer. The numbers are in @layout of the type of an array."""

import math

from .symbol_table import CheckError, Word, value_parts


def size_of(types, name: str | tuple, inside: tuple[str, ...] = ()) -> int:
    """How many bytes a value takes at least, or several do: without what is between fields, and none for a
    type parameter."""
    if isinstance(name, tuple):
        return sum(size_of(types, each, inside) for each in name if isinstance(each, tuple) or not each.isdecimal())
    type = types.get(name)
    if type is None or type.heap or type.native or name in inside:
        return 8
    if type.layout is not None:
        return type.layout[0]
    generic, times = types.generic.get(type.instance_of), 1
    if generic is not None and generic.layout:
        times = type.arguments.get(generic.layout[0], generic.layout[0])
    parts = tuple(value_parts(type) or type.arguments.values())
    return (int(times) if str(times).isdecimal() else 0) * size_of(types, parts, (*inside, name))


def check(checker, word: Word, name: str, stored: bool) -> None:
    """Refuses a value that is too large, for any place or for the stack. What an instance of a generic function
    has was written by someone who doesn't know its types, so it isn't refused there."""
    generic = checker.language.generic.values()
    most, local = next((each.layout[2:] for each in generic if each.layout and each.layout[2]), (math.inf, math.inf))
    size, limit = size_of(checker.types, name), most if stored else local
    if size > limit and not checker.table.own.get("types"):
        raise CheckError(word, "E0103", f"'{word.text}' takes {size} bytes, and {limit} is the most " + (
            "a type can have" if stored else "on the stack: put it in a class's field, or use a MemoryRange"))
