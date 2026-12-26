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
from .parser import MANY, NODE, WORD, Grammar, ParseError, Parser, State
from .reader import ONE, split
from .types import Checker

MISSING = "<missing>"  # the name that is put in where a name is missing, which no program can write
TRIES, REPAIRS = 80, 20  # how many ways to repair one place are tried, and how many places of a declaration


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
    """An item of one of a declaration's outermost lists, such as a member or a statement. A tree has `[MANY, [], n]`
    for its part with the number `n`."""
    wanted: tuple  # what the grammar wanted there
    nodes: bytes  # its trees, with the tokens numbered as when it was parsed, when it started at token `numbered`
    numbered: int
    first: int = 0  # its first token in the declaration, how many it has, and where they start and end in the text
    size: int = 0
    kinds: bytes = b""
    start: int = 0
    end: int = 0
    after: int = 0  # where the token behind it ends
    stays: bool = True  # no token was put in or taken out
    alone: dict | None = None  # what the declaration declares without its other parts

    def trees(self) -> list[list]:
        found, by = marshal.loads(self.nodes), self.first - self.numbered
        return [renumber(each, lambda token: token + by) for each in found] if by else found


def as_bytes(tree: list) -> bytes:
    """Equal trees give equal bytes. Newer formats of marshal also have which objects are the same one."""
    return marshal.dumps(tree, 2)


def is_part(node: list) -> bool:
    return node[0] == MANY and len(node) == 3


class RepairingParser(Parser):
    """Parses each declaration as a build does, and repairs one that has an error until it is whole."""

    def __init__(self, tokens: Tokens, grammar: Grammar):
        super().__init__(tokens, grammar)
        self.errors: list[list] = []
        self.known: dict[tuple, tuple] = {}  # the items of lists that were parsed, and the token after each
        self.place, self.fitting = -1, set()  # the furthest place that wanted a token, and those that fit there
        # What the text before had too, by where it starts now: whole declarations, and parts of others.
        self.kept: dict[int, object] = {}
        self.last: dict[tuple, Part] = {}
        self.parts: list[Part] = []  # those of this declaration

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
        if here not in self.known and not self.take_over(*here):
            item: list[list] = [[]]
            super().item(steps, separator, after, item)
            if self.taken:
                return groups[0].extend(item[0])
            found = [] if self.lacks_name(here[1], item[0][0]) else item[0]
            if here[2] == 1 and found:
                found = self.noted(Part(here[0], as_bytes(found), here[1] - self.base), here[1], self.position)
            self.known[here] = found, self.position
        node, self.position = self.known[here]
        groups[0].extend(node)

    def fits(self, known, place: int) -> bool:
        """Whether the tokens here are those of a declaration or a part whose text is here. An open bracket before
        them can make others of it."""
        starts, ends, end = self.tokens.starts, self.tokens.ends, place + known.size
        return (end < len(ends) and ends[end - 1] - starts[place] == known.end - known.start
                and bytes(self.tokens.kinds[place:end]) == known.kinds)

    def take_over(self, wanted: tuple, place: int, depth: int) -> bool:
        """Whether a part of the last text is here too."""
        part = self.last.get((wanted, self.tokens.starts[place])) if depth == 1 else None
        if part is None or not self.fits(part, place):
            return False
        self.known[wanted, place, depth] = self.noted(replace(part), place, place + part.size), place + part.size
        return True

    def noted(self, part: Part, place: int, end: int) -> list[list]:
        """Notes a part with these tokens, and gives what stands for it in the tree."""
        starts, ends = self.tokens.starts, self.tokens.ends
        part.first, part.size, part.start = place - self.base, end - place, starts[place]
        part.end, part.after, part.kinds = ends[end - 1], ends[end], bytes(self.tokens.kinds[place:end])
        part.stays = not isinstance(self.tokens, Repaired) or all(
            starts[at] < ends[at] for at in range(place, end + (self.tokens.kinds[end] != END)))
        self.parts.append(part)
        return [[MANY, [], len(self.parts) - 1]]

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
            if (item := self.kept.get(self.tokens.starts[base])) is not None and self.fits(item, base):
                found.append((base, item, base + item.size, []))
                base += item.size
                continue
            self.known, self.parts, repairs = {}, [], 0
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


def left_out(language, node: list, token: int) -> list | None:
    """Takes the smallest item of a list that has a token out of a tree, unless that is an expression or a type, and
    returns it."""
    if node[0] not in (NODE, MANY):
        return None
    for index, each in enumerate(node[-1]):
        if token in jobs.numbers(each, set()):
            if found := left_out(language, each, token):
                return found
            if (node[0] == MANY and each[0] == NODE
                    and language.grammar.patterns[each[1]][0].kind not in (VALUE, TYPE)):
                return node[-1].pop(index)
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


def collect_facts(loaded, checker: Checker, checked, labels: Callable[[dict], Iterable[str]]) -> dict:
    """Extracts declaration-relative hover, definition, and local facts from a checked `Core` tree."""
    hovers, defs, local_decls, taken = [], [], [], []

    def add(token: int, type: str, name: str = "", detail: str = "", place: tuple = (), kind: str = "") -> None:
        if token >= 0:
            hovers.append((token, type, name, detail))
            defs.extend([(token, place, kind)] if place else ())

    for node in every(checked):
        use = effects.origin(node.word)
        if node.closure:
            taken.append([each.text for each in node.closure.get("captures", ())])
        if node.type:
            add(use, loaded.spell(node.type))
        for param, val in zip(node.feature.parameters, node.values):
            if isinstance(val, symbol_table.Local):
                token = val.token if param.has("declares") and val.token >= 0 else use
                type = loaded.spell(val.type)
                add(token, type, val.text, f"{type} {val.text}", ("global", val.module, val.text, "")
                    if val.module is not None else ("local", val.token, val.text) if val.token >= 0 else (),
                    "Argument" if val.borrowed else "Variable")
                if token >= 0 and param.has("declares"):
                    local_decls.append((token, val.text, type, val.borrowed))
            elif param.takes == "Function" and isinstance(val, dict):
                sig = fmt_sig(loaded, val["name"], val["parameters"], val["result"], labels(val))
                add(effects.origin(node.named), sig, val["name"], sig, (
                    "global", val["module"], val.get("declared_in", val["name"]), val["name"]),
                    "Property" if val.get("accessor") else "Function")
            elif param.takes == "Field" and isinstance(val, symbol_table.Word):
                recv = None if param.has("declares") else next(
                    (v for p, v in operands(node) if p.takes == "value" and v.type), None)
                owner = checker.types.get(recv.type if recv is not None else checker.table.owner or checker.owner
                                          or f"{checker.table.module}.{checker.table.own['name']}")
                if isinstance(owner, symbol_table.UserType) and val.text in owner.fields:
                    type = loaded.spell(owner.fields[val.text][0])
                    add(effects.origin(val), type, val.text, f"{type} {owner.word}.{val.text}",
                        ("global", owner.module, owner.word, val.text), "Field")
            elif param.takes == "Annotation" and (known := checker.table.annotations.get(f":{val.text}")):
                module, _, word = known[0].rpartition(".")
                sig = f"@{word}" + (f" forbids {', '.join(map(restrictions.plain, known[1]))}" if known[1] else "")
                add(effects.origin(val), sig, f"@{word}", sig, ("global", module, f"@{word}", ""), "Annotation")
            elif param.takes in ("Type", "TypeName") and isinstance(val, symbol_table.Word):
                name = node.types.get(param.of, val.text) if param.of else val.text
                named = checker.types.get(split(name)[0]) or checker.types.get(name)
                if isinstance(named, symbol_table.UserType):
                    add(effects.origin(val), loaded.spell(named.name), named.word, loaded.spell(named.name),
                        ("global", named.module, named.word, ""), "TypeName")
    return {"hovers": hovers, "defs": defs, "locals": local_decls, "captures": taken}


def tok_span(decl: dict, tokens: Tokens, tok: int) -> tuple[int, int] | None:
    """Maps a declaration-relative token index to `(start_offset, end_offset)` in `tokens`."""
    if tok < 0:
        return None
    table = decl["tokens"]
    ft = decl["first"] + (table[tok] if table and tok < len(table) else tok)
    return (tokens.starts[ft], tokens.ends[ft]) if 0 <= ft < len(tokens.starts) - 1 else None
