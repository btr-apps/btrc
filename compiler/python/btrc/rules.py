"""Facts about a whole unit, worked out from the facts its core features state.

One so far: a function that gives a result gives one however it runs. A core feature says with
@ends that nothing runs after it, or with @ends(holes) that this holds when it holds for each of
those holes, one of which always runs.
"""

from __future__ import annotations

from .symbol_table import CheckError
from .types import Checker, Core


def check(checker: Checker, unit: Core) -> None:
    if checker.result is None:
        return
    for hole, code in zip(unit.feature.holes, unit.values):
        if hole.has("body") and not ends(code):
            name = checker.declared.text
            raise CheckError(checker.declared, "E0109", f"'{name}' gives {checker.result}, and it can run to its end "
                                                        f"without giving one")


def ends(code: Core | list) -> bool:
    """Whether nothing runs after this code, because every way through it leaves the function."""
    if isinstance(code, list):
        return any(ends(each) for each in code)
    fact = code.feature.fact("ends")
    if fact is None:
        return False
    holes = [hole.name for hole in code.feature.holes]
    return all(ends(code.values[holes.index(name)]) for name in fact.values)
