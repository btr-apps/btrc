"""A text that is being edited, as its parse finds it. Of the text before it, everything stays that didn't change.

A declaration at the top of a text is an `Item`, and its parts are the items of its outermost lists: the members of a
type, the statements of a function. The parser takes over the declarations and the parts whose text is as it was. Where
one part of a type has changed and declares the same as before, only that part is read again, and everything else that
the type declares only moves. So a letter in a function's body costs what that function costs, however long its type is.

Parts are kept as marshal writes them: a tree has some thousand lists, which Python's collector would go through again
and again.
"""

import json
import marshal
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from . import jobs
from .interface import renumber
from .lexer import LexError, Tokens, lex, location
from .parser import MANY, NODE
from .recovery import Part, Repaired, RepairingParser, as_bytes, is_part

SAME = "label", "declares", "access", "entry", "owner"  # what of a member the rest of its type can depend on
OWN = *SAME, "tree", "mentions", "contracts"  # and what only it has


def filled(tree: list, trees: dict[int, list]) -> list:
    """A tree with trees in place of the parts that it names, and without its other parts."""
    if tree[0] in (NODE, MANY):
        for each in tree[-1]:
            if not is_part(each):
                filled(each, trees)
    if tree[0] == MANY:
        tree[1] = [found for each in tree[1] for found in (trees.get(each[2], ()) if is_part(each) else (each,))]
    return tree


def in_order(tree: list, parts: list[Part], found: list[Part]) -> list[Part]:
    """The parts that a tree names, which it then has the numbers of in this list."""
    for each in tree[-1] if tree[0] in (NODE, MANY) else ():
        if is_part(each):
            found.append(parts[each[2]])
            each[2] = len(found) - 1
        else:
            in_order(each, parts, found)
    return found


@dataclass(slots=True)
class Item:
    """A declaration at the top of a text. `found` is what the parse of the text would have for it alone, and `counts`
    how often each name that it declares was declared before it and is after it. It holds for the next text too,
    wherever its tokens stand there, as long as those numbers are the same."""
    head: bytes  # its tree, which names its parts
    parts: list[Part]
    base: int  # its first token, how many it has, and where they start and end in the text
    size: int
    kinds: bytes
    start: int
    end: int
    found: dict
    counts: dict[str, tuple[int, int]]
    stays: bool

    def tree(self, numbers: Iterable[int]) -> list:
        """The tree with these parts of it."""
        return filled(marshal.loads(self.head), {number: self.parts[number].trees() for number in numbers})

    def beside(self, number: int) -> set[int]:
        """A part and those that are no declarations themselves, such as a type's parameters and its fields. Without
        them, the part means something else."""
        most, parts = len(self.parts) - 1, self.parts
        declare = {last_of(most, lambda at: parts[at].first <= each["first"] - self.base)
                   for each in self.found["declarations"][1:] if not each.get("implicit")}
        return {*range(len(parts))} - declare | {number}

    def moved(self, base: int, start: int) -> Item:
        """The same declaration at another place."""
        by, declared = base - self.base, self.found["declarations"]
        found = {**self.found, "declarations": [
            {**each, "first": each["first"] + by, "end": each["end"] + by} for each in declared]} if by else self.found
        return replace(self, base=base, start=start, end=self.end + start - self.start, found=found)

    def of_part(self, number: int, declared: list[dict]) -> list[dict]:
        """Which of these declarations are in a part."""
        first = self.base + self.parts[number].first
        return [each for each in declared if first <= each["first"] < first + self.parts[number].size
                and not each.get("implicit")]


class Reading:
    """A text: `parsed` is what a build's parse gives, and `declarations` has the trees too."""

    def __init__(self, loaded, source: str, last: Reading | None = None):
        self.loaded, self.source, self.items, self.counts, errors, tokens = loaded, source, [], {}, [], None
        while tokens is None:
            try:
                tokens = lex(source, loaded.symbols)
            except LexError as error:  # the rest of the line is left out, or all if the error is at the end
                errors.append([*location(source, error.offset), "E0001", str(error)])
                line = source[error.offset:].split("\n", 1)[0]
                source = source[:error.offset] + " " * len(line) + source[error.offset + len(line):] if (
                    line.strip()) else ""
        parser, self.last = RepairingParser(tokens, loaded.grammar), last
        parser.errors, self.text, self.before = errors, source, {}
        if last:
            parser.kept, parser.last = self.unchanged(last)
        found = parser.declarations(loaded.top)
        self.tokens = parser.tokens
        for each in found:
            self.items.append(self.item(*each))
        self.last, self.before = None, {}  # a text doesn't keep the one before it
        found = [each.found for each in self.items]
        self.declarations = [each for one in found for each in one["declarations"]]
        self.parsed = {
            "declarations": [{name: each[name] for name in each if name not in ("tree", "end", "implicit")}
                             for each in self.declarations],
            **{name: [each for one in found for each in one[name]] for name in ("imports", "diagnostics")},
            "has_forbids": any(one["has_forbids"] for one in found), "key": ""}
        self.parsed["diagnostics"] += errors

    def token_at(self, offset: int) -> int:
        """The last token that starts at a place in the text or in front of it."""
        starts = self.tokens.starts
        return last_of(len(starts) - 1, lambda at: starts[at] <= offset)

    def unchanged(self, last: Reading) -> tuple[dict[int, Item], dict[tuple, Part]]:
        """The declarations of the last text that this one can have too, by where they start here, and the parts of the
        others: those in front of all that differs and those behind it. The token behind one has to be the same,
        because the parser has looked at it."""
        old, new, items, parts, ends = last.text, self.text, {}, {}, last.tokens.ends
        size, more = min(len(old), len(new)), len(new) - len(old)
        front = last_of(size, lambda count: old[:count] == new[:count])
        back = len(old) - last_of(size - front, lambda count: old[-count:] == new[-count:])
        for item in last.items:
            by = more if item.start >= back else 0
            if item.start < front or by or item.start >= back:
                self.before[item.start + by] = item
            # An error and an import have a line and a column.
            if item.stays and (ends[item.base + item.size] < front or item.start >= back and not (
                    item.found["diagnostics"] or item.found["imports"])):
                items[item.start + by] = item
                continue
            for part in item.parts:
                if part.stays and (part.after < front or part.start >= back):
                    parts[part.wanted, part.start + (more if part.start >= back else 0)] = part
        return items, parts

    def read(self, item: Item, tokens: Tokens, tree: list, counts: dict[str, int]) -> dict:
        reader = jobs.Declarations(self.loaded, self.source, tokens, [])
        reader.counts = counts
        return json.loads(jobs.encode(reader.read([(item.base, tree, item.base + item.size)])))  # as the store has it

    def item(self, base: int, tree: list | Item, end: int, parts: list[Part]) -> Item:
        """The declaration with these tokens, by its tree or as the last text had it."""
        tokens, before = self.tokens, {**self.counts}
        start = tokens.starts[base]
        if isinstance(tree, Item):
            if self.counted(tree):
                return tree.moved(base, start)
            made = replace(tree, base=base, start=start, end=tokens.ends[end - 1])
        else:
            repaired = isinstance(tokens, Repaired) and any(
                tokens.starts[at] == tokens.ends[at] for at in range(base, end))
            parts = in_order(tree, parts, [])  # which changes the tree
            made = Item(as_bytes(tree), parts, base, end - base, bytes(tokens.kinds[base:end]), start,
                        tokens.ends[end - 1], {}, {}, not repaired)
            if (old := self.before.get(start)) is not None and (found := self.changed(old, made)) is not None:
                made.found, made.counts = found, old.counts
                return made
        made.found = self.read(made, tokens, made.tree(range(len(made.parts))), self.counts)
        made.counts = {name: (before.get(name, 0), now) for name, now in self.counts.items()
                       if now != before.get(name, 0)}
        made.parts = [replace(part, alone=None) for part in made.parts]
        return made

    def counted(self, item: Item) -> bool:
        """Whether the names that a declaration declares were declared as often before it as in the last text. Then they
        are counted."""
        if any(self.counts.get(name, 0) != count for name, (count, _) in item.counts.items()):
            return False
        self.counts.update((name, count) for name, (_, count) in item.counts.items())
        return True

    def changed(self, old: Item, new: Item) -> dict | None:
        """What a declaration declares if at most one part of it isn't as it was, and that one declares the same. None
        if anything else changed."""
        if len(old.parts) != len(new.parts) or old.found["diagnostics"] or old.found["imports"]:
            return None
        different = [number for number, (one, other) in enumerate(zip(old.parts, new.parts))
                     if one.nodes != other.nodes]
        if len(different) > 1:
            return None
        [number] = different or [None]
        place, more = 0 if number is None else old.parts[number].first, new.size - old.size
        if number is None and more or as_bytes(renumber(marshal.loads(old.head), lambda token: (
                token + more * (token > place)))) != new.head:
            return None
        found = old.found
        if number is not None:
            one, other = old.parts[number], new.parts[number]
            beside = old.beside(number)
            one.alone = one.alone or self.read(old, self.last.tokens, old.tree(beside), {})
            other.alone = self.read(new, self.tokens, new.tree(beside), {})
            if (found := self.replaced(old, new, number)) is None:
                return None
        elif new.base != old.base:
            found = old.moved(new.base, new.start).found
        return found if self.counted(old) else None

    @staticmethod
    def replaced(old: Item, new: Item, number: int) -> dict | None:
        """What a declaration declared, with what one part declares now, if that is the same to everything else."""
        before, after = old.parts[number].alone, new.parts[number].alone
        first, declared = old.base + old.parts[number].first, old.found["declarations"]
        theirs = [old.of_part(number, before["declarations"]), new.of_part(number, after["declarations"])]
        outside = [[each for each in alone["declarations"] if each not in own] for alone, own in zip(
            (before, after), theirs)]
        replacing = old.of_part(number, declared)
        if (after["diagnostics"] or after["imports"] or before["has_forbids"] != after["has_forbids"]
                or len(replacing) != len(theirs[0]) or not len(theirs[0]) == len(theirs[1])
                or [each["tree"] for each in outside[0]] != [each["tree"] for each in outside[1]]
                or any(one[name] != other[name] for one, other in zip(replacing, theirs[0]) for name in OWN)
                or any(one[name] != other[name] for own in (theirs, outside) for one, other in zip(*own)
                       for name in SAME)):
            return None
        by, more, made, given = new.base - old.base, new.size - old.size, [], iter(theirs[1])
        # A type has the numbers of its own tree's tokens, some of which are in the part.
        now = {token: other for one, two in zip(*outside)
               for token, other in zip(one["tokens"] or (), two["tokens"] or ())}

        def moved(token: int) -> int:
            return token + by + more * (token > first)

        for each in declared:
            if any(each is one for one in replacing):
                made.append({**next(given), "n": each["n"]})
            else:
                tokens = each["tokens"] and [
                    now.get(token, moved(token + old.base) - new.base) for token in each["tokens"]]
                made.append({**each, "first": moved(each["first"]), "end": moved(each["end"]), "tokens": tokens})
        return {**old.found, "declarations": made}


def last_of(most: int, holds: Callable[[int], bool]) -> int:
    """The largest number up to `most` that something holds for, which holds for all below too. 0 if there is none."""
    least = 0
    while least < most:
        middle = (least + most + 1) // 2
        least, most = (middle, most) if holds(middle) else (least, middle - 1)
    return least
