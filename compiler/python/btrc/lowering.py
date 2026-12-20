"""Lowering: each use of a shorthand is replaced by its body, until only core features are left.

A shorthand's body is written in the language itself and parsed once, when the language loads.
Where the body uses one of the shorthand's parameters, its tree has a PARAMETER node. To expand a
use of the shorthand, the type checker checks that tree with the arguments the program wrote:
expressions, already checked where the program wrote them; names; and code, which is checked where
the body uses it, as is an expression that follows code in the pattern. The names in the body get
an expansion number of their own, so its variables never collide with the program's (see
symbol_table.py). The result has core features only.

An expression is evaluated once. The body of a shorthand that is an expression can still read one
more than once, or where code doesn't always run, as `a || b` reads `a` to test it and again for
its value. An expression that only reads a variable, or is made of numbers and operators, is
written at each place. Any other is evaluated before the body, into a variable of the body's own,
by the language's @temporary feature, and the body reads that variable.

A body is checked every time it is used, with the types of that use. So an error in a body is
reported where a program uses the shorthand, and the message names the shorthand. A body can use
its own shorthand, or another overload of its pattern, with other types: `a == b` on two optionals
can be written with `==` on their values. With the same types it would never end, which is
reported.
"""

from __future__ import annotations

import collections

from . import types
from .flow_analysis import variable
from .inference import Core
from .lexer import END, LexError, lex
from .loader import SEVERAL, VALUE, Language
from .reader import LanguageError
from .parser import MANY, NODE, PARAMETER, ParseError, Parser, shape
from .symbol_table import CheckError, Expansion, Local, Word


def prepare(language: Language) -> None:
    """Parses every shorthand's body. Reports a body that doesn't use each expression it is given,
    or that would evaluate one more than once."""
    shorthands = [feature for feature in language.features if feature.body is not None]
    for feature in shorthands:
        where = f"{feature.where}: '{feature.name}'"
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
        found = uses(language, feature.tree, False, False, False, [])
        counts = collections.Counter(use[0] for use in found)
        repeating = {part[1] for part in feature.parts if part[0] == SEVERAL}
        # A shorthand that is an expression, with no code in it, can keep an expression in a variable.
        keeps = language.temporary is not None and feature.kind == VALUE and not any(
            parameter.takes == "code" for parameter in feature.parameters)
        feature.repeated = []  # the expressions it reads more than once, or where code doesn't always run
        for index, parameter in enumerate(feature.parameters):
            kept = keeps and parameter.takes == "value" and parameter.guard is None and index not in repeating
            again = counts[index] > 1 and (kept or parameter.has("assignable"))
            if parameter.takes in ("value", "Arguments") and counts[index] != 1 and not again:
                raise LanguageError(f"{where}: its body must use '{parameter.name}' once, and uses it {counts[index]} "
                                    f"times")
            if again or (kept and not parameter.has("assignable") and any(use[0] == index and use[3] for use in found)):
                feature.repeated.append(index)
        if any(use[0] in repeating and not use[1] for use in found):
            raise LanguageError(f"{where}: its body uses a parameter that repeats where only one node can go")
        for index, _, assigned, _ in found:
            if assigned and not feature.parameters[index].has("assignable"):
                raise LanguageError(f"{where}: its body assigns to '{feature.parameters[index].name}', so that "
                                    f"parameter is @assignable")
    for feature in shorthands:
        feature.loops = loops(language, feature.tree, set())


def uses(language: Language, node: list, several: bool, assigned: bool, guarded: bool, found: list) -> list[tuple]:
    """Every use of a parameter in a body: the parameter, whether the use is where nodes repeat,
    whether it is where a feature assigns, and whether it is where code doesn't always run."""
    if node[0] == PARAMETER:
        found.append((node[1], several, assigned, guarded))
    elif node[0] == MANY:
        for each in node[1]:
            uses(language, each, True, assigned, guarded, found)
    elif node[0] == NODE:
        feature = language.grammar.patterns[node[1]][0]
        for index, each in zip(feature.order, node[4]):
            parameter = feature.parameters[index]
            uses(language, each, False, assigned or parameter.has("assignable"),
                 guarded or parameter.guard is not None, found)
    return found


def loops(language: Language, node: list, seen: set[str]) -> bool:
    """Whether a body uses a core feature that has a loop, directly or through the bodies of the
    shorthands it uses."""
    for each in node[1] if node[0] == MANY else node[4] if node[0] == NODE else []:
        if loops(language, each, seen):
            return True
    for feature in language.grammar.patterns[node[1]] if node[0] == NODE else []:
        if feature.tree is None and feature.loops:
            return True
        if feature.tree is not None and feature.name not in seen:
            seen.add(feature.name)
            if loops(language, feature.tree, seen):
                return True
    return False


def expand(checker: types.Checker, core: Core) -> Core:
    """One use of a shorthand, replaced by its body and checked with the program's arguments."""
    outer = core.word.expansion
    while outer.feature is not None:  # each use of a shorthand that has this use in its body
        if outer.feature is core.feature and outer.types == core.types:
            raise CheckError(core.word, "E0003", f"'{core.feature.label}' is recursive: its body uses it with the "
                                                 f"same types")
        outer = outer.word.expansion
    checker.expansions += 1
    temporaries = []
    for index in core.feature.repeated:
        value = core.values[index]
        if core.feature.parameters[index].has("assignable"):
            if not repeatable(checker.place(value)):
                raise CheckError(value.word, "E0108", f"'{core.feature.label}' reads this more than once, so it must "
                                                      f"be a variable or a field of one")
        elif variable(value) is None and not constant(value):  # evaluated once, into a variable that the body reads
            if value.type is None:
                raise CheckError(value.word, "E0104", "can't infer which type this is")
            local = Local(core.feature.parameters[index].name, value.type, False)
            temporaries.append((local, value))
            core.values[index] = checker.added(checker.language.reads, [local], value.word)
    late = [index for index, value in enumerate(core.values)
            if isinstance(value, tuple) and core.feature.parameters[index].takes == "value"]
    expansion = Expansion(checker.expansions, core.feature, core.values, core.word, core.types)
    made = checker.node(core.feature.tree, expansion)
    for index in late:
        checker.late(core, index)
    declared, found = core.type or core.category, made.type or made.category
    if not (made.type or core.type) and checker.narrower(declared, found) == declared:
        made.category = declared  # its context gives it a type, which is one the shorthand is declared for
    elif declared != found:
        spell = checker.language.spell
        raise CheckError(core.word, "E0003", f"'{core.feature.label}' is declared as {core.described(spell)}, and its "
                                             f"body is {made.described(spell)}")
    if made.word.expansion is expansion:  # the body's own node is the value of this use, which the program uses
        made.word = core.word
    for local, value in reversed(temporaries):  # the first is evaluated first
        made = checker.added(checker.language.temporary, [local, value, made], core.word)
    return made


def constant(core: Core) -> bool:
    """Whether an expression is made of numbers and operators only, so that evaluating it again
    gives the same value and does nothing else."""
    return all(isinstance(value, Word) or (isinstance(value, Core) and constant(value)) for value in core.values)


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
