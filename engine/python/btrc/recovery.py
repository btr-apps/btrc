"""A parser for text that is being edited, and what an editor asks about a checked declaration.

Where the text isn't a program yet, the parser puts in the tokens that are missing, or takes out one that doesn't fit,
and goes on. What fits at a place is what the grammar's patterns wanted there, so nothing here knows the language.
A statement, a member or an argument that only lacks a symbol is checked like any other. One that lacks a name is
left out.
"""

from . import effects, jobs, symbol_table
from .flow_analysis import every, operands
from .lexer import END, NAME, SYMBOL, LexError, Tokens, lex, location
from .loader import ONE, TYPE, VALUE, split
from .parser import MANY, NODE, WORD, Grammar, ParseError, Parser, State
from .types import Checker

MISSING = "<missing>"  # the name that is put in where a name is missing, which no program can write
TRIES, REPAIRS = 80, 20  # how many ways to repair one place are tried, and how many places of a declaration


class Repaired(Tokens):
    """The tokens of a text, which can get others and lose some. One that is put in has no length."""

    def __init__(self, written: Tokens):
        super().__init__(written.source)
        self.kinds, self.starts, self.ends = [*written.kinds], [*written.starts], [*written.ends]
        self.words = [written.text(index) for index in range(len(written.kinds))]

    def text(self, index: int) -> str:
        return self.words[index]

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


class RepairingParser(Parser):
    """Parses each declaration as a build does, and repairs one that has an error until it is whole."""

    def __init__(self, tokens: Tokens, grammar: Grammar):
        super().__init__(tokens, grammar)
        self.errors: list[list] = []
        self.known: dict[tuple, tuple] = {}  # the items of lists that were parsed, and the token after each
        self.place, self.fitting = -1, set()  # the furthest place that wanted a token, and those that fit there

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
            super().item(steps, separator, after, item)
            if self.taken:
                return groups[0].extend(item[0])
            self.known[here] = [] if self.lacks_name(here[1], item[0][0]) else item[0], self.position
        node, self.position = self.known[here]
        groups[0].extend(node)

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
            self.known, repairs = {}, 0
            while (node := self.attempt(kind, base)) is None and kinds[base] != END and repairs < REPAIRS:
                self.repair(kind, base)
                kinds, repairs = self.tokens.kinds, repairs + 1
            if node is not None:
                found += [] if self.lacks_name(base, node) else [(base, node, self.position)]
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


def parse_recovering(loaded, source: str) -> tuple[dict, Tokens | None]:
    """Parses a text that is being edited: what a build's parse gives, and the tokens."""
    errors, text = [], source
    while True:
        try:
            tokens = lex(text, loaded.symbols)
            break
        except LexError as error:  # the rest of the line is left out
            errors.append([*location(source, error.offset), "E0001", str(error)])
            line = text[error.offset:].split("\n", 1)[0]
            if not line.strip():
                return {"declarations": [], "imports": [], "diagnostics": errors, "has_forbids": False}, None
            text = text[:error.offset] + " " * len(line) + text[error.offset + len(line):]
    parser = RepairingParser(tokens, loaded.grammar)
    parser.errors = errors
    found = parser.declarations(loaded.top)
    return jobs.Declarations(loaded, source, parser.tokens, errors).read(found), parser.tokens


def left_out(language, node: list, token: int) -> bool:
    """Takes the smallest item of a list that has a token out of a tree, unless that is an expression or a type."""
    if node[0] not in (NODE, MANY):
        return False
    for index, each in enumerate(node[-1]):
        if token in jobs.numbers(each, set()):
            if left_out(language, each, token):
                return True
            if (node[0] == MANY and each[0] == NODE
                    and language.grammar.patterns[each[1]][0].kind not in (VALUE, TYPE)):
                del node[-1][index]
                return True
    return False


def offset_of(source: str, line: int, col: int) -> int:
    """Converts 1-based `(line, col)` into a 0-based character offset in `source`."""
    cur, pos = 1, 0
    while cur < line and pos < len(source):
        nl = source.find("\n", pos)
        if nl < 0:
            return len(source)
        pos, cur = nl + 1, cur + 1
    return min(len(source), pos + max(0, col - 1))


def extract_doc(source: str, line: int) -> str:
    """Collects contiguous leading `///` doc comment lines immediately above 1-based `line`."""
    lines = source.splitlines()
    idx, acc = min(line - 2, len(lines) - 1), []
    while idx >= 0:
        stripped = lines[idx].strip()
        if stripped.startswith("///"):
            acc.append(stripped[3:].lstrip())
            idx -= 1
        elif stripped.startswith("@") and not acc:
            idx -= 1
        else:
            break
    return "\n".join(reversed(acc))


def fmt_sig(language, name: str, params: list[str], res: str | None) -> str:
    p = ", ".join(language.spell(t) for t in params)
    return f"{language.spell(res)} {name}({p})" if res else f"{name}({p})"


def collect_facts(loaded, checker: Checker, checked) -> dict:
    """Extracts declaration-relative hover, definition, and local facts from a checked `Core` tree."""
    hovers, defs, local_decls = [], [], []

    def add(token: int, type: str, name: str = "", detail: str = "", place: tuple = ()) -> None:
        if token >= 0:
            hovers.append((token, type, name, detail))
            defs.extend([(token, place)] if place else ())

    for node in every(checked):
        use = effects.origin(node.word)
        if node.type:
            add(use, loaded.spell(node.type))
        for param, val in zip(node.feature.parameters, node.values):
            if isinstance(val, symbol_table.Local):
                token = val.token if param.has("declares") and val.token >= 0 else use
                type = loaded.spell(val.type)
                add(token, type, val.text, f"{type} {val.text}", ("global", val.module, val.text, "")
                    if val.module is not None else ("local", val.token, val.text) if val.token >= 0 else ())
                if token >= 0 and param.has("declares"):
                    local_decls.append((token, val.text, type, val.type))
            elif param.takes == "Function" and isinstance(val, dict):
                sig = fmt_sig(loaded, val["name"], val["parameters"], val["result"])
                add(use, sig, val["name"], sig, ("global", val["module"], val.get("declared_in", val["name"]),
                                                 val["name"]))
            elif param.takes == "Field" and isinstance(val, symbol_table.Word):
                recv = None if param.has("declares") else next(
                    (v for p, v in operands(node) if p.takes == "value" and v.type), None)
                owner = checker.types.get(recv.type if recv is not None else checker.table.owner or checker.owner
                                          or f"{checker.table.module}.{checker.table.own['name']}")
                if isinstance(owner, symbol_table.UserType) and val.text in owner.fields:
                    type = loaded.spell(owner.fields[val.text][0])
                    add(effects.origin(val), type, val.text, f"{type} {owner.word}.{val.text}",
                        ("global", owner.module, owner.word, val.text))
            elif param.takes == "Annotation" and (known := checker.table.annotations.get(f":{val.text}")):
                module, _, word = known[0].rpartition(".")
                sig = f"@{word}" + (f" forbids {', '.join(map(effects.plain, known[1]))}" if known[1] else "")
                add(effects.origin(val), sig, f"@{word}", sig, ("global", module, f"@{word}", ""))
            elif param.takes in ("Type", "TypeName") and isinstance(val, symbol_table.Word):
                name = node.types.get(param.of, val.text) if param.of else val.text
                named = checker.types.get(split(name)[0]) or checker.types.get(name)
                if isinstance(named, symbol_table.UserType):
                    add(effects.origin(val), loaded.spell(named.name), named.word, loaded.spell(named.name),
                        ("global", named.module, named.word, ""))
    return {"hovers": hovers, "defs": defs, "locals": local_decls}


def tok_span(decl: dict, tokens: Tokens, tok: int) -> tuple[int, int] | None:
    """Maps a declaration-relative token index to `(start_offset, end_offset)` in `tokens`."""
    if tok < 0:
        return None
    table = decl["tokens"]
    ft = decl["first"] + (table[tok] if table and tok < len(table) else tok)
    return (tokens.starts[ft], tokens.ends[ft]) if 0 <= ft < len(tokens.starts) - 1 else None


def read_utf8(stream, size: int, is_bytes: bool) -> str:
    """Reads `size` UTF-8 bytes from a binary or text stream."""
    if is_bytes:
        return stream.read(size).decode("utf-8", errors="replace")
    buf = bytearray()
    while len(buf) < size and (ch := stream.read(1)):
        buf.extend(ch.encode("utf-8"))
    return buf.decode("utf-8", errors="replace")


def write_frame(stream, payload: str, framed: bool, is_bytes: bool) -> None:
    text = f"Content-Length: {len(payload.encode('utf-8'))}\r\n\r\n{payload}" if framed else payload + "\n"
    stream.write(text.encode("utf-8") if is_bytes else text)
    stream.flush()
