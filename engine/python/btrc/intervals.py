"""Abstract interval and symbolic relational domain for static bounds and divisor proofs.

Knows no btrc or target names; works only through `@bounds`, `@proven`, and `@logic` annotations.
Used by `bounds.py` to validate `@range` contracts, prove array indices and non-zero divisors,
and evaluate statically known branch conditions.
"""

from . import layout, releases
from .flow_analysis import every, variable
from .inference import Core
from .symbol_table import CheckError, Local, UserType, Word, value_parts

FLIP = {"lt": "ge", "ge": "lt", "le": "gt", "gt": "le", "eq": "ne", "ne": "eq"}
SWAP = {"lt": "gt", "gt": "lt", "le": "ge", "ge": "le", "eq": "eq", "ne": "ne"}


def const_int(checker, core: Core) -> int | None:
    """Compile-time integer value of a constant (literal, character, lossless widening,
    same-type coercion, or literal module constant), or None if not statically foldable."""
    while (core.feature.annotation("coercion") is not None and len(core.values) == 1
           and isinstance(core.values[0], Core)):
        if "lossless" not in core.feature.annotation("coercion").words():
            return None
        core = core.values[0]
    if ([p.takes for p in core.feature.parameters] == ["TypeName", "value"]
            and isinstance(core.values[1], Core) and core.values[1].type == core.type):
        return const_int(checker, core.values[1])
    if len(core.feature.parameters) == 1:
        p, v = core.feature.parameters[0], core.values[0]
        if p.takes == "Number" and v.text.isdecimal() and core.type and checker.types[core.type].mantissa is None:
            val = int(v.text)
            return -val if p.has("negative") else val
        if p.takes == "Character":
            return int(v.text)
    if len(core.values) == 1 and isinstance(core.values[0], Local) and core.values[0].module is not None:
        return core.values[0].const_value
    return None


def check_range_override(word: Word, own: dict, base: dict, base_word: str) -> None:
    """Enforces contravariant `@range` parameters and covariant `@range` returns on overrides/impls."""
    base_pr = {idx: (lo, hi) for idx, lo, hi in base.get("param_ranges", ())}
    for idx, lo, hi in own.get("param_ranges", ()):
        br = base_pr.get(idx)
        if br is None or br[0] < lo or (hi is not None and (br[1] is None or br[1] > hi)):
            raise CheckError(word, "E0142",
                             f"'{word.text}' adds tighter range on parameter {idx} than '{base_word}'")
    if (br := base.get("result_range")) is not None:
        orr = own.get("result_range")
        if orr is None or orr[0] < br[0] or (br[1] is not None and (orr[1] is None or orr[1] > br[1])):
            raise CheckError(word, "E0142", f"'{word.text}' must preserve result range of '{base_word}'")


class Env:
    """Abstract bounds state: closed intervals, strict `<` pairs, `!= const`, aliases, concrete types."""
    __slots__ = ("iv", "lt", "ne", "alias", "concrete")

    def __init__(self, iv=None, lt=None, ne=None, alias=None, concrete=None):
        self.iv = dict(iv or ())
        self.lt = set(lt or ())
        self.ne = set(ne or ())
        self.alias = dict(alias or ())
        self.concrete = dict(concrete or ())

    def copy(self) -> Env:
        return Env(self.iv, self.lt, self.ne, self.alias, self.concrete)


def type_iv(checker, ty_name: str | None) -> tuple[int, int] | None:
    if not ty_name:
        return None
    ty = checker.types.get(ty_name)
    if ty is None or ty.lowest is None or ty.mantissa is not None:
        return None
    return (ty.lowest, ty.highest)


def guards(feat) -> tuple[int | None, int | None]:
    then_i = next((i for i, p in enumerate(feat.parameters) if p.guard is True), None)
    else_i = next((i for i, p in enumerate(feat.parameters) if p.guard is False), None)
    return then_i, else_i


def unwrap_expr(core: Core) -> Core:
    while isinstance(core, Core) and core.values and len(core.values) == 1 and isinstance(core.values[0], Core):
        imp = core.feature.annotation("coercion")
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
    if len(cur.values) == 1 and cur.feature.parameters[0].takes == "Number" and not cur.values[0].text.isdecimal():
        return cur.values[0].text  # the length of a generic function's array, which is a type parameter
    if (parts := call_parts(cur)) is not None and parts[1].get("accessor") == "get" and not parts[3]:
        rl = recv_local(parts[2])
        return ("prop", rl, parts[1]["name"].rpartition(".")[2]) if rl is not None else None
    return None


def drop_matching(env: Env, pred) -> None:
    env.iv = {k: v for k, v in env.iv.items() if not pred(k)}
    env.lt = {(a, b) for a, b in env.lt if not pred(a) and not pred(b)}
    env.ne = {(k, c) for k, c in env.ne if not pred(k)}
    env.alias = {k: v for k, v in env.alias.items() if not pred(k) and not pred(v)}


def drop_local(env: Env, loc: Local) -> None:
    drop_matching(env, lambda k: k is loc or (isinstance(k, tuple) and k[1] is loc))
    env.concrete.pop(loc, None)


def assigned_locals(node, types=None) -> set[Local]:
    out = {loc for n in every(node) for p_i, _ in n.feature.assigns
           if (loc := n.values[p_i] if isinstance(n.values[p_i], Local)
               else variable(n.values[p_i], True)) is not None}
    if types is not None:
        out |= layout.mutated_locals(types, node, every, variable)
    return out


def _no_heap_reach(types, t_name: str | None, seen: set[str] | None = None) -> bool:
    """Whether a value of `t_name` can hold no heap references or raw native addresses."""
    vis = set() if seen is None else seen
    if not t_name or t_name in vis or (t := types.get(t_name)) is None:
        return False
    if t.heap or t.reference_counted or t.native:
        return False
    nxt = vis | {t_name}
    if isinstance(t, UserType):
        return all(_no_heap_reach(types, ft, nxt) for ft in value_parts(t))
    if t.instance_of is not None:
        return all(_no_heap_reach(types, e, nxt)
                   for a in t.arguments.values() for e in (a if isinstance(a, tuple) else (a,)))
    return True


def join_env(a: Env, b: Env) -> Env:
    iv = {k: (min(a.iv[k][0], b.iv[k][0]), max(a.iv[k][1], b.iv[k][1])) for k in a.iv if k in b.iv}
    alias = {k: v for k, v in a.alias.items() if b.alias.get(k) == v}
    concrete = {k: v for k, v in a.concrete.items() if b.concrete.get(k) == v}
    return Env(iv, a.lt & b.lt, a.ne & b.ne, alias, concrete)


def may_mutate_props(node: Core, checker, orig_proven=()) -> bool:
    """Whether `node` may mutate any object's property (such as a collection length)."""
    if node.feature.callable == "apply":
        return True
    if any(isinstance(place := node.values[p_i], Core) and (
            variable(place, True) is None and layout.root_value_local(checker.types, place) is None
            or not releases.quiet(checker.types, place.type)) for p_i, _ in node.feature.assigns):
        return True  # a field of an object changes, or the object that was in the place can end
    if node.feature.callable in ("reference", "bound"):
        return False
    if (parts := call_parts(node)) is None:
        return False
    _, fn, recv, args = parts
    owner_name = f"{fn['module']}.{fn['name'].rpartition('.')[0]}" if fn.get("module") else ""
    owner_t = (checker.types.generic.get(owner_name) or checker.types.get(owner_name)) if owner_name else None
    trusted = bool(owner_t is not None and owner_t.shape and owner_t.shape.get("native"))
    if trusted and fn.get("accessor") == "get" and fn.get("result_range"):
        return False
    fn_short = fn["name"].rpartition(".")[2]
    proven = orig_proven or fn.get("proven", ())
    is_idx = any(p[0] == "index" for p in proven) or (
        trusted and any(p[0] == "index" and p[2] == fn_short
                        for fns in owner_t.functions.values() for f in fns for p in f.get("proven", ())))
    if trusted and is_idx:
        res_t = checker.types.get(node.type)
        is_read = len(fn.get("parameters", ())) == 1 and res_t is not None and not res_t.void
        has_rc_arg = any(isinstance(a, Core) and a.type and checker.types[a.type].reference_counted for a in args)
        if is_read or not has_rc_arg:
            return False
    recv_type = recv.type if isinstance(recv, (Core, Local)) else None
    local = recv if isinstance(recv, Local) else layout.root_value_local(checker.types, recv)
    if (fn.get("object") and (not fn.get("mutating") or local is not None) and _no_heap_reach(checker.types, recv_type)
            and all(_no_heap_reach(checker.types, a.type) for a in args if isinstance(a, Core))):
        return False
    return bool(fn.get("object") or any(
        isinstance(a, Core) and a.type and checker.types[a.type].reference_counted for a in args))


def is_pure_expr(node: Core, checker) -> bool:
    """Whether evaluating `node` is guaranteed free of calls, assignments, throws, and side effects."""
    err_eff = checker.language.error_effect
    for sub in every(node):
        feat = sub.feature
        if feat.assigns or feat.callable in ("apply", "statements") or feat.handles is not None:
            return False
        if err_eff and err_eff in feat.effects:
            return False
        if call_parts(sub) is not None:
            return False
    return True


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
        cond = cur.values[cur.feature.order[cur.feature.condition]]
        ti, ei = guards(cur.feature)
        if ti is not None and ei is not None:
            a = eval_iv(cur.values[ti], refine(env, cond, True, checker), checker)
            b = eval_iv(cur.values[ei], refine(env, cond, False, checker), checker)
            return (min(a[0], b[0]), max(a[1], b[1])) if a is not None and b is not None else t_iv
    k = expr_key(cur)
    res = env.iv.get(k, t_iv) if k is not None else t_iv
    if k in env.alias and env.alias[k] in env.iv:
        res = (max(res[0], env.iv[env.alias[k]][0]), min(res[1], env.iv[env.alias[k]][1]))
    parts = call_parts(cur)
    if parts is not None and (rr := parts[1].get("result_range")):
        res = (max(res[0], rr[0]), min(res[1], rr[1] if rr[1] is not None else t_iv[1]))
    if k is not None or (parts is not None and parts[1].get("result_range")):
        return res if res[0] <= res[1] else t_iv
    if (role := cur.feature.bounds) in ("plus", "minus", "times", "bitAnd") and len(cur.values) == 2:
        la = eval_iv(cur.values[0], env, checker)
        lb = eval_iv(cur.values[1], env, checker)
        if la is not None and lb is not None:
            if role == "plus":
                lo, hi = la[0] + lb[0], la[1] + lb[1]
            elif role == "minus":
                lo, hi = la[0] - lb[1], la[1] - lb[0]
            elif role == "times":
                prods = (la[0] * lb[0], la[0] * lb[1], la[1] * lb[0], la[1] * lb[1])
                lo, hi = min(prods), max(prods)
            else:  # one that isn't negative clears every bit above its own
                lo, hi = (0, min(b for a, b in (la, lb) if a >= 0)) if max(la[0], lb[0]) >= 0 else t_iv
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
        sub = eval_cond(node.values[0], env, checker)
        return None if sub is None else not sub
    if node.feature.logic in ("conjunction", "disjunction"):
        a = eval_cond(node.values[0], env, checker)
        b = eval_cond(node.values[1], env, checker)
        short = node.feature.logic == "disjunction"
        if a is short or b is short:
            return short
        return (not short) if a is (not short) and b is (not short) else None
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


def changes(code, checker) -> bool:
    """Whether running `code`, or releasing what it leaves behind, may change any object's property."""
    return any(may_mutate_props(n, checker) for n in every(code)) or releases.runs_code(checker.types, code)


def refine(env: Env, cond: Core, truth: bool, checker) -> Env:
    """What is known where `cond` is `truth`, once what it has made is released."""
    out = refined(env, cond, truth, checker)
    if releases.runs_code(checker.types, cond):
        drop_matching(out, lambda k: isinstance(k, tuple))
    return out


def refined(env: Env, cond: Core, truth: bool, checker) -> Env:
    if not isinstance(cond, Core) or cond.values is None:
        return env.copy()
    if cond.feature.logic == "negation":
        return refine(env, cond.values[0], not truth, checker)
    if (cond.feature.logic == "conjunction" and truth) or (cond.feature.logic == "disjunction" and not truth):
        out = refine(env, cond.values[0], truth, checker)
        rhs = cond.values[1]
        for loc in assigned_locals(rhs, checker.types):
            drop_local(out, loc)
        if changes(rhs, checker):
            drop_matching(out, lambda k: isinstance(k, tuple))
        return refine(out, rhs, truth, checker)
    out, op = env.copy(), cond.feature.bounds
    if op not in FLIP or (cp := cmp_parts(cond, op if truth else FLIP[op], out, checker)) is None:
        return out
    op, a_n, b_n, ai, bi, ak, bk = cp
    if op in ("lt", "le"):
        step = 1 if op == "lt" else 0
        if ak is not None:
            tighten(out, ak, ai[0], bi[1] - step, checker)
            rhs = bk if op == "lt" else None
            if op == "le" and (inner := unwrap_expr(b_n)).feature.bounds == "minus":
                if const_int(checker, inner.values[1]) == 1:
                    y_iv = eval_iv(inner.values[0], out, checker)
                    it_iv = type_iv(checker, inner.type)
                    if y_iv is not None and it_iv is not None and y_iv[0] - 1 >= it_iv[0]:
                        rhs = expr_key(inner.values[0])
            if rhs is not None and rhs != ak:
                out.lt |= {(ak, rhs), *({(ak, out.alias[rhs])} if rhs in out.alias and out.alias[rhs] != ak else ())}
        if bk is not None:
            tighten(out, bk, ai[0] + step, bi[1], checker)
    elif op == "eq":
        for k in (ak, bk):
            if k is not None:
                tighten(out, k, max(ai[0], bi[0]), min(ai[1], bi[1]), checker)
    elif op == "ne":
        for k, other in ((ak, bi), (bk, ai)):
            if k is not None and other[0] == other[1]:
                c = other[0]
                out.ne.add((k, c))
                cur = out.iv.get(k) or (type_iv(checker, k.type) if isinstance(k, Local) else None)
                if cur is not None and c in (cur[0], cur[1]) and cur[0] < cur[1]:
                    out.iv[k] = (c + 1, cur[1]) if cur[0] == c else (cur[0], c - 1)
    return out


def checked_index(env: Env, index: Core, bound, checker) -> None:
    """What is known after a call that raises an error where `index` isn't less than `bound`, a property."""
    low = max((eval_iv(index, env, checker) or (0, 0))[0], 0) + 1
    env.iv[bound] = max(env.iv[bound][0], low) if bound in env.iv else low, env.iv.get(bound, (0, 2**63 - 1))[1]
    if isinstance(key := expr_key(index), Local):
        tighten(env, key, 0, env.iv[bound][1] - 1, checker)
        env.lt |= {(key, bound), *({(env.alias[key], bound)} if key in env.alias else ())}


def constant(core: Core, code: str = "E0118", message: str = "", types=None, allow_ctor: bool = False,
             req_cat: str | None = None, target=None, refs: list[str] | None = None) -> None:
    """The value of a module's variable is worked out wherever the variable is read, so it calls
    nothing and reads only other such variables."""
    msg = message or "the value of a module's constant is made of numbers, operators and other constants"
    if core.feature.callable or core.feature.effects:
        raise CheckError(core.word, code, msg)
    if req_cat is not None and types is not None and core.type:
        ct = types.get(core.type)
        if ct is not None and req_cat not in ct.categories:
            raise CheckError(core.word, code, msg)
    has_type = any(p.takes == "TypeName" for p in core.feature.parameters)
    if has_type and types is not None and (named := layout.static_field(types, core)) and not named[2]:
        raise CheckError(core.word, code, msg)
    ok_ctor = (allow_ctor and types is not None and bool(core.type)
               and (rt := types.get(core.type)) is not None and not rt.heap and not rt.reference_counted
               and any(p.takes == "Function" and isinstance(v, dict) and v.get("memberwise")
                       and not v.get("effects") for p, v in zip(core.feature.parameters, core.values)))
    if target is not None and not layout.static_node_ok(core, types, target, ok_ctor):
        raise CheckError(core.word, code, msg)
    for parameter, value in zip(core.feature.parameters, core.values):
        is_field = parameter.takes == "Field" and not has_type
        if (parameter.takes == "Function" and not ok_ctor) or is_field:
            raise CheckError(core.word, code, msg)
        if isinstance(value, Local):
            if value.module is None or (target is not None and refs is None and not value.static_ok):
                raise CheckError(core.word, code, msg)
            if refs is not None:
                refs.append(value.text)
        for each in value if isinstance(value, list) else [value]:
            if isinstance(each, Core):
                constant(each, code, msg, types, allow_ctor, req_cat, target, refs)
