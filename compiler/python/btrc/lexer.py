"""Source text to tokens.

A token is a name, a whole number, a string in double quotes or a symbol. The symbols are data: a
language's symbols are the ones in its patterns, matched longest first, so `<=` is one token in a
language that has it and two in one that doesn't. A comment runs from `//` to the end of its line
and isn't a token.
"""

from __future__ import annotations

import re

NAME, NUMBER, STRING, SYMBOL, END = range(5)
ALONE = "()[]{},;"  # each of these is a symbol of its own in every language, so brackets always pair up
ESCAPES = {"n": "\n", "t": "\t"}
_scanners: dict[tuple[str, ...], re.Pattern] = {}


class LexError(Exception):
    def __init__(self, offset: int, message: str):
        super().__init__(message)
        self.offset = offset


class Tokens:
    """A source text's tokens as parallel arrays: each token's kind, and where it starts and ends."""

    def __init__(self, source: str):
        self.source = source
        self.kinds: list[int] = []
        self.starts: list[int] = []
        self.ends: list[int] = []

    def add(self, kind: int, start: int, end: int) -> None:
        self.kinds.append(kind)
        self.starts.append(start)
        self.ends.append(end)

    def text(self, index: int) -> str:
        return self.source[self.starts[index]:self.ends[index]]

    def quoted(self, index: int) -> str:
        """A token as an error message quotes it."""
        return "the end of the file" if self.kinds[index] == END else f"'{self.text(index)}'"


def lex(source: str, symbols: tuple[str, ...]) -> Tokens:
    scanner = _scanners.get(symbols)
    if scanner is None:
        longest_first = sorted(symbols, key=lambda symbol: (-len(symbol), symbol))
        alternatives = "|".join(re.escape(symbol) for symbol in longest_first)
        scanner = re.compile(r'(\s+|//[^\n]*)|([A-Za-z_]\w*)|(\d+)|("(?:[^"\\\n]|\\.)*")|(' + alternatives + ")")
        _scanners[symbols] = scanner
    tokens, offset = Tokens(source), 0
    while offset < len(source):
        found = scanner.match(source, offset)
        if found is None:
            raise LexError(offset, f"nothing here starts with {source[offset]!r}")
        if found.lastindex > 1:
            tokens.add(found.lastindex - 2, offset, found.end())
        offset = found.end()
    tokens.add(END, offset, offset)
    return tokens


def location(source: str, offset: int) -> tuple[int, int]:
    """The line and column of an offset, both counted from 1."""
    return source.count("\n", 0, offset) + 1, offset - source.rfind("\n", 0, offset)


def unescape(text: str) -> str:
    """A string literal's value: `\\n` is a new line, `\\t` a tab, and any other escaped character itself."""
    return re.sub(r"\\(.)", lambda found: ESCAPES.get(found.group(1), found.group(1)), text[1:-1])
