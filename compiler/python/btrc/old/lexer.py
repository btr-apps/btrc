"""Source text to tokens.

The lexer knows names, numbers, text and symbols. Which symbols exist comes from the language:
every operator a pattern in core.btrd or features/ spells is added at startup, so a new operator
needs no change here. One compiled regular expression does the scanning, so the loop over
characters runs in C. Tokens are three parallel arrays, not objects.
"""

import re
from array import array
from dataclasses import dataclass
from enum import IntEnum
from functools import cache


class TokenKind(IntEnum):
    Name = 0
    Number = 1
    Text = 2
    Symbol = 3
    End = 4


# The punctuation declarations need before any pattern is read.
BASE_SYMBOLS = frozenset({"{", "}", "(", ")", "[", "]", ",", ";", ".", ":", "=", "@", "<", ">", "~"})

# Characters that can form an operator. Brackets, commas and semicolons always stand alone.
OPERATORS = re.compile(r"[!#$%&*+\-./:<=>?@^|~]+")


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
    """The operators a pattern spells: each run of operator characters."""
    return set(OPERATORS.findall(pattern))


@cache
def scanner(symbols: frozenset[str]) -> re.Pattern:
    """One pattern with a group per token kind, tried in order. Longer symbols come first, so
    `<=` wins over `<`. The last group catches anything else, which is an error."""
    alternatives = "|".join(re.escape(symbol) for symbol in sorted(symbols, key=lambda s: (-len(s), s)))
    return re.compile(r'(\s+|//[^\n]*)|([A-Za-z_]\w*)|(\d[\d_]*)|("(?:[^"\\\n]|\\.)*")|(' + alternatives + r")|(.)",
                      re.ASCII | re.DOTALL)


# Group 1 is space or a comment, which makes no token; groups 2 to 5 are token kinds.
GROUP_KINDS = (None, None, TokenKind.Name, TokenKind.Number, TokenKind.Text, TokenKind.Symbol)


def lex(source: str, symbols: frozenset[str] = BASE_SYMBOLS) -> Tokens:
    """Splits source into tokens, matching the longest symbol at each point. Comments are skipped."""
    kinds, starts, ends = array("B"), array("I"), array("I")
    for match in scanner(symbols).finditer(source):
        group = match.lastindex
        if group == 6:
            message = ("this text is missing its closing quote" if match.group() == '"'
                       else f"unexpected character '{match.group()}'")
            raise LexError(match.start(), message)
        if group > 1:
            kinds.append(GROUP_KINDS[group])
            starts.append(match.start())
            ends.append(match.end())
    kinds.append(TokenKind.End)
    starts.append(len(source))
    ends.append(len(source))
    return Tokens(source, kinds, starts, ends)


def line_and_column(source: str, offset: int) -> tuple[int, int]:
    line = source.count("\n", 0, offset) + 1
    column = offset - (source.rfind("\n", 0, offset) + 1) + 1
    return line, column
