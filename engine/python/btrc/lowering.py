"""Lowering: each use of a shorthand is replaced by its body, until only core features are left.

A shorthand's body is written in the language itself and parsed once, when the language loads.
Where the body uses one of the shorthand's parameters, its tree has a PARAMETER node. To expand a
use of the shorthand, the type checker checks that tree with the arguments the program wrote:
expressions, already checked where the program wrote them; names; and code, which is checked where
the body uses it, as is an expression that follows code in the pattern. The names in the body get
an expansion number of their own, so its variables never collide with the program's (see
symbol_table.py). The result has core features only.

An expression shorthand may also have a body of statements ending in a result statement: variable
declarations lower to @synthesized(temporary), expression statements lower to @synthesized(sequence)
(and repeat once per item when they use repeating parameters), and the final result statement gives
the value.

An expression is evaluated once. The body of a shorthand that is an expression can still read one
more than once, or where code doesn't always run, as `a || b` reads `a` to test it and again for
its value. An expression that only reads a variable, or is made of numbers and operators, is
written at each place. Any other is evaluated before the body, into a variable of the body's own,
by the language's @synthesized(temporary) feature, and the body reads that variable.
"""

import collections

from . import layout, types
from .flow_analysis import variable
from .inference import Core
from .lexer import END, LexError, lex
from .loader import ACCESS, TYPE, VALUE, Language
from .parser import CODE, LEAF, MANY, NODE, PARAMETER, ParseError, Parser, below, shape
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
        feature.loops = loops(language, feature, set())
    check_structural_cycles(language, [feature for feature in shorthands if feature.trees is not None])


def check_structural_cycles(language: Language, structural: list[Feature]) -> None:
    """Rejects cycles across structural shorthands, which expand syntactically at parse time."""
    done = set()

    def walk(feature: Feature, stack: list[Feature]) -> None:
        if feature in stack:
            raise LanguageError(f"{stack[-1].where}: '{stack[-1].name}' is recursive: its body expands to "
                                f"'{feature.name}'")
        for used, *_ in used_in(language, feature) if feature not in done else ():  # it expands to the first overload
            if used.trees is not None:
                walk(used, [*stack, feature])
        done.add(feature)

    for feature in structural:
        walk(feature, [])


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
        elif len(children) == 1 and len(values) == 1 and stmt_feature.annotation("terminates") is None and not (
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
    non-@lvalue parameters."""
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
        parameter.takes == "code" and not parameter.has("parts") for parameter in feature.parameters)
    if any(parameter.has("parts") for parameter in feature.parameters):  # the node of each part can read them
        counts.update(2 * [n for n, parameter in enumerate(feature.parameters) if parameter.has("lvalue") or (
            keeps and parameter.takes == "value")])
    feature.repeated = []
    for index, parameter in enumerate(feature.parameters):
        kept = keeps and parameter.takes == "value" and parameter.guard is None and index not in feature.repeats
        again = counts[index] > 1 and (kept or parameter.has("lvalue"))
        must_use = not (parameter.has("self") or parameter.has("context")) and (
            parameter.takes in ("value", "Arguments", "TypeArguments") or parameter.kind in language.lowers)
        if must_use and counts[index] != 1 and not again:
            raise LanguageError(f"{where}: its body must use '{parameter.name}' once, and uses it {counts[index]} "
                                f"times")
        if again or (kept and not parameter.has("lvalue") and any(use[0] == index and use[3] for use in found)):
            feature.repeated.append(index)
    if (feature.trees is None and feature.steps is None
            and any(use[0] in feature.repeats and not use[1] for use in found)):
        raise LanguageError(f"{where}: its body uses a parameter that repeats where only one node can go")
    for index, _, assigned, _ in found:
        if assigned and feature.parameters[index].takes == "value" and not feature.parameters[index].has("lvalue"):
            raise LanguageError(f"{where}: its body assigns to '{feature.parameters[index].name}', so that "
                                f"parameter is @lvalue")


def declared_fields(language: Language, trees: list[list]) -> set[str]:
    """Literal `@declares Field` names declared inside a structural shorthand's body."""
    nodes = [(language.grammar.patterns[node[1]][0], node[4])
             for tree in trees for node in below(tree) if node[0] == NODE]
    return {child[2] for feature, children in nodes for index, child in zip(feature.order, children) if child[0] == LEAF
            and feature.parameters[index].has("declares") and feature.parameters[index].kind == "Field"}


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
            uses(language, each, False, assigned or parameter.has("lvalue"),
                 guarded or parameter.guard is not None, found)
    return found


def used_in(language: Language, feature: Feature) -> list[list[Feature]]:
    """The features that a shorthand's body can use: the overloads of each pattern in it."""
    return [language.grammar.patterns[node[1]] for tree in body_nodes(feature) for node in below(tree)
            if node[0] == NODE]


def loops(language: Language, feature: Feature, seen: set[Feature]) -> bool:
    """Whether a shorthand's body uses a core feature that has a loop, directly or through the bodies of the
    shorthands it uses."""
    seen.add(feature)
    return any(each.loops if each.tree is None and each.steps is None
               else each not in seen and loops(language, each, seen)
               for overloads in used_in(language, feature) for each in overloads)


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
        if core.feature.parameters[index].has("lvalue"):
            if not repeatable(checker.types, place := checker.place(value)):
                layout.check_assignable(checker, core.feature, place)
                core.values[index] = found_once(checker, place, temporaries)
        elif ((var := variable(value)) is None or checker.is_closure_mutated(var)) and not (
                constant(value) and not (value.type and checker.narrowing(value))):  # only a variable is narrowed
            if value.type is None:
                raise CheckError(value.word, "E0104", "can't infer which type this is")
            local = Local(core.feature.parameters[index].name, value.type, False, True)
            temporaries.append((local, value))
            core.values[index] = checker.added(checker.language.reads, [local], value.word)
    late = [index for index, value in enumerate(core.values)
            if isinstance(value, tuple) and core.feature.parameters[index].takes == "value"]
    expansion = Expansion(checker.expansions, core.feature, core.values, core.word, core.types)
    made = (expand_steps(checker, core, expansion) if core.feature.steps is not None
            else checker.node(core.feature.tree, expansion))
    for index in late:
        checker.late(core, index)
    if core.type and made.pending is not None:
        checker.infer(made, core.type)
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
    """Expands a multi-statement expression shorthand body into nested @synthesized(temporary) and
    @synthesized(sequence) nodes."""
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
            if constant(effect) or repeatable(checker.types, effect, False):  # it only reads, so there is nothing to do
                return run(position + 1)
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
    """Whether an expression is made of numbers, constants, and pure operators only, so that
    evaluating it again gives the same value and does nothing else."""
    if core.feature.kind != VALUE or core.feature.callable or core.feature.assigns or core.feature.effects:
        return False
    return all(isinstance(v, (Word, str)) or (isinstance(v, Local) and v.module is not None and v.immutable)
               or (isinstance(v, Core) and constant(v))
               or (isinstance(v, list) and all(isinstance(e, Core) and constant(e) for e in v))
               for v in core.values)


def found_once(checker: types.Checker, place: Core, temporaries: list) -> Core:
    """A place that is read and written, with the object and the index that it takes to find it in variables."""
    base, made = layout.projected(checker.types, place), Core(place.feature, [], place.word)
    made.become(place)
    made.values = [*place.values]
    for index in place.feature.order:
        value = place.values[index]
        if value is base and base is not None:
            made.values[index] = found_once(checker, value, temporaries)
        elif isinstance(value, Core) and value.type and not constant(value) and (
                (var := variable(value)) is None or checker.is_closure_mutated(var)):
            local = Local(place.feature.parameters[index].name, value.type, False, True)
            temporaries.append((local, value))
            made.values[index] = checker.added(checker.language.reads, [local], value.word)
    return made


def repeatable(types, core: Core, root: bool = True) -> bool:
    """Whether evaluating an expression twice is the same as evaluating it once: a variable, a
    field of one, a root property/index whose operands are repeatable or constant, or as the operand
    of one an operator that does nothing else."""
    if core.feature.annotation("coercion") is not None:
        return repeatable(types, core.values[0], False)
    feature = core.feature
    if feature.annotation("lvalue") is None and (root or feature.callable or feature.assigns or feature.effects):
        return False
    setter = feature.language.setters.get(feature.name)
    if not root and not (setter and setter.part and not types[core.type].heap) and any(
            p.takes == "Function" and not p.has("declares") for p in feature.parameters):
        return False
    return all(isinstance(value, Core) and (repeatable(types, value, False) or constant(value))
               for parameter, value in zip(core.feature.parameters, core.values) if parameter.takes == "value")


def expand_deferred(checker: types.Checker, core: Core) -> None:
    """Expands a shorthand whose expansion waited until its context inferred its type."""
    saved, checker.narrowed = checker.narrowed, core.narrowed
    try:
        made = expand(checker, core)
    finally:
        checker.narrowed = saved
    core.become(made)


def located(error: CheckError) -> list:
    """An error as the build reports it: its token in the declaration, its code and its message. An
    error at a name in a shorthand's body is reported where the program used the shorthand."""
    word, message = error.word, str(error)
    while word.expansion.feature is not None:
        message += f", in the body of '{word.expansion.feature.label}'"
        word = word.expansion.word
    return [word.token, error.code, message]


def peel_wrappers(language: Language, node: list) -> tuple[list[tuple], list]:
    """Peels same-kind core wrapper nodes (access, @inline, effects, contracts), preserving siblings."""
    wrappers, inner = [], node
    while inner[0] == NODE:
        feat = language.grammar.patterns[inner[1]][0]
        is_fn_wrap = (feat.contract or feat.bounds in ("min", "range") or feat.proven
                      or any(p.kind in language.effect_kinds for p in feat.parameters[:-1]))
        if feat.order and feat.parameters[feat.order[-1]].kind == feat.kind and feat.body is None and (
                len(feat.order) == 1 or is_fn_wrap):
            is_acc = any(feat.annotation(a) is not None for a in ACCESS)
            wrappers.append((inner[1], inner[2], inner[3], inner[4][:-1], is_acc, bool(is_fn_wrap)))
            inner = inner[4][-1]
            continue
        break
    return wrappers, inner


def subst_tree(language: Language, node: list, args: dict[int, list] | None, at: int = 0, first: int = 0,
               rename: dict[str, str] | None = None, as_field: bool = False) -> list:
    """Clones a tree; when `args` is given, substitutes PARAMETER nodes and renames literal fields."""
    if args is not None and node[0] == PARAMETER:
        return subst_tree(language, args[node[1]], None)
    if node[0] == LEAF:
        return [LEAF, at, rename.get(node[2], node[2]) if as_field else node[2]] if args is not None else list(node)
    if node[0] == MANY:
        return [MANY, [item for each in node[1] for item in (
            [subst_tree(language, e, None) for e in args[each[1]][1]]
            if args is not None and each[0] == PARAMETER and args[each[1]][0] == MANY
            else [subst_tree(language, each, one, at, first, rename, as_field) for one in slots(each, args)])]]
    if node[0] != NODE:
        return list(node)
    overloads, orders = language.grammar.patterns[node[1]], language.grammar.orders[node[1]]
    return [NODE, node[1], at if args is not None else node[2], first if args is not None else node[3],
            [subst_tree(language, c, args, at, first, rename, any(
                f.parameters[o[pos]].kind == "Field" for f, (o, _) in zip(overloads, orders) if o[pos] is not None))
             for pos, c in enumerate(node[4])]]


def slots(node: list, args: dict[int, list] | None) -> list[dict[int, list] | None]:
    """The arguments for each time that an item of a list in a body is there: once, or once for each item of the
    repeating parameters that it uses where only one node can go."""
    def used(each: list) -> set[int]:
        return ({each[1]} if each[0] == PARAMETER and args[each[1]][0] == MANY else
                set().union(*map(used, each[4])) if each[0] == NODE else set())

    repeats = used(node) if args is not None else ()
    return [{**args, **dict(zip(repeats, n))} for n in zip(*(args[i][1] for i in repeats))] if repeats else [args]


def expand_item(language: Language, node: list, owner: str | None) -> list[list]:
    """Expands a structural @reducible (with outer modifier wrappers preserved) into 1+ trees."""
    wrappers, inner = peel_wrappers(language, node)
    if inner[0] != NODE or (feat := language.grammar.patterns[inner[1]][0]).trees is None:
        return [node]
    args = dict(zip(feat.order, inner[4]))
    name_leaf = next((args[i] for i in feat.order if feat.parameters[i].kind == "Name" and args[i][0] == LEAF), None)
    at, first = name_leaf[1] if name_leaf else inner[2], wrappers[0][2] if wrappers else inner[3]
    rename = {name: f"{owner or '0'}.{name_leaf[2] if name_leaf else feat.name}.{name}" for name in feat.literal_fields}
    expanded = []
    for tree in feat.trees:
        made = subst_tree(language, tree, args, at, first, rename)
        made_wraps, made_inner = peel_wrappers(language, made)
        already = any(w[4] for w in made_wraps)
        is_field = (made_inner[0] == NODE and any(
            p.has("declares") and p.kind == "Field" for p in language.grammar.patterns[made_inner[1]][0].parameters))
        for w_pat, w_at, _, siblings, is_acc, fn_only in reversed(wrappers):
            if not (already and is_acc) and not (is_field and fn_only):
                cloned = [subst_tree(language, s, None) for s in siblings]
                made = [NODE, w_pat, w_at, first, [*cloned, made]]
        expanded.extend(expand_item(language, made, owner))
    return expanded


def expand_structural(language: Language, node: list, owner: str | None = None) -> list[list]:
    """Expands declaration/member structural shorthands across a parsed tree before member splitting."""
    items = expand_item(language, node, owner)
    for item in items:
        if item[0] != NODE:
            continue
        feat = language.grammar.patterns[item[1]][0]
        if not any(p.takes == "code" and not p.has("body") for p in feat.parameters):
            continue
        params = [(feat.parameters[index], child) for index, child in zip(feat.order, item[4])]
        next_owner = next((c[2] for p, c in params if p.has("declares") and p.kind == "TypeName"), owner)
        for pos, (p, child) in enumerate(params):
            if not p.has("body") and p.takes == "code":
                if child[0] == MANY and p.kind in language.structural:
                    child[1] = [out for each in child[1] for out in expand_structural(language, each, next_owner)]
                elif child[0] == NODE:
                    replaced = expand_structural(language, child, next_owner)
                    if len(replaced) == 1:
                        item[4][pos] = replaced[0]
    return items
