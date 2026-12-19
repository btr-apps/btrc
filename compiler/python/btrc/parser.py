"""Tokens to a tree, by the patterns alone.

The grammar is built from every feature's pattern, so nothing here knows a statement from a
declaration. Patterns of one sort that start alike share their steps, and the tokens decide between
them as late as they can. A pattern that starts with a hole of its own sort, like `a + b`, goes on
from whatever came before it, by precedence.

A tree is lists, so it can be kept in the store and handed to a job:

    [NODE, pattern, at, first, pieces]   the features that share a pattern, put to use. `pattern`
                                         numbers them, `at` is the token a message points to,
                                         `first` the token it starts at, and `pieces` fill its
                                         holes, in the pattern's order
    [LEAF, token, text]                  one word: a name or a number
    [MANY, pieces]                       what fills a hole that repeats
    [HOLE, index, token]                 in a shorthand's body only: the shorthand's own hole,
                                         named where the code a program put in it goes

Tokens are numbered from the start of the unit the tree is in, so a unit's tree doesn't change
when the code before it does.
"""

from __future__ import annotations

from .lexer import END, NAME, NUMBER, SYMBOL, Tokens
from .loader import LITERAL, ONE, VALUE, Feature, Language, LanguageError, a

NODE, LEAF, MANY, HOLE = range(4)
# What a hole takes from the tokens: (PIECE, sort, floor) a piece of code that binds at least as
# tight as `floor`, (WORD, kind) one name or number, (PATH,) names joined by dots, and
# (EACH, shape, between) any number of the same.
PIECE, WORD, PATH, EACH = range(4)
WORDS = {"Name": NAME, "Variable": NAME, "Function": NAME, "Type": NAME, "Number": NUMBER}


class ParseError(Exception):
    def __init__(self, token: int, message: str):
        super().__init__(message)
        self.token = token


class State:
    """A point in the patterns that share a beginning: what can come next from there."""

    def __init__(self, sort: str | None = None):
        self.sort = sort  # at the start of a sort's patterns: the sort, for a message to name
        self.literals: dict[str, State] = {}
        self.holes: list[tuple[tuple, State]] = []  # in the order the language declares them
        self.pattern: int | None = None  # the pattern that can end here
        self.precedence: int | None = None  # after the first word of a pattern that goes on from a piece

    def after(self, shape: tuple) -> State:
        for known, state in self.holes:
            if known == shape:
                return state
        self.holes.append((shape, State()))
        return self.holes[-1][1]


def shape(feature: Feature, index: int) -> tuple:
    """What a feature's hole takes from the tokens."""
    hole = feature.holes[index]
    if hole.kind in WORDS:
        return WORD, WORDS[hole.kind]
    if hole.kind == "Module":
        return (PATH,)
    return PIECE, hole.kind if hole.takes == "code" else VALUE  # code, or an expression: a value, or an argument


def like(feature: Feature, index: int) -> tuple:
    """What overloads have in common at one hole: what it takes, and what it is marked with."""
    hole = feature.holes[index]
    return hole.takes, sorted(annotation.name for annotation in hole.annotations)


class Grammar:
    def __init__(self, language: Language):
        self.language = language
        sorts = [VALUE, *language.sorts]
        self.lead = {sort: State(sort) for sort in sorts}  # how a piece of each sort can start
        self.more = {sort: State() for sort in sorts}  # how one can go on, once something came before
        self.patterns: list[list[Feature]] = []  # each pattern's overloads
        for feature in language.features:
            self.add(feature)

    def add(self, feature: Feature) -> None:
        parts, where = feature.parts, f"{feature.where}: '{feature.name}'"
        goes_on = parts[0][0] == ONE and shape(feature, parts[0][1]) == (PIECE, feature.sort)
        if goes_on and (len(parts) < 2 or parts[1][0] != LITERAL or feature.precedence is None):
            raise LanguageError(f"{where}: a pattern that starts with its own sort goes on with a word or a "
                                f"symbol, and has a precedence")
        state = (self.more if goes_on else self.lead)[feature.sort]
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            if index == 0 and goes_on:
                continue
            if part[0] == LITERAL:
                state = state.literals.setdefault(part[1], State())
                if goes_on and index == 1 and state.precedence not in (None, feature.precedence):
                    raise LanguageError(f"{where}: `{part[1]}` already goes on a piece with another precedence")
                state.precedence = feature.precedence if goes_on and index == 1 else state.precedence
                continue
            wanted = shape(feature, part[1])
            if wanted[0] == PIECE:
                # A pattern that ends with its own sort takes there only what binds at least as tight
                # as it does, and tighter if it also starts with one, so `a - b - c` groups from the left.
                tight = last and wanted[1] == feature.sort and feature.precedence is not None
                wanted = (PIECE, wanted[1], feature.precedence + goes_on if tight else 0)
            if part[0] != ONE:
                if last or parts[index + 1][0] != LITERAL:
                    raise LanguageError(f"{where}: a word or a symbol follows `...`, to end it")
                wanted = (EACH, wanted, part[2])
            state = state.after(wanted)
        if state.pattern is None:
            state.pattern = len(self.patterns)
            self.patterns.append([])
        feature.pattern = state.pattern
        self.patterns[state.pattern].append(feature)
        first = self.patterns[state.pattern][0]
        if [like(first, index) for index in first.order] != [like(feature, index) for index in feature.order]:
            raise LanguageError(f"{where}: it shares its pattern with '{first.name}', so it differs from it only in "
                                f"the types its holes take")


class Parser:
    def __init__(self, tokens: Tokens, grammar: Grammar, holes: dict[str, tuple] | None = None):
        self.tokens = tokens
        self.grammar = grammar
        self.holes = holes or {}  # in a shorthand's body: each of its holes by name, as (index, shape)
        self.position = 0
        self.base = 0  # the token the unit being read starts at
        self.furthest: ParseError | None = None  # the failure that got furthest, which is the one to report

    def word(self) -> str:
        """The word or symbol that is next, as a pattern would spell it; nothing for a number or the end."""
        kind = self.tokens.kinds[self.position]
        return self.tokens.text(self.position) if kind in (NAME, SYMBOL) else ""

    def fail(self, expected: str):
        error = ParseError(self.position, f"expected {expected}, found {self.tokens.shown(self.position)}")
        if self.furthest is None or error.token >= self.furthest.token:  # of two at one token, the outer one
            self.furthest = error
        raise error

    def units(self, sort: str) -> list[tuple]:
        """A file: pieces of one sort to its end. Each comes as the token it starts at and its
        tree, whose own tokens are numbered from there."""
        found = []
        while self.tokens.kinds[self.position] != END:
            self.base = self.position
            found.append((self.base, self.piece(sort)))
        return found

    def piece(self, sort: str, floor: int = 0) -> list:
        first = self.position
        passed = self.holes.get(self.word())
        if passed is not None and passed[1][:2] == (PIECE, sort):
            self.position += 1
            node = [HOLE, passed[0], first - self.base]
        else:
            pieces: list = []
            pattern, at = self.match(self.grammar.lead[sort], pieces, None)
            node = [NODE, pattern, (first if at is None else at) - self.base, first - self.base, pieces]
        while True:
            step = self.grammar.more[sort].literals.get(self.word())
            if step is None or step.precedence < floor:
                return node
            at, pieces = self.position, [node]
            self.position += 1
            pattern, _ = self.match(step, pieces, at)
            node = [NODE, pattern, at - self.base, first - self.base, pieces]

    def match(self, state: State, pieces: list, at: int | None) -> tuple[int, int | None]:
        """Follows the patterns from `state` as far as the tokens go. Returns the pattern that ends
        there and the token of its first word or symbol, and leaves what filled its holes in `pieces`."""
        here, filled = self.position, len(pieces)
        after = state.literals.get(self.word())
        if after is not None:
            self.position += 1
            try:
                return self.match(after, pieces, here if at is None else at)
            except ParseError:
                self.position = here
                del pieces[filled:]
        for wanted, after in state.holes:
            try:
                pieces.append(self.hole(wanted, after))
                return self.match(after, pieces, at)
            except ParseError:
                self.position = here
                del pieces[filled:]
        if state.pattern is None:
            self.fail(self.expected(state))
        return state.pattern, at

    def expected(self, state: State) -> str:
        if state.sort is not None:
            return a(state.sort)
        if state.literals:
            return " or ".join(f"'{word}'" for word in sorted(state.literals))
        wanted = state.holes[0][0]
        wanted = wanted[1] if wanted[0] == EACH else wanted
        return a(wanted[1]) if wanted[0] == PIECE else "a number" if wanted == (WORD, NUMBER) else "a name"

    def hole(self, wanted: tuple, after: State) -> list:
        token = self.position
        if wanted[0] == EACH:
            return self.each(wanted[1], wanted[2], after)
        if wanted[0] == PIECE:
            return self.piece(wanted[1], wanted[2])
        passed = self.holes.get(self.word())
        if passed is not None and passed[1] == wanted:
            self.position += 1
            return [HOLE, passed[0], token - self.base]
        names = [self.one(NAME if wanted[0] == PATH else wanted[1])]
        while wanted[0] == PATH and self.word() == ".":
            self.position += 1
            names.append(self.one(NAME))
        return [LEAF, token - self.base, ".".join(names)]

    def one(self, kind: int) -> str:
        """Steps over one name or number and returns it. A word the patterns spell is no name."""
        text = self.tokens.text(self.position)
        if self.tokens.kinds[self.position] != kind or text in self.grammar.language.words:
            self.fail("a name" if kind == NAME else "a number")
        self.position += 1
        return text

    def each(self, wanted: tuple, between: str | None, after: State) -> list:
        """What fills a hole that repeats: pieces up to a word or symbol that ends them."""
        pieces: list = []
        while self.word() not in after.literals and self.tokens.kinds[self.position] != END:
            pieces.append(self.hole(wanted, after))
            if between is None:
                continue
            if self.word() != between:
                break
            self.position += 1
            if self.word() in after.literals:
                self.fail(self.expected(State(wanted[1])) if wanted[0] == PIECE else "a name")
        return [MANY, pieces]
