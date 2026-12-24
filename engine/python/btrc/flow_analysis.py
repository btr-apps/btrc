"""Flow analysis: what the code that runs before a piece of code tells the type checker about it.

A test can narrow a variable (@narrows): where `next != null` is true, `next` has a value, and a
read of it goes inside the @coercion(narrowed) feature that takes its type. The features say where
a test is true. Code under @whenTrue runs only where the named expression is true, and code under
@whenFalse only where it is false. `@logic` (`conjunction`, `disjunction`, `negation`) says what a
feature that is true or false tells about its own parameters. After a feature with such code, a variable is
narrowed if it is at the end of every path through the feature that goes on: after
`if (next == null) { return; }`, `next` has a value.

A variable stays narrowed until it is assigned. A loop can run its code again, so a variable that
the loop assigns anywhere isn't narrowed in it, and nothing that the loop narrows is narrowed
after it.
"""

from collections.abc import Iterable

from . import layout
from .inference import Core
from .loader import TYPE
from .members import Members
from .parser import LEAF, MANY, NODE, PARAMETER
from .reader import Parameter
from .symbol_table import CheckError, Expansion, Local, Word


class Flow(Members):
    """The part of the type checker that follows what tests tell. types.py has the rest."""
    narrowed: frozenset = frozenset()  # the variables that are narrowed where the checker is
    unwraps = False  # whether the declaration has read a narrowed variable so far
    root_tree = None  # whole declaration syntax tree for closure-mutation analysis
    closure_mutated_tokens: frozenset[int] | None = None

    def is_closure_mutated(self, local: Local) -> bool:
        """Whether `local` is directly assigned inside an inner closure (never safe to narrow)."""
        if local.immutable or local.token < 0:
            return False
        if self.closure_mutated_tokens is None:
            mutated: set[int] = set()
            if self.root_tree is not None:
                self.scan_closure_mutations(self.root_tree, 0, [{}], mutated)
            self.closure_mutated_tokens = frozenset(mutated)
        return local.token in self.closure_mutated_tokens

    def assigned_var_name(self, node: list) -> str | None:
        """Direct variable name targeted by an `@lvalue` parse node, unwrapping single-operand grouping."""
        while node[0] == NODE:
            feat = self.language.grammar.patterns[node[1]][0]
            if feat is self.language.reads and len(node[4]) == 1 and node[4][0][0] == LEAF:
                return node[4][0][2]
            if len(feat.parameters) == 1 and feat.parameters[0].takes == "value" and len(node[4]) == 1:
                node = node[4][0]
                continue
            if feat.annotation("lvalue") is not None and any(
                    p.has("memberOf") and p.takes == "Field" for p in feat.parameters) and node[4]:
                node = node[4][0]
                continue
            return None
        return None

    def scan_closure_mutations(self, node: list, depth: int, scopes: list[dict], mutated: set[int]) -> None:
        """Scope-aware scan recording declaration tokens assigned from a deeper closure nesting level."""
        if node[0] == MANY:
            for each in node[1]:
                self.scan_closure_mutations(each, depth, scopes, mutated)
            return
        if node[0] != NODE:
            return
        feat = self.language.grammar.patterns[node[1]][0]
        is_lam = (node[1] in self.language.lambda_patterns
                  or feat.callable in ("expression", "statements"))
        new_depth = depth + (1 if is_lam else 0)
        pushed = is_lam or feat.scoped or feat.loops or "Function" in feat.declares
        if pushed:
            scopes.append({})
        pending: list[tuple[str, int]] = []
        for index, child in zip(feat.order, node[4]):
            param = feat.parameters[index]
            if param.has("declares") and param.takes == "Variable" and child[0] == LEAF:
                pending.append((child[2], child[1]))
                continue
            if param.has("binds"):
                bscope = [{}]
                self.scan_closure_mutations(child, new_depth, bscope, mutated)
                pending.extend((n, tok) for n, (_, tok) in bscope[0].items())
                continue
            if pending and param.takes == "code":
                for n, tok in pending:
                    scopes[-1][n] = (new_depth, tok)
                pending.clear()
            if param.has("lvalue") and (name := self.assigned_var_name(child)) is not None:
                found = next((s[name] for s in reversed(scopes) if name in s), None)
                if found is not None and new_depth > found[0]:
                    mutated.add(found[1])
            inner_scope = param.has("scope") or param.has("body")
            if inner_scope:
                scopes.append({})
            self.scan_closure_mutations(child, new_depth, scopes, mutated)
            if inner_scope:
                scopes.pop()
        for n, tok in pending:
            scopes[-1][n] = (new_depth, tok)
        if pushed:
            scopes.pop()

    def facts(self, core, truth: bool) -> frozenset:
        """The variables that are narrowed where an expression is true, or where it is false."""
        if not isinstance(core, Core):
            return frozenset()
        feature = core.feature
        if feature.logic == "negation":
            return self.facts(core.values[0], not truth)
        if feature.logic == ("conjunction" if truth else "disjunction"):
            return frozenset().union(*(self.facts(value, truth) for value in core.values))
        narrows = feature.annotation("narrows")
        if truth and narrows is not None:
            names = [parameter.name for parameter in feature.parameters]
            loc = variable(core.values[names.index(str(narrows.values[0]))])
            if loc is not None and not self.is_closure_mutated(loc):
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
        if variable(core) in self.narrowed:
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
        if (not local.weak and not self.is_closure_mutated(local)
                and (variable(value) in self.narrowed or (made is not None and made.type == value.values[0].type))):
            self.narrowed |= {local}
        elif local in self.narrowed:
            self.narrowed -= {local}

    def unassigned(self, locals: frozenset, node: list, expansion: Expansion) -> frozenset:
        """Those of some variables that a piece of code doesn't assign."""
        names: set[str] = set()
        self.assigned(node, expansion, False, names)
        return frozenset(local for local in locals if local.text not in names)

    def assigned(self, node: list, expansion: Expansion, inside: bool, names: set[str]) -> None:
        """The names of the variables that code may assign: every name in what it writes for an
        @lvalue parameter. `inside` is whether the node is in one."""
        if node[0] == NODE:
            feature = self.language.grammar.patterns[node[1]][0]
            for index, child in zip(feature.order, node[4]):
                self.assigned(child, expansion, inside or feature.parameters[index].has("lvalue"), names)
        elif node[0] == MANY:
            for each in node[1]:
                self.assigned(each, expansion, inside, names)
        elif node[0] == LEAF and inside:
            names.add(node[2])
        elif node[0] == PARAMETER:  # in a shorthand's body: what the program wrote for the parameter
            argument = expansion.arguments[node[1]]
            if isinstance(argument, tuple):
                self.assigned(*argument, inside, names)
            elif isinstance(argument, Word):
                names.update([argument.text] if inside else [])
            else:  # checked already
                for each in every(argument):
                    targets = [value for parameter, value in zip(each.feature.parameters, each.values)
                               if inside or parameter.has("lvalue")]
                    names.update(value.text for target in targets for inner in every(target)
                                 for value in inner.values if type(value) is Local)

    def fresh(self, argument, narrowed: frozenset) -> None:
        """Reports an expression that reads a variable as narrowed where the variable isn't
        narrowed any more. The expression was checked where the program wrote it, and a
        shorthand's body can run it after an assignment to the variable. `narrowed` are the
        variables that are narrowed where the expression runs. A test inside it narrows more
        for the parts of it that run only where the test is true, or only where it is false."""
        for core in argument if isinstance(argument, list) else [argument]:
            if not isinstance(core, Core) or core.values is None:
                continue
            feature = core.feature
            local = variable(core.values[0]) if feature in self.language.narrowed else None
            if local is not None and local not in narrowed:
                raise CheckError(core.word, "E0120", f"'{local.text}' is assigned before this runs, so it can't be "
                                                     f"read as checked here")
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
        child, expansion = value
        before, items = self.narrowed, child[1] if child[0] == MANY else [child]
        made, afters = self.arms(items, expansion, before, "loop")
        afters = [self.unassigned(before, each, expansion) if has_break(arm) else after
                  for each, arm, after in zip(items, made, afters)]
        core.values[index] = made if child[0] == MANY else made[0]
        self.narrowed = meet(afters, before)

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
        return expansion.arguments[child[1]] if child[0] == PARAMETER else Word(child[2], child[1], expansion)

    def checked(self, child: list, expansion: Expansion) -> Core | list[Core]:
        """Checks what the program wrote for a parameter: one node, or each of several. Where a
        shorthand's body uses a parameter of its own that repeats, the program's nodes replace it."""
        if child[0] != MANY:
            return self.node(child, expansion)
        found = []
        for each in child[1]:
            made = self.node(each, expansion)
            found += made if isinstance(made, list) else [made]
        return found

    def added(self, feature, values: list, word: Word) -> Core:
        """A node of a feature that no program writes, which the checker adds itself."""
        made = self.fitted(Core(feature, values, word), None)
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
                self.assignable(core.feature, place)
            self.expect(core, pack[pos] if pack is not None else parameter.kind, each, deferred,
                        parameter.has("lvalue"), retry)

    def unchecked(self, overloads: list, orders: list, given: list, word: Word, pattern: int = -1,
                  setter: bool = False) -> None:
        """Where no overload fits a node: reports the first of its expressions that isn't narrowed
        and has to be for an overload to fit. The message is the @compileError of the @coercion(narrowed)
        feature that would narrow it: its first one for a variable, which a test can narrow, and
        its last one for any other expression."""
        rows = [list(value) if isinstance(value, list) else [value] for value in given]
        for row in reversed(rows):  # from the last one, so that the one which makes an overload fit is the first needed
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
        """Partitions overloads into fast-matching and generic-head-mismatched groups."""
        heads = self.language.pattern_heads[pattern]
        if not heads or len(over) != len(heads):
            return (over,)
        fast, rest = [], []
        for item, h in zip(over, heads):
            ok = True
            for p, pf, cats in h:
                g = given[p]
                if isinstance(g, Core) and ((g.type and not g.type.startswith(pf)) or (
                        g.type is None and g.category is not None and g.category not in cats)):
                    ok = False
                    break
            (fast if ok else rest).append(item)
        return (fast, rest) if fast and rest else (over,)


def meet(afters: Iterable[frozenset | None], before: frozenset) -> frozenset:
    """The variables that are narrowed after each of some paths. One that is None never gets there."""
    reached = [each for each in afters if each is not None]
    return frozenset.intersection(*reached) if reached else before


def variable(core, include_weak: bool = False) -> Local | None:
    """The variable that an expression reads, if reading it is all the expression does."""
    if isinstance(core, Core) and core.values and core.feature.annotation("lvalue") is not None:
        if len(core.values) == 1 and type(core.values[0]) is Local:
            return core.values[0] if include_weak or not core.values[0].weak else None
    return None


def every(code) -> list[Core]:
    """Each node of some checked code, and every node inside it."""
    found = []
    for each in code if isinstance(code, list) else [code]:
        if isinstance(each, Core) and each.values is not None:
            found.append(each)
            for value in each.values:
                found += every(value) if isinstance(value, (Core, list)) else []
    return found


def origin(word: Word) -> int:
    """Source token index in the program file, unwinding any shorthand expansions."""
    while word.expansion.feature is not None:
        word = word.expansion.word
    return word.token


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


def escapes(code: Core | list, breaks: bool = True, continues: bool = True) -> bool:
    """Whether `code` has an uncaptured @exits targeting outside `code` (`breaks` or `continues`)."""
    if not (breaks or continues):
        return False
    for item in code if isinstance(code, list) else [code]:
        if not isinstance(item, Core) or item.values is None:
            continue
        if (lv := item.feature.annotation("exits")) is not None:
            if continues if "loop" in lv.words() else breaks:
                return True
        exh = item.feature.annotation("exhaustive")
        branch = exh is not None and "wildcard" not in exh.words()
        for param, val in zip(item.feature.parameters, item.values):
            if not param.has("loop") and isinstance(val, (Core, list)) and escapes(
                    val, False if branch else breaks, continues):
                return True
    return False


def has_break(code: Core | list) -> bool:
    """Whether `code` contains a non-loop @exits targeting the enclosing branch (ignoring nested ones)."""
    return escapes(code, True, False)


def ends(code: Core | list, leaves: str = "") -> bool:
    """Whether no code runs after this code: `""` means leaves the function, `"loop"` means
    leaves the function or enclosing loop, and `"any"` includes leaving an enclosing branch."""
    if isinstance(code, list):
        return any(ends(each, leaves) for each in code)
    if leaves and (lv := code.feature.annotation("exits")) is not None:
        if leaves == "any" or "loop" in lv.words():
            return True
    if code.feature.handles is not None:
        _, g_idx, h_idx, c_idx = code.feature.handles
        cleanup = code.values[c_idx]
        if cleanup:
            if ends(cleanup, leaves):
                return True
            if leaves != "any" and escapes(cleanup, True, leaves == ""):
                return False
        return ends(code.values[g_idx], leaves) and all(ends(h, leaves) for h in code.values[h_idx])
    annotation = code.feature.annotation("terminates")
    if annotation is None:
        return False
    parameters = [parameter.name for parameter in code.feature.parameters]
    if "all" in annotation.named:
        items = code.values[parameters.index(str(annotation.named["all"]))]
        inner = "loop" if leaves == "any" else leaves
        return bool(items) and all(ends(item, inner) for item in items)
    return all(ends(code.values[parameters.index(name)], leaves) for name in annotation.values)


def analyze_captures(declaration: Core, types=None) -> None:
    """Computes bottom-up captures for every closure and marks mutated captured locals `boxed`."""
    assigned = layout.mutated_locals(types, declaration, every, variable)

    def walk(node, declared: set[Local], read: list[Local]) -> None:
        if isinstance(node, list):
            for each in node:
                walk(each, declared, read)
        if not isinstance(node, Core) or node.values is None:
            return
        if node.feature.callable == "statements" and node.closure is not None:
            own, inner = set(node.closure["param_locals"]), []
            walk(next(v for p, v in zip(node.feature.parameters, node.values) if p.has("body")), own, inner)
            node.closure["captures"] = [*dict.fromkeys(each for each in inner if each not in own)]
            for each in node.closure["captures"]:
                each.boxed = each.boxed or each in assigned
            read += node.closure["captures"]
            return
        for parameter, value in zip(node.feature.parameters, node.values):
            if not isinstance(value, Local):
                walk(value, declared, read)
            elif parameter.has("declares") or node.feature.generated == "temporary":
                declared.add(value)
            elif value.module is None:
                read.append(value)

    walk(declaration, set(), [])
