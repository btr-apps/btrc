"""A parser for text that is being edited, and what an editor asks about a checked declaration.

Where the text isn't a program yet, the parser puts in the tokens that are missing, or takes out one that doesn't fit,
and goes on. What fits at a place is what the grammar's patterns wanted there, so nothing here knows the language.
A statement, a member or an argument that only lacks a symbol is checked like any other. One that lacks a name is
left out.
"""

import marshal
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from . import effects, jobs, restrictions, symbol_table
from .flow_analysis import every, operands
from .interface import renumber
from .lexer import END, NAME, SYMBOL, Tokens, location
from .loader import TYPE, VALUE
from .parser import LEAF, MANY, NODE, WORD, Grammar, ParseError, Parser, State
from .reader import ONE, split
from .types import Checker

MISSING = "<missing>"  # the name that is put in where a name is missing, which no program can write
TRIES, REPAIRS = 80, 20  # how many ways to repair one place are tried, and how many places of a declaration
PART = 9  # the kind of the node that stands for a part, beside those of parser.py
ALIKE = 3  # the words by which it finds what the last text had


class Repaired(Tokens):
    """The tokens of a text, which can get others and lose some. One that is put in has no length."""

    def __init__(self, written: Tokens):
        super().__init__(written.source)
        self.kinds, self.starts, self.ends = [*written.kinds], [*written.starts], [*written.ends]
        self.words = [*written.words]

    def put(self, index: int, words: tuple[str, ...]) -> None:
        place = [self.ends[index - 1] if index else 0] * len(words)
        self.kinds[index:index] = [NAME if word == MISSING else SYMBOL for word in words]
        self.starts[index:index], self.ends[index:index], self.words[index:index] = place, place, words

    def take(self, index: int, count: int = 1) -> None:
        for each in (self.kinds, self.starts, self.ends, self.words):
            del each[index:index + count]

    def new_line(self, index: int) -> bool:
        """Whether a token is the first one on its line."""
        return "\n" in self.source[self.ends[index - 1] if index else 0:self.starts[index]]


@dataclass(slots=True)
class Part:
    """An item of one of a declaration's outermost lists, such as a member or a statement. A tree has `[PART, 0, first]`
    in place of it."""
    wanted: object  # what the grammar wanted there
    kinds: bytes  # its tokens, with the one behind it, which the parser has looked at too
    words: list[str]
    nodes: bytes  # its trees, with the tokens numbered from its first one
    first: int  # that token in the declaration
    alone: dict | None  # what the declaration declares without its other members

    @property
    def size(self) -> int:
        return len(self.words) - 1

    def has(self, token: int) -> bool:
        return self.first <= token < self.first + self.size

    def trees(self) -> list[list]:
        return [renumber(each, lambda token: token + self.first) for each in marshal.loads(self.nodes)]


def as_bytes(tree: list) -> bytes:
    """Equal trees give equal bytes. Newer formats of marshal also have which objects are the same one."""
    return marshal.dumps(tree, 2)


class RepairingParser(Parser):
    """Parses each declaration as a build does, and repairs one that has an error until it is whole."""

    def __init__(self, tokens: Tokens, grammar: Grammar):
        super().__init__(tokens, grammar)
        self.errors: list[list] = []
        self.known: dict[tuple, tuple] = {}  # the items of lists that were parsed, and the token after each
        self.place, self.fitting = -1, set()  # the furthest place that wanted a token, and those that fit there
        self.last: dict[tuple, list[Part]] = {}  # what the text before had, by what was wanted and the first words
        self.parts: dict[int, Part] = {}  # those of this declaration, by their first tokens

    def note(self, words) -> None:
        if self.position > self.place:
            self.place, self.fitting = self.position, set()
        if self.position == self.place:
            self.fitting.update(words)

    def expected(self, state: State) -> str:
        self.note(state.literals if state.kind is None or len(state.literals) == 1 and not state.parameters else ())
        self.note([MISSING] if any(wanted == (WORD, NAME) for wanted, _ in state.parameters) else ())
        return super().expected(state)

    def one(self, kind: int) -> str:
        if kind == NAME:
            self.note([MISSING])
        return super().one(kind)

    def item(self, steps: tuple, separator: str | None, after: State, groups: list[list]) -> None:
        self.note(self.stops[-1])
        if len(steps) > 1 or steps[0][0] != ONE or self.taken:
            return super().item(steps, separator, after, groups)
        here = steps[0][1], self.position, len(self.stops)
        if here not in self.known:
            item: list[list] = [[]]
            if here[2] != 1 or (part := self.again(*here[:2])) is None:
                super().item(steps, separator, after, item)
                if self.taken:
                    return groups[0].extend(item[0])
                found = [] if self.lacks_name(here[1], item[0][0]) else item[0]
                part = self.part_of(here[0], found, here[1]) if here[2] == 1 and found else None
            if part is not None:
                self.position = here[1] + part.size
                self.parts[here[1] - self.base] = replace(part, first=here[1] - self.base)
                found = [[PART, 0, here[1] - self.base]]
            self.known[here] = found, self.position
        node, self.position = self.known[here]
        groups[0].extend(node)

    def part_of(self, wanted, found: list[list], start: int) -> Part:
        """The part that starts at a token and ends in front of the current one, from a copy of its trees."""
        by, end = self.base - start, self.position + 1
        return Part(wanted, bytes(self.tokens.kinds[start:end]), self.tokens.words[start:end], as_bytes(
            [renumber(each, lambda token: token + by) for each in marshal.loads(as_bytes(found))]), -by, None)

    def again(self, wanted, place: int) -> Part | None:
        """What the last text had with the tokens that are here."""
        kinds, words = self.tokens.kinds, self.tokens.words
        return next((each for each in self.last.get((wanted, *words[place:place + ALIKE]), ()) if (
            words[place:place + len(each.words)] == each.words
            and bytes(kinds[place:place + len(each.words)]) == each.kinds)), None)

    def lacks_name(self, start: int, node: list) -> bool:
        """Whether a node that ends at the current token has a name that was put in, except in what was left out."""
        return (isinstance(self.tokens, Repaired) and MISSING in self.tokens.words[start:self.position]
                and MISSING in jobs.written(node))

    def attempt(self, kind: str, base: int) -> list | None:
        """The declaration that starts at a token, or None and the error at the furthest token."""
        self.position = self.base = base
        self.taken, self.furthest, self.place = 0, None, -1
        try:
            return self.node(kind)
        except ParseError:
            return None

    def declarations(self, kind: str) -> list[tuple]:
        found, base, kinds = [], 0, self.tokens.kinds
        while kinds[base] != END:
            if (item := self.again(kind, base)) is not None:
                found.append((base, item, base + item.size, {}))
                base += item.size
                continue
            self.known, self.parts, repairs = {}, {}, 0
            while (node := self.attempt(kind, base)) is None and kinds[base] != END and repairs < REPAIRS:
                self.repair(kind, base)
                kinds, repairs = self.tokens.kinds, repairs + 1
            if node is not None:
                found += [] if self.lacks_name(base, node) else [(base, node, self.position, self.parts)]
                base = self.position
                continue
            starts = self.grammar.prefix[kind].literals  # too much is wrong here: it goes on at the next declaration
            base += kinds[base] != END
            while kinds[base] != END and not (self.tokens.new_line(base) and self.tokens.text(base) in starts):
                base += 1
        return found

    def repair(self, kind: str, base: int) -> None:
        """Puts a few tokens in front of the furthest one, those that get the parser furthest, or takes that one out."""
        at, message = self.furthest.token, self.furthest.message(self.tokens)
        if not isinstance(self.tokens, Repaired):
            self.tokens = Repaired(self.tokens)
        tokens, place, seen = self.tokens, self.tokens.starts[at], [self.fitting]
        tries, best = [(word,) for word in sorted(self.fitting)], (0, 0, ())
        for words in tries:  # the shortest come first, since each adds longer ones at the end
            reached = self.reached(kind, base, at, words)
            best = max(best, (reached or 0, -len(words), words))
            if best[0] == len(tokens.kinds):
                break  # the declaration is whole
            tokens.take(at, len(words))
            if reached:  # the next token fits here already, so a token that never does shows what else would
                self.reached(kind, base, at, (*words, ""))
                tokens.take(at, len(words) + 1)
            if reached is not None and seen.count(self.fitting) < 2 and len(tries) < TRIES:
                seen.append(self.fitting)  # what fitted twice before leads nowhere new
                tries += [(*words, word) for word in sorted(self.fitting)]
        if put := best[2]:
            if best[0] < len(tokens.kinds):
                self.forget(at)
                tokens.put(at, put)
            place = tokens.ends[at - 1] if at and tokens.new_line(at + len(put)) else place
            if put[0] != MISSING:
                message = ParseError(at + len(put), f"'{put[0]}'").message(tokens)
        else:  # at the end of the text, all that there is of the declaration goes
            self.forget(at)
            tokens.take(*((at,) if tokens.kinds[at] != END else (base, at - base)))
        line, column = location(tokens.source, place)
        if all(line != each[0] for each in self.errors):  # what else is wrong on a line comes from the first error
            self.errors.append([line, column, "E0001", message])

    def reached(self, kind: str, base: int, at: int, words: tuple[str, ...]) -> int | None:
        """How far the parser gets with more tokens at a place: the number of tokens if the declaration is whole, 0 if
        they fit and the next one doesn't yet, and None if they don't fit themselves."""
        self.forget(at)
        self.tokens.put(at, words)
        after, whole = at + len(words), self.attempt(kind, base) is not None
        reached = self.position if whole else self.furthest.token
        if whole and reached == after:
            if self.tokens.kinds[after] == END or self.attempt(kind, after) or self.furthest.token > after:
                return at
            return None
        if reached > after:
            return len(self.tokens.kinds) if whole else reached - len(words)
        return 0 if reached == after else None

    def forget(self, at: int) -> None:
        """Forgets the items that end where the tokens are about to change, or behind that."""
        self.known = {key: each for key, each in self.known.items() if each[1] < at}


def incomplete(declarations: list[dict], tokens: Tokens | None) -> set[int]:
    """The declarations that something was left out of: for each name that was put in, the smallest one around it."""
    words = tokens.words if isinstance(tokens, Repaired) else ()
    lacking = [index for index, word in enumerate(words) if word == MISSING]
    around = [[(each["end"] - each["first"], number) for number, each in enumerate(declarations)
               if each["first"] <= index < each["end"]] for index in lacking]
    return {min(each)[1] for each in around if each}


def around(node: list, token: int) -> list[list]:
    """The nodes of a tree that have a token, the smallest first."""
    for each in node[-1] if node[0] in (NODE, MANY) else ():
        if found := around(each, token):
            return [*found, node]
    return [node] if node[0] == NODE and token in node[2:4] or node[0] == LEAF and node[1] == token else []


def left_out(language, tree: list, token: int) -> list | None:
    """Takes the smallest item of a list that has a token out of a tree, unless that is an expression or a type, and
    returns it."""
    found = around(tree, token)
    for each, items in zip(found, found[1:]):
        if items[0] == MANY and each[0] == NODE and (
                language.grammar.patterns[each[1]][0].kind not in (VALUE, TYPE)):
            items[1].remove(each)
            return each
    return None


def offset_of(source: str, line: int, col: int) -> int:
    """Converts 1-based `(line, col)` into a 0-based character offset in `source`."""
    before = sum(len(each) + 1 for each in source.split("\n")[:line - 1])
    return min(len(source), before + max(0, col - 1))


def extract_doc(source: str, line: int) -> str:
    """Collects contiguous leading `///` doc comment lines immediately above 1-based `line`."""
    above, found = source.splitlines()[:max(line - 1, 0)], []
    while above and (text := above.pop().strip()).startswith("///" if found else ("///", "@")):
        found += [text[3:].removeprefix(" ")] if text[0] == "/" else []
    return "\n".join(reversed(found))


def fmt_sig(language, name: str, params: list[str], res: str | None, labels: Iterable[str] = ()) -> str:
    """A function as its declaration has it: its result, its name, and its parameters, with their names if given."""
    p = ", ".join(" ".join([language.spell(type), *label]) for type, *label in (
        zip(params, labels, strict=True) if labels else zip(params)))
    return f"{language.spell(res)} {name}({p})" if res else f"{name}({p})"


def described(language, function: dict, name: str, labels: Iterable[str]) -> str:
    """A function as its declaration has it, and a property as a field."""
    given, result = function["parameters"], function["result"]
    return f"{language.spell(given[-1] if given else result)} {name}" if function.get("accessor") else fmt_sig(
        language, name, given, result, labels)


def collect_facts(loaded, checker: Checker, checked, labels: Callable[[dict], Iterable[str]]) -> dict:
    """What a checked declaration says about its tokens: the type of each, how it's declared, the place of that and its
    kind. A place is `global` with a module and a label, or `local` with a token of this declaration and a name. And
    the names that each function value in it takes along."""
    names, taken = [], []

    def add(token: int, type: str, detail: str = "", place: tuple = (), kind: str = "") -> None:
        if token >= 0:
            names.append((token, type, detail or type, place, kind))

    def field(owner, word: str, token: int) -> bool:
        """Adds the name of a field, of what a type itself has, or of a property whose own field is meant."""
        found = isinstance(owner, symbol_table.UserType) and {**owner.static_fields, **owner.fields}.get(word)
        if found:
            type, name = loaded.spell(found[0]), word.rpartition(".")[0] or f"{owner.word}.{word}"
            add(token, type, f"{type} {name}", ("global", owner.module, name), "Field")
        return bool(found)

    own = checker.table.owner or checker.owner or f"{checker.table.module}.{checker.table.own['name']}"
    inside = None if checker.table.owner else checker.types.get(own)  # the type whose fields are declared here
    for node in every(checked):
        use = effects.origin(node.word)
        if node.closure:
            taken.append([each.text for each in node.closure.get("captures", ())])
        if node.type:
            add(use, loaded.spell(node.type))
        for param, val in zip(node.feature.parameters, node.values):
            if isinstance(val, symbol_table.Local):
                if param.has("declares") and field(inside, val.text, val.token):
                    continue
                type = loaded.spell(val.type)
                add(val.token if param.has("declares") and val.token >= 0 else use, type, f"{type} {val.text}",
                    ("global", val.module, val.text) if val.module is not None else
                    ("local", val.token, val.text) if val.token >= 0 else (),
                    "Argument" if val.borrowed else "Variable")
            elif param.takes == "Function" and isinstance(val, dict):
                sig = described(loaded, val, val["name"], labels(val))
                add(effects.origin(node.named), sig, sig, ("global", val["module"], val["name"]),
                    "Property" if val.get("accessor") else "Function")
            elif param.takes == "Field" and isinstance(val, symbol_table.Word):
                of = () if param.has("declares") else [v.type for p, v in operands(node) if p.takes == "value"] + [
                    node.types.get(p.of, v.text) for p, v in zip(node.feature.parameters, node.values)
                    if p.takes == "TypeName"]
                field(checker.types.get(next(filter(None, of), own)), val.text, effects.origin(val))
            elif param.takes == "Annotation" and (known := checker.table.annotations.get(f":{val.text}")):
                module, _, word = known[0].rpartition(".")
                sig = f"@{word}" + (f" forbids {', '.join(map(restrictions.plain, known[1]))}" if known[1] else "")
                add(effects.origin(val), sig, sig, ("global", module, f"@{word}"), "Annotation")
            elif param.takes in ("Type", "TypeName") and isinstance(val, symbol_table.Word):
                name = node.types.get(param.of, val.text) if param.of else val.text
                named = checker.types.get(split(name)[0]) or checker.types.get(name)
                if isinstance(named, symbol_table.UserType):
                    add(effects.origin(val), loaded.spell(named.name), "", ("global", named.module, named.word),
                        "TypeName")
    return {"names": names, "captures": taken}


def tok_span(decl: dict, tokens: Tokens, tok: int) -> tuple[int, int] | None:
    """Maps a declaration-relative token index to `(start_offset, end_offset)` in `tokens`."""
    if tok < 0:
        return None
    table = decl["tokens"]
    ft = decl["first"] + (table[tok] if table and tok < len(table) else tok)
    return (tokens.starts[ft], tokens.ends[ft]) if 0 <= ft < len(tokens.starts) - 1 else None
