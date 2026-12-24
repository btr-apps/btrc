"""Static bounds and divisor proof pass: `@range` validation and override checking, `@inline`
devirtualization, `@proven` fast-path rewriting, and statically-dead branch elimination.

Runs after `ownership.check()` and before `effects.summarize()`, so proven `@inline @realtime`
fast paths (such as unchecked indexing and non-zero division) eliminate throws before effect
verification. Delegates the abstract interval/relational domain to `intervals.py`.
"""

from . import layout, ownership
from .flow_analysis import ends, every, variable
from .inequalities import Env, join
from .inference import Core
from .intervals import (
    among, assigned_fields, assigned_locals, call_parts, changes, eval_cond, eval_iv, expr_key, forget, form,
    getter_key, guards, is_pure_expr, may_mutate_props, not_eq, owner, proves_lt, refine, rooted, settled, type_iv,
    unwrap_expr,
)
from .releases import runs_code
from .rules import returns, within
from .symbol_table import CheckError, Local, UserType


def matching_fast_path(owner_t: UserType | None, fn: dict, fast_n: str) -> dict | None:
    """Finds an overload of `fast_n` on `owner_t` with exact matching signature, kind, and generics."""
    if owner_t is None:
        return None
    want_sig = owner_t.signature(fn)
    want_obj = bool(fn.get("object"))
    want_gen = list(fn.get("generics", ()))
    for cand in owner_t.functions.get(fast_n, ()):
        if (bool(cand.get("object")) == want_obj and not cand.get("accessor")
                and list(cand.get("generics", ())) == want_gen
                and owner_t.signature(cand) == want_sig):
            return cand
    return None


def steps(loc: Local, loop_node: Core, env: Env, checker) -> list[tuple[int, int]]:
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
    moves, first = steps(loc, loop_node, env, checker), start.range((loc,))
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
    node.values[fn_idx] = cand
    node.generics = {**node.generics, **cand.get("generics", {})}
    node.types.update(ct.arguments)
    return cand


def apply_assigns(node: Core, cur: Env, checker) -> None:
    """Updates `cur` for every variable declaration, reassignment, or field write on `node`."""
    for p_i, v_i in node.feature.assigns:
        place, rhs = node.values[p_i], node.values[v_i] if v_i is not None else None
        loc = place if isinstance(place, Local) else (
            variable(place, True) or layout.root_value_local(checker.types, place))
        view = settled(cur, node.values, checker)
        key, concrete = expr_key(place, checker), None
        if not view.settled and isinstance(key, tuple) and isinstance(key[1], tuple):
            key = None  # the object that had the field may be another by now
        value = form(rhs, view, checker)
        if key is not None and value is not None:
            cur.types[key] = type_iv(checker, place.type)
        if key is loc is not None and isinstance(rhs, Core) and rhs.type:
            in_r = unwrap_expr(rhs)
            made = checker.types.get(in_r.type) if in_r.type != loc.type else None
            concrete = in_r.type if isinstance(made, UserType) and made.heap else (
                cur.concrete.get(expr_key(rhs, checker)) if in_r.type == loc.type else None)
        cur.assign(key, None if key is None else value,
                   among(assigned_fields(node, checker)) if loc is None else rooted(loc))
        if concrete is not None:
            cur.concrete[loc] = concrete
    if assigned_fields(node, checker) is None or may_mutate_props(node, checker):
        forget(cur, None)


def seed_env(checker, declaration: Core, fn_node: Core | None) -> Env:
    """Validates `@range`/`@proven` on the declaration and returns its seeded entry `Env`."""
    own = checker.table.own
    env = Env()
    word = checker.declared or declaration.word
    params = [x for p, v in (zip(fn_node.feature.parameters, fn_node.values) if fn_node is not None else ())
              if p.takes == "code" and not p.has("body") for n in every(v)
              for pp, x in zip(n.feature.parameters, n.values) if pp.has("declares") and isinstance(x, Local)]
    targets = ([(p.type, f"'{p.text}'", p) for p in params] if fn_node is not None
               else [(t, f"parameter {i}", None) for i, t in enumerate(own.get("parameters", ()))])
    for idx, lo, hi in own.get("param_ranges", ()):
        if idx < len(targets):
            ty, desc, loc = targets[idx]
            t_iv = type_iv(checker, ty)
            top = t_iv[1] if (t_iv is not None and hi is None) else hi
            if t_iv is None or lo < t_iv[0] or top > t_iv[1] or lo > top:
                raise CheckError(word, "E0142", f"invalid range for {desc}")
            if loc is not None:
                env.iv[loc] = lo, top
    if (rr := own.get("result_range")) is not None:
        t_iv = type_iv(checker, checker.result)
        if t_iv is None or rr[0] < t_iv[0] or rr[0] > t_iv[1]:
            raise CheckError(word, "E0142", "invalid result range")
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
                    f.get("accessor") == "get" and not f["parameters"] for f in owner_t.functions.get(bound_n, ())):
                raise CheckError(word, "E0142", f"unknown bound property '{bound_n}'")
    for pre in checker.preconditions:
        env = refine(env, pre, True, checker)
    return env


def check(checker, declaration: Core) -> None:
    """Validates `@range`/`@proven`, proves bounds and divisors, and rewrites proven calls."""
    fn_node = within(declaration, lambda p: p.has("body"))
    env = seed_env(checker, declaration, fn_node)
    if fn_node is None:
        return
    res_rng = checker.table.own.get("result_range")
    body = next(v for p, v in zip(fn_node.feature.parameters, fn_node.values) if p.has("body"))
    ownership.elide_box_struct(body, checker)
    break_envs: list[list[Env] | None] = []

    def walk_expr(node, cur: Env) -> None:
        if isinstance(node, list):
            for e in node:
                walk_expr(e, cur)
            return
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return
        feat = node.feature
        if feat.callable == "statements" and node.closure is not None:
            sub, captures = cur.copy(), node.closure.get("captures", ())
            sub.drop(lambda each: each not in captures or each.boxed)
            walk_code(next(v for p, v in zip(feat.parameters, node.values) if p.has("body")), sub, None)
            return
        if feat.callable in ("reference", "bound"):
            for p, v in zip(feat.parameters, node.values):
                if p.takes == "value" and isinstance(v, Core):
                    walk_expr(v, cur)
            fn_v = next((v for p, v in zip(feat.parameters, node.values)
                         if p.takes == "Function" and not p.has("declares") and isinstance(v, dict)), None)
            if fn_v is not None and fn_v.get("param_ranges"):
                raise CheckError(node.word, "E0142",
                                 f"'{fn_v['name']}' has range constraints and can't be used as a function value")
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
                        for loc in assigned_locals(sub_node, checker.types):
                            cur.drop(rooted(loc))
                        forget(cur, changes(sub_node, checker))
            return
        for v in node.values:
            if isinstance(v, (Core, list)):
                walk_expr(v, cur)
        if feat.callable == "apply":
            forget(cur, None)
        elif (parts := call_parts(node)) is not None:
            fn_idx, fn, recv, args = parts
            fn = devirtualize_inline(node, fn_idx, fn, recv, cur, checker)
            ml = recv if isinstance(recv, Local) else layout.root_value_local(checker.types, recv)
            if fn.get("mutating") and ml is not None:
                cur.drop(rooted(ml))
            view = settled(cur, node.values, checker)
            for r_idx, lo, hi in fn.get("param_ranges", ()):
                if r_idx < len(args) and ((a_iv := eval_iv(args[r_idx], view, checker)) is None
                                          or a_iv[0] < lo or (hi is not None and a_iv[1] > hi)):
                    bound_s = f"[{lo}, {hi}]" if hi is not None else f">= {lo}"
                    raise CheckError(args[r_idx].word, "E0142", f"argument isn't proven {bound_s}")
            orig_proven = fn.get("proven", ())
            if orig_proven and not fn.get("virtual"):
                owner_t = owner(checker.types, fn)
                for kind, bound_n, fast_n in orig_proven:
                    ok = (((base := expr_key(recv, checker)) is not None and bool(args)
                           and (a_iv := eval_iv(args[0], view, checker)) is not None and a_iv[0] >= 0
                           and proves_lt(args[0], getter_key(checker.types, fn, base, bound_n), view, checker))
                          if kind == "index"
                          else (len(args) >= 2 and not_eq(args[1], 0, view, checker)
                                and (kind != "safeDiv" or not_eq(args[1], -1, view, checker))))
                    cand = matching_fast_path(owner_t, fn, fast_n) if ok else None
                    if cand is not None:
                        node.values[fn_idx] = cand
                        break
            if may_mutate_props(node, checker, orig_proven):
                forget(cur, None)
        if feat.assigns:
            apply_assigns(node, cur, checker)

    def walk_code(code, cur: Env, ret_min: int | None) -> Env:
        if isinstance(code, list):
            out_items = []
            changed = False
            for item in code:
                if (isinstance(item, Core) and item.values is not None and item.feature.condition is not None
                        and not item.feature.loops):
                    cond = item.values[item.feature.order[item.feature.condition]]
                    then_i, else_i = guards(item.feature)
                    if then_i is not None and is_pure_expr(cond, checker) and (
                            static := eval_cond(cond, cur, checker)) is not None:
                        dead_i, live_i = (else_i, then_i) if static else (then_i, else_i)
                        if dead_i is not None:
                            changed = True
                            if live_i is not None:
                                live_v = item.values[live_i]
                                cur = walk_code(live_v, cur, ret_min)
                                out_items.extend(live_v if isinstance(live_v, list) else [live_v])
                            continue
                cur = walk_code(item, cur, ret_min)
                if runs_code(checker.types, item):  # what the statement ends goes now
                    forget(cur, None)
                out_items.append(item)
            if changed:
                code[:] = out_items
            return cur
        if not isinstance(code, Core) or code.values is None:
            return cur
        feat = code.feature
        if feat.handles is not None:
            _, g_i, h_i, c_i = feat.handles
            b_slot = break_envs[-1] if break_envs and break_envs[-1] is not None else None
            b_start = len(b_slot) if b_slot is not None else 0
            for idx, (part, multi) in enumerate(((code.values[g_i], False), (code.values[h_i], True),
                                                 (code.values[c_i], False))):
                b_fin = len(b_slot) if idx == 2 and b_slot is not None else b_start
                for sub in (part if multi else (part,)):
                    walk_code(sub, cur.copy(), ret_min)
                part_locs = assigned_locals(part, checker.types)
                for target_env in (cur, *(b_slot[b_start:b_fin] if idx == 2 and b_slot is not None and part else ())):
                    for loc in part_locs:
                        target_env.drop(rooted(loc))
                    forget(target_env, None)
            return cur
        if (lv := feat.annotation("exits")) is not None:
            if "loop" not in lv.words() and break_envs and break_envs[-1] is not None:
                break_envs[-1].append(cur.copy())
            return cur
        if feat.scrutinee is not None:
            walk_expr(code.values[feat.scrutinee], cur)
            arms = next(v for p, v in zip(feat.parameters, code.values) if p.has("matches") and p.takes == "code")
            outs = []
            has_default = False
            break_envs.append([])
            try:
                for arm in arms:
                    if arm.feature.generated == "unreachable":
                        has_default = True
                        continue
                    exh = arm.feature.annotation("exhaustive")
                    if exh is not None and "wildcard" in exh.words():
                        has_default = True
                    arm_stmts = next((v for p, v in zip(arm.feature.parameters, arm.values)
                                      if p.takes == "code" and not p.has("binds")), [])
                    arm_env = walk_code(arm_stmts, cur.copy(), ret_min)
                    if not ends(arm_stmts, "any"):
                        outs.append(arm_env)
            finally:
                outs.extend(break_envs.pop() or ())
            if not has_default:
                outs.append(cur.copy())
            if not outs:
                return cur
            return join(outs)
        if feat.loops:
            cond = code.values[feat.order[feat.condition]] if feat.condition is not None else None
            loop_env, assigned = cur.copy(), assigned_locals(code, checker.types)
            forget(loop_env, changes(code, checker))
            round_env = loop_env.copy()
            for loc in assigned:
                round_env.drop(rooted(loc))
            found = {loc: made for loc in {variable(each) for each in every(cond or [])} & assigned
                     if (made := loop_range(loc, code, cond, cur, round_env.copy(), checker)) is not None}
            for loc in assigned - found.keys():
                loop_env.drop(rooted(loc))
            loop_env.drop(lambda _: False, {loc: way for loc, (way, *_) in found.items()})
            loop_env.iv.update((loc, ends) for loc, (_, ends, *_) in found.items())
            if cond is not None:
                walk_expr(cond, loop_env)
            body_env = refine(loop_env, cond, True, checker) if cond is not None else loop_env.copy()
            for loc, (way, _, first, step) in found.items():
                low, high = body_env.range((loc,))
                body_env.iv[loc] = ((low, high - (high - first) % step) if way > 0
                                    else (low + (first - low) % step, high))
            break_envs.append(None)
            try:
                for p, v in zip(feat.parameters, code.values):
                    if p.has("loop"):
                        walk_code(v, body_env, ret_min)
                    elif p.guard is not None and isinstance(v, (Core, list)):
                        walk_expr(v, loop_env.copy())
            finally:
                break_envs.pop()
            return loop_env
        if feat.condition is not None:
            cond = code.values[feat.order[feat.condition]]
            walk_expr(cond, cur)
            then_i, else_i = guards(feat)
            if (static := eval_cond(cond, cur, checker)) is not None and then_i is not None:
                dead, live = (else_i, then_i) if static else (then_i, else_i)
                both_end = else_i is not None and ends(code.values[then_i], "any") and ends(code.values[else_i], "any")
                if dead is not None and not both_end:
                    old = code.values[dead]
                    if isinstance(old, list):
                        code.values[dead] = []
                    elif isinstance(old, Core) and len(old.values or ()) == 1 and isinstance(old.values[0], list):
                        code.values[dead] = Core(old.feature, [[]], code.word)
                return walk_code(code.values[live], cur, ret_min) if live is not None else cur
            t_in = refine(cur, cond, True, checker)
            e_in = refine(cur, cond, False, checker)
            t_env = walk_code(code.values[then_i], t_in, ret_min) if then_i is not None else t_in
            e_env = walk_code(code.values[else_i], e_in, ret_min) if else_i is not None else e_in
            t_e = then_i is not None and ends(code.values[then_i], "any")
            e_e = else_i is not None and ends(code.values[else_i], "any")
            return e_env if t_e and not e_e else (t_env if e_e and not t_e else join((t_env, e_env)))
        for p, v in zip(feat.parameters, code.values):
            if p.takes == "value" and isinstance(v, Core):
                walk_expr(v, cur)
            elif p.takes == "code" and isinstance(v, (Core, list)):
                cur = walk_code(v, cur, ret_min)
        if ret_min is not None and returns(code) and not checker.table.native:
            rv = next((v for p, v in zip(feat.parameters, code.values) if p.has("result")), None)
            if isinstance(rv, Core) and ((riv := eval_iv(rv, cur, checker)) is None or riv[0] < ret_min):
                raise CheckError(rv.word, "E0142", f"value isn't proven >= {ret_min}")
        if feat.assigns:
            apply_assigns(code, cur, checker)
        return cur

    walk_code(body, env, res_rng[0] if res_rng is not None else None)
