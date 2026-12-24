"""What a lambda takes with it: the variables from outside that its code uses, and whether one of them keeps it.

A variable that a lambda shares and that is assigned lives in a cell. A @weak expression takes a variable's object
without keeping it alive: it becomes a read of a weak variable, whose `source` is the variable that the program named.
The weak variable is made from its source where the lambda is made. A lambda inside another lambda gets the weak
variable of the outer one, unless the outer one keeps the source itself.

An object that keeps a lambda that keeps the object never ends. That is an error where one function shows it with
nothing but fields, variables and what lambdas take. A call can do anything with a lambda, so nothing follows from one.
"""

from collections import defaultdict

from . import layout, ownership, releases
from .flow_analysis import every, variable
from .inference import Core
from .loader import VALUE
from .symbol_table import CheckError, Local


def analyze(checker, declaration: Core) -> None:
    """Computes bottom-up captures for every closure and marks mutated captured locals `boxed`."""
    types, assigned = checker.types, layout.mutated_locals(checker.types, declaration, every, variable)
    made: dict[Local, Local] = {}  # the weak variable of each variable that a lambda takes without keeping it

    def walk(node, declared: set[Local], read: list[Local], taken: list[tuple[Core, Local]] | None) -> None:
        """Adds the variables that code declares and reads. `taken` has those that a lambda names with @weak itself."""
        if isinstance(node, list):
            for each in node:
                walk(each, declared, read, taken)
        if not isinstance(node, Core) or node.values is None:
            return
        feature = node.feature
        if feature.callable == "statements" and node.closure is not None:
            own, inner, named = set(node.closure["param_locals"]), [], []
            walk(next(v for p, v in zip(feature.parameters, node.values) if p.has("body")), own, inner, named)
            kept = {*own, *inner}
            for each, source in named:
                if source in kept or source in assigned:
                    raise CheckError(each.word, "E0140", f"'{each.feature.label}' does nothing here, since this lambda "
                                     f"has '{source.text}' without it too" if source in kept else f"'{source.text}' is "
                                     f"assigned again somewhere: copy the object that you mean into a variable first")
            node.closure["captures"] = [*dict.fromkeys(
                each for each in inner if each not in own and each.source not in kept)]
            for each in node.closure["captures"]:
                each.boxed = each.boxed or each in assigned
                if each.by_ref:
                    raise CheckError(node.word, "E0108", f"can't capture mutable '{each.text}' in a closure; copy it "
                                                         f"into a variable first")
            read += node.closure["captures"]
        elif taken is not None and feature.weak and feature.kind == VALUE:
            source = node.values[0]
            ownership.check_weak_type(checker, node.type, feature.weak_category, feature.label, node.word)
            if not source.weak:
                taken.append((Core(feature, node.values, node.word), source))
                source = made.setdefault(source, Local(source.text, node.type, False, True, source=source))
            node.become(checker.added(checker.language.reads, [source], node.word))
            read.append(source)
        else:
            for parameter, value in zip(feature.parameters, node.values):
                if not isinstance(value, Local):
                    walk(value, declared, read, taken)
                elif parameter.has("declares") or feature.generated == "temporary":
                    declared.add(value)
                elif value.module is None:
                    read.append(value)

    def root(value) -> tuple[Local | int | None, bool]:
        """The variable that a value is, or the id of the lambda, and whether it is in a field of that instead."""
        part = False
        while isinstance(value, Core) and value.values and variable(value, True) is None:
            feature, first = value.feature, value.values[0]
            if feature.callable in ("statements", "bound"):
                return id(value), part
            if releases.field_of(types, value)[1] and not releases.is_weak_expr(types, value):
                part = True
            elif len(value.values) > 1 or not isinstance(first, Core) or not feature.cast and releases.objects(
                    types, value.type) != releases.objects(types, first.type):
                return None, part
            value = first
        local = value if isinstance(value, Local) else variable(value)
        return (None if local is None or local.weak or local.module or local in assigned else local), part

    walk(declaration, set(), [], None)
    weak = next((each.label for each in checker.language.features if each.weak and each.kind == VALUE), "")
    keeps, lambdas = defaultdict(list), []  # what each variable or lambda keeps, and each lambda with what it takes
    for node in every(declaration):
        feature = node.feature
        if feature.callable in ("statements", "bound"):
            lambdas.append((node, [root(each)[0] for each in (
                node.closure["captures"] if feature.callable == "statements" else node.values)]))
            keeps[id(node)] += lambdas[-1][1]
        for place, value in feature.assigns or ([(0, 1)] if feature.generated == "temporary" else ()):
            (kept, part), holder = root(value is not None and node.values[value]), root(node.values[place])[0]
            if not part:
                keeps[holder].append(kept)
            if isinstance(node.values[place], Local):  # a new variable is what it starts as, or a part of that
                keeps[kept].append(holder)
    keeps[None].clear()
    for node, taken in lambdas if weak else ():
        for each in taken:
            reached = [each]
            for one in reached:
                reached += {*keeps[one]}.difference(reached)
            if id(node) in reached:
                raise CheckError(node.word, "E0140", f"'{each.text}' keeps this function, which keeps '{each.text}', "
                                                     f"so neither ever ends: use '{weak}({each.text})' in a lambda")
