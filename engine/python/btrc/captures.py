"""What a lambda takes with it: the variables from outside that its code uses, and whether one of them keeps it.

A variable that a lambda shares and that is assigned lives in a cell. A @weak expression takes a variable's object
without keeping it alive: it becomes a read of a weak variable, whose `source` is the variable that the program named.
The weak variable is made from its source where the lambda is made. A lambda inside another lambda gets the weak
variable of the outer one, unless the outer one keeps the source itself.

An object that keeps a lambda that keeps the object never ends. That is an error where one function shows it with
nothing but fields, variables and what lambdas take. A call can do anything with a lambda, so nothing follows from one.
"""

from . import layout, ownership, releases
from .flow_analysis import every, variable
from .inference import Core
from .loader import VALUE
from .symbol_table import CheckError, Local


def analyze(checker, declaration: Core) -> None:
    """Computes bottom-up captures for every closure and marks mutated captured locals `boxed`."""
    assigned = layout.mutated_locals(checker.types, declaration, every, variable)
    made: dict[Local, Local] = {}  # the weak variable of each variable that a lambda takes without keeping it

    def walk(node, declared: set[Local], read: list[Local], taken: list[tuple[Core, Local]] | None) -> None:
        """Adds the variables that code declares and reads. `taken` has those that a lambda itself names with @weak."""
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
                check(each, source, own, kept)
            node.closure["captures"] = [*dict.fromkeys(
                each for each in inner if each not in own and each.source not in kept)]
            for each in node.closure["captures"]:
                each.boxed = each.boxed or each in assigned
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

    def check(node: Core, source: Local, own: set[Local], kept: set[Local]) -> None:
        """Reports a @weak that can't do what it says for the lambda that it is in."""
        name, label = f"'{source.text}'", f"'{node.feature.label}'"
        why = (f"{name} is the lambda's own, and {label} is for a variable from outside it" if source in own else
               f"this lambda also uses {name} without {label}, and that keeps the object alive" if source in kept else
               f"{name} is assigned again somewhere, so {label} can't tell which object it means: copy it into a "
               f"variable first" if source in assigned else "")
        if why:
            raise CheckError(node.word, "E0140", why)

    walk(declaration, set(), [], None)
    check_kept(checker, declaration, assigned)


def check_kept(checker, declaration: Core, assigned: set[Local]) -> None:
    """Reports a lambda, or a method taken as a value, that is kept by an object that it keeps."""
    weak = next((each.label for each in checker.language.features if each.weak and each.kind == VALUE), None)
    types = checker.types
    keeps: dict[Local | int, list] = {}  # by variable or by the id of a lambda: the variables and lambdas that it keeps

    def root(value) -> tuple[Local | int | None, bool]:
        """The variable or lambda that a value is, or that it is in a field of, and whether it is in a field."""
        inside = False
        while isinstance(value, Core) and value.values and variable(value, True) is None:
            feature, first = value.feature, value.values[0]
            if feature.callable in ("statements", "bound"):
                return id(value), inside
            if releases.field_of(types, value)[1] and not releases.is_weak_expr(types, value):
                inside = True
            elif len(value.values) > 1 or not isinstance(first, Core) or not feature.cast and releases.objects(
                    types, value.type) != releases.objects(types, first.type):
                return None, inside
            value = first
        local = value if isinstance(value, Local) else variable(value)
        return (None if local is None or local.weak or local.module or local in assigned else local), inside

    def reaches(start, wanted: int, seen: set) -> bool:
        seen.add(start)
        return start == wanted or any(each not in seen and reaches(each, wanted, seen) for each in keeps.get(start, ()))

    lambdas = []
    for node in every(declaration):
        feature, edges = node.feature, []
        if feature.callable in ("statements", "bound"):
            lambdas.append((node, [root(each)[0] for each in (
                node.closure["captures"] if feature.callable == "statements" else node.values)]))
            edges = [(id(node), each) for each in lambdas[-1][1]]
        for place, value in feature.assigns or ([(0, 1)] if feature.generated == "temporary" else ()):
            (kept, part), (holder, inside) = root(node.values[value]) if value is not None else (None, True), root(
                node.values[place])
            if isinstance(node.values[place], Local):  # a new variable is what it starts as, or a part of that
                edges += [(kept, holder)] if part else [(holder, kept), (kept, holder)]
            elif inside and not part:
                edges.append((holder, kept))
        for holder, kept in edges:
            keeps.setdefault(holder, []).append(kept)
    keeps.pop(None, None)
    for node, taken in lambdas if weak else ():
        for each in taken:
            if each is not None and reaches(each, id(node), set()):
                name, what = f"'{each.text}'", "lambda" if node.feature.callable == "statements" else "method"
                raise CheckError(node.word, "E0140", f"{name} keeps this {what}, which keeps {name}, so neither ever "
                                                     f"ends: use '{weak}({each.text})' in a lambda")
