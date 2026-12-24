"""Which nodes of a closure or an `@send` function have something that other threads could change."""

from collections.abc import Callable, Iterable

from .flow_analysis import every, in_order
from .inference import Core
from .releases import changed
from .symbol_table import Local


def at_risk(code: Core, shares: Callable[[str], bool]) -> set[int]:
    """The ids of those nodes. `shares` is whether code that has a value of a type can reach something with it that
    other threads could change.

    Values that can reach each other are in one group: a variable and what it gets, everything that one call gets, and
    an object and what is stored in it. What the code didn't make is at risk, and so is all that is in a group with it,
    from there on in the order that the code runs."""
    groups: dict[Local, set[Local]] = {}
    own: set[Local] = set()
    found: set[int] = set()

    def reach(node, matched: Iterable[Local] = ()) -> set[Local]:
        """The variables with an object that a value can have in it or belong to. `matched` are those of the value
        that a pattern takes apart."""
        if isinstance(node, list):
            return set().union(*[reach(each, matched) for each in node])
        if isinstance(node, Local):
            return {node} if shares(node.type) else set()
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return set()
        if node.feature.callable == "statements" and node.closure is not None:  # its code is checked by itself
            values, inner, made = [*node.closure["captures"], *node.closure["param_locals"]], [], set()
        else:
            pairs = [*zip(node.feature.parameters, node.values)]
            values = [value for parameter, value in pairs if isinstance(value, Local) or parameter.has("binds")]
            values += [each for _, each in in_order(node)]
            inner = [(value, parameter.has("matches")) for parameter, value in pairs
                     if parameter.takes == "code" and not parameter.has("binds")]
            made = {value for each in [node, *every([value for parameter, value in pairs if parameter.has("binds")])]
                    if all(parameter.subtype is None for parameter in each.feature.parameters)  # not a caught error
                    for parameter, value in zip(each.feature.parameters, each.values)
                    if isinstance(value, Local) and not value.borrowed and (
                        parameter.has("declares") or each.feature.generated == "temporary")}
        own.update(made)
        for each in made:  # a new one in each round of a loop
            groups.pop(each, set()).discard(each)
        for _ in range(1 + node.feature.loops):  # what the end of a loop's body does counts at its start
            reached = {each for each in made if shares(each.type)}.union(matched, reach(values))
            group = set().union(*(groups.get(each, {each}) for each in reached))
            groups.update(dict.fromkeys(group, group))
            places = node.values if node.feature.annotation("lvalue") else [node.values[each] for each in changed(node)]
            if not group <= own or any(id(each) in found for each in places):
                found.add(id(node))
            for each, matches in inner:
                reach(each, reached if matches else ())
        return reached if node.type is not None and shares(node.type) else set()

    reach(code)
    return found
