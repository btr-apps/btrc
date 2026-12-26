"""What the code of a function says about its integers, for static bounds and divisor proofs.

Knows no btrc or target names; works only through `@bounds`, `@proven`, and `@logic` annotations.
Used by `bounds.py` to validate `@range` contracts, prove array indices and non-zero divisors,
and evaluate statically known branch conditions. inequalities.py keeps what is known.
"""

from collections.abc import Callable

from . import constant_rules, exclusive, layout, releases
from .changes import assigned_fields, call_parts, changes, ends_objects, field, known, owner, runs_other_code
from .fields import fixed_fields
from .flow_analysis import always, every, variable
from .inequalities import UNKNOWN, Env, Sum, join, number, only, plus, times
from .inference import Core
from .lexer import unescape
from .loader import split
from .reader import PLACE
from .symbol_table import CheckError, Local, UserType, Word
from .type_text import STEPS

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
    return found if isinstance(found := named_value(v), int) else None


def named_value(constant) -> int | str | None:
    """The whole number or the text in quotes that a constant of a module is."""
    if not isinstance(constant, Local):
        return None
    constant.asked = True
    return constant.const_value


def step(node: Core) -> tuple[str, list]:
    """What @bounds calls the step that an expression is, and what it takes."""
    if (parts := call_parts(node)) is not None and (shorthand := next((
            each.expansion.feature for each in node.values if isinstance(each, Word)), None)) is not None:
        return shorthand.bounds, parts[3]  # a / b stands for a call, since it can throw
    return node.feature.bounds, node.values


def without_calls(checker, value):
    """A constant's value, with the number in place of each division of constants, which would be a call."""
    if isinstance(value, list):
        return [without_calls(checker, each) for each in value]
    if not isinstance(value, Core) or value.values is None:
        return value
    if call_parts(value) is None or (found := exact(checker, value)) is None:
        value.values = [without_calls(checker, each) for each in value.values]
        return value
    return literal(checker, value, found)


def literal(checker, value: Core, number: int) -> Core:
    """A number in place of the expression that has it."""
    [feature] = [each for each in checker.language.features if each.result in each.generics and [
        (one.takes, one.has("negative")) for one in each.parameters] == [("Number", number < 0)]]
    made = Core(feature, [Word(str(abs(number)), value.word.token, value.word.expansion)], value.word)
    made.type = made.types[feature.result] = value.type
    return made


def exact(checker, node: Core) -> int | None:
    """The whole number that an expression is, if no step to it leaves the range of its type."""
    if (found := const_int(checker, node)) is None and (within := type_iv(checker, node.type)) is not None:
        role, given = step(node := unwrap_expr(node))
        values = [exact(checker, each) for each in given] if role in STEPS and len(given) == 2 else [None]
        found = None if None in values else STEPS[role](*values)
        found = found if found is not None and within[0] <= found <= within[1] else None
    return found


def branch_value(checker, core: Core) -> int | str | None:
    """The number or the text in quotes that a branch is for."""
    core = unwrap_expr(core)
    value = core.values[0].text if core.feature.parameters[0].takes == "String" else named_value(core.values[0])
    return f'"{unescape(value)}"' if isinstance(value, str) else const_int(checker, core)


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
    """Which of its parameters a feature has where its condition is true, and which where it is false."""
    return tuple(next((i for i, p in enumerate(feat.parameters) if p.guard is truth), None) for truth in (True, False))


def converted(core: Core) -> Core | None:
    """The number that an expression gives as a type that the program names."""
    return core.values[1] if [p.takes for p in core.feature.parameters] == ["TypeName", "value"] and isinstance(
        core.values[1], Core) else None


def unwrap_expr(core: Core) -> Core:
    """Peel off conversions that keep the same place. A cast that boxes a value creates a new object."""
    while isinstance(core, Core) and core.values and not core.feature.owns_result:
        imp, inner = core.feature.annotation("coercion"), core.values[0]
        if (same := converted(core)) is not None and same.type == core.type:
            inner = same
        elif len(core.values) > 1 or not isinstance(inner, Core) or not (
                core.feature.cast or (imp is not None and "lossless" in imp.words())):
            break
        core = inner
    return core


def getter_key(types, fn: dict, base, name: str) -> tuple | None:
    """What a getter gives, read through `base`. Only code of a @native package changes the length that
    one of its types checks indexes against. A getter that gives nothing but fixed fields always gives the
    same. Another one can give something else each time. One of a @native type that only reads fields has no key,
    since another thread can change them between two reads that nothing is between, as in a ring."""
    found = owner(types, fn)
    if found is not None and name in found.fields:
        return "fixed" if name in fixed_fields(types, found) else "stored", base, name
    if found is not None and split(found.name)[0] != types.starting and any(
            each.get("gives") for each in found.functions.get(name, ()) if each.get("accessor") == "get"):
        return "fixed", base, name
    native = found is not None and found.shape and found.shape.get("native")
    if native and not fn.get("virtual") and any(
            proof[1] == name for each in found.functions.values() for one in each for proof in one.get("proven", ())):
        return "prop", base, name
    return None if native and fn.get("result_range") else ("computed", base, name)


def const_range(type, name: str) -> list | None:
    """What a const field says that its value is in."""
    return (type.shape or {}).get("consts", {}).get(name)


def expr_key(node, checker):
    """The variable that an expression reads, or the field or getter that it reads through one."""
    if isinstance(node, Local) and node.by_ref:  # a place of the caller's, which other code can assign
        return "stored", node, ""
    if isinstance(node, Local):
        return node if node.module is None and not node.boxed and not node.weak else None
    if not isinstance(node, Core) or node.values is None:
        return None
    cur, types = unwrap_expr(node), checker.types
    if (loc := variable(cur)) is not None or cur.feature in cur.feature.language.narrowed:  # or its value
        return expr_key(loc or cur.values[0], checker)
    if len(cur.values) == 1 and cur.feature.parameters[0].takes == "Number" and not cur.values[0].text.isdecimal():
        return cur.values[0].text  # the length of an array in a generic function, which is a type parameter
    if (parts := call_parts(cur)) is not None:
        base = expr_key(parts[2], checker) if parts[1].get("accessor") == "get" and not parts[3] else None
        return None if base is None else getter_key(types, parts[1], base, parts[1]["name"].rpartition(".")[2])
    found, name = field(cur)
    if found is None or releases.is_weak_expr(types, cur) or (base := expr_key(found, checker)) is None:
        return None
    whole = fixed_fields(types, types[found.type]).get(name)
    kind = types[cur.type]  # an index writes to what an immutable structure looks at, not to the structure
    fixed = whole is not None and (kind.heap or (whole or isinstance(kind, UserType)) and steady(types, cur.type))
    return "fixed" if fixed else "stored", base, name


def steady(types, name: str) -> bool:
    """Whether a value of this type changes only where its variable or field is assigned. A @mut method can change
    a structure in place, and any thread a cell."""
    type = types[name]
    if PLACE in type.categories:
        return False
    if isinstance(type, UserType) and not type.heap:
        return bool(type.shape.get("immutable")) and all(
            steady(types, type.of(each)) for _, each in type.shape.get("layout_fields", ()))
    return type.heap or type.native or not type.abstract and all(
        steady(types, each) for given in type.arguments.values()
        for each in (given if isinstance(given, tuple) else (given,)))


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


def place_key(value, checker):
    """`expr_key` of a place, for the object in it. A fixed field that code asks about with @counted is like one that is
    assigned there, since whoever read it needs a reference of its own by then."""
    key = expr_key(value, checker)
    if isinstance(key, tuple) and key[0] == "fixed":
        found, name = field(unwrap_expr(value))
        if found is not None and name in checker.types[found.type].shape.get("asked", ()):
            return "stored", *key[1:]
    return key


def lasts(checker, value, assigned: set[Local], names: set[str] | None = None) -> bool:
    """Whether a value stays where it is read from, a variable or a field that is read through one, while code runs that
    assigns these variables and changes the fields of these names. Without names that is any field that isn't fixed. An
    object in such a place needs no reference of its own: the variable keeps the object that has the field."""
    key = root = place_key(value, checker)
    while isinstance(root, tuple):
        root = root[1]
    return isinstance(root, Local) and not root.by_ref and root not in assigned and not among(names)(key) and not any(
        map(releases.called, every(value)))  # what a getter gives can be a new object, if another class overrides it


def forget(env: Env, names: set[str] | None) -> None:
    """Forgets what fields of these names can change, or all that is read through a variable."""
    if names is None or names:
        env.drop(among(names))


def assigned_locals(code, types=None) -> set[Local]:
    """The variables that some code assigns, and with `types` those too that it changes or gives away."""
    return set().union(*(assigned(each) if types is None else moved(types, each) for each in every(code)))


def assigned(node: Core) -> set[Local]:
    return {loc for place, _ in node.feature.assigns if (loc := node.values[place] if isinstance(
        node.values[place], Local) else variable(node.values[place], True)) is not None}


@known
def moved(types, node: Core) -> set[Local]:
    given = {variable(releases.itself(node.feature.language, each)) for each in exclusive.handed(node)}
    return assigned(node) | layout.mutated_locals(types, [node]) | given - {None}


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
    object, name = field(cur)
    if rr := parts[1].get("result_range") if (parts := call_parts(cur)) is not None else object is not None and (
            name in fixed_fields(checker.types, holder := checker.types[object.type])) and const_range(holder, name):
        t_iv = max(t_iv[0], rr[0]), min(t_iv[1], rr[1] if rr[1] is not None else t_iv[1])
    if (k := expr_key(cur, checker)) is not None and (env.settled or not among(None)(k)):
        env.types[k] = (1, t_iv[1]) if isinstance(k, str) else t_iv
        return only(k)
    role, given = step(cur)
    if (inner := converted(cur)) is not None:
        made = form(inner, env, checker) or number(*t_iv)
    elif role not in ("plus", "minus", "times", "dividedBy", "remainder", "bitAnd", "rightShift") or len(given) != 2:
        return number(*t_iv)
    else:
        a, b = (form(each, env, checker) for each in given)
        la, lb = env.ends(a), env.ends(b)
        prods = [one * other for one in la for other in lb]
        if role in ("plus", "minus"):
            made = plus(a, b, 1 if role == "plus" else -1)
        elif role == "times":
            made = times(a, b) if a[1] == a[2] and b[1] == b[2] else number(min(prods), max(prods))
        elif role == "rightShift":  # by a count that the type has, a value keeps its sign and never grows
            count = lb[0] if 0 <= lb[0] == lb[1] < (t_iv[1] - t_iv[0]).bit_length() else 0
            made = limited(cur, env, *((la[0] >> count, la[1] >> count) if count else (min(la[0], 0), max(la[1], 0))),
                           a if la[0] >= 0 else None)
        elif role == "dividedBy":  # a divisor of 0 gives no value
            by = max(1, lb[0])
            made = limited(cur, env, -(-min(la[0], 0) // by), max(la[1], 0) // by, a if la[0] >= 0 else None) if (
                lb[0] >= 0) else number(*t_iv)
        elif role == "remainder":
            most = max(0, abs(lb[0]) - 1, abs(lb[1]) - 1)
            made = limited(cur, env, max(min(la[0], 0), -most), min(max(la[1], 0), most),
                           a if la[0] >= 0 else None, plus(b, number(1), -1) if lb[0] >= 0 else None)
        else:
            sides = [side for side, (low, _) in ((a, la), (b, lb)) if low >= 0]
            made = limited(cur, env, 0, min(env.ends(side)[1] for side in sides), *sides) if sides else number(*t_iv)
    low, high = env.ends(made)
    return made if t_iv[0] <= low and high <= t_iv[1] else number(*t_iv)


def limited(node: Core, env: Env, low: int, high: int, *limits: Sum | None) -> Sum:
    """The value of a node that is from `low` to `high`, and at most each of some sums. If one of those has a variable
    in it, the node is a variable of the proof itself."""
    if not any(each and each[0] for each in limits):
        return number(low, high)
    key = "fixed", node, ""  # nothing changes a value that is worked out, until it's worked out again
    env.drop(lambda each: each == key)
    env.iv[key], made = (low, high), only(key)
    for each in filter(None, limits):
        env.learn(plus(made, each, -1))
    return made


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


def settled(env: Env, code, checker) -> Env:
    """`env` for an expression that has run. The target picks the order in which it works out operands, so
    where one of them can change a field, another can have read it before or after that. The value that a
    getter of the program's own gives is the last thing that it can have changed."""
    moving = [n for n in every(code) if runs_other_code(checker.types, n) or assigned_fields(checker.types, n) != set()]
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
    if ends_objects(checker.types, cond):
        forget(out, None)
    return out


def refined(env: Env, cond: Core, truth: bool, checker) -> Env:
    if not isinstance(cond, Core) or cond.values is None:
        return env.copy()
    if cond.feature.logic == "negation":
        return refine(env, cond.values[0], not truth, checker)
    if cond.feature.logic and not cond.values:
        (out := env.copy()).impossible |= not always(cond, truth)
        return out
    if cond.feature.logic:
        first, second = cond.values
        last = cond.feature.logic == "conjunction"  # what the first has to be for the second to run
        out = refine(env, first, last, checker)
        out.drop(rooted(*assigned_locals(second, checker.types)))
        forget(out, changes(checker.types, second))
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
             req_cat: str | None = None, target=None) -> None:
    """The value of a module's variable is worked out wherever the variable is read, so it calls
    nothing and reads only other such variables."""
    msg = message or "the value of a module's constant is made of numbers, texts, operators and other constants"
    if core.feature.callable or core.feature.effects:
        raise CheckError(core.word, code, msg)
    if req_cat is not None and types is not None and core.type:
        ct = types.get(core.type)
        if ct is not None and req_cat not in ct.categories and not constant_rules.form(target, ct):
            raise CheckError(core.word, code, f"this value is stored in the program, and "
                                              f"'{types.language.spell(core.type)}' can't be")
    has_type = any(p.takes == "TypeName" for p in core.feature.parameters)
    if has_type and types is not None and (named := layout.static_field(types, core)) and not named.constant:
        raise CheckError(core.word, code, msg)
    ok_ctor = (allow_ctor and types is not None and bool(core.type)
               and (rt := types.get(core.type)) is not None and not rt.heap
               and any(p.takes == "Function" and isinstance(v, dict) and v.get("memberwise")
                       and not v.get("effects") for p, v in zip(core.feature.parameters, core.values)))
    if target is not None and not constant_rules.static_node_ok(core, types, target, ok_ctor):
        raise CheckError(core.word, code, msg)
    for parameter, value in zip(core.feature.parameters, core.values):
        is_field = parameter.takes == "Field" and not has_type
        if (parameter.takes == "Function" and not ok_ctor) or is_field:
            raise CheckError(core.word, code, msg)
        if isinstance(value, Local) and (value.module is None or value.settable):
            raise CheckError(core.word, code, f"'{value.text}' can get its value from outside the program, so only "
                                              "code reads it, and no constant" if value.settable else msg)
        for each in value if isinstance(value, list) else [value]:
            if isinstance(each, Core):
                constant(each, code, msg, types, allow_ctor, req_cat, target)
