"""What a lambda takes with it: the variables from outside that its code uses, and whether it keeps one for good.

A variable that a lambda shares and that is assigned lives in a cell. A @weak expression takes a variable's object
without keeping it alive: it becomes a read of a weak variable, whose `source` is the variable that the program named.
The weak variable is made from its source where the lambda is made. A lambda inside another lambda gets the weak
variable of the outer one, unless the outer one keeps the source itself.

An object that keeps a lambda that keeps the object ends only when a field on the way is assigned. That is an error
where one assignment makes the whole cycle, as in `self.button.onClick = () => self.count()`, and nothing else in the
function, in its file, or in the file of a class that has such a field, assigns one of the fields, and no other file
sets a field of that name to `null`. A cycle that takes more than one assignment isn't found.
"""

from collections import Counter

from . import layout, ownership, releases
from .flow_analysis import every, reassigned, variable
from .inference import Core
from .loader import VALUE, split
from .symbol_table import CheckError, Local


class Captures:
    """The captures of every closure of a declaration."""

    def __init__(self, checker, declaration: Core):
        self.checker, self.types = checker, checker.types
        self.assigned = layout.mutated_locals(checker.types, declaration, every)
        self.made: dict[Local, Local] = {}  # the weak variable of each one that a lambda takes without keeping it
        self.starts: dict[Local, Core] = {}  # what each variable starts as
        self.changed: set[int] = set()  # the tokens of the variables from outside that a closure assigns
        self.walk(declaration, set(), [], None)

    def walk(self, node, declared: set[Local], read: list[Local], taken: list[tuple[Core, Local]] | None) -> None:
        """Adds the variables that code declares and reads. `taken` has those that a lambda names with @weak itself."""
        if isinstance(node, list):
            for each in node:
                self.walk(each, declared, read, taken)
        if not isinstance(node, Core) or node.values is None:
            return
        feature = node.feature
        if feature.callable == "statements" and node.closure is not None:
            read += self.closure(node)
        elif taken is not None and feature.weak and feature.kind == VALUE:
            read.append(self.weak(node, taken))
        else:
            for parameter, value in zip(feature.parameters, node.values):
                if not isinstance(value, Local):
                    self.walk(value, declared, read, taken)
                elif parameter.has("declares") or feature.generated == "temporary":
                    declared.add(value)
                elif value.module is None:
                    read.append(value)

    def closure(self, node: Core) -> list[Local]:
        """Works out what a lambda takes, and marks the assigned variables among that `boxed`."""
        own, inner, named = set(node.closure["param_locals"]), [], []
        self.walk(next(v for p, v in zip(node.feature.parameters, node.values) if p.has("body")), own, inner, named)
        kept = {*own, *inner}
        for each, source in named:
            if source in kept or source in self.assigned:
                raise CheckError(each.word, "E0140", f"'{each.feature.label}' does nothing here, since this lambda "
                                 f"has '{source.text}' without it too" if source in kept else f"'{source.text}' is "
                                 f"assigned again somewhere: copy the object that you mean into a variable first")
        node.closure["captures"] = found = [*dict.fromkeys(
            each for each in inner if each not in own and each.source not in kept)]
        self.changed.update(each.token for each in reassigned(node.values) if each in found)
        for each in found:
            each.boxed = each.boxed or each in self.assigned
            if each.by_ref:
                raise CheckError(node.word, "E0108", f"can't capture mutable '{each.text}' in a closure; copy it "
                                                     f"into a variable first")
        return found

    def weak(self, node: Core, taken: list[tuple[Core, Local]]) -> Local:
        """The weak variable that a @weak expression reads, which the node becomes a read of."""
        source, feature = node.values[0], node.feature
        ownership.check_weak_type(self.checker, node.type, feature.weak_category, feature.label, node.word, source.type)
        if not source.weak:
            taken.append((Core(feature, node.values, node.word), source))
            source = self.made.setdefault(source, Local(source.text, node.type, False, True, source=source))
        node.become(self.checker.added(self.checker.language.reads, [source], node.word))
        return source

    def path(self, value) -> tuple[Local | Core | None, tuple[str, ...]]:
        """The variable or lambda that a value starts at, and the fields that lead from there to it, with their classes.
        The start is None if the value comes from anything else, or from a variable that can change."""
        fields: tuple[str, ...] = ()
        while isinstance(value, Core) and value.feature.callable not in ("statements", "bound"):
            if not value.values:
                return None, fields
            name, declared, _ = releases.field_of(self.types, value)
            if variable(value, True) is not None:
                value = variable(value, True)
            elif declared and not releases.is_weak_expr(self.types, value):
                value = next(each for each in value.values if isinstance(each, Core))
                owner = next(each.name for each in self.types.chain(value.type) if name in each.fields)
                fields = (f"{split(owner)[0]}.{name}", *fields)
            elif self.checker.language.converts(value.feature):
                value = value.values[0]
            else:
                return None, fields
        if not isinstance(value, Local):
            return value, fields
        if value.weak or value.module or value in self.assigned:
            return None, fields
        start, before = self.path(self.starts.get(value))  # a variable that never changes is what it starts as
        return (value, fields) if start is None else (start, (*before, *fields))

    def lasting(self, declaration: Core) -> list[tuple[CheckError, tuple[str, ...]]]:
        """Each lambda that one assignment gives to an object that the lambda keeps. It is an error unless one of the
        fields that come with it is assigned in another function."""
        found, assigned = [], Counter()  # how often the function assigns each field
        for node in every(declaration):
            for place, value in node.feature.assigns:
                given = node.values[value] if value is not None else None
                if isinstance(node.values[place], Local):
                    self.starts[node.values[place]] = given
                    continue
                root, fields = self.path(node.values[place])
                kept, inside = self.path(given)
                assigned.update(fields[-1:])
                if root is None or inside or not isinstance(kept, Core):
                    continue
                # What the lambda takes, or the object of a bound method. It keeps the lambda if the fields that lead to
                # it are the first of those that lead to the lambda.
                for each in kept.closure.get("captures") or map(variable, kept.values):
                    start, before = self.path(each)
                    if start is root and before != fields and before == fields[:len(before)]:
                        found.append((kept.word, each.text, fields))
                        break
        if not found:
            return []
        for _, _, fields in found:
            assigned[fields[-1]] -= 1  # what is left are the assignments that can end it
        weak = next((each for each in self.checker.language.features if each.weak and each.kind == VALUE), None)
        errors = []
        for word, text, fields in found:
            if any(assigned[each] for each in fields):
                continue
            advice = "clear it when the work is done"
            if weak is not None:
                written = weak.annotation("irreducible").text().replace(weak.parameters[0].name, text)
                advice = f"use '{written}' in a lambda, or {advice}"
            field = fields[-1].rpartition(".")[2]
            errors.append((CheckError(word, "E0140", f"this function keeps '{text}' for good, because nothing clears "
                                      f"'{field}': {advice}"), fields))
        return errors


def report(run, path: str, own: dict, made: dict):
    """The errors of one declaration of a file for the lambdas that keep an object for good."""
    found = []
    for *error, fields in made.get("lasting", ()):
        [table] = yield [("table",)]
        near = {path, *(table["names"][field.rsplit(".", 2)[0]] for field in fields)}
        names = {field.rpartition(".")[2] for field in fields}
        for files, kind in (near, "AssignedAnywhere"), ({*table["names"].values()} - near, "Cleared"):
            parsed = yield [("parse", each) for each in sorted(files)]
            if any(names.intersection(each["mentions"].get(kind, ())) for file in parsed
                   for each in file["declarations"] if each["hash"] != own["hash"]):
                break
        else:
            found.append(error)
    return found
