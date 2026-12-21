"""Flow analysis: what the code that runs before a piece of code tells the type checker about it.

A test can narrow a variable (@narrows): where `next != null` is true, `next` has a value, and a
read of it goes inside the @implicit(narrowed) feature that takes its type. The features say where
a test is true. Code under @where runs only where the named expression is true, and code under
@unless only where it is false. @conjunction, @disjunction and @negation say what a feature that
is true or false tells about its own parameters. After a feature with such code, a variable is
narrowed if it is at the end of every path through the feature that goes on: after
`if (next == null) { return; }`, `next` has a value.

A variable stays narrowed until it is assigned. A loop can run its code again, so a variable that
the loop assigns anywhere isn't narrowed in it, and nothing that the loop narrows is narrowed
after it.
"""

from __future__ import annotations

from .inference import Core
from .members import Members
from .parser import LEAF, MANY, NODE, PARAMETER
from .symbol_table import CheckError, Expansion, Local, Word


class Flow(Members):
    """The part of the type checker that follows what tests tell. types.py has the rest."""
    narrowed: frozenset = frozenset()  # the variables that are narrowed where the checker is
    unwraps = False  # whether the declaration has read a narrowed variable so far

    def facts(self, core, truth: bool) -> frozenset:
        """The variables that are narrowed where an expression is true, or where it is false."""
        if not isinstance(core, Core):
            return frozenset()
        feature = core.feature
        if feature.annotation("negation") is not None:
            return self.facts(core.values[0], not truth)
        if feature.annotation("conjunction" if truth else "disjunction") is not None:
            return frozenset().union(*(self.facts(value, truth) for value in core.values))
        narrows = feature.annotation("narrows")
        if truth and narrows is not None:
            names = [parameter.name for parameter in feature.parameters]
            return frozenset(filter(None, [variable(core.values[names.index(str(narrows.values[0]))])]))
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
        """After a feature with code under @where or @unless: a variable is narrowed if it is at
        the end of each path that goes on. `sides` has, for the code that runs where the
        condition is true and for the code that runs where it is false, the variables narrowed at
        its end, or None if nothing runs after it. A side with no code goes on from the condition."""
        for truth in (True, False):
            sides.setdefault(truth, self.narrowed | self.facts(condition, truth))
        reached = [after for after in sides.values() if after is not None]
        if reached:
            self.narrowed = frozenset.intersection(*reached)

    def narrow(self, core):
        """A read of a narrowed variable, inside the @implicit(narrowed) feature that takes its type."""
        if variable(core) in self.narrowed:
            self.unwraps = True
            return self.narrowing(core) or core
        return core

    def place(self, core: Core) -> Core:
        """The variable itself, where an expression reads it narrowed."""
        return core.values[0] if core.feature in self.language.narrowed else core

    def store(self, local: Local, value) -> None:
        """A variable that gets a new value isn't narrowed any more. It is narrowed from here if
        the value is a narrowed variable, or one of the narrowed type, which an @implicit feature
        made the variable's type from: after `next = Track()`, `next` has a value."""
        made = self.narrowing(value) if isinstance(value, Core) and value.feature in self.language.implicit else None
        if variable(value) in self.narrowed or (made is not None and made.type == value.values[0].type):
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
        @assignable parameter. `inside` is whether the node is in one."""
        if node[0] == NODE:
            feature = self.language.grammar.patterns[node[1]][0]
            for index, child in zip(feature.order, node[4]):
                self.assigned(child, expansion, inside or feature.parameters[index].has("assignable"), names)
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
                               if inside or parameter.has("assignable")]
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

    def commit_code(self, core: Core, index: int, parameter, value: tuple, prop_val: int | None,
                    bodies: int, sides: dict) -> None:
        """Checks one code or late-expression child inside commit(), handling scopes, loops and property setters."""
        feature, setter_body, saved = core.feature, bodies == 2 and prop_val is not None, self.result
        self.in_body, self.result = self.in_body or parameter.has("body"), None if setter_body else self.result
        if parameter.has("scope"):
            self.table.open()
        if setter_body:
            vp, exp = feature.parameters[prop_val], self.declared.expansion if self.declared else core.word.expansion
            core.values[prop_val] = self.table.declare(
                Word(vp.name, core.word.token, exp), core.resolve(vp.of)[1], True)
        self.loops += parameter.has("loop")
        facts = frozenset() if parameter.guard is None else self.facts(
            core.values[feature.order[feature.condition]], parameter.guard)
        core.values[index], after = self.guarded(facts, *value)
        if parameter.has("loop"):
            self.loops -= 1
        elif parameter.guard is None:
            self.narrowed = after
        else:
            sides[parameter.guard] = None if ends(core.values[index], True) else after
        if parameter.has("scope"):
            self.table.close()
        if setter_body:
            self.result = saved
        if parameter.takes == "value":
            self.late(core, index)

    def unchecked(self, overloads: list, orders: list, given: list, word: Word, pattern: int = -1,
                  setter: bool = False) -> None:
        """Where no overload fits a node: reports the first of its expressions that isn't narrowed
        and has to be for an overload to fit. The message is the @error of the @implicit(narrowed)
        feature that would narrow it: its first one for a variable, which a test can narrow, and
        its last one for any other expression."""
        rows = [list(value) if isinstance(value, list) else [value] for value in given]
        for row in reversed(rows):  # from the last one, so that the one which makes an overload fit is the first needed
            for index in reversed(range(len(row))):
                each = row[index]
                target = each.values[1] if isinstance(each, Core) and each.feature.named_argument else each
                made = self.narrowing(target) if isinstance(target, Core) and target.type else None
                if made is not None and made.feature.annotation("error") is not None:
                    row[index] = Core(each.feature, [each.values[0], made], each.word) if target is not each else made
                    other = [one if isinstance(value, list) else one[0] for one, value in zip(rows, given)]
                    if self.fits_any(overloads, orders, other, word, pattern, setter):
                        raise CheckError(target.word, "E0119", made.feature.annotation("error").texts()[
                            0 if variable(target) else -1])


def variable(core) -> Local | None:
    """The variable that an expression reads, if reading it is all the expression does."""
    if isinstance(core, Core) and core.values and core.feature.annotation("assignable") is not None:
        return core.values[0] if len(core.values) == 1 and type(core.values[0]) is Local else None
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


def ends(code: Core | list, leaves: bool = False) -> bool:
    """Whether no code runs after this code, because every path through it leaves the function,
    or with `leaves`, the function or the body of the loop the code is in."""
    if isinstance(code, list):
        return any(ends(each, leaves) for each in code)
    if leaves and code.feature.annotation("leaves") is not None:
        return True
    annotation = code.feature.annotation("ends")
    if annotation is None:
        return False
    parameters = [parameter.name for parameter in code.feature.parameters]
    return all(ends(code.values[parameters.index(name)], leaves) for name in annotation.values)
