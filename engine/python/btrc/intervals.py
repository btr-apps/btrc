"""What the code of a function says about its integers, for static bounds and divisor proofs.

Knows no btrc or target names; works only through `@bounds`, `@proven`, and `@logic` annotations.
Used by `bounds.py` to validate `@range` contracts, prove array indices and non-zero divisors,
and evaluate statically known branch conditions. inequalities.py keeps what is known.
"""

from collections.abc import Callable

from . import constant_rules, layout, releases
from .flow_analysis import every, variable
from .inequalities import UNKNOWN, Env, Sum, join, number, only, plus, times
from .inference import Core
from .symbol_table import CheckError, Local, UserType, Word, value_parts

FLIP = {"lt": "ge", "ge": "lt", "le": "gt", "gt": "le", "eq": "ne", "ne": "eq"}
SWAP = {"lt": "gt", "gt": "lt", "le": "ge", "ge": "le", "eq": "eq", "ne": "ne"}


def const_int(checker, core: Core) -> int | None:
    """Compile-time integer value of a constant (literal, character, lossless widening,
    same-type coercion, or literal module constant), or None if not statically foldable."""
    core = unwrap_expr(core)
    if len(core.values) != 1 or not core.type or checker.types[core.type].mantissa is not None:
        return None
    p, v = core.feature.parameters[0], core.values[0]
    if p.takes in ("Number", "Character") and v.text.isdecimal():
        return -int(v.text) if p.has("negative") else int(v.text)
    if not isinstance(v, Local):
        return None
    v.asked = True
    return v.const_value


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


def converted(core: Core) -> Core | None:
    """The number that an expression gives as a type that the program names."""
    return core.values[1] if [p.takes for p in core.feature.parameters] == ["TypeName", "value"] and isinstance(
        core.values[1], Core) else None


def unwrap_expr(core: Core) -> Core:
    while isinstance(core, Core) and core.values:
        imp, inner = core.feature.annotation("coercion"), core.values[0]
        if (same := converted(core)) is not None and same.type == core.type:
            inner = same
        elif len(core.values) > 1 or not isinstance(inner, Core) or not (
                core.feature.cast or (imp is not None and "lossless" in imp.words())):
            break
        core = inner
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


def owner(types, fn: dict) -> UserType | None:
    """The type that a function is a member of."""
    name = f"{fn['module']}.{fn['name'].rpartition('.')[0]}" if fn.get("module") else ""
    return types.generic.get(name) or types.get(name)


def getter_key(types, fn: dict, base, name: str) -> tuple:
    """What a getter gives, read through `base`. Only code of a @native package changes the length that
    one of its types checks indexes against. A getter that gives nothing but fixed fields always gives the
    same. Another one can give something else each time."""
    found = owner(types, fn)
    if found is not None and not types.starting and any(
            each.get("gives") for each in found.functions.get(name, ()) if each.get("accessor") == "get"):
        return "fixed", base, name
    kept = found is not None and found.shape and found.shape.get("native") and not fn.get("virtual") and any(
        proof[1] == name for each in found.functions.values() for one in each for proof in one.get("proven", ()))
    return "prop" if kept else "computed", base, name


def expr_key(node, checker):
    """The variable that an expression reads, or the field or getter that it reads through one."""
    if isinstance(node, Local):
        return node if node.module is None and not node.boxed and not node.weak else None
    if not isinstance(node, Core) or node.values is None:
        return None
    cur, types = unwrap_expr(node), checker.types
    if (loc := variable(cur)) is not None:
        return expr_key(loc, checker)
    if len(cur.values) == 1 and cur.feature.parameters[0].takes == "Number" and not cur.values[0].text.isdecimal():
        return cur.values[0].text  # the length of an array in a generic function, which is a type parameter
    if (parts := call_parts(cur)) is not None:
        base = expr_key(parts[2], checker) if parts[1].get("accessor") == "get" and not parts[3] else None
        return None if base is None else getter_key(types, parts[1], base, parts[1]["name"].rpartition(".")[2])
    found, name = field(cur)
    if found is None or releases.is_weak_expr(types, cur) or (base := expr_key(found, checker)) is None:
        return None
    whole = None if types.starting else (types[found.type].shape or {}).get("fixed", {}).get(name)
    fixed = whole is not None and (types[cur.type].heap or whole and steady(types, cur.type))
    return "fixed" if fixed else "stored", base, name


def steady(types, name: str) -> bool:
    """Whether a value of this type changes only where its variable or field is assigned. A method can change
    a structure in place."""
    type = types[name]
    return type.heap or type.native or not (isinstance(type, UserType) or type.abstract) and all(
        steady(types, each) for given in type.arguments.values()
        for each in (given if isinstance(given, tuple) else (given,)))


def field(node: Core) -> tuple[Core | None, str]:
    """The object that a node reads a field of, and the field's name."""
    parameters = node.feature.parameters
    name = next((v.text for p, v in zip(parameters, node.values) if p.has("memberOf") and isinstance(v, Word)), "")
    return next((v for p, v in zip(parameters, node.values) if name and p.takes == "value"), None), name


def rooted(*bases) -> Callable[[object], bool]:
    """Whether something is one of these or read through one."""
    def one(key) -> bool:
        return key in bases or isinstance(key, tuple) and one(key[1])

    return one


def among(names: set[str] | None) -> Callable[[object], bool]:
    """Whether something can change with the fields of these names, or with any field."""
    def one(key) -> bool:
        return isinstance(key, tuple) and (names is None and key[0] != "fixed" or key[0] == "computed" or (
            key[0] == "stored" and key[2] in names) or one(key[1]))

    return one


def forget(env: Env, names: set[str] | None) -> None:
    """Forgets what fields of these names can change, or all that is read through a variable."""
    if names is None or names:
        env.drop(among(names))


def assigned_locals(node, types=None) -> set[Local]:
    out = {loc for n in every(node) for p_i, _ in n.feature.assigns
           if (loc := n.values[p_i] if isinstance(n.values[p_i], Local)
               else variable(n.values[p_i], True)) is not None}
    if types is not None:
        out |= layout.mutated_locals(types, node, every, variable)
    return out


def may_mutate_props(node: Core, checker) -> bool:
    """Whether what `node` calls may change what a field or a getter gives. An index read or written in a
    type of a @native package changes neither, unless it can release an object. A method that only has
    values without objects doesn't either."""
    if node.feature.callable == "apply":
        return True
    if node.feature.callable in ("reference", "bound") or (parts := call_parts(node)) is None:
        return False
    _, fn, recv, args = parts
    kind, name = owner(checker.types, fn), fn["name"].rpartition(".")[2]
    counted = any(isinstance(each, Core) and each.type and checker.types[each.type].reference_counted for each in args)
    if kind is not None and kind.shape and kind.shape.get("native") and not fn.get("virtual"):
        if fn.get("accessor") == "get" and fn.get("result_range") or not counted and any(
                proof[0] == "index" and name in (proof[2], each["name"].rpartition(".")[2])
                for functions in kind.functions.values() for each in functions for proof in each.get("proven", ())):
            return False
    return counted or bool(fn.get("object")) and (fn.get("mutating") and not apart(recv, checker) or any(
        reaches(checker.types, each.type) for each in (recv, *args) if isinstance(each, (Core, Local))))


def apart(value, checker) -> bool:
    """Whether a value is in an element of an array or a list, which nothing is known about here: it can only be
    known by another name in a method of a structure, whose `self` can be that element."""
    types, own = checker.types, checker.table.owner
    while isinstance(value, Core) and value.values and (own is None or types[own].heap):
        first = value.values[0]
        if value.feature.otherwise or isinstance(first, Core) and first.type and types[first.type].native:
            return True
        value = layout.projected(types, value)
    return False


def reaches(types, name: str) -> bool:
    """Whether a value of this type has an object or an address in it."""
    type = types[name]
    return type.reference_counted or type.heap or type.native or any(
        reaches(types, each) for each in releases.inside(type))


def form(node: Core, env: Env, checker) -> Sum | None:
    """The value of an integer expression as a sum. One that can wrap around, or that nothing is
    known about, is a number that can be any of its type."""
    if not isinstance(node, Core) or node.values is None:
        return None
    if (c := const_int(checker, node)) is not None:
        return number(c)
    cur = unwrap_expr(node)
    if (t_iv := type_iv(checker, cur.type)) is None:
        return None
    if cur.feature.condition is not None:
        cond = cur.values[cur.feature.order[cur.feature.condition]]
        sides = [eval_iv(cur.values[i], refine(env, cond, truth, checker), checker)
                 for i, truth in zip(guards(cur.feature), (True, False)) if i is not None]
        return number(min(a for a, _ in sides), max(b for _, b in sides)) if len(sides) == 2 and all(
            sides) else number(*t_iv)
    parts = call_parts(cur)
    if parts is not None and (rr := parts[1].get("result_range")):
        t_iv = max(t_iv[0], rr[0]), min(t_iv[1], rr[1] if rr[1] is not None else t_iv[1])
    if (k := expr_key(cur, checker)) is not None and (env.settled or not among(None)(k)):
        env.types[k] = (1, t_iv[1]) if isinstance(k, str) else t_iv
        return only(k)
    role = cur.feature.bounds
    if (inner := converted(cur)) is not None:
        made = form(inner, env, checker) or number(*t_iv)
    elif role not in ("plus", "minus", "times", "bitAnd", "rightShift") or len(cur.values) != 2:
        return number(*t_iv)
    else:
        a, b = (form(each, env, checker) for each in cur.values)
        la, lb = env.ends(a), env.ends(b)
        prods = [one * other for one in la for other in lb]
        if role in ("plus", "minus"):
            made = plus(a, b, 1 if role == "plus" else -1)
        elif role == "times":
            made = times(a, b) if a[1] == a[2] and b[1] == b[2] else number(min(prods), max(prods))
        elif role == "rightShift":  # by a count that the type has, a value keeps its sign and never grows
            count = lb[0] if 0 <= lb[0] == lb[1] < (t_iv[1] - t_iv[0]).bit_length() else 0
            made = number(la[0] >> count, la[1] >> count) if count else number(min(la[0], 0), max(la[1], 0))
        else:
            made = (number(0, min(high for low, high in (la, lb) if low >= 0)) if la[0] >= 0 or lb[0] >= 0
                    else number(*t_iv))
    low, high = env.ends(made)
    return made if t_iv[0] <= low and high <= t_iv[1] else number(*t_iv)


def eval_iv(node: Core, env: Env, checker) -> tuple[int, int] | None:
    """The lowest and the highest value that an integer expression can have."""
    return None if (made := form(node, settled(env, node, checker), checker)) is None else env.ends(made)


def not_eq(node: Core, target: int, env: Env, checker) -> bool:
    return (made := form(node, env, checker)) is not None and env.nonzero(plus(made, number(target), -1))


def against(index: Core, length: Sum, env: Env, checker) -> tuple[int, int, int, int]:
    """The lowest and the highest value of an index, and the lowest and the highest that it is past a length."""
    at = form(index, env, checker) or number(*UNKNOWN)
    return *env.ends(at), *env.ends(plus(at, length, -1))


def compared(node: Core, op: str, env: Env, checker) -> tuple[str, Sum] | None:
    """A comparison of two integers as one of a sum with 0."""
    a, b = (form(each, settled(env, node.values, checker), checker) for each in node.values[:2])
    if a is None or b is None:
        return None
    return (SWAP[op], plus(b, a, -1)) if op in ("gt", "ge") else (op, plus(a, b, -1))


def changes(code, checker) -> set[str] | None:
    """The names of the fields that running `code`, or releasing what it leaves behind, may change,
    or None where that may be any field."""
    names: set[str] = set()
    for node in every(code):
        if may_mutate_props(node, checker) or (made := assigned_fields(node, checker)) is None:
            return None
        names |= made
    return None if releases.runs_code(checker.types, code) else names


def assigned_fields(node: Core, checker) -> set[str] | None:
    """The names of the fields that a node assigns, or None where that may change more: what a getter of a
    @native package gives, a structure, which a method can have by another name, or all that the
    destructor of an object changes."""
    types, names = checker.types, set()
    for p_i, _ in node.feature.assigns:
        if isinstance(place := node.values[p_i], Core):
            root = variable(place, True) or layout.root_value_local(types, place)
            if root is None or root.by_ref:
                (found, name), kind = field(place), types[place.type]
                known = not apart(place, checker)
                if known and (found is None or not types[found.type].heap) or not kind.heap and (
                        kind.instance_of is not None or value_parts(kind)) or known and any(
                        each.shape.get("native") for each in types.chain(found.type)):
                    return None
                names |= {name} if known else set()
            if not releases.quiet(types, place.type):
                return None
    return names


def settled(env: Env, code, checker) -> Env:
    """`env` for an expression that has run. The target picks the order in which it works out operands, so
    where one of them can change a field, another can have read it before or after that. The value that a
    getter of the program's own gives is the last thing that it can have changed."""
    moving = [n for n in every(code) if may_mutate_props(n, checker) or assigned_fields(n, checker) != set()]
    own = expr_key(moving[0], checker) if len(moving) == 1 else None
    if not moving or own is not None and all(rooted(key)(own) for n in every(code) if isinstance(
            key := expr_key(n, checker), tuple)):
        return env
    out = env.copy()
    out.settled = False
    return out


def refine(env: Env, cond: Core, truth: bool, checker) -> Env:
    """What is known where `cond` is `truth`, once what it has made is released."""
    out = refined(env, cond, truth, checker)
    if releases.runs_code(checker.types, cond):
        forget(out, None)
    return out


def refined(env: Env, cond: Core, truth: bool, checker) -> Env:
    if not isinstance(cond, Core) or cond.values is None:
        return env.copy()
    if cond.feature.logic == "negation":
        return refine(env, cond.values[0], not truth, checker)
    if cond.feature.logic in ("conjunction", "disjunction"):
        first, second = cond.values
        last = cond.feature.logic == "conjunction"  # what the first has to be for the second to run
        out = refine(env, first, last, checker)
        out.drop(rooted(*assigned_locals(second, checker.types)))
        forget(out, changes(second, checker))
        out = refine(out, second, truth, checker)
        return out if truth is last else join([refine(env, first, truth, checker), out])
    out, op = env.copy(), cond.feature.bounds
    if op not in FLIP or (made := compared(cond, op if truth else FLIP[op], out, checker)) is None:
        return out
    op, sum = made
    (low, high), other = out.ends(sum), plus(number(0), sum, -1)
    if op == "ne":
        out.impossible |= low == high == 0
        for each in (sum, other):
            if out.highest(each) == 0:
                out.learn(plus(each, number(1)))
        if sum[0] and sum[1] == sum[2]:
            out.unequal.append(sum)
        return out
    out.impossible |= low + (op == "lt") > 0 or op == "eq" and out.nonzero(sum)
    out.learn(plus(sum, number(1 if op == "lt" else 0)))
    if op == "eq":
        out.learn(other)
    return out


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
            raise CheckError(core.word, code, f"this value is stored in the program, and "
                                              f"'{types.language.spell(core.type)}' can't be")
    has_type = any(p.takes == "TypeName" for p in core.feature.parameters)
    if has_type and types is not None and (named := layout.static_field(types, core)) and not named[2]:
        raise CheckError(core.word, code, msg)
    ok_ctor = (allow_ctor and types is not None and bool(core.type)
               and (rt := types.get(core.type)) is not None and not rt.heap and not rt.reference_counted
               and any(p.takes == "Function" and isinstance(v, dict) and v.get("memberwise")
                       and not v.get("effects") for p, v in zip(core.feature.parameters, core.values)))
    if target is not None and not constant_rules.static_node_ok(core, types, target, ok_ctor):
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
