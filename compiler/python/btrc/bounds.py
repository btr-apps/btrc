"""Static interval and symbolic bounds proofs: `@range` checking, `@inline` devirtualization,
`@proven` fast-path rewriting, and statically-dead branch elimination.

Runs after `ownership.check()` and before `effects.summarize()`, so proven `@inline @realtime`
fast paths (such as unchecked indexing and non-zero division) eliminate throws before effect
verification. Knows no btrc or target names; works only through `@bounds`, `@proven`, and `@logic`.
"""

from __future__ import annotations

from .flow_analysis import ends, every, variable
from .inference import Core
from .rules import const_int, returns, within
from .symbol_table import CheckError, Local, UserType

FLIP = {"lt": "ge", "ge": "lt", "le": "gt", "gt": "le", "eq": "ne", "ne": "eq"}
SWAP = {"lt": "gt", "gt": "lt", "le": "ge", "ge": "le", "eq": "eq", "ne": "ne"}


class Env:
    """Abstract bounds state: closed intervals, strict `<` pairs, `!= const`, aliases, concrete types."""
    __slots__ = ("iv", "lt", "ne", "alias", "concrete")

    def __init__(self, iv=None, lt=None, ne=None, alias=None, concrete=None):
        self.iv, self.lt, self.ne = dict(iv or ()), set(lt or ()), set(ne or ())
        self.alias, self.concrete = dict(alias or ()), dict(concrete or ())

    def copy(self) -> Env:
        return Env(self.iv, self.lt, self.ne, self.alias, self.concrete)


def type_iv(checker, ty_name: str | None) -> tuple[int, int] | None:
    if not ty_name or (t := checker.types.get(ty_name)) is None or t.lowest is None or t.mantissa is not None:
        return None
    return (t.lowest, t.highest)


def guards(feat) -> tuple[int | None, int | None]:
    return (next((i for i, p in enumerate(feat.parameters) if p.guard is True), None),
            next((i for i, p in enumerate(feat.parameters) if p.guard is False), None))


def unwrap_expr(core: Core) -> Core:
    while isinstance(core, Core) and core.values and len(core.values) == 1 and isinstance(core.values[0], Core):
        imp = core.feature.annotation("implicit")
        if not (core.feature.cast or (imp is not None and "lossless" in imp.words())):
            break
        core = core.values[0]
    return core


def call_parts(node: Core):
    fn_idx = next((i for i, p in enumerate(node.feature.parameters)
                   if p.takes == "Function" and not p.has("declares") and isinstance(node.values[i], dict)), None)
    if fn_idx is None:
        return None
    fn = node.values[fn_idx]
    arg_idx = next((i for i, p in enumerate(node.feature.parameters) if p.takes == "Arguments"), None)
    vals = [v for i, (p, v) in enumerate(zip(node.feature.parameters, node.values))
            if i != fn_idx and (p.takes == "value" or (p.takes == "Variable" and not p.has("declares")))]
    recv = vals[0] if fn.get("object") and vals else None
    args = node.values[arg_idx] if arg_idx is not None else (vals[1:] if fn.get("object") else vals)
    return fn_idx, fn, recv, args


def recv_local(recv) -> Local | None:
    loc = recv if isinstance(recv, Local) else (variable(unwrap_expr(recv)) if isinstance(recv, Core) else None)
    return loc if loc is not None and loc.module is None and not loc.boxed else None


def expr_key(node: Core):
    cur = unwrap_expr(node)
    if (loc := variable(cur)) is not None and loc.module is None and not loc.boxed:
        return loc
    if (parts := call_parts(cur)) is not None and parts[1].get("accessor") == "get" and not parts[3]:
        return ("prop", rl, parts[1]["name"].rpartition(".")[2]) if (rl := recv_local(parts[2])) is not None else None
    return None


def drop_matching(env: Env, pred) -> None:
    env.iv = {k: v for k, v in env.iv.items() if not pred(k)}
    env.lt = {(a, b) for a, b in env.lt if not pred(a) and not pred(b)}
    env.ne = {(k, c) for k, c in env.ne if not pred(k)}
    env.alias = {k: v for k, v in env.alias.items() if not pred(k) and not pred(v)}


def drop_local(env: Env, loc: Local) -> None:
    drop_matching(env, lambda k: k is loc or (isinstance(k, tuple) and k[1] is loc))
    env.concrete.pop(loc, None)


def assigned_locals(node) -> set[Local]:
    return {loc for n in every(node) if n.feature.assigns
            and (loc := variable(n.values[n.feature.assigns[0][0]], True)) is not None}


def join_env(a: Env, b: Env) -> Env:
    iv = {k: (min(a.iv[k][0], b.iv[k][0]), max(a.iv[k][1], b.iv[k][1])) for k in a.iv if k in b.iv}
    return Env(iv, a.lt & b.lt, a.ne & b.ne, {k: v for k, v in a.alias.items() if b.alias.get(k) == v},
               {k: v for k, v in a.concrete.items() if b.concrete.get(k) == v})


def eval_iv(node: Core, env: Env, checker) -> tuple[int, int] | None:
    if not isinstance(node, Core) or node.values is None:
        return None
    if (c := const_int(checker, node)) is not None:
        return (c, c)
    if (cur := unwrap_expr(node)) is not node:
        return eval_iv(cur, env, checker)
    if (t_iv := type_iv(checker, cur.type)) is None:
        return None
    if cur.feature.condition is not None:
        cond, (ti, ei) = cur.values[cur.feature.order[cur.feature.condition]], guards(cur.feature)
        if ti is not None and ei is not None:
            a, b = eval_iv(cur.values[ti], refine(env, cond, True, checker), checker), eval_iv(
                cur.values[ei], refine(env, cond, False, checker), checker)
            return (min(a[0], b[0]), max(a[1], b[1])) if a is not None and b is not None else t_iv
    k = expr_key(cur)
    res = env.iv.get(k, t_iv) if k is not None else t_iv
    if k in env.alias and env.alias[k] in env.iv:
        res = (max(res[0], env.iv[env.alias[k]][0]), min(res[1], env.iv[env.alias[k]][1]))
    if (parts := call_parts(cur)) is not None and (rr := parts[1].get("result_range")):
        res = (max(res[0], rr[0]), min(res[1], rr[1] if rr[1] is not None else t_iv[1]))
    if k is not None or (parts is not None and parts[1].get("result_range")):
        return res if res[0] <= res[1] else t_iv
    if (role := cur.feature.bounds) in ("plus", "minus", "times", "bitAnd") and len(cur.values) == 2:
        la, lb = eval_iv(cur.values[0], env, checker), eval_iv(cur.values[1], env, checker)
        if la is not None and lb is not None:
            lo, hi = (
                (la[0] + lb[0], la[1] + lb[1]) if role == "plus"
                else (la[0] - lb[1], la[1] - lb[0]) if role == "minus"
                else (min(p := (la[0] * lb[0], la[0] * lb[1], la[1] * lb[0], la[1] * lb[1])), max(p))
                if role == "times" else ((0, min(la[1], lb[1])) if la[0] >= 0 and lb[0] >= 0 else t_iv))
            return (lo, hi) if t_iv[0] <= lo and hi <= t_iv[1] else t_iv
    return t_iv


def not_eq(node: Core, target: int, env: Env, checker) -> bool:
    if (iv := eval_iv(node, env, checker)) is not None and (iv[1] < target or iv[0] > target):
        return True
    k = expr_key(node)
    return k is not None and ((k, target) in env.ne or (k in env.alias and (env.alias[k], target) in env.ne))


def proves_lt(a_node: Core, b_key, env: Env, checker) -> bool:
    a_iv, b_iv = eval_iv(a_node, env, checker), env.iv.get(b_key)
    if a_iv is not None and b_iv is not None and a_iv[1] < b_iv[0]:
        return True
    if (ak := expr_key(a_node)) is None:
        return False
    cands = {ak, *([env.alias[ak]] if ak in env.alias else ())}
    targets = {b_key, *(k for k, v in env.alias.items() if v == b_key)}
    return any((c, t) in env.lt for c in cands for t in targets)


def cmp_parts(node: Core, op: str, env: Env, checker):
    a_n, b_n = node.values[0], node.values[1]
    ai, bi = eval_iv(a_n, env, checker), eval_iv(b_n, env, checker)
    if ai is None or bi is None:
        return None
    ak, bk = expr_key(a_n), expr_key(b_n)
    return (SWAP[op], b_n, a_n, bi, ai, bk, ak) if op in ("gt", "ge") else (op, a_n, b_n, ai, bi, ak, bk)


def eval_cond(node: Core, env: Env, checker) -> bool | None:
    if not isinstance(node, Core) or node.values is None:
        return None
    if node.feature.logic == "negation":
        return None if (sub := eval_cond(node.values[0], env, checker)) is None else not sub
    if node.feature.logic in ("conjunction", "disjunction"):
        a, b = eval_cond(node.values[0], env, checker), eval_cond(node.values[1], env, checker)
        s = node.feature.logic == "disjunction"
        return s if (a is s or b is s) else (not s if a is (not s) and b is (not s) else None)
    if (op := node.feature.bounds) not in FLIP or (cp := cmp_parts(node, op, env, checker)) is None:
        return None
    op, a_n, b_n, ai, bi, ak, bk = cp
    lt_ab = bk is not None and proves_lt(a_n, bk, env, checker)
    lt_ba = ak is not None and proves_lt(b_n, ak, env, checker)
    if op in ("lt", "le"):
        yes = (ai[1] < bi[0] if op == "lt" else ai[1] <= bi[0]) or lt_ab
        no = (ai[0] >= bi[1] if op == "lt" else ai[0] > bi[1]) or lt_ba
        return True if yes else (False if no else None)
    eq = (True if ai[0] == ai[1] == bi[0] == bi[1] else False if (
        ai[1] < bi[0] or ai[0] > bi[1] or lt_ab or lt_ba
        or (bi[0] == bi[1] and not_eq(a_n, bi[0], env, checker))
        or (ai[0] == ai[1] and not_eq(b_n, ai[0], env, checker))) else None)
    return eq if op == "eq" else (None if eq is None else not eq)


def tighten(env: Env, key, lo: int, hi: int, checker) -> None:
    cur = env.iv.get(key) or (type_iv(checker, key.type) if isinstance(key, Local) else None)
    if cur is not None and (lo2 := max(cur[0], lo)) <= (hi2 := min(cur[1], hi)):
        env.iv[key] = (lo2, hi2)


def refine(env: Env, cond: Core, truth: bool, checker) -> Env:
    if not isinstance(cond, Core) or cond.values is None:
        return env.copy()
    if cond.feature.logic == "negation":
        return refine(env, cond.values[0], not truth, checker)
    if (cond.feature.logic == "conjunction" and truth) or (cond.feature.logic == "disjunction" and not truth):
        return refine(refine(env, cond.values[0], truth, checker), cond.values[1], truth, checker)
    out, op = env.copy(), cond.feature.bounds
    if op not in FLIP or (cp := cmp_parts(cond, op if truth else FLIP[op], out, checker)) is None:
        return out
    op, a_n, b_n, ai, bi, ak, bk = cp
    if op in ("lt", "le"):
        step = 1 if op == "lt" else 0
        if ak is not None:
            tighten(out, ak, ai[0], bi[1] - step, checker)
            rhs = bk if op == "lt" else (
                expr_key(inner.values[0]) if (inner := unwrap_expr(b_n)).feature.bounds == "minus"
                and const_int(checker, inner.values[1]) == 1 else None)
            if rhs is not None:
                out.lt |= {(ak, rhs), *({(ak, out.alias[rhs])} if rhs in out.alias else ())}
        if bk is not None:
            tighten(out, bk, ai[0] + step, bi[1], checker)
    elif op == "eq":
        for k in (ak, bk):
            if k is not None:
                tighten(out, k, max(ai[0], bi[0]), min(ai[1], bi[1]), checker)
    elif op == "ne":
        for k, other in ((ak, bi), (bk, ai)):
            if k is not None and other[0] == other[1]:
                out.ne.add((k, c := other[0]))
                cur = out.iv.get(k) or (type_iv(checker, k.type) if isinstance(k, Local) else None)
                if cur is not None and c in (cur[0], cur[1]) and cur[0] < cur[1]:
                    out.iv[k] = (c + 1, cur[1]) if cur[0] == c else (cur[0], c - 1)
    return out


def is_unit_step(loc: Local, loop_node: Core, delta: int, checker) -> bool:
    """True iff `loc` is assigned exactly once in `loop_node`, not inside a nested loop, by `loc +/- 1`."""
    count, want = 0, "plus" if delta > 0 else "minus"
    for n in every(loop_node):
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
    """Replaces a virtual interface call with its `@inline` concrete implementation when known."""
    if not fn.get("virtual") or (rl := recv_local(recv)) is None or rl not in env.concrete:
        return fn
    ct, ifc = checker.types.get(env.concrete[rl]), checker.types.get(rl.type)
    if not isinstance(ct, UserType) or not isinstance(ifc, UserType):
        return fn
    mname, acc, want_sig = fn["name"].rpartition(".")[2], fn.get("accessor", ""), ifc.signature(fn)
    cand = next((f for f in ct.functions.get(mname, ()) if f.get("accessor", "") == acc
                 and f.get("inline") and ct.signature(f) == want_sig), None)
    if cand is not None:
        node.values[fn_idx] = cand
        node.types.update(ct.arguments)
    return cand or fn


def may_mutate_props(node: Core, checker, orig_proven=()) -> bool:
    if node.feature.callable == "apply" or any(
            not isinstance(node.values[p_i], Local) and variable(node.values[p_i], True) is None
            for p_i, _ in node.feature.assigns):
        return True
    if (parts := call_parts(node)) is None:
        return False
    _, fn, _, args = parts
    if fn.get("accessor") == "get" or any(p[0] == "index" for p in (orig_proven or fn.get("proven", ()))):
        return False
    return bool(fn.get("object") or any(
        isinstance(a, Core) and a.type and checker.types[a.type].reference_counted for a in args))


def seed_env(checker, declaration: Core, fn_node: Core | None) -> Env:
    """Validates `@range`/`@proven` on the declaration and returns its seeded entry `Env`."""
    own, env, word = checker.table.own, Env(), checker.declared or declaration.word
    params = [x for p, v in (zip(fn_node.feature.parameters, fn_node.values) if fn_node is not None else ())
              if p.takes == "code" and not p.has("body") for n in every(v)
              for pp, x in zip(n.feature.parameters, n.values) if pp.has("declares") and isinstance(x, Local)]
    for idx, lo, hi in own.get("param_ranges", ()):
        if idx < len(params):
            loc, t_iv = params[idx], type_iv(checker, params[idx].type)
            top = t_iv[1] if (t_iv is not None and hi is None) else hi
            if t_iv is None or lo < t_iv[0] or top > t_iv[1] or lo > top:
                raise CheckError(word, "E0142", f"invalid range for '{loc.text}'")
            env.iv[loc] = (lo, top)
    if (rr := own.get("result_range")) is not None:
        if (t_iv := type_iv(checker, checker.result)) is None or rr[0] < t_iv[0] or rr[0] > t_iv[1]:
            raise CheckError(word, "E0142", "invalid result range")
    if own.get("proven") and checker.table.owner is not None:
        owner_t = checker.types[checker.table.owner]
        for kind, bound_n, fast_n in own["proven"]:
            if not owner_t.functions.get(fast_n):
                raise CheckError(word, "E0142", f"unknown fast path '{fast_n}'")
            if kind == "index" and bound_n not in owner_t.functions and bound_n not in owner_t.fields:
                raise CheckError(word, "E0142", f"unknown bound '{bound_n}'")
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

    def walk_expr(node, cur: Env) -> None:
        if isinstance(node, list):
            for e in node:
                walk_expr(e, cur)
            return
        if not isinstance(node, Core) or node.values is None or node.feature.table:
            return
        if node.feature.callable == "statements" and node.closure is not None:
            sub = Env({c: cur.iv[c] for c in node.closure.get("captures", ()) if not c.boxed and c in cur.iv})
            walk_code(next(v for p, v in zip(node.feature.parameters, node.values) if p.has("body")), sub, None)
            return
        if node.feature.condition is not None:
            c_idx = node.feature.order[node.feature.condition]
            walk_expr(cond := node.values[c_idx], cur)
            for i, p in enumerate(node.feature.parameters):
                if i != c_idx and isinstance(node.values[i], (Core, list)):
                    walk_expr(node.values[i], refine(cur, cond, p.guard, checker) if p.guard is not None else cur)
            return
        for v in node.values:
            if isinstance(v, (Core, list)):
                walk_expr(v, cur)
        if node.feature.callable == "apply":
            drop_matching(cur, lambda k: isinstance(k, tuple))
        elif (parts := call_parts(node)) is not None:
            fn_idx, fn, recv, args = parts
            fn = devirtualize_inline(node, fn_idx, fn, recv, cur, checker)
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
                    cand = next((f for f in (owner_t.functions.get(fast_n, ()) if owner_t else ())
                                 if len(f["parameters"]) == len(fn["parameters"])), None)
                    if ok and cand is not None:
                        node.values[fn_idx] = cand
                        break
            if may_mutate_props(node, checker, orig_proven):
                drop_matching(cur, lambda k: isinstance(k, tuple))

    def walk_code(code, cur: Env, ret_min: int | None) -> Env:
        if isinstance(code, list):
            for item in code:
                cur = walk_code(item, cur, ret_min)
            return cur
        if not isinstance(code, Core) or code.values is None:
            return cur
        feat = code.feature
        if feat.handles is not None:
            _, g_i, h_i, c_i = feat.handles
            walk_code(code.values[g_i], cur.copy(), ret_min)
            for src, run_h in ((code.values[g_i], True), (code, False)):
                for loc in assigned_locals(src):
                    drop_local(cur, loc)
                drop_matching(cur, lambda k: isinstance(k, tuple))
                for h in ([*code.values[h_i], code.values[c_i]] if run_h else ()):
                    walk_code(h, cur.copy(), ret_min)
            return cur
        if feat.loops:
            cond = code.values[feat.order[feat.condition]] if feat.condition is not None else None
            all_n, loop_env = every(code), cur.copy()
            if any(may_mutate_props(n, checker) for n in all_n):
                drop_matching(loop_env, lambda k: isinstance(k, tuple))
            for loc in assigned_locals(code):
                old_iv, old_lt = cur.iv.get(loc), {(a, b) for a, b in loop_env.lt if a is loc}
                t_iv = type_iv(checker, loc.type)
                drop_local(loop_env, loc)
                if (t_iv and old_iv and old_iv[0] >= 0 and cond is not None
                        and is_unit_step(loc, code, 1, checker) and cond_bounds_upper(cond, loc)):
                    loop_env.iv[loc] = (old_iv[0], t_iv[1])
                if (t_iv and t_iv[0] < 0 and old_lt and cond is not None and is_unit_step(loc, code, -1, checker)
                        and refine(Env(), cond, True, checker).iv.get(loc, t_iv)[0] >= 0):
                    loop_env.lt |= old_lt
            if cond is not None:
                walk_expr(cond, loop_env)
            body_env = refine(loop_env, cond, True, checker) if cond is not None else loop_env.copy()
            for p, v in zip(feat.parameters, code.values):
                if p.has("loop"):
                    walk_code(v, body_env, ret_min)
                elif p.guard is not None and isinstance(v, (Core, list)):
                    walk_expr(v, refine(loop_env, cond, p.guard, checker) if cond is not None else loop_env)
            return loop_env
        if feat.condition is not None:
            walk_expr(cond := code.values[feat.order[feat.condition]], cur)
            then_i, else_i = guards(feat)
            if (static := eval_cond(cond, cur, checker)) is not None and then_i is not None:
                dead, live = (else_i, then_i) if static else (then_i, else_i)
                if dead is not None:
                    code.values[dead] = [] if isinstance(code.values[dead], list) else Core(
                        checker.language.block_feat, [[]], code.word)
                return walk_code(code.values[live], cur, ret_min) if live is not None else cur
            t_in, e_in = refine(cur, cond, True, checker), refine(cur, cond, False, checker)
            t_env = walk_code(code.values[then_i], t_in, ret_min) if then_i is not None else t_in
            e_env = walk_code(code.values[else_i], e_in, ret_min) if else_i is not None else e_in
            t_e, e_e = then_i is not None and ends(code.values[then_i], "any"), else_i is not None and ends(
                code.values[else_i], "any")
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
        for p_i, v_i in feat.assigns:
            lhs = code.values[p_i]
            loc = lhs if isinstance(lhs, Local) else variable(lhs, True)
            if loc is not None and loc.module is None and not loc.boxed:
                rhs = code.values[v_i] if v_i is not None and isinstance(code.values[v_i], Core) else None
                rhs_iv, rhs_k = (eval_iv(rhs, cur, checker), expr_key(rhs)) if rhs is not None else (None, None)
                in_r = unwrap_expr(rhs) if rhs is not None else None
                lt_rhs = (yk if (in_r is not None and in_r.feature.bounds == "minus"
                                 and (yk := expr_key(in_r.values[0])) is not None
                                 and (dk := const_int(checker, in_r.values[1])) is not None and dk >= 1
                                 and (y_iv := eval_iv(in_r.values[0], cur, checker)) is not None
                                 and (t_iv := type_iv(checker, loc.type)) is not None and y_iv[0] - dk >= t_iv[0])
                          else None)
                drop_local(cur, loc)
                if rhs_iv is not None:
                    cur.iv[loc] = rhs_iv
                if rhs_k is not None and rhs_k is not loc:
                    cur.alias[loc] = rhs_k
                if lt_rhs is not None:
                    cur.lt |= {(loc, lt_rhs), *({(loc, cur.alias[lt_rhs])} if lt_rhs in cur.alias else ())}
                if in_r is not None and in_r.type and in_r.type != loc.type and isinstance(
                        checker.types.get(in_r.type), UserType):
                    cur.concrete[loc] = in_r.type
            elif lhs is not None and not isinstance(lhs, Local):
                drop_matching(cur, lambda k: isinstance(k, tuple))
        return cur

    walk_code(body, env, res_rng[0] if res_rng is not None else None)
