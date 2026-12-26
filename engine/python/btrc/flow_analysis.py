"""Flow analysis: what the code that runs before a piece of code tells the type checker about it.

A test can narrow a variable (@narrows): where `next != null` is true, `next` has a value, and a
read of it goes inside the @coercion(narrowed) feature that takes its type. The features say where
a test is true. Code under @whenTrue runs only where the named expression is true, and code under
@whenFalse only where it is false. `@logic` (`conjunction`, `disjunction`, `negation`) says what a
feature that is true or false tells about its own parameters. After a feature with such code, a variable is
narrowed if it is at the end of every path through the feature that goes on: after
`if (next == null) { return; }`, `next` has a value.

So can a test of a field that can't change (fields.py) and that is read through a variable: `row.next` has a value after
`if (row.next != null)`, whatever the program calls. Where this says variable, it means such a field too.

A variable stays narrowed until it is assigned, and so does a field that is read through it. A loop can
run its code again, so a variable that the loop assigns anywhere isn't narrowed in it, and nothing that
the loop narrows is narrowed after it.
"""

from collections.abc import Callable, Iterable

from .fields import fixed_fields
from .inference import Core
from .loader import TYPE, VALUE
from .members import Members
from .parser import LEAF, MANY, NODE, PARAMETER
from .reader import LENGTH, Parameter
from .symbol_table import CheckError, Expansion, Local, Word, resolved
from .type_names import constant


class Flow(Members):
    """The part of the type checker that follows what tests tell. types.py has the rest."""
    narrowed: frozenset = frozenset()  # the variables that are narrowed where the checker is
    unwraps = False  # whether the declaration has read a narrowed variable so far

    def tested(self, core) -> Local | tuple | None:
        """What a test of an expression tells about: the variable that it reads, or the field that can't change, as what
        it is read through and its name."""
        if (local := variable(core)) is not None or not isinstance(core, Core) or not core.values:
            return local
        if core.feature.cast or core.feature in self.language.narrowed:
            return self.tested(core.values[0])
        name, object = member(core, "Field"), core.values[0]
        if name is None or not isinstance(object, Core) or object.type is None:
            return None
        kind, base = self.types[object.type], self.tested(object)
        if base is None or isinstance(base, Local) and base.by_ref or (
                name not in fixed_fields(self.types, kind)) or not (kind.heap or kind.shape.get("immutable")):
            return None
        return base, name

    def is_closure_mutated(self, local: Local) -> bool:
        """Whether a closure assigns a variable, so a test of it can stop holding at any call. Only checked code
        tells what closures assign: jobs.py checks a declaration again if a variable that it relied on is one."""
        self.relied[local.token] = local.text
        return local.token in self.mutated

    def in_closures(self, node: list) -> set[tuple[str, int]]:
        """The names that closures in code assign and don't declare, each with where its closure begins: the variable is
        the last one of that name before it. This is for code with an error, which isn't checked to its end."""
        found = set().union(*map(self.in_closures, node[1] if node[0] == MANY else node[4] if node[0] == NODE else ()))
        if node[0] == NODE and self.language.grammar.patterns[node[1]][0].callable in ("expression", "statements"):
            self.assigned(node, self.root_exp, False, names := set())
            self.assigned(node, self.root_exp, False, own := set(), "declares")
            found |= {(name, node[3]) for name in names - own}
        return found

    def facts(self, core, truth: bool, null: bool = False) -> frozenset:
        """The variables that are narrowed where an expression is true, or where it is false, or those that are null."""
        if not isinstance(core, Core):
            return frozenset()
        feature = core.feature
        if feature.logic == "negation":
            return self.facts(core.values[0], not truth, null)
        if feature.logic == ("conjunction" if truth else "disjunction"):
            return frozenset().union(*(self.facts(value, truth, null) for value in core.values))
        narrows = feature.annotation("narrows")
        if truth is not null and narrows is not None:
            names = [parameter.name for parameter in feature.parameters]
            loc = self.tested(core.values[names.index(str(narrows.values[0]))])
            if loc is not None and not self.is_closure_mutated(root(loc)):
                return frozenset([loc])
        return frozenset()

    def guarded(self, facts: frozenset, child: list, expansion: Expansion) -> tuple:
        """Checks code or an expression that runs only where a test has narrowed some variables.
        Returns it, and the variables that are narrowed at its end."""
        before = self.narrowed
        self.narrowed = before | facts
        made = self.checked(child, expansion)
        after, self.narrowed = self.narrowed, before
        return made, after

    def join(self, condition, sides: dict[bool, frozenset | None]) -> None:
        """After a feature with code under @whenTrue or @whenFalse: a variable is narrowed if it is at
        the end of each path that goes on. `sides` has, for the code that runs where the
        condition is true and for the code that runs where it is false, the variables narrowed at
        its end, or None if nothing runs after it. A side with no code goes on from the condition."""
        for truth in (True, False):
            sides.setdefault(truth, self.narrowed | self.facts(condition, truth))
        self.narrowed = meet(sides.values(), self.narrowed)

    def narrow(self, core):
        """A read of a narrowed variable, inside the @coercion(narrowed) feature that takes its type."""
        if isinstance(core, Core) and core.feature not in self.language.narrowed and self.tested(core) in self.narrowed:
            self.unwraps = True
            return self.narrowing(core) or core
        return core

    def place(self, core: Core) -> Core:
        """The variable itself, where an expression reads it narrowed."""
        return core.values[0] if core.feature in self.language.narrowed else core

    def store(self, local: Local, value) -> None:
        """A variable that gets a new value isn't narrowed any more. It is narrowed from here if
        the value is a narrowed variable, or one of the narrowed type, which a @coercion feature
        made the variable's type from: after `next = Track()`, `next` has a value."""
        made = self.narrowing(value) if isinstance(value, Core) and value.feature in self.language.implicit else None
        has_value = not local.weak and not self.is_closure_mutated(local) and (
            self.tested(value) in self.narrowed or made is not None and made.type == value.values[0].type)
        self.narrowed = frozenset(each for each in self.narrowed if root(each) is not local) | (
            {local} if has_value else frozenset())

    def unassigned(self, locals: frozenset, node: list, expansion: Expansion) -> frozenset:
        """Those of some variables that a piece of code doesn't assign."""
        names: set[str] = set()
        self.assigned(node, expansion, False, names)
        return frozenset(local for local in locals if root(local).text not in names)

    def assigned(self, node: list, expansion: Expansion, inside: bool, names: set[str], role: str = "lvalue") -> None:
        """The names of the variables that code may assign, which are those that it writes for an @lvalue
        parameter, or another `role`. A new value for a field of one or an element of one isn't a new value for the
        variable. `inside` is whether the node is what the code has for such a parameter."""
        if node[0] == NODE:
            feature = self.language.grammar.patterns[node[1]][0]
            for index, child in zip(feature.order, node[4]):
                parameter = feature.parameters[index]
                here = parameter.has(role) or inside and parameter.takes == "Variable"
                self.assigned(child, expansion, here, names, role)
        elif node[0] == MANY:
            for each in node[1]:
                self.assigned(each, expansion, inside, names, role)
        elif node[0] == LEAF and inside:
            names.add(node[2])
        elif node[0] == PARAMETER:  # in a shorthand's body: what the program wrote for the parameter
            argument = expansion.arguments[node[1]]
            if isinstance(argument, tuple):
                self.assigned(*argument, inside, names, role)
            elif isinstance(argument, Word):
                names.update([argument.text] if inside else [])
            else:  # checked already
                itself = {variable(argument, True)} if inside else set()
                names.update(each.text for each in reassigned(argument) | itself - {None})

    def fresh(self, argument, narrowed: frozenset) -> None:
        """Reports an expression that reads a variable as narrowed where the variable isn't
        narrowed any more. The expression was checked where the program wrote it, and a
        shorthand's body can run it after an assignment to the variable. `narrowed` are the
        variables that are narrowed where the expression runs. A test inside it narrows more
        for the parts of it that run only where the test is true, or only where it is false."""
        for core in argument if isinstance(argument, list) else [argument]:
            if not isinstance(core, Core) or not core.values:
                continue
            feature = core.feature
            local = self.tested(core.values[0]) if feature in self.language.narrowed else None
            # Only variables in scope here can be assigned by the shorthand. Locals inside its argument
            # were checked with the control flow of that argument, including tests that return early.
            if local is not None and local not in narrowed and any(
                    root(local) in scope.values() for scope in self.table.scopes):
                raise CheckError(core.word, "E0120", f"'{root(local).text}' is assigned before this runs, so it can't "
                                                     f"be read as checked here")
            for parameter, value in zip(feature.parameters, core.values):
                self.fresh(value, narrowed if parameter.guard is None else narrowed | self.facts(
                    core.values[feature.order[feature.condition]], parameter.guard))

    def fits_any(self, overloads: list, orders: list, other: list, word: Word, pattern: int, setter: bool) -> bool:
        """Whether any setter, operator overload, or feature overload fits `other` without committing."""
        if setter or pattern in self.language.pattern_operators:
            try:
                if (self.setter_call(overloads[0], other, word, False) if setter
                        else self.operator_call(pattern, overloads[0], other, word, False)) is not None:
                    return True
            except CheckError:
                if setter:
                    return False
        return any(isinstance(core, Core) for feature, order in zip(overloads, orders)
                   for core in self.fit(feature, order, other, word, []))

    def commit_code(self, core: Core, index: int, parameter, value: tuple, sides: dict) -> None:
        """Checks one code or late-expression child inside commit(), handling scopes and loops."""
        feature = core.feature
        self.in_body = self.in_body or parameter.has("body")
        if parameter.has("body") and feature.annotation("entry") is not None and self.result is None:
            rt = next((core.resolve(p.of)[1] for p in feature.parameters if p.kind == "Type" and p.of), None)
            if rt is not None and rt in self.types and not self.types[rt].void:
                self.result, self.declared = rt, Word(feature.label, core.word.token, core.word.expansion)
        if parameter.has("scope"):
            self.table.open()
        self.loops += parameter.has("loop")
        facts = frozenset() if parameter.guard is None else self.facts(
            core.values[feature.order[feature.condition]], parameter.guard)
        core.values[index], after = self.guarded(facts, *value)
        if parameter.has("loop"):
            self.loops -= 1
        elif parameter.guard is None:
            self.narrowed = after
        else:
            sides[parameter.guard] = None if ends(core.values[index], "any") else after
        if parameter.has("scope"):
            self.table.close()
        if parameter.takes == "value":
            self.late(core, index)

    def commit_matches(self, core: Core, index: int, value: tuple) -> None:
        """Checks @matches branch arms against the enclosing scrutinee and joins narrowing."""
        child, expansion = resolved(*value)
        before, items = self.narrowed, child[1] if child[0] == MANY else [child]
        if core.feature.scrutinee is None and index != core.feature.order[0]:
            core.values[index] = [self.label(core.values[core.feature.order[0]], each, expansion) for each in items]
            return
        made, afters = self.arms(items, expansion, before, "loop")
        afters = [self.unassigned(before, each, expansion) if escapes(arm, continues=False) else after
                  for each, arm, after in zip(items, made, afters)]
        core.values[index] = made if child[0] == MANY else made[0]
        self.narrowed = meet(afters, before)

    def label(self, first: Core, node: list, expansion: Expansion) -> Core:
        """Checks a further label of a branch. It declares the variables that the first one does, and gets those."""
        scopes, type = self.table.scopes, self.types[self.matched].word
        shared, scopes[-1] = scopes[-1], {}
        made = self.node(node, expansion)
        own, scopes[-1] = scopes[-1], shared
        for lacking, names in ((made, shared.keys() - own.keys()), (first, own.keys() - shared.keys())):
            if names:
                raise CheckError(lacking.word, "E0135", f"'{type}.{member(lacking)}' has no '{min(names)[0]}' here, "
                                                        f"and a variable of a case is in each of its values")
        for name, local in own.items():
            if local.type != shared[name].type:
                one, other = map(self.language.spell, (shared[name].type, local.type))
                raise CheckError(made.word, "E0135", f"'{name[0]}' is {one} in '{type}.{member(first)}' and {other} in "
                                                     f"'{type}.{member(made)}', and a variable has one type")
        same = {id(local): shared[name] for name, local in own.items()}
        for each in every(made):
            each.values[:] = [same.get(id(value), value) for value in each.values]
        return made

    def arms(self, items: list, expansion: Expansion, before: frozenset, leaves: str) -> tuple[list[Core], list]:
        """Checks arms of which one runs, and the variables narrowed after each, or None if it `leaves`."""
        made, afters = [], []
        for each in items:
            self.narrowed = before
            made.append(self.node(each, expansion))
            afters.append(None if ends(made[-1], leaves) else self.narrowed)
        return made, afters

    def commit_handles(self, core: Core) -> None:
        """Checks @handles guarded body, handler clauses, and optional cleanup with sound narrowing."""
        _, g_idx, h_idx, c_idx = core.feature.handles
        before = self.narrowed
        g_raw, h_raw, c_raw = core.values[g_idx], core.values[h_idx], core.values[c_idx]
        catch_entry = self.unassigned(before, *g_raw)
        core.values[g_idx] = self.checked(*g_raw)
        after = None if ends(core.values[g_idx], "any") else self.narrowed
        h_items, h_exp = ((h_raw[0][1] if h_raw[0][0] == MANY else [h_raw[0]], h_raw[1])
                          if isinstance(h_raw, tuple) else ([], None))
        made_h, afters = self.arms(h_items, h_exp, catch_entry, "any")
        core.values[h_idx] = made_h if not isinstance(h_raw, tuple) or h_raw[0][0] == MANY else made_h[0]
        if isinstance(c_raw, tuple) and (c_raw[0][0] != MANY or c_raw[0][1]):
            clean_entry = catch_entry
            for each in h_items:
                clean_entry = self.unassigned(clean_entry, each, h_exp)
            self.narrowed = clean_entry
            core.values[c_idx] = self.checked(*c_raw)
        else:
            core.values[c_idx] = []
            self.narrowed = meet([after, *afters], before)

    def words(self, takes: str, child: list, expansion: Expansion) -> Word | list[Word]:
        """The type or the name that the program wrote for a parameter, as a word, or each of several."""
        if child[0] == MANY:
            found = [self.words(takes, each, expansion) for each in child[1]]
            return [word for each in found for word in (each if isinstance(each, list) else [each])]
        if takes == TYPE or (takes == "TypeArguments" and child[0] != PARAMETER):
            return self.written(child, expansion)
        if child[0] == NODE:
            return self.length_of(Word(constant(self.language, child, self.length, expansion), child[2], expansion))
        return expansion.arguments[child[1]] if child[0] == PARAMETER else Word(child[2], child[1], expansion)

    def checked(self, child: list, expansion: Expansion) -> Core | list[Core]:
        """Checks what the program wrote for a parameter: one node, or each of several. Where a
        shorthand's body uses a parameter of its own that repeats, the program's nodes replace it."""
        found = []
        for each in child[1] if child[0] == MANY else [child]:
            made = self.node(each, expansion)
            if isinstance(made, Core):
                made.raw = each, expansion
            if each is child:
                return made
            found += made if isinstance(made, list) else [made]
        return found

    def added(self, feature, values: list, word: Word, **types: str) -> Core:
        """A node of a feature that no program writes, which the checker adds itself."""
        made = Core(feature, values, word)
        made.types.update(types)
        made = self.fitted(made, None)
        if isinstance(made, CheckError):
            raise made
        return self.commit(made)

    def late(self, core: Core, index: int) -> None:
        """Checks an expression that followed code, now that the code is checked. If the overload's
        own type depended on it, that is inferred too."""
        deferred = []
        self.expressions(core, index, deferred)
        self.compatible(core, deferred)
        known, type = core.resolve(core.feature.result)
        if core.pending is not None and known:
            core.type, core.pending = type, None
        core.deferred += deferred
        self.convert(core)
        self.propagate(core)

    def expressions(self, core: Core, index: int, deferred: list, retry: list | None = None) -> None:
        """Checks the expressions that the program wrote for one parameter: each can have the type
        the parameter expects, and can be assigned to if the parameter is @lvalue. A core
        feature assigns to the variable itself, whether a test has narrowed it or not."""
        parameter, value = core.feature.parameters[index], core.values[index]
        values = places = value if isinstance(value, list) else [value]
        if self.unwraps and parameter.has("lvalue"):  # a narrowed read is assigned to as the variable it reads
            places = [self.place(each) for each in values]
            if core.feature.body is None:
                values, core.values[index] = places, places if isinstance(value, list) else places[0]
        pack = core.packs.get(parameter.kind)
        for pos, (each, place) in enumerate(zip(values, places)):
            if each.feature.named_argument:
                raise CheckError(each.word, "E0103", "named arguments are only for function calls")
            if parameter.has("lvalue"):
                self.layout.check_assignable(self, core.feature, place)
            self.expect(core, pack[pos] if pack is not None else parameter.kind, each, deferred,
                        parameter.has("lvalue"), retry)

    def unchecked(self, overloads: list, orders: list, given: list, word: Word, pattern: int = -1,
                  setter: bool = False) -> None:
        """Where no overload fits a node: reports the first of its expressions that isn't narrowed
        and has to be for an overload to fit. The message is the @compileError of the @coercion(narrowed)
        feature that would narrow it: its first one for a variable, which a test can narrow, and
        its last one for any other expression."""
        rows = [list(value) if isinstance(value, list) else [value] for value in given]
        for row in reversed(rows[setter:]):  # from the last, so the one that lets an overload fit is needed first
            for index in reversed(range(len(row))):
                each = row[index]
                target = each.values[1] if isinstance(each, Core) and each.feature.named_argument else each
                made = self.narrowing(target) if isinstance(target, Core) and target.type else None
                if made is not None and made.feature.annotation("compileError") is not None:
                    row[index] = Core(each.feature, [each.values[0], made], each.word) if target is not each else made
                    other = [one if isinstance(value, list) else one[0] for one, value in zip(rows, given)]
                    if self.fits_any(overloads, orders, other, word, pattern, setter):
                        raise CheckError(target.word, "E0119", made.feature.annotation("compileError").texts()[
                            0 if variable(target) else -1])

    def filter_overloads(self, over: list, pattern: int, given: list) -> tuple:
        """Partitions overloads into fast-matching and generic-head-mismatched groups. A name is a variable or a
        function, or else the length that a type parameter stands for."""
        if over and over[0][0] is self.language.reads:
            named = isinstance(given[0], Word) and self.types.get(self.table.type_names.get(given[0].text))
            used = [each for each in over if all(one.takes != "TypeName" for one in each[0].parameters)]
            return (used, over) if named and LENGTH in named.categories else (used,)
        if not (heads := self.language.pattern_heads[pattern]) or len(over) != len(heads):
            return (over,)
        others = [any(isinstance(g := given[p], Core) and (
            not g.type.startswith(pf) if g.type else g.category is not None and g.category not in cats)
            for p, pf, cats in h) for h in heads]
        fast, rest = ([each for each, other in zip(over, others) if other is late] for late in (False, True))
        return (fast, rest) if fast and rest else (over,)


def meet(afters: Iterable[frozenset | None], before: frozenset) -> frozenset:
    """The variables that are narrowed after each of some paths. One that is None never gets there."""
    reached = [each for each in afters if each is not None]
    return frozenset.intersection(*reached) if reached else before


def root(place: Local | tuple) -> Local:
    """The variable that a field is read through, or the variable itself."""
    return place if isinstance(place, Local) else root(place[0])


def variable(core, include_weak: bool = False) -> Local | None:
    """The variable that an expression reads, if reading it is all the expression does."""
    if (isinstance(core, Core) and len(core.values) == 1 and type(core.values[0]) is Local
            and core.feature.annotation("lvalue") is not None and (include_weak or not core.values[0].weak)):
        return core.values[0]
    return None


def marked(node: Core, mark: str, takes: str = ""):
    """What a node has for its first parameter with an annotation."""
    return next((value for parameter, value in zip(node.feature.parameters, node.values)
                 if parameter.has(mark) and parameter.takes == (takes or parameter.takes)), None)


def member(node: Core, takes: str = "") -> str | None:
    """The member that a node names. A list of field names does not identify a single field."""
    found = marked(node, "memberOf", takes)
    if isinstance(found, dict):
        return found["name"].rpartition(".")[2]
    return found.text if isinstance(found, Word) else None


def steps(node: Core) -> list:
    """The statements inside a node, such as those of an arm of a switch."""
    return next((value for parameter, value in zip(node.feature.parameters, node.values)
                 if parameter.takes == "code" and not (parameter.has("binds") or parameter.has("matches"))), [])


def declared(node: Core) -> list[Local]:
    """The variables that a node declares."""
    return [value for parameter, value in zip(node.feature.parameters, node.values)
            if parameter.has("declares") and isinstance(value, Local)]


def given(function: Core) -> list[Local]:
    """The variables for what a function is given."""
    found = []
    for parameter, value in zip(function.feature.parameters, function.values):
        for each in value if isinstance(value, list) else [value]:
            if parameter.takes != "code" or parameter.has("body") or not isinstance(each, Core):
                continue
            while not declared(each) and each.values and isinstance(each.values[-1], Core):  # after an annotation
                each = each.values[-1]
            found += declared(each)
    return found


def every(code, closures: bool = True) -> list[Core]:
    """Each node of some checked code, and every node inside it, with those of the `closures` in it or without."""
    found, left = [], [code]
    while left:
        each = left.pop()
        if isinstance(each, list):
            left += each[::-1]
        elif isinstance(each, Core) and each.values is not None and (
                closures or each.feature.callable != "statements"):
            found.append(each)
            left += each.values[::-1]
    return found


def reassigned(code: Core | list) -> set[Local]:
    """The variables that some code gives a new value."""
    places = [value if isinstance(value, Local) else variable(value, True) for node in every(code)
              for parameter, value in zip(node.feature.parameters, node.values) if parameter.has("lvalue")]
    return {*places} - {None}


def outermost(word: Word) -> Word:
    """The word of the program's own code that a word in the bodies of shorthands is there for."""
    while word.expansion.feature is not None:
        word = word.expansion.word
    return word


def origin(word: Word) -> int:
    """Source token index in the program file, unwinding any shorthand expansions."""
    return outermost(word).token


def in_order(node: Core) -> list[tuple[Parameter, Core]]:
    """The expressions of a node in the order that they run in, each with the parameter that it is for. They run as they
    are written, which named arguments and a feature like `a > b`, for `b < a`, can change, and what a call leaves out
    comes last."""
    return sorted(operands(node), key=lambda each: (each[1].feature.default_argument, origin(each[1].word)))


def operands(node: Core) -> list[tuple[Parameter, Core]]:
    """The expressions of a node, in the order of its parameters."""
    return [(parameter, each) for parameter, value in zip(node.feature.parameters, node.values)
            if parameter.takes in ("value", "Arguments")
            for each in (value if isinstance(value, list) else [value]) if isinstance(each, Core)]


def within(core: Core, wanted: Callable[[Parameter], bool]) -> Core | None:
    """The node that this node is, or wraps, which has a parameter that `wanted` holds for."""
    if core.values is None or core.feature.kind == VALUE:
        return None
    if any(wanted(parameter) for parameter in core.feature.parameters):
        return core
    for value in core.values:
        for each in value if isinstance(value, list) else [value]:
            found = isinstance(each, Core) and within(each, wanted)
            if found:
                return found
    return None


def escapes(code: Core | list, breaks: bool = True, continues: bool = True) -> bool:
    """Whether `code` has an uncaptured @exits targeting outside `code` (`breaks` or `continues`)."""
    for item in code if isinstance(code, list) else [code]:
        if not isinstance(item, Core) or item.values is None:
            continue
        if (lv := item.feature.annotation("exits")) and (continues if "loop" in lv.words() else breaks):
            return True
        for param, val in zip(item.feature.parameters, item.values):
            if not param.has("loop") and isinstance(val, (Core, list)) and escapes(
                    val, breaks and item.feature.scrutinee is None, continues):
                return True
    return False


def always(condition: Core, truth: bool) -> bool:
    """Whether a condition is `truth` each time, because it's written so: as `true`, or as `a && b` of two such."""
    logic = condition.feature.logic
    if logic == "negation":
        return always(condition.values[0], not truth)
    met = (always(each, truth) for each in condition.values if logic)
    return all(met) if logic == ("conjunction" if truth else "disjunction") else any(met)


def loop_test(loop: Core) -> Core:
    """The condition of a loop."""
    return next(value for parameter, value in operands(loop) if parameter.takes == "value" and parameter.guard is None)


def ends(code: Core | list, leaves: str = "") -> bool:
    """Whether no code runs after this code: `""` means leaves the function, `"loop"` means
    leaves the function or enclosing loop, and `"any"` includes leaving an enclosing branch. Nothing runs after a
    loop whose condition always holds and that has no `break`."""
    if isinstance(code, list):
        return any(ends(each, leaves) for each in code)
    if leaves and (lv := code.feature.annotation("exits")) is not None and (leaves == "any" or "loop" in lv.words()):
        return True
    if code.feature.handles is not None:
        _, g_idx, h_idx, c_idx = code.feature.handles
        cleanup = code.values[c_idx]
        if cleanup and ends(cleanup, leaves):
            return True
        if leaves != "any" and escapes(cleanup or [], True, leaves == ""):
            return False
        return ends(code.values[g_idx], leaves) and all(ends(h, leaves) for h in code.values[h_idx])
    if code.feature.loops:
        return always(loop_test(code), True) and not escapes(marked(code, "loop"), continues=False)
    annotation = code.feature.annotation("terminates")
    if annotation is None:
        return False
    parameters = [parameter.name for parameter in code.feature.parameters]
    if "all" in annotation.named:
        items = code.values[parameters.index(str(annotation.named["all"]))]
        inner = "loop" if leaves == "any" else leaves
        return bool(items) and all(ends(item, inner) for item in items)
    return all(ends(code.values[parameters.index(name)], leaves) for name in annotation.values)


def returns(core: Core) -> bool:
    """Whether a node always leaves the function, and not with an error."""
    feature, left = core.feature, core.feature.annotation("terminates")
    return left is not None and not (left.values or left.named or feature.language.error_effect in feature.effects)


def catches_all(node: Core) -> bool:
    """Whether the handlers of a node catch every error."""
    effect, _, handlers, _ = node.feature.handles
    return effect == node.feature.language.error_effect and any(
        each.resolve(parameter.of)[1] == parameter.subtype
        for each in node.values[handlers] for parameter in each.feature.parameters if parameter.subtype is not None)
