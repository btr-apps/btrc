"""Static bounds and divisor proof pass: `@range` validation and override checking, `@inline`
devirtualization, `@proven` fast-path rewriting, and statically-dead branch elimination.

Runs after `ownership.check()` and before `effects.summarize()`, so proven `@inline @realtime`
fast paths (such as unchecked indexing and non-zero division) eliminate throws before effect
verification. Delegates the abstract interval/relational domain to `intervals.py`.
"""

from . import layout, lengths, loop_ends, ownership
from .changes import assigned_fields, call_parts, changes, ends_objects, field, owner, runs_other_code
from .flow_analysis import ends, every, given, marked, steps, variable
from .inequalities import Env, join, only
from .inference import Core
from .intervals import (
    against, among, assigned_locals, const_range, eval_iv, expr_key, forget, form, getter_key, guards, not_eq,
    refine, rooted, settled, type_iv, unwrap_expr,
)
from .loader import VALUE, split
from .loop_ends import MOST
from .releases import called, runs_functions
from .rules import returns, within
from .symbol_table import CheckError, Local, UserType


def matching_fast_path(kind: UserType | None, fn: dict, name: str) -> dict | None:
    """The method of this name that takes and gives the same as `fn`, another method of the type."""
    return next((each for each in (kind.functions.get(name, ()) if kind is not None else ()) if not each.get("accessor")
                 and all((each.get(key) or None) == (fn.get(key) or None) for key in ("object", "generics"))
                 and kind.signature(each) == kind.signature(fn)), None)


def growth(loc: Local, loop_node: Core, env: Env, checker) -> list[tuple[int, int]]:
    """The least and the most that each assignment to a variable in a loop adds to it. Empty if one does
    anything else, or can run more than once in a round."""
    found = []
    for n in every(loop_node):
        if n is not loop_node and n.feature.loops and loc in assigned_locals(n):
            return []
        for place, value in n.feature.assigns:
            if n.values[place] is loc:
                return []
            if variable(n.values[place], True) is loc:
                rhs = unwrap_expr(n.values[value]) if value is not None else n
                if rhs.feature.bounds not in ("plus", "minus") or variable(unwrap_expr(rhs.values[0])) is not loc:
                    return []
                low, high = eval_iv(rhs.values[1], env, checker)
                found.append((low, high) if rhs.feature.bounds == "plus" else (-high, -low))
    return found


def loop_range(loc: Local, loop_node: Core, cond: Core, start: Env, env: Env, checker) -> tuple | None:
    """For a variable that a loop only makes higher (1), or only lower (-1), and that can't wrap around:
    which of them, its range at the start of every round, and what it is a multiple of steps away from,
    with the step. `env` has what holds in every round without it."""
    if (limits := type_iv(checker, loc.type)) is None or loc in assigned_locals(cond):
        return None
    start.types[loc] = limits
    moves, first = growth(loc, loop_node, env, checker), start.range((loc,))
    least, most = sum(min(low, 0) for low, _ in moves), sum(max(high, 0) for _, high in moves)
    way = 1 if least >= 0 else -1 if most <= 0 else 0
    if not moves or not way:
        return None

    def after(limit: int) -> int:
        """How far a round gets that starts no further than `limit`."""
        env.iv[loc] = (first[0], limit) if way > 0 else (limit, first[1])
        return refine(env, cond, True, checker).range((loc,))[way > 0] + (most if way > 0 else least)

    near = after(limits[way > 0] // 2)
    for limit in (max(first[1], near) if way > 0 else min(first[0], near), limits[way > 0]):
        if (limit - after(limit)) * way >= 0:
            step = moves[0][0] if len(moves) == 1 and moves[0][0] == moves[0][1] and first[0] == first[1] else 0
            return way, env.iv[loc], first[0], abs(step) or 1
    return None


def devirtualize_inline(node: Core, fn_idx: int, fn: dict, recv, env: Env, checker) -> dict:
    """Replaces a virtual interface call with its unconstrained `@inline` concrete method when known."""
    if not fn.get("virtual") or not isinstance(rl := expr_key(recv, checker), Local) or rl not in env.concrete:
        return fn
    ct = checker.types.get(env.concrete[rl])
    ifc = checker.types.get(rl.type)
    if not isinstance(ct, UserType) or not ct.heap or not isinstance(ifc, UserType):
        return fn
    if (cand := ownership.own_method(ct, ifc, fn)) is None or not cand.get("inline"):
        return fn
    ownership.call_directly(node, fn_idx, cand, ct)
    return cand


def ran(node: Core, cur: Env, checker) -> None:
    """Updates `cur` for what `node` itself has done: other code that it ran, and each variable declaration,
    reassignment and field write."""
    if (other := runs_other_code(checker.types, node)) or not node.feature.assigns:
        forget(cur, None if other else assigned_fields(checker.types, node))
    for p_i, v_i in node.feature.assigns:
        place, rhs = node.values[p_i], node.values[v_i] if v_i is not None else None
        loc = place if isinstance(place, Local) else (
            variable(place, True) or layout.root_value_local(checker.types, place))
        view = settled(cur, node.values, checker)
        key, concrete = expr_key(place, checker), None
        if not view.settled and isinstance(key, tuple) and isinstance(key[1], tuple):
            key = None  # the object that had the field may be another by now
        value = form(rhs, view, checker) if (limits := type_iv(checker, place.type)) is not None else None
        object, name = field(place) if loc is None else (None, "")
        if object is not None and not checker.table.native and (
                said := const_range(checker.types[object.type], name)) and isinstance(rhs, Core):
            proven(checker, rhs, *said, view, "value")
        if key is not None and value is not None:
            cur.types[key] = limits
        if key is loc is not None and isinstance(rhs, Core) and rhs.type:
            in_r = unwrap_expr(rhs)
            made = checker.types.get(in_r.type) if in_r.type != loc.type else None
            concrete = in_r.type if isinstance(made, UserType) and made.heap else (
                cur.concrete.get(expr_key(rhs, checker)) if in_r.type == loc.type else None)
        so_far = None if loc is None else cur.iv.get(loop_ends.moves(loc))
        by = None if so_far is None else loop_ends.added(loc, rhs, view, checker)
        cur.assign(key, None if key is None else value,
                   among(assigned_fields(checker.types, node)) if loc is None else rooted(loc))
        if concrete is not None:
            cur.concrete[loc] = concrete
        if so_far is not None and by is not None:
            cur.iv[loop_ends.moves(loc)] = loop_ends.added_up(so_far, by, 1)
    if node.feature.assigns and assigned_fields(checker.types, node) is None:
        forget(cur, None)


def proven(checker, value, low: int, high: int | None, env: Env, what: str) -> None:
    """Checks that a value is in a range."""
    if (found := eval_iv(value, env, checker)) is None or found[0] < low or high is not None and found[1] > high:
        raise CheckError(value.word, "E0142", f"{what} isn't proven " + (
            f"[{low}, {high}]" if high is not None else f">= {low}"))


def fitting(checker, name: str | None, low: int, high: int | None, word, what: str) -> tuple[int, int]:
    """A range that a type can have, up to the type's highest value where it has no end."""
    limits = type_iv(checker, name)
    if limits is None or not limits[0] <= low <= (top := limits[1] if high is None else high) <= limits[1]:
        raise CheckError(word, "E0142", f"invalid {what}")
    return low, top


def seed_env(checker, declaration: Core, fn_node: Core | None) -> Env:
    """Validates `@range`/`@proven` on the declaration and returns its seeded entry `Env`."""
    own = checker.table.own
    env = Env()
    word = checker.declared or declaration.word
    targets = ([(p.type, f"'{p.text}'", p) for p in given(fn_node)] if fn_node is not None
               else [(t, f"parameter {i}", None) for i, t in enumerate(own.get("parameters", ()))])
    for idx, lo, hi in own.get("param_ranges", ()):
        if idx < len(targets):
            ty, desc, loc = targets[idx]
            found = fitting(checker, ty, lo, hi, word, f"range for {desc}")
            if loc is not None:
                env.iv[loc] = found
    if (rr := own.get("result_range")) is not None:
        fitting(checker, checker.result, *rr, word, "result range")
    if own.get("proven") and checker.table.owner is not None:
        owner_t = checker.types[checker.table.owner]
        mname = own["name"].rpartition(".")[2]
        own_fn = next((f for f in owner_t.functions.get(mname, ()) if f["n"] == own["n"]), None)
        for kind, bound_n, fast_n in own["proven"]:
            if not owner_t.functions.get(fast_n):
                raise CheckError(word, "E0142", f"unknown fast path '{fast_n}'")
            if own_fn is not None and matching_fast_path(owner_t, own_fn, fast_n) is None:
                raise CheckError(word, "E0142", f"fast path '{fast_n}' doesn't match signature of '{mname}'")
            if kind == "index" and not any(
                    f.get("accessor") == "get" and not f["parameters"] for f in owner_t.functions.get(bound_n, ())
                    ) and bound_n not in (owner_t.shape.get("consts") or ()):
                raise CheckError(word, "E0142", f"unknown bound property '{bound_n}'")
    return env


def check(checker, declaration: Core) -> None:
    """Validates `@range`/`@proven`, proves bounds and divisors, and rewrites proven calls."""
    fn_node = within(declaration, lambda p: p.has("body"))
    own, native = checker.table.own, checker.table.native
    # The type whose fixed fields this can assign.
    checker.types.starting = split(checker.table.owner)[0] if own.get("constructor") else ""
    env = seed_env(checker, declaration, fn_node)
    res_rng, language = own.get("result_range"), checker.language
    break_envs: list[list[Env] | None] = []
    rounds: list[list[Env]] = []  # for each loop around the code, what is known where a round of it ends
    walked: dict[int, Core] = {}  # the expressions that were checked where they run, by id
    ended: dict[int, tuple] = {}  # which nodes of the statements so far end an object, by id
    instead: dict[int, list] = {}  # the statements that a list has for one of its own

    def walk_operands(values: list, cur: Env) -> None:
        """The target can run the operands in any order, so what one of them changes isn't known for the others."""
        moved = [(place, change) for place, each in enumerate(values) if (change := (
            assigned_locals([each], checker.types), changes(checker.types, [each]))) != (set(), set())]
        for index, each in enumerate(values):
            others = [change for place, change in moved if place != index]
            own = cur.copy() if others else cur
            for local, fields in others:
                own.drop(rooted(*local))
                forget(own, fields)
            walk_expr(each, own)
        for _, (local, fields) in moved:
            cur.drop(rooted(*local))
            forget(cur, fields)

    def walk_expr(node, cur: Env) -> None:
        if isinstance(node, list):
            return walk_operands(node, cur)
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return
        walked[id(node)] = node
        feat = node.feature
        if feat.callable == "statements" and node.closure is not None:
            sub, captures = cur.copy(), node.closure.get("captures", ())
            sub.drop(lambda each: each not in captures or each.boxed)
            walk_code(marked(node, "body"), sub, None)
            if captures:
                forget(cur, None)
            return
        if feat.condition is not None:
            c_idx = feat.order[feat.condition]
            cond = node.values[c_idx]
            walk_expr(cond, cur)
            for i, p in enumerate(feat.parameters):
                if i != c_idx and isinstance(node.values[i], (Core, list)):
                    sub_node = node.values[i]
                    sub_env = refine(cur, cond, p.guard, checker) if p.guard is not None else cur
                    walk_expr(sub_node, sub_env)
                    if p.guard is not None:
                        cur.drop(rooted(*assigned_locals(sub_node, checker.types)))
                        forget(cur, changes(checker.types, sub_node))
            return
        operands = [each for each in node.values if isinstance(each, (Core, list))]
        for each in [[one] for one in operands] if feat in (language.temporary, language.sequence) else [operands]:
            walk_operands(each, cur)  # what these two are given first runs before the rest
        if feat.otherwise:
            lengths.check_index(checker, node, cur)
        if feat.callable in ("reference", "bound"):
            if (function := called(node)).get("param_ranges"):
                raise CheckError(node.word, "E0142",
                                 f"'{function['name']}' has range constraints and can't be used as a function value")
        elif (parts := call_parts(node)) is not None:
            fn_idx, fn, recv, args = parts
            fn = devirtualize_inline(node, fn_idx, fn, recv, cur, checker)
            ml = recv if isinstance(recv, Local) else layout.root_value_local(checker.types, recv)
            if fn.get("mutating") and ml is not None:
                cur.drop(rooted(ml))
            view = settled(cur, node.values, checker)
            for r_idx, lo, hi in fn.get("param_ranges", ()):
                if r_idx < len(args):
                    proven(checker, args[r_idx], lo, hi, view, "argument")
            orig_proven = fn.get("proven", ())
            if orig_proven and not fn.get("virtual"):
                owner_t = owner(checker.types, fn)
                for kind, bound_n, fast_n in orig_proven:
                    ok = (((base := expr_key(recv, checker)) is not None and bool(args) and (place := against(
                               args[0], only(getter_key(checker.types, fn, base, bound_n)), view, checker))[0] >= 0
                           and place[3] < 0)
                          if kind == "index"
                          else (len(args) >= 2 and not_eq(args[1], 0, view, checker)
                                and (kind != "safeDiv" or not_eq(args[1], -1, view, checker))))
                    cand = matching_fast_path(owner_t, fn, fast_n) if ok else None
                    if cand is not None:
                        node.values[fn_idx] = {**cand, "entry": True} if fn.get("entry") else cand
                        break
        ran(node, cur, checker)

    def walk_code(code, cur: Env, ret_min: int | None) -> Env:
        if isinstance(code, list):
            for item in code:
                cur = walk_code(item, cur, ret_min)
                if ends_objects(checker.types, item, ended):  # what the statement ends goes now
                    forget(cur, None)
            code[:] = [each for item in code for each in instead.get(id(item), [item])]
            return cur
        if not isinstance(code, Core) or code.values is None:
            return cur
        feat = code.feature
        if feat.handles is not None:
            guarded, handlers, last = (code.values[i] for i in feat.handles[1:])
            moved = rooted(*assigned_locals(code, checker.types))
            left = break_envs[-1] if break_envs and break_envs[-1] is not None else []
            start = len(left)
            walk_code(guarded, cur.copy(), ret_min)
            cur.drop(moved)
            forget(cur, None)
            for each in (*handlers, last):
                walk_code(each, cur.copy(), ret_min)
            for env in left[start:]:  # the last part runs before the statement is left
                env.drop(moved)
                forget(env, None)
            return cur
        if (lv := feat.annotation("exits")) is not None:
            if "loop" in lv.words():
                rounds[-1].append(cur.copy())
            elif break_envs and break_envs[-1] is not None:
                break_envs[-1].append(cur.copy())
            return cur
        if feat.scrutinee is not None:
            walk_expr(code.values[feat.scrutinee], cur)
            outs, whole = [], False
            break_envs.append(outs)
            for arm in marked(code, "matches", "code"):
                exhaustive = arm.feature.annotation("exhaustive")
                whole |= arm.feature.generated == "unreachable" or (
                    exhaustive is not None and "wildcard" in exhaustive.words())
                if arm.feature.generated != "unreachable":
                    arm_stmts, arm_env = steps(arm), cur.copy()
                    forget(arm_env, changes(checker.types, [v for p, v in zip(arm.feature.parameters, arm.values)
                                                            if p.has("binds")]))
                    arm_env = walk_code(arm_stmts, arm_env, ret_min)
                    outs += [] if ends(arm_stmts, "any") else [arm_env]
            break_envs.pop()
            outs += [] if whole else [cur.copy()]
            return join(outs) if outs else cur
        if feat.loops:
            cond = code.values[feat.order[feat.condition]] if feat.condition is not None else None
            loop_env, assigned = cur.copy(), assigned_locals(code, checker.types)
            forget(loop_env, changes(checker.types, code))
            round_env = loop_env.copy()
            round_env.drop(rooted(*assigned))
            found = {loc: made for loc in {variable(each) for each in every(cond or [])} & assigned
                     if (made := loop_range(loc, code, cond, cur, round_env.copy(), checker)) is not None}
            loop_env.drop(rooted(*assigned - found.keys()))
            loop_env.drop(lambda _: False, {loc: way for loc, (way, *_) in found.items()})
            loop_env.iv.update((loc, ends) for loc, (_, ends, *_) in found.items())
            for loc, (way, *_) in found.items():  # how far a loop around this one has moved it
                if (so_far := cur.iv.get(loop_ends.moves(loc))) is not None:
                    loop_env.iv[loop_ends.moves(loc)] = (so_far[0], MOST) if way > 0 else (-MOST, so_far[1])
            if cond is not None:
                walk_expr(cond, loop_env)
            body_env = refine(loop_env, cond, True, checker) if cond is not None else loop_env.copy()
            for loc, (way, _, first, step) in found.items():
                low, high = body_env.range((loc,))
                body_env.iv[loc] = ((low, high - (high - first) % step) if way > 0
                                    else (low + (first - low) % step, high))
            break_envs.append(None)
            rounds.append([])
            loop_ends.begin(body_env, code, checker)
            done = walk_code(body := marked(code, "loop"), body_env, ret_min)
            break_envs.pop()
            last, step = [*rounds.pop(), *([] if ends(body, "any") else [done])], loop_env.copy()
            loop_ends.carry(last, step)
            for v in code.values:
                if v is not body and v is not cond:
                    walk_expr(v, step)
            test = next(v for p, v in zip(feat.parameters, code.values) if p.takes == "value" and p.guard is None)
            if not last or loop_ends.ends(test, step, loop_ends.written(code, checker), checker):
                checker.bounded.add(code)
            return loop_env
        if feat.condition is not None:
            cond = code.values[feat.order[feat.condition]]
            walk_expr(cond, cur)
            paths = [(i, refine(cur, cond, truth, checker)) for i, truth in zip(guards(feat), (True, False))]
            taken = [path for path in paths if not path[1].impossible] or paths
            whole = all(i is not None and ends(code.values[i], "any") for i, _ in paths)
            if len(taken) == 1 and whole and not any(n.feature.assigns or runs_functions(n) for n in every(cond)):
                instead[id(code)] = live if isinstance(live := code.values[taken[0][0]], list) else [live]
            for i, _ in paths if len(taken) == 1 else ():
                old = code.values[i] if i not in (None, taken[0][0]) else None  # what never runs
                walked.update((id(each), each) for each in every(old))
                if whole:
                    continue
                if isinstance(old, list):
                    code.values[i] = []
                elif old is not None and len(old.values or ()) == 1 and isinstance(old.values[0], list):
                    code.values[i] = Core(old.feature, [[]], code.word)
            outs = [(i, env if i is None else walk_code(code.values[i], env, ret_min)) for i, env in taken]
            return join([env for i, env in outs if i is None or not ends(code.values[i], "any")] or [outs[0][1]])
        if feat.proven == "loop":
            if (loop := loop_ends.outermost(code)) is None:
                raise CheckError(code.word, "E0142", f"'{feat.label}' goes before a loop")
            checker.bounded.add(loop)
        for p, v in zip(feat.parameters, code.values):
            if p.takes == "value" and isinstance(v, Core):
                walk_expr(v, cur)
            elif p.takes == "code" and isinstance(v, (Core, list)):
                cur = walk_code(v, cur, ret_min)
        if ret_min is not None and returns(code) and not native and isinstance(rv := marked(code, "result"), Core):
            proven(checker, rv, ret_min, None, cur, "value")
        ran(code, cur, checker)
        return cur

    for pre in checker.preconditions:
        walk_expr(pre, env)
        env = refine(env, pre, True, checker)
    for p, v in zip(fn_node.feature.parameters, fn_node.values) if fn_node is not None else ():
        if p.has("body"):
            ownership.elide_box_struct(v, checker)
            walk_code(v, env, res_rng[0] if res_rng is not None else None)
        elif p.takes == "code":  # the parent's constructor, which runs first
            walk_expr([each for each in every(v) if each.feature.kind != VALUE and call_parts(each) is not None], env)
    for each in every(declaration):  # where no more is known: a default argument, a field's value, a postcondition
        for p, v in zip(each.feature.parameters, each.values):
            if p.takes == "Field" and p.has("declares") and (said := (own.get("consts") or {}).get(v.text)):
                fitting(checker, each.types[p.of], *said, v, f"range for '{v.text}'")
                if isinstance(each.values[-1], Core) and not native:
                    proven(checker, each.values[-1], *said, Env(), "value")
        if each.feature.kind == VALUE and id(each) not in walked:
            walk_expr(each, Env())
