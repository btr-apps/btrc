"""The name of a type as text: the lengths in it, and how a message writes it.

`T[N * 2]` has the length `@times(N;2)` until N is known, and then it is worked out: with an N of 4 it is 8.
type_names.py reads one from what a program writes.
"""

import re

from .reader import LITERAL, REPEAT, SEVERAL, qualifiers, split

# What @bounds calls each step between two whole numbers, and what the step gives, or None.
STEPS = {"plus": lambda a, b: a + b, "minus": lambda a, b: a - b, "times": lambda a, b: a * b,
         "dividedBy": lambda a, b: a // b if a >= 0 < b else None,
         "leftShift": lambda a, b: a << b if a >= 0 <= b < 63 else None}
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


class Spelling:
    """How a language writes its types."""

    def spell(self, type: str, full: bool = False) -> str:
        """A type as a program writes it, for a message: `i64?` for `Optional<i64>`, and `Box<i64>`
        for a generic class of the program. A name is written without its module, unless `full`."""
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
            if part[0] == REPEAT:
                first_param = next(each[1] for each in part[1] if each[0] != LITERAL)
                count = len(of.get(feature.parameters[first_param].of, ()))
                chunks = []
                for idx in range(count):
                    chunk = ""
                    for inner in part[1]:
                        piece = inner[1] if inner[0] == LITERAL else self.spell(
                            of[feature.parameters[inner[1]].of][idx], full)
                        gap = chunk and piece and (chunk[-1] == "," or (chunk[-1].isalnum() and piece[0].isalnum()))
                        chunk += f" {piece}" if gap else piece
                    chunks.append(chunk)
                text = (f"{part[2]} " if part[2] else "").join(chunks)
            else:
                written = [part[1]] if part[0] == LITERAL else of[feature.parameters[part[1]].of]
                texts = written if part[0] == LITERAL else [self.spell(each, full) for each in written]
                text = f"{part[2]} ".join(texts) if part[0] == SEVERAL else texts[0]
            gap = made and text and (made[-1] == "," or (made[-1].isalnum() and text[0].isalnum()))
            made += f" {text}" if gap else text
        return prefix + made

    def spell_forbids(self, forbids: frozenset[str]) -> str:
        """Greedily spells effect-forbid qualifiers using the language's declared @forbids labels."""
        if not forbids:
            return ""
        rem, labels = set(forbids), []
        for tags, label in self.forbid_labels:
            if tags and tags <= rem:
                labels.append(label)
                rem -= tags
        labels += [f"@{tag}" for tag in sorted(rem)]
        return " ".join(labels) + " "
