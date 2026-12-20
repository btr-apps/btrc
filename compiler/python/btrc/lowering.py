"""Shorthands: each use of one becomes its body.

A shorthand's body is written in the language itself and is read once, when the language loads.
Where the body names one of the shorthand's holes, the tree has a hole instead of a word. To check
a use of the shorthand is to check that tree with what the program put in each hole: its
expressions, already checked where the program wrote them, its words, and its code, which is
checked where the body puts it. So is an expression that follows code in the pattern. The body's
own words get a color no other word has, so the names it makes up are its own. What comes back
holds core features only.

A body is checked each time it is used, with the types that use gives it. So a mistake in a body
shows up where a program uses the shorthand, and says which body it is in.
"""

from __future__ import annotations

import collections

from . import types
from .lexer import END, LexError, lex
from .loader import SEVERAL, Language, LanguageError
from .symbol_table import CheckError, Frame
from .parser import HOLE, MANY, NODE, ParseError, Parser, shape


def prepare(language: Language) -> None:
    """Reads every shorthand's body, and refuses one that names an expression's hole other than
    once, since the expression runs where it is named, or that reaches its own shorthand again."""
    shorthands = [feature for feature in language.features if feature.body is not None]
    for feature in shorthands:
        where = f"{feature.where}: '{feature.name}'"
        if any(hole.takes in ("Function", "Arguments") for hole in feature.holes):
            raise LanguageError(f"{where}: a shorthand can't take a function or its arguments yet")
        holes = {hole.name: (index, shape(feature, index)) for index, hole in enumerate(feature.holes)}
        try:
            parser = Parser(lex(feature.body, language.symbols), language.grammar, holes)
            feature.tree = parser.piece(feature.sort)
            if parser.tokens.kinds[parser.position] != END:
                parser.fail("the end of the body")
        except LexError as error:
            raise LanguageError(f"{where}: in its body, {error}") from None
        except ParseError:
            raise LanguageError(f"{where}: in its body, {parser.furthest}") from None
        found = uses(feature.tree, False, [])
        counts = collections.Counter(index for index, _ in found)
        repeating = {part[1] for part in feature.parts if part[0] == SEVERAL}
        for index, hole in enumerate(feature.holes):
            if hole.takes == "value" and counts[index] != 1:
                raise LanguageError(f"{where}: its body must use '{hole.name}' once, and uses it {counts[index]} times")
        if any(index in repeating and not several for index, several in found):
            raise LanguageError(f"{where}: its body names a hole that repeats where one piece goes")
    for feature in shorthands:
        if reaches(language, feature.tree, feature, set()):
            raise LanguageError(f"{feature.where}: '{feature.name}' reaches itself through its body")


def uses(node: list, several: bool, found: list) -> list[tuple]:
    """Every place a body names a hole: the hole, and whether it stands among pieces that repeat."""
    if node[0] == HOLE:
        found.append((node[1], several))
    for each in node[1] if node[0] == MANY else node[4] if node[0] == NODE else []:
        uses(each, node[0] == MANY, found)
    return found


def reaches(language: Language, node: list, wanted: object, seen: set[str]) -> bool:
    """Whether a body uses a shorthand, directly or through the bodies of the shorthands it uses."""
    for each in node[1] if node[0] == MANY else node[4] if node[0] == NODE else []:
        if reaches(language, each, wanted, seen):
            return True
    for feature in language.grammar.patterns[node[1]] if node[0] == NODE else []:
        if feature is wanted:
            return True
        if feature.body is not None and feature.name not in seen:
            seen.add(feature.name)
            if reaches(language, feature.tree, wanted, seen):
                return True
    return False


def expand(checker: types.Checker, core: types.Core) -> types.Core:
    """One use of a shorthand as its body, checked with what the program put in the holes."""
    checker.colors += 1
    waited = [index for index, value in enumerate(core.values)
              if isinstance(value, tuple) and core.feature.holes[index].takes == "value"]
    made = checker.piece(core.feature.tree, Frame(checker.colors, core.feature, core.values, core.word))
    for index in waited:
        checker.late(core, index)
    if made.shown() != core.shown():
        raise CheckError(core.word, "E0003", f"'{core.feature.label}' says it gives {core.shown()}, and its body gives "
                                             f"{made.shown()}")
    return made


def located(error: CheckError) -> list:
    """An error as the build reports it: its token in the unit, its code and what it says. One at
    a word of a shorthand's body is reported where the program used the shorthand."""
    word, message = error.word, str(error)
    while word.frame.feature is not None:
        message += f", in the body of '{word.frame.feature.label}'"
        word = word.frame.word
    return [word.token, error.code, message]
