"""The name of a type as text: the lengths in it, and how a message writes it.

`T[N * 2]` has the length `@times(N;2)` until N is known, and then it is worked out: with an N of 4 it is 8.
type_names.py reads one from what a program writes.
"""

import functools
import re

from .reader import LITERAL, ONE, REPEAT, qualifiers, split

def divided(a: int, b: int) -> int | None:
    """The whole number of times that one is in another, cut toward 0 as every target does."""
    return (abs(a) // abs(b) if (a < 0) == (b < 0) else -(abs(a) // abs(b))) if b else None


# What @bounds calls each step between two whole numbers, and what the step gives, or None.
STEPS = {"plus": lambda a, b: a + b, "minus": lambda a, b: a - b, "times": lambda a, b: a * b,
         "dividedBy": divided, "remainder": lambda a, b: a - b * divided(a, b) if b else None,
         "leftShift": lambda a, b: a << b if a >= 0 <= b < 63 else None,
         "rightShift": lambda a, b: a >> b if a >= 0 <= b < 63 else None}
STEP = re.compile(r"@(\w+)\((-?\d+);(-?\d+)\)")


def worked_out(text: str, lowest: float = float("-inf"), highest: float = float("inf")) -> str:
    """A length, or a type with lengths, once the numbers in it are known: `@times(4;2)` is 8. A step that
    has no result, or one out of range, stays as it is."""
    while (step := STEP.search(text)) is not None:
        made = STEPS[step[1]](int(step[2]), int(step[3]))
        if made is None or not lowest <= made <= highest:
            break
        text = f"{text[:step.start()]}{made}{text[step.end():]}"
    return text


def float_bits(written: str, mantissa: int) -> str:
    """The bits of the 16-bit number nearest to one that isn't negative. `mantissa` counts the bit that isn't stored."""
    top, bottom = (value := float(written)).as_integer_ratio()
    bias = (1 << 15 - mantissa) - 1
    exponent = max(top.bit_length() - bottom.bit_length(), 1 - bias) if value else 1 - bias
    return hex(round(value * 2.0 ** (mantissa - 1 - exponent)) + (exponent + bias - 1 << mantissa - 1))


def no_length(text: str, spelled: str) -> str:
    """Why a text is no length, or "" for a number, and for a step that has a type parameter in it."""
    if text[:1].isdecimal() or text[:1] in {"-", "@"}:
        wrong = STEP.search(text) if text[0] == "@" else text == "0" or not text.isdecimal()
        return f"a length is a whole number from 1, not {spelled if text[0] == '@' else text}" if wrong else ""
    return f"a length is a whole number, or a constant that is one{f", not '{spelled}'" * bool(text)}"


def plural(count: int | str, word: str) -> str:
    """A number of things, for an error message: `1 argument`, `2 arguments`."""
    return f"{count} {word}{'s' * (str(count) != '1')}"


def given(count: str, needed: str) -> str:
    return f"{plural(count, 'element')} given, {needed} needed"


def steps_spelled(text: str, features: list) -> str:
    """A length or a type with each step in it as a program writes it: `N * 2` for `@times(N;2)`."""
    while (step := re.search(r"@(\w+)\(([^();]*);([^();]*)\)", text)) is not None:
        label = next(each.label for each in features if each.bounds == step[1])
        inside = text[:step.start()].endswith((";", "("))
        made = f" {label} ".join(each.rpartition(".")[2].lstrip("$") for each in step.groups()[1:])
        text = f"{text[:step.start()]}{f'[{made}]' if inside else made}{text[step.end():]}"
    return text.replace("[", "(").replace("]", ")")


def beside(left: str, right: str) -> str:
    """Two parts of a type as a program writes them: with a space after a comma, and between two names."""
    gap = left and right and (left[-1] == "," or left[-1].isalnum() and right[0].isalnum())
    return f"{left} {right}" if gap else left + right


class Spelling:
    """How a language writes its types."""

    def spell(self, type: str, full: bool = False) -> str:
        """A type as a program writes it, for a message: `i64?` for `Optional<i64>`, and `Box<i64>`
        for a generic class of the program. A name is written without its module, unless `full`. An overload that
        doesn't fit writes some, and most never reach a message, so each is worked out once."""
        if (type, full) not in self.spellings:
            self.spellings[type, full] = self.spelled_out(type, full)
        return self.spellings[type, full]

    def spelled_out(self, type: str, full: bool) -> str:
        forbids, type = qualifiers(steps_spelled(type, self.features))
        prefix = self.spell_forbids(forbids)
        if type in self.alias_names:
            return prefix + self.alias_names[type]
        head, arguments = split(type)
        feature = self.spelled.get(head, self.spelled.get(""))
        if feature is None or not arguments:
            return prefix + (head if full else head.rpartition(".")[2]).lstrip("$")
        if feature.right:  # the first length that a program writes is the outer one: `f32[2][3]`
            tail = ""
            while split(type)[0] == head:
                type, length = split(type)[1]
                tail += "".join(part[1] if part[0] == LITERAL else self.spell(length) for part in feature.parts[1:])
            return prefix + self.spell(type, full) + tail
        (generic, names), made = split(feature.of), ""
        if len(arguments) < len(names) - (1 if feature.variadic else 0):
            return prefix + f"{head}<{', '.join(self.spell(a, full) for a in arguments)}>"
        of = {generic: [head], **dict(zip(names, ([each] for each in arguments)))}
        of[names[-1]] = arguments[len(names) - 1:]  # the last one writes the rest of them
        for part in feature.parts:
            text = part[1]
            if part[0] != LITERAL:
                columns = [[each[1]] * len(arguments) if each[0] == LITERAL else [
                    self.spell(one, full) for one in of.get(feature.parameters[each[1]].of, ())]
                           for each in (text if part[0] == REPEAT else [part])]
                rows = [functools.reduce(beside, row) for row in zip(*columns)]
                text = rows[0] if part[0] == ONE else (f"{part[2]} " if part[2] else "").join(rows)
            made = beside(made, text)
        return prefix + made

    def spell_forbids(self, forbids: frozenset[str]) -> str:
        """Greedily spells effect-forbid qualifiers using the language's declared @forbids labels."""
        left, labels = set(forbids), []
        for tags, label in sorted([*self.forbid_labels, *self.rules], key=lambda each: -len(each[0])):
            if tags and tags <= left:
                labels.append(label)
                left -= tags
        return "".join(f"{each} " for each in (*labels, *(f"@{tag.rpartition('.')[2]}" for tag in sorted(left))))
