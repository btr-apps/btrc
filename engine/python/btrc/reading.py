"""A text that is being edited, as its parse finds it. Of the text before it, everything stays that didn't change.

A declaration at the top of a text is an `Item`, and its parts are the items of its outermost lists: the members of a
type, the statements of a function. The parser takes over the declarations and the parts that have the same tokens.
Where one part of a type has changed and declares the same as before, only that part is read again, and everything else
that the type declares only moves. So a letter in a function's body costs what that function costs, however long its
type is.

Trees are kept as marshal writes them: they have some thousand lists, which Python's collector would go through again
and again.
"""

import json
import marshal
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from . import jobs
from .interface import renumber
from .lexer import LexError, lex, location
from .parser import MANY, NODE
from .recovery import ALIKE, PART, Part, RepairingParser, as_bytes


def filled(tree: list, trees: dict[int, list]) -> list:
    """A tree with trees in place of the parts that it names, and without its other parts."""
    if tree[0] in (NODE, MANY):
        tree[-1] = [made for each in tree[-1] for made in (
            trees.get(each[2], ()) if each[0] == PART else (filled(each, trees),))]
    return tree


def same(declared: Iterable[dict]) -> list[list]:
    """What everything else in a type can depend on of some of its declarations."""
    return [[each[name] for name in ("label", "declares", "access", "entry", "owner")] for each in declared]


def of_part(found: dict, part: Part) -> tuple[dict, list[dict]]:
    """The declaration of a type, and those of its members that are in a part."""
    type, *members = found["declarations"]
    return type, [each for each in members if part.has(each["first"] - type["first"])]


def at(each: dict, number: Callable[[int], int]) -> dict:
    """A declaration with other numbers for its first token and the one behind it."""
    return {**each, "first": number(each["first"]), "end": number(each["end"])}


@dataclass(slots=True)
class Item(Part):
    """A declaration at the top of a text: a part of that, which has parts itself. `nodes` is its tree, which names
    them, and `found` what the parse of the text would have for it alone."""
    parts: list[Part]
    found: dict

    def tree(self, numbers: Iterable[int]) -> list:
        """The tree with these parts of it."""
        return filled(marshal.loads(self.nodes), {
            each.first: each.trees() for each in map(self.parts.__getitem__, numbers)})


class Reading:
    """A text: `parsed` is what a build's parse gives, and `declarations` has the trees too."""

    def __init__(self, loaded, source: str, last: Reading | None = None):
        self.loaded, self.source, errors, tokens, text = loaded, source, [], None, source
        while tokens is None:
            try:
                tokens = lex(text, loaded.symbols)
            except LexError as error:  # the rest of the line is left out, or all if the error is at the end
                errors.append([*location(text, error.offset), "E0001", str(error)])
                line = text[error.offset:].split("\n", 1)[0]
                text = text[:error.offset] + " " * len(line) + text[error.offset + len(line):] if line.strip() else ""
        parser = RepairingParser(tokens, loaded.grammar)
        parser.errors = errors
        for each in [*last.items, *(part for item in last.items for part in item.parts)] if last else ():
            parser.last.setdefault((each.wanted, *each.words[:ALIKE]), []).append(each)
        found = parser.declarations(loaded.top)
        self.tokens = parser.tokens
        self.items = [self.item(last, *each) for each in found]
        self.declarations, counts = [], {}
        for item in self.items:  # in the whole text, a declaration has the number of those before it with its name
            self.declarations += (own := [{**each, "n": each["n"] + counts[each["label"]]} if (
                each["label"] in counts) else each for each in item.found["declarations"]])
            counts.update((each["label"], each["n"] + 1) for each in own)
        self.parsed = {
            "declarations": [{name: each[name] for name in each if name not in ("tree", "end", "implicit")}
                             for each in self.declarations],
            **{name: [each for item in self.items for each in item.found[name]] for name in ("imports", "diagnostics")},
            "has_forbids": jobs.has_forbids(self.declarations), "key": ""}
        self.parsed["diagnostics"] += errors

    def token_at(self, offset: int) -> int:
        """The last token that starts at a place in the text or in front of it."""
        return max(0, sum(start <= offset for start in self.tokens.starts) - 1)

    def read(self, item: Item, numbers: Iterable[int]) -> dict:
        """What the parse of the text would have for a declaration with only some of its parts."""
        found = jobs.Declarations(self.loaded, self.source, self.tokens, []).read(
            [(item.first, item.tree(numbers), item.first + item.size)])
        return json.loads(jobs.encode(found))  # as the store has it

    def item(self, last: Reading | None, base: int, tree: list | Item, end: int, parts: dict[int, Part]) -> Item:
        """The declaration with these tokens, by its tree or as the last text had it."""
        if isinstance(tree, Item):
            by = base - tree.first
            found = [at(each, lambda token: token + by) for each in tree.found["declarations"]] if by else (
                tree.found["declarations"])
            made = replace(tree, first=base, found={**tree.found, "declarations": found})
            if not (made.found["diagnostics"] or made.found["imports"]):  # which have a line and a column
                return made
        else:
            nodes, named = as_bytes(tree), jobs.numbers(tree, set())
            made = Item(self.loaded.top, bytes(self.tokens.kinds[base:end + 1]), self.tokens.words[base:end + 1], nodes,
                        base, None, [part for first, part in sorted(parts.items()) if first in named], {})
            for old in last.items if last else ():
                if found := self.changed(last, old, made):
                    made.found = {**old.found, "declarations": found}
                    return made
        made.found = self.read(made, range(len(made.parts)))
        made.parts = [replace(each, alone=None) for each in made.parts]
        return made

    def changed(self, last: Reading, old: Item, new: Item) -> list[dict] | None:
        """What a type declares if one part of it isn't as it was, and that one declares the same to everything else.
        None if anything else changed."""
        different = [number for number, (one, other) in enumerate(zip(old.parts, new.parts))
                     if (one.words[:-1], one.nodes) != (other.words[:-1], other.nodes)]
        if len(different) != 1 or old.found["diagnostics"] or old.found["imports"]:
            return None
        one, other = old.parts[different[0]], new.parts[different[0]]

        def moved(token: int) -> int:
            return token + (other.size - one.size) * (token >= one.first + one.size)

        if (moved(old.size) != new.size or [moved(each.first) for each in old.parts] != [
                each.first for each in new.parts] or renumber(marshal.loads(old.nodes), moved) != marshal.loads(
                new.nodes)):
            return None
        whole, mine = of_part(old.found, one)
        if not mine:  # it's a field or a statement
            return None
        # With the parts that have no members, such as the parameters of the type, the part means what it does in it.
        members = {each["first"] - old.first for each in old.found["declarations"][1:]}
        alone = [number for number, each in enumerate(old.parts) if each is one or members.isdisjoint(
            range(each.first, each.first + each.size))]
        one.alone, other.alone = one.alone or last.read(old, alone), self.read(new, alone)
        (type, before), (changed, after) = of_part(one.alone, one), of_part(other.alone, other)
        if (not same(mine) == same(before) == same(after) or same([type]) != same([changed])
                or type["tree"] != changed["tree"] or other.alone["imports"] or [
                    each[2:] for each in one.alone["diagnostics"]] != [
                    each[2:] for each in other.alone["diagnostics"]]):
            return None
        given = iter(after)
        made = [{**next(given), "n": each["n"]} if one.has(each["first"] - old.first) else at(
            each, lambda token: moved(token - old.first) + new.first) for each in old.found["declarations"]]
        made[0]["tokens"] = sorted([*(moved(token) for token in whole["tokens"] if not one.has(token)),
                                    *filter(other.has, changed["tokens"])])
        return made
