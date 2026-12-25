"""Source text to tokens.

A token is a name, a number, a string in double quotes, a character in single quotes or a symbol.
A name is a letter of ASCII or `_`, and then any number of those and digits.
A number is decimal, with an optional fraction and exponent, or a whole number in hexadecimal
(`0xFF`), binary (`0b101`) or octal (`0o17`). A `_` can stand between two digits: `1_000_000`. No letter or
digit follows a number, so `017` and `5u` are errors and not two tokens. The symbols are data: a language's symbols
are the ones in its patterns, matched longest first, so `<=` is one token in a language that has it and two in one
that doesn't. A comment runs from `//` to the end of its line and isn't a token.
A symbol that ends in `(` starts a list, and each item of it stands for a symbol of its own: where
`@(` is one, `@(a, b(1))` gives the same tokens as `@a @b(1)`.
"""

import re

NAME, NUMBER, STRING, CHARACTER, SYMBOL, END = range(6)
ALONE = "()[]{},;"  # each of these is a symbol of its own in every language, so brackets always pair up
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", **{each: each for each in "\"'\\{}"}}
ESCAPED = re.compile(r"\\(?:u\{([0-9A-Fa-f]{1,6})\}|(.))")
LAST = chr(0x10FFFF)  # of all characters
BRACKETS = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}
NAMED = re.compile(r"[A-Za-z_]\w*", re.ASCII)
NUMBERS = (r"0[xX][0-9A-Fa-f](?:_?[0-9A-Fa-f])*|0[bB][01](?:_?[01])*|0[oO][0-7](?:_?[0-7])*|"
           r"(?:0|[1-9](?:_?\d)*)(?:\.\d(?:_?\d)*)?(?:[eE][+-]?\d+)?")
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

    def bracketed(self, index: int) -> str:
        """The text in the brackets after a token, on one line."""
        last = index + 1
        while (depth := sum((each in "([{") - (each in ")]}") for each in map(self.text, range(index + 1, last + 1)))):
            last += 1
        return " ".join(self.source[self.ends[index + 1]:self.starts[last]].split())

    def quoted(self, index: int) -> str:
        """A token as an error message quotes it."""
        return "the end of the file" if self.kinds[index] == END else f"'{self.text(index)}'"


def escaped(found: re.Match) -> str:
    """The character that an escape stands for, or nothing if there's no such character."""
    if found[1] is None:
        return ESCAPES.get(found[2], "")
    code = int(found[1], 16)  # half of a pair in UTF-16 is no character
    return chr(code) if code < 0xD800 or 0xE000 <= code <= ord(LAST) else ""


def check_escapes(source: str, start: int, end: int, last: str = LAST) -> None:
    """Checks each escape between two places of a source text, none of which can be above `last`."""
    for found in ESCAPED.finditer(source, start, end):
        if not (made := escaped(found)):
            why = "there's no character with this number" if found[1] else (
                "a backslash is written '\\\\', and a character by its number '\\u{41}'")
            raise LexError(found.start(), f"'{found[0]}' isn't an escape: {why}")
        if made > last:
            raise LexError(found.start(), "a character in single quotes is one byte, up to '\\u{7f}'")


class Listed(Tokens):
    """The tokens of a source text that has lists, with the lists written out."""

    def __init__(self, written: Tokens):
        super().__init__(written.source)
        self.written = written  # the tokens as the program has them
        self.places: list[int] = []  # where each token is among those
        self.texts: dict[int, str] = {}  # the symbol that each item of a list stands for

    def text(self, index: int) -> str:
        return self.texts.get(index) or super().text(index)


def write_out(written: Tokens, lists: frozenset[str], symbols: tuple[str, ...]) -> Listed:
    """Replaces each list by the symbols that its items stand for. The first starts where the list does."""
    tokens, start, opener, item, depth = Listed(written), 0, "", False, 0
    for place, kind in enumerate(written.kinds):
        text, offset = written.text(place), written.starts[place]
        if opener and kind == END:
            raise LexError(offset, f"expected ')' to end the list that '{opener}' starts")
        if item:
            symbol, item = opener[:-1] + text, False
            if symbol in symbols:
                tokens.texts[len(tokens.kinds)] = symbol
                kind, offset = SYMBOL, start or offset
            elif kind == NAME and opener[:-1] in symbols:  # a name that the program declared, after the symbol
                tokens.texts[len(tokens.kinds)] = opener[:-1]
                tokens.places.append(place)
                tokens.add(SYMBOL, start or offset, offset)
            else:
                raise LexError(offset, f"expected a name, found '{text}'" if kind != NAME else f"there's no '{symbol}'")
        elif not opener and kind == SYMBOL and text in lists:
            opener, start, item = text, offset, True
            continue
        elif opener and not depth and text != "(":
            if text not in (",", ")"):
                raise LexError(offset, f"expected ',' or ')', found '{text}'")
            opener, start, item = opener if text == "," else "", 0, text == ","
            continue
        elif opener and kind == SYMBOL and text in BRACKETS:
            depth += BRACKETS[text]
        tokens.places.append(place)
        tokens.add(kind, offset, written.ends[place])
    return tokens


def scan_text(source: str, offset: int, tokens: Tokens, braces: list[int]) -> int:
    """Scans text of an interpolated string from `offset` up to `{` or the closing `"`."""
    start = offset
    while offset < len(source):
        character = source[offset]
        if character == "\n":
            raise LexError(offset, "a string is in double quotes on one line")
        if character == "\\":
            if offset + 1 >= len(source) or source[offset + 1] == "\n":
                raise LexError(offset, "a string is in double quotes on one line")
            end = ESCAPED.match(source, offset).end()
            check_escapes(source, offset, end)
            offset = end
        elif character == '"':
            if offset > start:
                tokens.add(STRING, start, offset)
            tokens.add(SYMBOL, offset, offset + 1)
            return offset + 1
        elif character == "{":
            if offset > start:
                tokens.add(STRING, start, offset)
            tokens.add(SYMBOL, offset, offset + 1)
            braces.append(0)
            return offset + 1
        elif character == "}":
            raise LexError(offset, "a '}' in a string is written '\\}'")
        else:
            offset += 1
    raise LexError(start, "a string is in double quotes on one line")


def lex(source: str, symbols: tuple[str, ...]) -> Tokens:
    cached = _scanners.get(symbols)
    if cached is None:
        openers = {symbol for symbol in symbols if len(symbol) > 1 and symbol.endswith('"')}
        name_openers = frozenset(symbol[:-1] for symbol in openers if symbol[:-1].isidentifier())
        other_openers = frozenset(symbol for symbol in openers if symbol[:-1] not in name_openers)
        plain = [symbol for symbol in symbols if symbol != '"' and symbol[:-1] not in name_openers]
        longest_first = sorted(plain, key=lambda symbol: (-len(symbol), symbol))
        # A symbol that ends in a letter, as `@native` does, is a whole word.
        alternatives = "|".join(re.escape(symbol) + r"(?!\w)" * (symbol[-1].isalnum() or symbol[-1] == "_")
                                for symbol in longest_first)
        quoted = r'|("(?:[^"\\\n]|\\.)*")' r"|('(?:[ -&(-\[\]-~]|\\u\{[0-9A-Fa-f]+\}|\\[ -~])')"
        scanner = re.compile(r"(\s+|//[^\n]*)|(" + NAMED.pattern + r")|((?:" + NUMBERS + r")(?!\w))" + quoted
                             + "|(" + alternatives + ")", re.ASCII)
        lists = frozenset(symbol for symbol in symbols if len(symbol) > 1 and symbol.endswith("("))
        cached = _scanners[symbols] = (scanner, name_openers, other_openers, lists)
    scanner, name_openers, other_openers, lists = cached
    tokens, offset, braces, size = Tokens(source), 0, [], len(source)
    while offset < size:
        found = scanner.match(source, offset)
        if found is None:
            raise LexError(offset, wrong(source, offset))
        end = found.end()
        if found.lastindex > 1:
            kind = found.lastindex - 2
            if kind in (STRING, CHARACTER):
                check_escapes(source, offset, end, "\x7f" if kind == CHARACTER else LAST)
            if (kind == NAME and name_openers and end < size and source[end] == '"'
                    and source[offset:end] in name_openers):
                tokens.add(SYMBOL, offset, end + 1)
                offset = scan_text(source, end + 1, tokens, braces)
                continue
            tokens.add(kind, offset, end)
            if kind == SYMBOL and (other_openers or braces):
                text = source[offset:end]
                if text in other_openers:
                    offset = scan_text(source, end, tokens, braces)
                    continue
                if braces and text == "{":
                    braces[-1] += 1
                elif braces and text == "}":
                    if braces[-1]:
                        braces[-1] -= 1
                    else:
                        braces.pop()
                        offset = scan_text(source, end, tokens, braces)
                        continue
        offset = end
    if braces:
        raise LexError(offset, "a string is in double quotes on one line")
    tokens.add(END, offset, offset)
    return write_out(tokens, lists, symbols) if any(symbol in source for symbol in lists) else tokens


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


def unescape(text: str, quote: str = '"') -> str:
    """The value of a string or a character as written, without its quotes: `\\n` is a new line, `\\t`
    a tab, `\\r` a carriage return, `\\0` the zero byte, `\\u{41}` the character with that number, which is `A`, and
    `"`, `'`, `\\`, `{` and `}` themselves."""
    return ESCAPED.sub(escaped, text[1:-1] if text[:1] == quote else text)


def number(text: str) -> int | float:
    """The value of a number as written: whole unless it has a fraction or an exponent."""
    try:
        return int(text, 0)
    except ValueError:
        return float(text)
