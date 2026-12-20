"""Source text to tokens.

A token is a name, a number, a string in double quotes, a character in single quotes or a symbol.
A name is a letter of ASCII or `_`, and then any number of those and digits.
A number is decimal, with an optional fraction and exponent, or a whole number in hexadecimal
(`0xFF`), binary (`0b101`) or octal (`0o17`). No letter or digit follows it, so `017` and `5u` are
errors and not two tokens. The symbols are data: a language's symbols are the
ones in its patterns, matched longest first, so `<=` is one token in a language that has it and two
in one that doesn't. A comment runs from `//` to the end of its line and isn't a token.
"""

from __future__ import annotations

import re

NAME, NUMBER, STRING, CHARACTER, SYMBOL, END = range(6)
ALONE = "()[]{},;"  # each of these is a symbol of its own in every language, so brackets always pair up
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}
NAMED = re.compile(r"[A-Za-z_]\w*", re.ASCII)
NUMBERS = r"0[xX][0-9A-Fa-f]+|0[bB][01]+|0[oO][0-7]+|(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?"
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
        # A symbol that ends in a letter, as `@native` does, is a whole word.
        alternatives = "|".join(re.escape(symbol) + r"(?!\w)" * (symbol[-1].isalnum() or symbol[-1] == "_")
                                for symbol in longest_first)
        quoted = r'|("(?:[^"\\\n]|\\.)*")' r"|('(?:[ -&(-\[\]-~]|\\[ -~])')"
        scanner = re.compile(r"(\s+|//[^\n]*)|(" + NAMED.pattern + r")|((?:" + NUMBERS + r")(?!\w))" + quoted
                             + "|(" + alternatives + ")", re.ASCII)
        _scanners[symbols] = scanner
    tokens, offset = Tokens(source), 0
    while offset < len(source):
        found = scanner.match(source, offset)
        if found is None:
            raise LexError(offset, wrong(source, offset))
        if found.lastindex > 1:
            tokens.add(found.lastindex - 2, offset, found.end())
        offset = found.end()
    tokens.add(END, offset, offset)
    return tokens


def wrong(source: str, offset: int) -> str:
    """Why no token starts here."""
    if source[offset] in "0123456789":
        return f"'{re.compile(r'\w+').match(source, offset).group()}' isn't a number"
    if source[offset] == "'":
        return "a character is one character in single quotes, like 'a'"
    if source[offset] == '"':
        return "a string is in double quotes on one line"
    return f"nothing here starts with {source[offset]!r}"


def location(source: str, offset: int) -> tuple[int, int]:
    """The line and column of an offset, both counted from 1."""
    return source.count("\n", 0, offset) + 1, offset - source.rfind("\n", 0, offset)


def unescape(text: str) -> str:
    """The value of a string or a character as written, without its quotes: `\\n` is a new line, `\\t`
    a tab, `\\r` a carriage return, `\\0` the zero byte, and any other escaped character itself."""
    inner = text[1:-1] if text[:1] in ('"', "'") else text
    return re.sub(r"\\(.)", lambda found: ESCAPES.get(found.group(1), found.group(1)), inner)


def number(text: str) -> int | float:
    """The value of a number as written: whole unless it has a fraction or an exponent."""
    try:
        return int(text, 0)
    except ValueError:
        return float(text)
