"""Whether a loop ends: its condition compares two numbers, and each round brings one nearer to the other.

While bounds.py walks a round, `Env.iv` has how far each variable has moved since the round began, by the
key that `moves` gives. So a step under an `if` counts only where both paths have one, and a step can be a
variable, where what is known at that place says that it's above 0. That a number wraps around at the end
of its type isn't looked at.
"""

from .changes import call_parts, field, named
from .flow_analysis import every, steps, variable
from .inequalities import UNKNOWN, Env, join, number, plus
from .inference import Core
from .intervals import assigned_locals, compared, converted, eval_iv, refine, type_iv, unwrap_expr
from .symbol_table import Local

STILL, MOST = (0, 0), UNKNOWN[1]


def moves(local: Local) -> tuple:
    """The key for how far a variable has moved. Like a fixed field, it stays when other code runs."""
    return "fixed", local, "+"


def begin(env: Env, code: Core, checker) -> None:
    """Starts a round of a loop: nothing that it assigns has moved yet."""
    env.iv.update((moves(each), STILL) for each in assigned_locals(code, checker.types))


def carry(last: list[Env], env: Env) -> None:
    """Adds to `env` what is known of each variable at the end of a round, on every path in `last`."""
    env.iv.update((key, ends) for key, ends in (join(last).iv.items() if last else ()) if isinstance(
        key, Local) or key[2:] == ("+",))


def outermost(code) -> Core | None:
    """The loop that a statement is, or the last one in the block that a `for` is made of."""
    while isinstance(code, Core) and not code.feature.loops:
        inner = steps(code)
        code = inner[-1] if isinstance(inner, list) and inner else inner
    return code or None


def added(local: Local, value, env: Env, checker) -> tuple[int, int] | None:
    """The least and the most that an assignment adds to a variable, or None where nothing says so."""
    if not isinstance(value, Core) or type_iv(checker, local.type) is None:
        return None
    cur = unwrap_expr(value)
    role = cur.feature.bounds
    if role not in ("plus", "minus", "rightShift") or variable(unwrap_expr(cur.values[0])) is not local:
        return None
    now, by = (eval_iv(each, env, checker) or UNKNOWN for each in cur.values)
    if role != "rightShift":
        return by if role == "plus" else (-by[1], -by[0])
    low, high = type_iv(checker, local.type)  # only the low bits of a shift's count are used
    return (-now[1], -1) if now[0] > 0 and 0 < by[0] and by[1] < (high - low).bit_length() else None


def written(code: Core, checker) -> set:
    """The variables that a loop assigns, and the names of the fields that it does. What other code changes isn't
    looked at: a list that grows while a loop goes over it has more rounds, and still an end."""
    made: set = {each for each in assigned_locals(code, checker.types) if type_iv(checker, each.type)}
    for each in every(code):
        for place in (each.values[place] for place, _ in each.feature.assigns):
            local = place if isinstance(place, Local) else variable(place, True)
            made.add(local if local is not None else field(place)[1])
        if (parts := call_parts(each)) is not None and parts[1].get("mutating"):
            made |= named(checker.types, parts[2].type)
    return made - {""}


def moved(node: Core, env: Env, changed: set, checker) -> tuple[int, int] | None:
    """The least and the most that a number has grown in a round of a loop that has `changed` these."""
    node = unwrap_expr(node)
    if (local := variable(node)) is not None and moves(local) in env.iv:
        return env.iv[moves(local)]
    if not any(variable(each, True) in changed or field(each)[1] in changed for each in every(node)):
        return STILL
    if (inner := converted(node)) is not None:
        return moved(inner, env, changed, checker)
    if node.feature.bounds not in ("plus", "minus"):
        return None
    grown = [moved(each, env, changed, checker) for each in node.values]
    return None if None in grown else added_up(*grown, 1 if node.feature.bounds == "plus" else -1)


def added_up(a: tuple[int, int], b: tuple[int, int], by: int) -> tuple[int, int]:
    made = plus(number(*a), number(*b), by)
    return made[1], made[2]


def ends(cond: Core, env: Env, changed: set, checker) -> bool:
    """Whether a loop's condition is false after some number of rounds, where `env` is what a round has done."""
    cond = unwrap_expr(cond)
    if cond.feature.logic == "conjunction":
        return any(ends(each, env, changed, checker) for each in cond.values)
    op, alone = cond.feature.bounds, Env()
    if op not in ("lt", "le", "gt", "ge", "ne") or (made := compared(cond, op, alone, checker)) is None:
        return False
    if op == "ne":  # of two numbers of which one is never above the other
        low, high = alone.ends(made[1])
        op = "lt" if high == 0 else "gt" if low == 0 else op
    grown = [moved(each, env, changed, checker) for each in cond.values]
    if op == "ne" or None in grown or refine(Env(), cond, False, checker).impossible:  # it holds for every number
        return False
    return added_up(*(grown if op in ("gt", "ge") else reversed(grown)), -1)[1] < 0
