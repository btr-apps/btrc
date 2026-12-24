"""Whole numbers in a type's name, as text. `T[N * 2]` has the length `@times(N;2)` until N is known, and then
it is worked out: with an N of 4 it is 8. type_names.py reads one from what a program writes."""

import math
import re

# What @bounds calls each step between two whole numbers, and what the step gives, or None.
STEPS = {"plus": lambda a, b: a + b, "minus": lambda a, b: a - b, "times": lambda a, b: a * b,
         "dividedBy": lambda a, b: a // b if a >= 0 < b else None,
         "shiftLeft": lambda a, b: a << b if a >= 0 <= b < 63 else None}
STEP = re.compile(r"@(\w+)\((-?\d+);(-?\d+)\)")


def worked_out(text: str, lowest: float = -math.inf, highest: float = math.inf) -> str:
    """A length, or a type with lengths, once the numbers in it are known: `@times(4;2)` is 8. A step that
    has no result, or one out of range, stays as it is."""
    while (step := STEP.search(text)) is not None:
        made = STEPS[step[1]](int(step[2]), int(step[3]))
        if made is None or not lowest <= made <= highest:
            break
        text = f"{text[:step.start()]}{made}{text[step.end():]}"
    return text


def no_length(text: str, spelled: str) -> str:
    """Why a text is no length, or "" for a number, and for a step that has a type parameter in it."""
    if text[:1].isdecimal() or text[:1] in {"-", "@"}:
        wrong = STEP.search(text) if text[0] == "@" else text == "0" or not text.isdecimal()
        return f"a length is a whole number from 1, not {spelled if text[0] == '@' else text}" if wrong else ""
    return f"a length is a whole number, or a constant of a module that is one{f", not '{spelled}'" * bool(text)}"


def given(count: str, needed: str) -> str:
    return f"{count} element{'s' * (count != '1')} given, {needed} needed"


def steps_spelled(text: str, features: list) -> str:
    """A length or a type with each step in it as a program writes it: `N * 2` for `@times(N;2)`."""
    while (step := re.search(r"@(\w+)\(([^();]*);([^();]*)\)", text)) is not None:
        label = next(each.label for each in features if each.bounds == step[1])
        inside = text[:step.start()].endswith((";", "("))
        made = f" {label} ".join(each.rpartition(".")[2].lstrip("$") for each in step.groups()[1:])
        text = f"{text[:step.start()]}{f'[{made}]' if inside else made}{text[step.end():]}"
    return text.replace("[", "(").replace("]", ")")
