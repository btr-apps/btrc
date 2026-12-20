"""Lowering: each use of a shorthand is replaced by its body, until only core features are left.

A shorthand's body is written in the language itself and parsed once, when the language loads.
Where the body uses one of the shorthand's parameters, its tree has a PARAMETER node. To expand a
use of the shorthand, the type checker checks that tree with the arguments the program wrote:
expressions, already checked where the program wrote them; names; and code, which is checked where
the body uses it, as is an expression that follows code in the pattern. The names in the body get
an expansion number of their own, so its variables never collide with the program's (see
symbol_table.py). The result has core features only.

A body is checked every time it is used, with the types of that use. So an error in a body is
reported where a program uses the shorthand, and the message names the shorthand.
"""

from __future__ import annotations

import collections

from . import types
from .inference import Core
from .lexer import END, LexError, lex
from .loader import SEVERAL, Language
from .reader import LanguageError
from .parser import MANY, NODE, PARAMETER, ParseError, Parser, shape
from .symbol_table import CheckError, Expansion


def prepare(language: Language) -> None:
    """Parses every shorthand's body. Reports a body that doesn't use an expression parameter
    exactly once, since the expression is evaluated where the body uses it, and a shorthand that
    is recursive."""
    shorthands = [feature for feature in language.features if feature.body is not None]
    for feature in shorthands:
        where = f"{feature.where}: '{feature.name}'"
        if any(parameter.takes in ("Function", "Arguments") for parameter in feature.parameters):
            raise LanguageError(f"{where}: a shorthand can't take a function or its arguments yet")
        parameters = {parameter.name: (index, shape(feature, index))
                      for index, parameter in enumerate(feature.parameters)}
        try:
            parser = Parser(lex(feature.body, language.symbols), language.grammar, parameters)
            feature.tree = parser.node(feature.kind)
            if parser.tokens.kinds[parser.position] != END:
                parser.fail("the end of the body")
        except LexError as error:
            raise LanguageError(f"{where}: in its body, {error}") from None
        except ParseError:
            raise LanguageError(f"{where}: in its body, {parser.furthest.message(parser.tokens)}") from None
        found = uses(feature.tree, False, [])
        counts = collections.Counter(index for index, _ in found)
        repeating = {part[1] for part in feature.parts if part[0] == SEVERAL}
        # An @assignable parameter may be used more than once: the checker then requires its argument to be repeatable.
        feature.repeated = [index for index, parameter in enumerate(feature.parameters)
                            if parameter.has("assignable") and counts[index] > 1]
        for index, parameter in enumerate(feature.parameters):
            once = counts[index] == 1 or (parameter.has("assignable") and counts[index])
            if parameter.takes == "value" and not once:
                raise LanguageError(f"{where}: its body must use '{parameter.name}' once, and uses it {counts[index]} "
                                    f"times")
        if any(index in repeating and not several for index, several in found):
            raise LanguageError(f"{where}: its body uses a parameter that repeats where only one node can go")
    for feature in shorthands:
        if reaches(language, feature.tree, feature, set()):
            raise LanguageError(f"{feature.where}: '{feature.name}' is recursive: its body uses it, directly or "
                                f"through another shorthand")


def uses(node: list, several: bool, found: list) -> list[tuple]:
    """Every use of a parameter in a body: the parameter, and whether the use is where nodes repeat."""
    if node[0] == PARAMETER:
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


def expand(checker: types.Checker, core: Core) -> Core:
    """One use of a shorthand, replaced by its body and checked with the program's arguments."""
    checker.expansions += 1
    for index in core.feature.repeated:  # the body evaluates this argument more than once
        if not repeatable(core.values[index]):
            raise CheckError(core.values[index].word, "E0108", f"'{core.feature.label}' reads this more than once, "
                                                               f"so it must be a variable or a field of one")
    late = [index for index, value in enumerate(core.values)
            if isinstance(value, tuple) and core.feature.parameters[index].takes == "value"]
    made = checker.node(core.feature.tree, Expansion(checker.expansions, core.feature, core.values, core.word))
    for index in late:
        checker.late(core, index)
    if (made.type or made.category) != (core.type or core.category):
        spell = checker.language.spell
        raise CheckError(core.word, "E0003", f"'{core.feature.label}' is declared as {core.described(spell)}, and its "
                                             f"body is {made.described(spell)}")
    return made


def repeatable(core: Core) -> bool:
    """Whether evaluating an expression twice is the same as evaluating it once: a variable, or a
    field of one."""
    values = zip(core.feature.parameters, core.values)
    return core.feature.annotation("assignable") is not None and all(
        repeatable(value) for parameter, value in values if parameter.takes == "value")


def located(error: CheckError) -> list:
    """An error as the build reports it: its token in the declaration, its code and its message. An
    error at a name in a shorthand's body is reported where the program used the shorthand."""
    word, message = error.word, str(error)
    while word.expansion.feature is not None:
        message += f", in the body of '{word.expansion.feature.label}'"
        word = word.expansion.word
    return [word.token, error.code, message]
