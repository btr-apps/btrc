"""Lowering: each use of a shorthand is replaced by its body, until only core features are left.

A shorthand's body is written in the language itself and parsed once, when the language loads.
Where the body uses one of the shorthand's parameters, its tree has a PARAMETER node. To expand a
use of the shorthand, the type checker checks that tree with the arguments the program wrote:
expressions, already checked where the program wrote them; names; and code, which is checked where
the body uses it, as is an expression that follows code in the pattern. The names in the body get
an expansion number of their own, so its variables never collide with the program's (see
symbol_table.py). The result has core features only.

An expression shorthand may also have a body of statements ending in a result statement: variable
declarations lower to @generated(temporary), expression statements lower to @generated(sequence)
(and repeat once per item when they use repeating parameters), and the final result statement gives
the value.

An expression is evaluated once. The body of a shorthand that is an expression can still read one
more than once, or where code doesn't always run, as `a || b` reads `a` to test it and again for
its value. An expression that only reads a variable, or is made of numbers and operators, is
written at each place. Any other is evaluated before the body, into a variable of the body's own,
by the language's @generated(temporary) feature, and the body reads that variable.
"""

from __future__ import annotations

import collections

from . import types
from .flow_analysis import variable
from .inference import Core
from .lexer import END, LexError, lex
from .loader import TYPE, VALUE, Language
from .parser import CODE, LEAF, MANY, NODE, PARAMETER, ParseError, Parser, shape
from .reader import Feature, LanguageError
from .symbol_table import CheckError, Expansion, Local, Word

LET, STEP, RESULT = range(3)  # the kinds of step in an expression shorthand's statement body


def prepare(language: Language) -> None:
    """Parses every shorthand's body. Reports a body that doesn't use each expression it is given,
    or that would evaluate one more than once."""
    shorthands = [feature for feature in language.features if feature.body is not None]
    for feature in shorthands:
        where = f"{feature.where}: '{feature.name}'"
        parameters = {parameter.name: (index, (CODE, language.lowers[parameter.kind])
                                       if parameter.kind in language.lowers else shape(feature, index))
                      for index, parameter in enumerate(feature.parameters)}
        try:
            tokens = lex(feature.body, language.symbols)
        except LexError as error:
            raise LanguageError(f"{where}: in its body, {error}") from None
        body_kind = language.lowers.get(feature.kind, feature.kind)
        parser = Parser(tokens, language.grammar, parameters)
        if body_kind in language.structural:
            trees = []
            try:
                while tokens.kinds[parser.position] != END:
                    trees.append(parser.node(body_kind))
            except ParseError:
                raise LanguageError(f"{where}: in its body, {parser.furthest.message(tokens)}") from None
            if not trees:
                raise LanguageError(f"{where}: its body can't be empty")
            feature.trees = trees
            feature.literal_fields = frozenset(declared_fields(language, trees))
        else:
            try:
                feature.tree = parser.node(body_kind)
                if parser.tokens.kinds[parser.position] != END:
                    parser.fail("the end of the body")
            except ParseError:
                if not (body_kind == VALUE and language.temporary and language.sequence and language.statement_kind):
                    raise LanguageError(f"{where}: in its body, {parser.furthest.message(tokens)}") from None
                feature.steps = prepare_steps(language, feature, tokens, parameters, parser.furthest, where)
        check_uses(language, feature, where)
    for feature in shorthands:
        feature.loops = any(loops(language, node, set()) for node in body_nodes(feature))
    check_structural_cycles(language, [feature for feature in shorthands if feature.trees is not None])


def check_structural_cycles(language: Language, structural: list[Feature]) -> None:
    """Rejects cycles across structural shorthands, which expand syntactically at parse time."""
    by_name, done = {feature.name: feature for feature in structural}, set()

    def walk(nodes: list[list], stack: list[str]) -> None:
        for node in nodes:
            if node[0] == MANY:
                walk(node[1], stack)
            elif node[0] == NODE:
                nxt = language.grammar.patterns[node[1]][0]
                if nxt.trees is not None:
                    if nxt.name in stack:
                        f = by_name[stack[-1]]
                        raise LanguageError(f"{f.where}: '{f.name}' is recursive: its body expands to '{nxt.name}'")
                    if nxt.name not in done:
                        walk(nxt.trees, [*stack, nxt.name])
                        done.add(nxt.name)
                walk(node[4], stack)

    for feature in structural:
        if feature.name not in done:
            walk(feature.trees, [feature.name])
            done.add(feature.name)


def prepare_steps(language: Language, feature: Feature, tokens, parameters: dict, first_error: ParseError,
                  where: str) -> list[tuple]:
    """Parses a multi-statement body for an expression shorthand into LET, STEP and RESULT steps."""
    parser, statements = Parser(tokens, language.grammar, parameters), []
    try:
        while tokens.kinds[parser.position] != END:
            statements.append(parser.node(language.statement_kind))
    except ParseError:
        best = parser.furthest if parser.furthest.token > first_error.token else first_error
        raise LanguageError(f"{where}: in its body, {best.message(tokens)}") from None
    steps: list[tuple] = []
    for index, statement in enumerate(statements):
        last = index == len(statements) - 1
        stmt_feature = language.grammar.patterns[statement[1]][0]
        children = [(stmt_feature.parameters[i], child) for i, child in zip(stmt_feature.order, statement[4])]
        result = next((child for parameter, child in children if parameter.has("result")), None)
        declared = next((child for parameter, child in children
                         if parameter.has("declares") and parameter.takes == "Variable"), None)
        values = [child for parameter, child in children if parameter.takes == "value"]
        if result is not None:
            if not last:
                raise LanguageError(f"{where}: in its body, the final statement must come last")
            steps.append((RESULT, result))
        elif declared is not None and len(values) == 1:
            written = next((child for parameter, child in children if parameter.takes == TYPE), None)
            steps.append((LET, written, declared, values[0]))
        elif len(children) == 1 and len(values) == 1 and stmt_feature.annotation("ends") is None and not (
                stmt_feature.declares):
            used = uses(language, values[0], False, False, False, [])
            repeats = tuple(dict.fromkeys(
                use[0] for use in used if use[0] in feature.repeats
                and feature.parameters[use[0]].takes not in ("Arguments", "TypeArguments")))
            steps.append((STEP, values[0], repeats))
        else:
            raise LanguageError(f"{where}: in its body, only a variable declaration, an expression statement and a "
                                f"final result are allowed")
    if not steps or steps[-1][0] != RESULT:
        raise LanguageError(f"{where}: its body must end with a final result")
    return steps


def check_uses(language: Language, feature: Feature, where: str) -> None:
    """Checks that a shorthand's body uses each expression parameter safely and doesn't assign to
    non-@assignable parameters."""
    found: list[tuple] = []
    if feature.trees is not None:
        for tree in feature.trees:
            uses(language, tree, False, False, False, found)
    elif feature.steps is None:
        uses(language, feature.tree, False, False, False, found)
    else:
        for step in feature.steps:
            part = uses(language, step[-1] if step[0] == LET else step[1], False, False, False, [])
            if step[0] != STEP and any(use[0] in feature.repeats and not use[1] for use in part):
                raise LanguageError(f"{where}: its body uses a parameter that repeats where only one node can go")
            found += part
    counts = collections.Counter(use[0] for use in found)
    keeps = language.temporary is not None and feature.kind == VALUE and not any(
        parameter.takes == "code" for parameter in feature.parameters)
    feature.repeated = []
    for index, parameter in enumerate(feature.parameters):
        kept = keeps and parameter.takes == "value" and parameter.guard is None and index not in feature.repeats
        again = counts[index] > 1 and (kept or parameter.has("assignable"))
        must_use = not parameter.has("self") and (
            parameter.takes in ("value", "Arguments", "TypeArguments") or parameter.kind in language.lowers)
        if must_use and counts[index] != 1 and not again:
            raise LanguageError(f"{where}: its body must use '{parameter.name}' once, and uses it {counts[index]} "
                                f"times")
        if again or (kept and not parameter.has("assignable") and any(use[0] == index and use[3] for use in found)):
            feature.repeated.append(index)
    if (feature.trees is None and feature.steps is None
            and any(use[0] in feature.repeats and not use[1] for use in found)):
        raise LanguageError(f"{where}: its body uses a parameter that repeats where only one node can go")
    for index, _, assigned, _ in found:
        if assigned and not feature.parameters[index].has("assignable"):
            raise LanguageError(f"{where}: its body assigns to '{feature.parameters[index].name}', so that "
                                f"parameter is @assignable")


def declared_fields(language: Language, nodes: list[list]) -> set[str]:
    """Literal `@declares Field` names declared inside a structural shorthand's body."""
    found: set[str] = set()
    for node in nodes:
        if node[0] == MANY:
            found |= declared_fields(language, node[1])
        elif node[0] == NODE:
            feat = language.grammar.patterns[node[1]][0]
            for i, child in zip(feat.order, node[4]):
                if feat.parameters[i].has("declares") and feat.parameters[i].kind == "Field" and child[0] == LEAF:
                    found.add(child[2])
                elif child[0] in (NODE, MANY):
                    found |= declared_fields(language, [child])
    return found


def body_nodes(feature: Feature) -> list[list]:
    """Every parsed tree belonging to a shorthand's body."""
    if feature.trees is not None:
        return feature.trees
    if feature.tree is not None:
        return [feature.tree]
    if feature.steps is None:
        return []
    found = []
    for step in feature.steps:
        if step[0] == LET:
            found += [each for each in (step[1], step[3]) if each is not None]
        else:
            found.append(step[1])
    return found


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
        if feature.tree is None and feature.steps is None and feature.loops:
            return True
        if (feature.tree is not None or feature.steps is not None) and feature.name not in seen:
            seen.add(feature.name)
            if any(loops(language, each, seen) for each in body_nodes(feature)):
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
    made = (expand_steps(checker, core, expansion) if core.feature.steps is not None
            else checker.node(core.feature.tree, expansion))
    for index in late:
        checker.late(core, index)
    declared, found = core.type or core.category, made.type or made.category
    if core.feature.kind in checker.language.lowers:
        pass
    elif not (made.type or core.type) and checker.narrower(declared, found) == declared:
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


def expand_steps(checker: types.Checker, core: Core, expansion: Expansion) -> Core:
    """Expands a multi-statement expression shorthand body into nested @generated(temporary) and
    @generated(sequence) nodes."""
    steps = core.feature.steps

    def run(position: int) -> Core:
        step = steps[position]
        if step[0] == RESULT:
            return checker.node(step[1], expansion)
        if step[0] == LET:
            init = checker.node(step[3], expansion)
            if step[1] is not None:
                expected = checker.written(step[1], expansion).text
                if init.pending is not None:
                    checker.infer(init, expected)
                elif init.type != expected:
                    raise checker.mismatch(init.word, expected, init.type)
            elif init.type is None:
                raise CheckError(init.word, "E0104", "can't infer which type this is")
            name = checker.words("Variable", step[2], expansion)
            local = checker.table.declare(name, init.type, False)
            checker.provided.append(local)
            try:
                rest = run(position + 1)
            finally:
                checker.provided.pop()
            return checker.added(checker.language.temporary, [local, init, rest], core.word)
        repeats = step[2]
        if not repeats:
            effect = checker.node(step[1], expansion)
            return checker.added(checker.language.sequence, [effect, run(position + 1)], core.word)
        items = {}
        for index in repeats:
            argument = expansion.arguments[index]
            if isinstance(argument, tuple):
                child, arg_expansion = argument
                items[index] = [(each, arg_expansion) for each in (child[1] if child[0] == MANY else [child])]
            else:
                items[index] = argument
        effects = []
        for slot in range(len(items[repeats[0]])):
            arguments = list(expansion.arguments)
            for index in repeats:
                arguments[index] = items[index][slot]
            step_expansion = Expansion(expansion.number, expansion.feature, arguments, expansion.word, expansion.types)
            effects.append(checker.node(step[1], step_expansion))
        rest = run(position + 1)
        for effect in reversed(effects):
            rest = checker.added(checker.language.sequence, [effect, rest], core.word)
        return rest

    checker.table.open()
    try:
        return run(0)
    finally:
        checker.table.close()


def constant(core: Core) -> bool:
    """Whether an expression is made of numbers and operators only, so that evaluating it again
    gives the same value and does nothing else."""
    return all(isinstance(value, Word) or (isinstance(value, Core) and constant(value)) for value in core.values)


def repeatable(core: Core, root: bool = True) -> bool:
    """Whether evaluating an expression twice is the same as evaluating it once: a variable, a
    field of one, or a root property/index whose operands are repeatable or constant."""
    if core.feature.annotation("implicit") is not None:
        return repeatable(core.values[0], False)
    if core.feature.annotation("assignable") is None or (not root and any(
            p.takes == "Function" and not p.has("declares") for p in core.feature.parameters)):
        return False
    return all(repeatable(value, False) or constant(value)
               for parameter, value in zip(core.feature.parameters, core.values) if parameter.takes == "value")


def located(error: CheckError) -> list:
    """An error as the build reports it: its token in the declaration, its code and its message. An
    error at a name in a shorthand's body is reported where the program used the shorthand."""
    word, message = error.word, str(error)
    while word.expansion.feature is not None:
        message += f", in the body of '{word.expansion.feature.label}'"
        word = word.expansion.word
    return [word.token, error.code, message]
