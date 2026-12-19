"""Source text to tokens.

The lexer knows names, numbers, text and symbols. Which symbols exist comes from the language:
every operator a pattern in core.btrd spells is added at startup, so a new operator needs no
change here. Tokens are three parallel arrays, not objects.
"""

from array import array
from dataclasses import dataclass
from enum import IntEnum


class TokenKind(IntEnum):
    Name = 0
    Number = 1
    Text = 2
    Symbol = 3
    End = 4


# The punctuation declarations need before any pattern is read.
BASE_SYMBOLS = frozenset({"{", "}", "(", ")", "[", "]", ",", ";", ".", ":", "=", "@", "<", ">"})

# Characters that can form an operator. Brackets, commas and semicolons always stand alone.
OPERATOR_CHARACTERS = frozenset("!#$%&*+-./:<=>?@^|~")


class LexError(Exception):
    def __init__(self, offset: int, message: str):
        super().__init__(message)
        self.offset = offset


@dataclass
class Tokens:
    source: str
    kinds: array
    starts: array
    ends: array

    def __len__(self) -> int:
        return len(self.kinds)

    def kind(self, index: int) -> TokenKind:
        return TokenKind(self.kinds[index])

    def text(self, index: int) -> str:
        return self.source[self.starts[index]:self.ends[index]]


def symbol_runs(pattern: str) -> set[str]:
    """The operators a pattern spells: each maximal run of operator characters."""
    runs, index = set(), 0
    while index < len(pattern):
        if pattern[index] not in OPERATOR_CHARACTERS:
            index += 1
            continue
        end = index
        while end < len(pattern) and pattern[end] in OPERATOR_CHARACTERS:
            end += 1
        runs.add(pattern[index:end])
        index = end
    return runs


def lex(source: str, symbols: frozenset[str] = BASE_SYMBOLS) -> Tokens:
    """Splits source into tokens, matching the longest symbol at each point. Comments are skipped."""
    kinds, starts, ends = array("B"), array("I"), array("I")
    longest = max(len(symbol) for symbol in symbols)
    index, length = 0, len(source)

    def add(kind: TokenKind, start: int) -> None:
        kinds.append(kind)
        starts.append(start)
        ends.append(index)

    while index < length:
        character = source[index]
        start = index
        if character.isspace():
            index += 1
        elif source.startswith("//", index):
            newline = source.find("\n", index)
            index = length if newline < 0 else newline
        elif character.isalpha() or character == "_":
            while index < length and (source[index].isalnum() or source[index] == "_"):
                index += 1
            add(TokenKind.Name, start)
        elif character.isdigit():
            while index < length and (source[index].isdigit() or source[index] == "_"):
                index += 1
            add(TokenKind.Number, start)
        elif character == '"':
            index += 1
            while index < length and source[index] != '"':
                if source[index] == "\n":
                    break
                index += 2 if source[index] == "\\" else 1
            if index >= length or source[index] != '"':
                raise LexError(start, "this text is missing its closing quote")
            index += 1
            add(TokenKind.Text, start)
        else:
            size = next((size for size in range(min(longest, length - index), 0, -1)
                         if source[index:index + size] in symbols), 0)
            if size == 0:
                raise LexError(start, f"unexpected character '{character}'")
            index += size
            add(TokenKind.Symbol, start)
    add(TokenKind.End, index)
    return Tokens(source, kinds, starts, ends)


def line_and_column(source: str, offset: int) -> tuple[int, int]:
    line = source.count("\n", 0, offset) + 1
    column = offset - (source.rfind("\n", 0, offset) + 1) + 1
    return line, column
