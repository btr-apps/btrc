"""Static bounds and divisor proof pass: `@range` validation and override checking, `@inline`
devirtualization, `@proven` fast-path rewriting, and statically-dead branch elimination.

Runs after `ownership.check()` and before `effects.summarize()`, so proven `@inline @realtime`
fast paths (such as unchecked indexing and non-zero division) eliminate throws before effect
verification. Delegates the abstract interval/relational domain to `intervals.py`.
"""

from . import layout, ownership
from .flow_analysis import ends, every, variable
from .inference import Core
from .intervals import (
    Env, assigned_locals, call_parts, changes, const_int, drop_local, drop_matching, eval_cond, eval_iv, expr_key,
    guards, is_pure_expr, join_env, may_mutate_props, not_eq, proves_lt, recv_local, refine,
    type_iv, unwrap_expr,
)
from .loader import VALUE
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


def is_unit_step(loc: Local, loop_node: Core, delta: int, checker, nodes: list[Core]) -> bool:
    """True iff `loc` is assigned exactly once in `loop_node`, not inside a nested loop, by `loc +/- 1`."""
    count = 0
    want = "plus" if delta > 0 else "minus"
    for n in nodes:
        if n is not loop_node and n.feature.loops and loc in assigned_locals(n):
            return False
        if n.feature.assigns and variable(n.values[n.feature.assigns[0][0]], True) is loc:
            v_i = n.feature.assigns[0][1]
            if v_i is None or (rhs := unwrap_expr(n.values[v_i])).feature.bounds != want:
                return False
            if variable(rhs.values[0]) is not loc or const_int(checker, rhs.values[1]) != abs(delta):
                return False
            count += 1
    return count == 1


def cond_bounds_upper(node: Core, loc: Local) -> bool:
    if isinstance(node, Core) and node.values is not None and node.feature.logic == "conjunction":
        return cond_bounds_upper(node.values[0], loc) or cond_bounds_upper(node.values[1], loc)
    if isinstance(node, Core) and node.values is not None and (op := node.feature.bounds) in ("lt", "gt"):
        side = node.values[0 if op == "lt" else 1]
        return side.type == loc.type and variable(unwrap_expr(side)) is loc
    return False


def devirtualize_inline(node: Core, fn_idx: int, fn: dict, recv, env: Env, checker) -> dict:
    """Replaces a virtual interface call with its unconstrained `@inline` concrete method when known."""
    if not fn.get("virtual") or (rl := recv_local(recv)) is None or rl not in env.concrete:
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
        lhs = node.values[p_i]
        if (loc := lhs if isinstance(lhs, Local) else variable(lhs, True)) is None:
            if (root := layout.root_value_local(checker.types, lhs)) is not None:
                drop_local(cur, root)
        if loc is not None and loc.module is None and not loc.boxed:
            rhs = node.values[v_i] if v_i is not None and isinstance(node.values[v_i], Core) else None
            rhs_iv = eval_iv(rhs, cur, checker) if rhs is not None else None
            rhs_k = expr_key(rhs) if rhs is not None else None
            in_r = unwrap_expr(rhs) if rhs is not None else None
            lt_rhs = None
            if (in_r is not None and in_r.feature.bounds == "minus"
                    and (yk := expr_key(in_r.values[0])) is not None and yk is not loc
                    and (dk := const_int(checker, in_r.values[1])) is not None and dk >= 1):
                y_iv = eval_iv(in_r.values[0], cur, checker)
                rt_iv = type_iv(checker, in_r.type)
                if y_iv is not None and rt_iv is not None and y_iv[0] - dk >= rt_iv[0] and y_iv[1] - dk <= rt_iv[1]:
                    lt_rhs = yk
            ct_r = checker.types.get(in_r.type) if in_r is not None and in_r.type and in_r.type != loc.type else None
            concrete = in_r.type if isinstance(ct_r, UserType) and ct_r.heap else None
            if concrete is None and isinstance(rhs_k, Local) and rhs_k in cur.concrete and loc.type == rhs_k.type:
                concrete = cur.concrete[rhs_k]
            drop_local(cur, loc)
            if rhs_iv is not None:
                cur.iv[loc] = rhs_iv
            if rhs_k is not None and rhs_k is not loc:
                cur.alias[loc] = rhs_k
            if lt_rhs is not None:
                cur.lt |= {(loc, lt_rhs), *({(loc, cur.alias[lt_rhs])}
                                            if lt_rhs in cur.alias and cur.alias[lt_rhs] is not loc else ())}
            if concrete is not None:
                cur.concrete[loc] = concrete
    if may_mutate_props(node, checker):
        drop_matching(cur, lambda k: isinstance(k, tuple))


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
                env.iv[loc] = (lo, top)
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
    return env


def check(checker, declaration: Core) -> None:
    """Validates `@range`/`@proven`, proves bounds and divisors, and rewrites proven calls."""
    fn_node = within(declaration, lambda p: p.has("body"))
    env = seed_env(checker, declaration, fn_node)
    res_rng = checker.table.own.get("result_range")
    break_envs: list[list[Env] | None] = []
    walked: dict[int, Core] = {}  # the expressions that were checked where they run, by id

    def walk_expr(node, cur: Env) -> None:
        if isinstance(node, list):
            for e in node:
                walk_expr(e, cur)
            return
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return
        walked[id(node)] = node
        feat = node.feature
        if feat.callable == "statements" and node.closure is not None:
            sub = Env({c: cur.iv[c] for c in node.closure.get("captures", ()) if not c.boxed and c in cur.iv})
            walk_code(next(v for p, v in zip(feat.parameters, node.values) if p.has("body")), sub, None)
            if may_mutate_props(node, checker):
                drop_matching(cur, lambda k: isinstance(k, tuple))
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
            if may_mutate_props(node, checker):
                drop_matching(cur, lambda k: isinstance(k, tuple))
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
                            drop_local(cur, loc)
                        if changes(sub_node, checker):
                            drop_matching(cur, lambda k: isinstance(k, tuple))
            return
        operands = [v for v in node.values if isinstance(v, (Core, list))]
        for n, v in enumerate(operands):
            # A read without a check can run after a later operand, because only what can throw goes before a statement.
            if any(changes(later, checker) for later in operands[n + 1:]):
                drop_matching(cur, lambda k: isinstance(k, tuple))
            walk_expr(v, cur)
        orig_proven = ()
        if (parts := call_parts(node)) is not None:
            fn_idx, fn, recv, args = parts
            fn = devirtualize_inline(node, fn_idx, fn, recv, cur, checker)
            ml = recv if isinstance(recv, Local) else layout.root_value_local(checker.types, recv)
            if fn.get("mutating") and ml is not None:
                drop_local(cur, ml)
            for r_idx, lo, hi in fn.get("param_ranges", ()):
                if r_idx < len(args) and ((a_iv := eval_iv(args[r_idx], cur, checker)) is None
                                          or a_iv[0] < lo or (hi is not None and a_iv[1] > hi)):
                    bound_s = f"[{lo}, {hi}]" if hi is not None else f">= {lo}"
                    raise CheckError(args[r_idx].word, "E0142", f"argument isn't proven {bound_s}")
            orig_proven = fn.get("proven", ())
            if orig_proven and not fn.get("virtual"):
                owner_name = f"{fn['module']}.{fn['name'].rpartition('.')[0]}"
                owner_t = checker.types.generic.get(owner_name) or checker.types.get(owner_name)
                for kind, bound_n, fast_n in orig_proven:
                    ok = (((rl := recv_local(recv)) is not None and bool(args)
                           and (a_iv := eval_iv(args[0], cur, checker)) is not None and a_iv[0] >= 0
                           and proves_lt(args[0], ("prop", rl, bound_n), cur, checker)) if kind == "index"
                          else (len(args) >= 2 and not_eq(args[1], 0, cur, checker)
                                and (kind != "safeDiv" or not_eq(args[1], -1, cur, checker))))
                    cand = matching_fast_path(owner_t, fn, fast_n) if ok else None
                    if cand is not None:
                        node.values[fn_idx] = {**cand, "entry": True} if fn.get("entry") else cand
                        break
        if feat.assigns:
            apply_assigns(node, cur, checker)
        elif may_mutate_props(node, checker, orig_proven):
            drop_matching(cur, lambda k: isinstance(k, tuple))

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
                    drop_matching(cur, lambda k: isinstance(k, tuple))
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
                        drop_local(target_env, loc)
                    drop_matching(target_env, lambda k: isinstance(k, tuple))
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
            merged = outs[0]
            for nxt in outs[1:]:
                merged = join_env(merged, nxt)
            return merged
        if feat.loops:
            cond = code.values[feat.order[feat.condition]] if feat.condition is not None else None
            all_n = every(code)
            loop_env = cur.copy()
            if changes(code, checker):
                drop_matching(loop_env, lambda k: isinstance(k, tuple))
            assigned = assigned_locals(code, checker.types)
            for loc in assigned:
                old_iv = cur.iv.get(loc)
                old_lt = {(a, b) for a, b in loop_env.lt if a is loc}
                t_iv = type_iv(checker, loc.type)
                drop_local(loop_env, loc)
                if (t_iv and old_iv and old_iv[0] >= 0 and cond is not None
                        and is_unit_step(loc, code, 1, checker, all_n) and cond_bounds_upper(cond, loc)):
                    loop_env.iv[loc] = (old_iv[0], t_iv[1])
                if (t_iv and t_iv[0] < 0 and old_lt and cond is not None
                        and is_unit_step(loc, code, -1, checker, all_n)
                        and refine(Env(), cond, True, checker).iv.get(loc, t_iv)[0] >= 0):
                    loop_env.lt |= old_lt
            if cond is not None:
                walk_expr(cond, loop_env)
            body_env = refine(loop_env, cond, True, checker) if cond is not None else loop_env.copy()
            break_envs.append(None)
            try:
                for p, v in zip(feat.parameters, code.values):
                    if p.has("loop"):
                        walk_code(v, body_env, ret_min)
                    elif v is not cond:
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
                if dead is not None and both_end:
                    walked.update((id(each), each) for each in every(code.values[dead]))
                elif dead is not None:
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
            return e_env if t_e and not e_e else (t_env if e_e and not t_e else join_env(t_env, e_env))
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
        if each.feature.kind == VALUE and id(each) not in walked:
            walk_expr(each, Env())
