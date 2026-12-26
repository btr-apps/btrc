"""A template's text, taken apart once into its lines, and the slots in them: see templates.py."""

import re
from collections.abc import Callable

from .layout import LAYOUT_SLOTS
from .loader import HELPER

SLOT = re.compile(r"\{\{|\}\}|\{(\w+(?:<[\w<>,]+>)?)(?:\.(\w+))?(\+)?(?::([^{}|]*)(?:\|([^{}]*))?)?\}")
FREE = 99  # a slot that accepts any expression without parentheses


class Slot:
    """A slot in a template: `{name}`, `{name.named}`, `{name:separator|empty}` or `{name+:prefix}`.
    The name is a parameter's or a type parameter's, or a type made of type parameters: `{Optional<T>}`.
    `limit` is the loosest precedence an expression can have and go there without parentheses,
    `beside` the operators next to the slot, and `glue` a prefix operator right before it, which
    an expression that starts with the same character would merge with."""
    __slots__ = ("name", "named", "prefix", "separator", "empty", "limit", "beside", "glue")

    def __init__(self, name: str, named: str | None = None, prefix: str | None = None, separator: str | None = None,
                 empty: str | None = None):
        self.name, self.named, self.separator, self.empty = name, named, separator or "", empty or ""
        self.prefix = prefix == "+"  # `+`: prefix each item instead of placing between items
        self.limit, self.beside, self.glue = FREE, [], ""

    def joined(self, items) -> str:
        """These items as the slot writes them, or its text for none."""
        text = self.separator.join(items)
        return (self.separator + text if self.prefix and items else text) or self.empty


class Template:
    def __init__(self, text: str, target):
        parts, position = [], 0
        for found in SLOT.finditer(text):
            parts += [text[position:found.start()], Slot(*found.groups()) if found.group(1) else found.group()[0]]
            position = found.end()
        parts.append(text[position:])
        self.slots = [part for part in parts if isinstance(part, Slot)]
        lines: list[list] = [[]]  # each line's text and slots; its first part is text, which has its indent
        tokens = []
        for part in parts:
            if isinstance(part, Slot):
                lines[-1].append(part)
                tokens.append(part)
            else:
                first, *rest = part.split("\n")
                lines[-1].append(first)
                lines += [[each] for each in rest]
                tokens += target.scanner.findall(part)
        self.lines: list[tuple[str, list]] = [(line[0][:len(line[0]) - len(line[0].lstrip())], line) for line in lines]
        # One slot and nothing else, which a parameter fills.
        self.passthrough = len(tokens) == 1 and len(self.slots) == 1 and self.slots[0].name not in (HELPER, *LAYOUT_SLOTS)
        self.precedence, self.operator = target.scan(tokens)
        target.identifiers.update(w for p, w in zip(["", *tokens], tokens)
                                  if isinstance(w, str) and (w[0].isalpha() or w[0] == "_") and p not in (".", "\\"))
        target.identifiers.update(w + "{n}" for w, slot in zip(tokens, tokens[1:])
                                  if isinstance(w, str) and isinstance(slot, Slot) and slot.name == "n")

    def fill(self, value: Callable[[Slot], str]) -> str:
        """The text with `value(slot)` in each slot."""
        made = []
        for indent, line in self.lines:
            text = ("".join(p if isinstance(p, str) else value(p).replace("\n", "\n" + indent) for p in line)
                    if indent else "".join(p if isinstance(p, str) else value(p) for p in line))
            if text.strip() or len(line) == 1:
                made.append(text)
        return "\n".join(made)
