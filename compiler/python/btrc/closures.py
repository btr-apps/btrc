"""First-class callables: lambda inference, function-value checking, and capture analysis.

Knows no target syntax and no btrc names. Works purely through `@callable` and language metadata;
code generation for closures and capture cells lives in closure_emit.py.
"""

from __future__ import annotations

from . import flow_analysis, inference
from .loader import TYPE, a, split
from .parser import MANY
from .reader import qualifiers, qualify_type
from .symbol_table import CheckError, Local, Word


def fit(checker, core: Core, function: dict | None) -> Core:
    """Type-checks a `@callable(expression|statements|reference|bound)` node during overload fitting."""
    feat, kind = core.feature, core.feature.callable
    head = split(feat.result)[0]
    cat = checker.types.generic[head].category if head in checker.types.generic else None
    if kind in ("expression", "statements"):
        p_idx = next(i for i, p in enumerate(feat.parameters) if not p.has("body"))
        b_idx = next(i for i, p in enumerate(feat.parameters) if p.has("body"))
        raw_params, body_raw = core.values[p_idx], core.values[b_idx]
        items = raw_params[0][1] if raw_params[0][0] == MANY else [raw_params[0]]
        p_exp, params, seen = raw_params[1], [], set()
        for each in items:
            p_feat = checker.language.grammar.patterns[each[1]][0]
            t_node = next((c for idx, c in zip(p_feat.order, each[4]) if p_feat.parameters[idx].takes == TYPE), None)
            n_leaf = next(c for idx, c in zip(p_feat.order, each[4]) if p_feat.parameters[idx].has("declares"))
            word = Word(n_leaf[2], n_leaf[1], p_exp)
            if word.text in seen:
                raise CheckError(word, "E0111", f"'{word.text}' is already declared in this scope")
            seen.add(word.text)
            t_name = None
            if t_node is not None:
                t_name = checker.written(t_node, p_exp).text
                if checker.types[t_name].void:
                    raise CheckError(word, "E0103",
                                     f"'{word.text}' can't be {checker.types[t_name].word}, which has no values")
            params.append((word, t_name, each, p_exp))
        core.closure = {"kind": kind, "params": params, "body": body_raw, "forbids": frozenset(),
                        "literal": True, "narrowed": checker.narrowed, "captures": []}
        core.pending, core.category = head, cat
        return core
    deferred, fn_ref = [], function
    for index, parameter in enumerate(feat.parameters):
        value = core.values[index]
        if parameter.takes == "Function":
            if parameter.has("memberOf"):
                fn_ref = checker.member(core, parameter, value)
            if "names" in fn_ref:
                raise CheckError(value, "E0139", f"'{fn_ref['name']}' is native and can't be used as a function value")
            core.values[index] = fn_ref
            core.generics = {**feat.generics, **fn_ref.get("generics", {})}
            for each in [*fn_ref["parameters"], fn_ref["result"]]:
                checker.known(core, each, value)
            pack = feat.variadic
            p_names = tuple(f"{pack}${i}" for i in range(len(fn_ref["parameters"])))
            core.packs = {pack: p_names}
            core.generics.update({n: feat.generics[pack] for n in p_names})
            checker.bind(core, parameter.of, fn_ref["result"], value)
            for p_name, p_ty in zip(p_names, fn_ref["parameters"]):
                checker.bind(core, p_name, p_ty, value)
        elif parameter.takes == "value":
            if isinstance(value, Word):
                raise CheckError(value, "E0101", f"'{value.text}' is a type, not a variable", False)
            checker.expressions(core, index, deferred)
        else:
            checker.name(core, parameter, value, deferred)
    known, base = core.resolve(feat.result)
    forbids = frozenset(fn_ref.get("forbids", ()))
    full_type = qualify_type(forbids, base)
    core.closure = {"kind": kind, "fn": fn_ref, "forbids": forbids}
    if not known:
        core.pending, core.category = full_type, cat
    elif full_type not in checker.types:
        raise CheckError(core.word, "E0102", checker.types.instance(full_type))
    else:
        core.type = full_type
    checker.compatible(core, deferred)
    core.deferred = deferred
    return core


def commit_lambda(checker, core: Core) -> Core:
    """Eagerly checks a lambda whose parameters are all explicitly typed when its body is concrete."""
    params = core.closure["params"]
    if all(t is not None for _, t, _, _ in params):
        resolve_lambda(checker, core, None, [t for _, t, _, _ in params], frozenset(), eager=True)
    return core


def check_compatible(checker, core: Core, wanted: str, value: Core) -> None:
    """Verifies a deferred closure can match `wanted` without mutating `value` during overload trial."""
    known, target = core.resolve(wanted)
    fine = False
    if not known and target in core.generics:
        if target == core.pending:
            wraps = [c for c in (core.category, value.category) if c in checker.language.wraps]
            narrower = checker.narrower(core.category, value.category) or (wraps[0] if wraps else None)
            if narrower is not None:
                core.category, fine = narrower, True
        else:
            cat = core.generics[target]
            fine = (cat is None or value.category is None or cat == value.category
                    or checker.narrower(value.category, cat) == value.category)
    elif not known:
        fine = match_shape(checker, core, target, value)
    else:
        if value.category is not None and value.category not in checker.types[target].categories:
            through = checker.through(target, value.category, value.word)
            target = through[2] if through is not None else ""
        fine = bool(target) and match_shape(checker, core, target, value)
    if not fine:
        expected = checker.language.spell(target) if known else a(core.category or "value")
        raise CheckError(value.word, "E0103",
                         f"expected {expected}, found {value.described(checker.language.spell)}")


def match_shape(checker, core: Core, target: str, value: Core) -> bool:
    """Checks arity and explicitly typed parameters of a deferred closure against a target type."""
    forbids, base = qualifiers(target)
    head, args = split(base)
    if head in checker.language.flattens and args:
        return match_shape(checker, core, args[0], value)
    if head != split(value.feature.result)[0]:
        return False
    if "params" in value.closure:
        params = value.closure["params"]
        if len(args) - 1 != len(params):
            return False
        return all(t is None or core.unbound(exp) or t == exp for (_, t, _, _), exp in zip(params, args[1:]))
    if not (forbids <= value.closure["forbids"]):
        return False
    saved = dict(value.types)
    try:
        return checker.binds(value, value.feature.result, base, value.word)
    finally:
        value.types = saved


def propagate_partial(checker, core: Core, deferred: list) -> list:
    """Resolves any deferred lambdas whose parameter types are concrete, binding `core`'s generics."""
    progressed = True
    while deferred and progressed:
        progressed, still = False, []
        for wanted, value in deferred:
            known, resolved = core.resolve(wanted)
            if not known and try_resolve_partial(checker, core, wanted, resolved, value):
                progressed = True
                if core.pending is not None:
                    ok, res = core.resolve(core.feature.result)
                    if ok:
                        core.type, core.pending = res, None
            else:
                still.append((wanted, value))
        deferred = still
    return deferred


def try_resolve_partial(checker, core: Core, wanted: str, resolved: str, value) -> bool:
    """Resolves a deferred lambda once all its parameter types in `resolved` are concrete."""
    if not (isinstance(value, inference.Core) and value.closure is not None and "params" in value.closure):
        return False
    forbids, base = qualifiers(resolved)
    head, args = split(base)
    if head != split(value.feature.result)[0] or len(args) - 1 != len(value.closure["params"]):
        return False
    if any(core.unbound(p) for p in args[1:]):
        return False
    expected_r = None if core.unbound(args[0]) else args[0]
    resolve_lambda(checker, value, expected_r, args[1:], forbids)
    checker.bind(core, wanted, value.type, value.word)
    return True


def infer(checker, value: Core, expected_type: str) -> None:
    """Infers a deferred lambda or generic function value from its concrete expected type."""
    forbids, base = qualifiers(expected_type)
    head, args = split(base)
    if head != split(value.feature.result)[0]:
        raise checker.unexpected(value, expected_type)
    if "params" in value.closure:
        if len(args) - 1 != len(value.closure["params"]):
            raise checker.unexpected(value, expected_type)
        resolve_lambda(checker, value, args[0], args[1:], forbids)
        return
    if not (forbids <= value.closure["forbids"]):
        raise checker.unexpected(value, expected_type)
    try:
        checker.bind(value, value.feature.result, base, value.word)
    except CheckError:
        raise checker.unexpected(value, expected_type) from None
    for name in value.closure["fn"].get("generics", {}):
        if name not in value.types:
            raise CheckError(value.word, "E0104", f"can't infer which type '{name.lstrip('$')}' is")
    value.type = qualify_type(value.closure["forbids"], value.resolve(value.feature.result)[1])
    value.pending = None


def wrap_implicit(core: Core, conversion: list[tuple]) -> Core:
    """Wraps `core` in an ordered list of `@implicit` conversion features."""
    made = core
    for feat, types in conversion:
        made = inference.Core(feat, [made], core.word)
        made.types = types
        made.type = made.resolve(feat.result)[1]
    return made


def can_adopt(checker, value: Core, expected: str) -> bool:
    """Whether a direct lambda literal can adopt `expected`'s stricter effect qualifiers."""
    if not (value.closure is not None and value.closure.get("literal") and value.type):
        return False
    one, other = checker.types.get(value.type), checker.types.get(expected)
    return (one is not None and other is not None and bool(other.forbids)
            and (one.base_type or one.name) == (other.base_type or other.name))


def resolve_lambda(checker, core: Core, expected_r: str | None, param_types: list[str],
                   forbids: frozenset[str], eager: bool = False) -> bool:
    """Checks a lambda body in an isolated frame and lowers expression lambdas to statements."""
    info = core.closure
    params = info["params"]
    if len(param_types) != len(params):
        raise CheckError(core.word, "E0103",
                         f"expected {len(param_types)} parameter{'s' * (len(param_types) != 1)}, found {len(params)}")
    for (word, written_t, _, _), exp_t in zip(params, param_types):
        if written_t is not None and written_t != exp_t:
            raise checker.mismatch(word, exp_t, written_t)
    saved = (checker.loops, checker.breaks, checker.result, checker.declared, checker.in_body, checker.narrowed,
             checker.contracts, checker.preconditions, checker.matched, checker.param_index, checker.current_fn,
             checker.inferred_returns)
    checker.loops, checker.breaks, checker.matched = 0, 0, None
    checker.contracts, checker.preconditions, checker.param_index, checker.current_fn = [], [], 0, None
    checker.declared = Word(core.feature.label, core.word.token, core.word.expansion)
    checker.narrowed = checker.unassigned(info["narrowed"], checker.root_tree, checker.root_exp)
    checker.result = None if (expected_r is None or checker.types[expected_r].void) else expected_r
    checker.inferred_returns = [] if (info["kind"] == "statements" and expected_r is None) else None
    checker.table.open()
    try:
        param_cores, param_locals = [], []
        for (word, _, raw_node, p_exp), p_type in zip(params, param_types):
            p_feat = checker.language.grammar.patterns[raw_node[1]][0]
            local = checker.table.declare(word, p_type, True)
            param_locals.append(local)
            p_vals = [Word(p_type, word.token, p_exp) if p.takes == TYPE else local for p in p_feat.parameters]
            p_core = inference.Core(p_feat, p_vals, word)
            p_core.types = {g: p_type for g in p_feat.generics}
            param_cores.append(p_core)
        checker.in_body = True
        if info["kind"] == "expression":
            expr = checker.checked(*info["body"])
            if expected_r is not None:
                r_type, expr = check_arrow_result(checker, expr, expected_r)
            elif expr.pending is not None:
                if eager:
                    return False
                raise CheckError(expr.word, "E0104", "can't infer which type this is")
            else:
                r_type = expr.type
            stmt_feat = checker.language.expr_stmt if checker.types[r_type].void else checker.language.return_stmt
            stmt = inference.Core(stmt_feat, [expr], expr.word)
            stmt.types = {stmt_feat.parameters[0].kind: r_type}
            body_core = inference.Core(checker.language.block_feat, [[stmt]], expr.word)
        else:
            body_core = checker.checked(*info["body"])
            if expected_r is not None:
                if checker.result is not None and not flow_analysis.ends(body_core):
                    raise CheckError(core.word, "E0109", f"closure returns {checker.language.spell(expected_r)}, "
                                                         f"but it can reach its end without returning")
                r_type = expected_r
            elif (r_type := unify_returns(checker, core, body_core, eager)) is None:
                return False
    finally:
        checker.table.close()
        (checker.loops, checker.breaks, checker.result, checker.declared, checker.in_body, checker.narrowed,
         checker.contracts, checker.preconditions, checker.matched, checker.param_index, checker.current_fn,
         checker.inferred_returns) = saved
    bl = checker.language.block_lambda
    pack = bl.variadic
    p_names = tuple(f"{pack}${i}" for i in range(len(param_types)))
    r_param = next(g for g in bl.generics if g != pack)
    core.feature, core.values = bl, [param_cores, body_core]
    core.packs = {pack: p_names}
    core.generics = {**bl.generics, **{n: bl.generics[pack] for n in p_names}}
    core.types = {r_param: r_type, **dict(zip(p_names, param_types))}
    full_type = qualify_type(forbids, core.resolve(bl.result)[1])
    if full_type not in checker.types:
        raise CheckError(core.word, "E0102", checker.types.instance(full_type))
    core.type, core.pending = full_type, None
    info.update(kind="statements", forbids=forbids, return_type=r_type, param_locals=param_locals)
    return True


def check_arrow_result(checker, expr: Core, expected_r: str) -> tuple[str, Core]:
    """Checks an expression lambda's body expression against its expected return type."""
    if checker.types[expected_r].void:
        if expr.pending is not None:
            raise CheckError(expr.word, "E0104", "can't infer which type this is")
        if expr.type != expected_r:
            raise checker.mismatch(expr.word, expected_r, expr.type)
        return expected_r, expr
    if expr.pending is not None:
        checker.infer(expr, expected_r)
        return expected_r, expr
    if expr.type != expected_r:
        if (conv := checker.conversion(expr.type, expected_r, expr.word)) is not None:
            return expected_r, wrap_implicit(expr, conv)
        if can_adopt(checker, expr, expected_r):
            expr.type = expected_r
            expr.closure["forbids"] = checker.types[expected_r].forbids
            return expected_r, expr
        raise checker.mismatch(expr.word, expected_r, expr.type)
    return expected_r, expr


def unify_returns(checker, core: Core, body_core: Core, eager: bool) -> str | None:
    """Infers and unifies the return type of a statement-block lambda without an expected result."""
    val_rets = [(rc, v) for rc, v in checker.inferred_returns if v is not None]
    void_rets = [rc for rc, v in checker.inferred_returns if v is None]
    if not val_rets:
        return checker.language.void_type
    if void_rets:
        lbl = void_rets[0].feature.label
        raise CheckError(void_rets[0].word, "E0109", f"can't mix empty '{lbl}' and valued '{lbl}' in a closure")
    r_type = next((v.type for _, v in val_rets if v.pending is None), None)
    if r_type is None:
        if eager:
            return None
        raise CheckError(val_rets[0][1].word, "E0104", "can't infer which type this is")
    for _, v in val_rets:
        if v.pending is not None or v.type == r_type or checker.conversion(v.type, r_type, v.word) is not None:
            continue
        if checker.conversion(r_type, v.type, v.word) is not None:
            r_type = v.type
        else:
            raise checker.mismatch(v.word, r_type, v.type)
    for _, v in val_rets:
        if v.pending is not None and v.category and v.category not in checker.types[r_type].categories:
            for gen in checker.types.generic.values():
                wider = f"{gen.name}<{r_type}>"
                if v.category in gen.categories and checker.conversion(r_type, wider, v.word) is not None:
                    r_type = wider
                    break
    for rc, v in val_rets:
        if v.pending is not None:
            checker.infer(v, r_type)
        elif v.type != r_type:
            conv = checker.conversion(v.type, r_type, v.word)
            if conv is None:
                raise checker.mismatch(v.word, r_type, v.type)
            rc.values = [wrap_implicit(v, conv) if each is v else each for each in rc.values]
        rc.types[rc.feature.parameters[0].kind] = r_type
    if not flow_analysis.ends(body_core):
        msg = f"closure returns {checker.language.spell(r_type)}, but it can reach its end without returning"
        raise CheckError(core.word, "E0109", msg)
    return r_type


def analyze(declaration: Core) -> None:
    """Computes bottom-up captures for every closure and marks mutated captured locals `boxed`."""
    assigned: set[Local] = set()
    for node in flow_analysis.every(declaration):
        for p, v in zip(node.feature.parameters, node.values):
            if p.has("assignable") and isinstance(v, inference.Core):
                loc = flow_analysis.variable(v)
                if loc is not None and loc.module is None:
                    assigned.add(loc)

    def walk(node) -> tuple[set[Local], list[Local]]:
        if isinstance(node, list):
            decls, refs = set(), []
            for each in node:
                d, r = walk(each)
                decls |= d
                refs += r
            return decls, refs
        if not isinstance(node, inference.Core) or node.values is None:
            return set(), []
        if node.feature.callable == "statements" and node.closure is not None:
            own = set(node.closure["param_locals"])
            body = next(v for p, v in zip(node.feature.parameters, node.values) if p.has("body"))
            body_decls, body_refs = walk(body)
            own |= body_decls
            captures = list(dict.fromkeys(loc for loc in body_refs if loc not in own and loc.module is None))
            node.closure["captures"] = captures
            for loc in captures:
                if loc in assigned:
                    loc.boxed = True
            return set(), captures
        decls, refs = set(), []
        for p, v in zip(node.feature.parameters, node.values):
            if (p.has("declares") or node.feature.generated == "temporary") and isinstance(v, Local):
                decls.add(v)
            elif isinstance(v, Local) and v.module is None:
                refs.append(v)
            elif isinstance(v, (inference.Core, list)):
                d, r = walk(v)
                decls |= d
                refs += r
        return decls, refs

    walk(declaration)
