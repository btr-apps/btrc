"""First-class callables: lambda inference, function-value checking, and capture analysis.

Knows no target syntax and no btrc names. Works purely through `@callable` and language metadata;
code generation for closures and capture cells lives in closure_emit.py.
"""

from . import flow_analysis, inference
from .loader import TYPE, a, split
from .parser import LEAF, MANY, PARAMETER
from .reader import covers, qualifiers, qualify_type
from .symbol_table import CheckError, Word, shadows_callee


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
            word = p_exp.arguments[n_leaf[1]] if n_leaf[0] == PARAMETER else Word(n_leaf[2], n_leaf[1], p_exp)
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
    deferred, fn_ref, index, found_fn = [], function, 0, False
    try:
        for index, parameter in enumerate(feat.parameters):
            value = core.values[index]
            if parameter.takes == "Function":
                if parameter.has("memberOf"):
                    fn_ref = checker.member(core, parameter, value)
                found_fn = True
                if "names" in fn_ref or fn_ref.get("mutating"):
                    why = "is native" if "names" in fn_ref else "mutates its receiver"
                    raise CheckError(value, "E0139", f"'{fn_ref['name']}' {why} and can't be used as a function value")
                if fn_ref.get("exclusive_params") or fn_ref.get("exclusive") == "self":
                    raise CheckError(value, "E0148", f"'{fn_ref['name']}' uses '@exclusive', which a function value "
                                                     f"can't promise: call it in a closure")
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
    except CheckError as error:
        error.reached, error.called = index, error.called or found_fn
        raise
    known, base = core.resolve(feat.result)
    forbids = frozenset(fn_ref.get("forbids", ()))
    full_type = qualify_type(forbids, base)
    non_virt = not ((fn_ref.get("virtual") or fn_ref.get("abstract")) and not fn_ref.get("inline")
                    and fn_ref.get("access") != "private")
    core.closure = {"kind": kind, "fn": fn_ref, "forbids": forbids, "no_box": non_virt}
    if not known:
        core.pending, core.category = full_type, cat
    elif full_type not in checker.types:
        raise CheckError(core.word, "E0102", checker.types.instance(full_type))
    else:
        core.type = full_type
    checker.compatible(core, deferred)
    core.deferred = deferred
    return core


def lazy(checker, core: Core, wanted: str, value: Core) -> Core:
    """What a call gives to a @lazy parameter: the argument if the parameter takes it, or a lambda that it is the body
    of, which is checked at the argument's place."""
    trial, deferred, raw = inference.Core(core.feature, core.values, core.word), [], value.raw
    trial.generics, trial.types, trial.packs, trial.loose = core.generics, dict(core.types), core.packs, None
    try:
        if value.closure is None:
            checker.expect(trial, wanted, value, deferred)
            checker.compatible(trial, deferred)
        return value
    except CheckError:
        feature = next(each for each in checker.language.features if each.callable == "expression")
        values = [raw if each.has("body") else ([MANY, []], raw[1]) for each in feature.parameters]
        return checker.fitted(inference.Core(feature, values, value.word), None)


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
    avail = value.closure["forbids"] | (checker.language.box_effects if value.closure.get("no_box") else frozenset())
    if not covers(avail, forbids):
        return False
    saved = dict(value.types)
    try:
        return checker.binds(value, value.feature.result, base, value.word)
    finally:
        value.types = saved


def propagate_partial(checker, core: Core, deferred: list, allow_eager: bool = False) -> list:
    """Resolves deferred lambdas whose parameter types are concrete (or eagerly when top-level)."""
    eager, progressed = allow_eager or core.pending is None, True
    while deferred and progressed:
        progressed, still = False, []
        for idx, (wanted, value) in enumerate(deferred):
            known, resolved = core.resolve(wanted)
            if not known and try_resolve_partial(checker, core, wanted, resolved, value, eager,
                                                 lambda: [*still, *deferred[idx + 1:]]):
                progressed = True
                if core.pending is not None:
                    ok, res = core.resolve(core.feature.result)
                    if ok:
                        if res not in checker.types:
                            raise CheckError(core.word, "E0102", checker.types.instance(res))
                        core.type, core.pending = res, None
            else:
                still.append((wanted, value))
        deferred = still
    return deferred


def resolve_eager(checker, value, forbids: frozenset[str] = frozenset()) -> bool:
    """Resolves an all-typed lambda (or pending wrapper/container holding one) without outer context."""
    if not isinstance(value, inference.Core) or value.pending is None:
        return False
    if value.closure is not None and "params" in value.closure:
        params = value.closure["params"]
        if all(t is not None for _, t, _, _ in params):
            return resolve_lambda(checker, value, None, [t for _, t, _, _ in params], forbids, eager=True)
        return False
    if value.deferred:
        value.deferred = propagate_partial(checker, value, value.deferred, allow_eager=True)
        if value.pending is None:
            checker.propagate(value)
            if value.feature.body is not None:
                checker.expand_deferred(value)
            return True
    return False


def try_resolve_partial(checker, core: Core, wanted: str, resolved: str, value, eager: bool, others) -> bool:
    """Resolves a deferred lambda when its parameter types are concrete or eagerly at top-level."""
    if eager and resolved in core.generics and resolve_eager(checker, value):
        target_type = value.type
        for ow, ov in others():
            if (core.resolve(ow)[1] == resolved and isinstance(ov, inference.Core) and ov.category is not None
                    and ov.category not in checker.types[target_type].categories):
                for gen in checker.types.generic.values():
                    wider = f"{gen.name}<{target_type}>"
                    if ov.category in gen.categories and (conv := checker.conversion(target_type, wider, value.word)):
                        wrapped = inference.wrap_implicit(value, conv)
                        core.values = [wrapped if e is value else [wrapped if x is value else x for x in e]
                                       if isinstance(e, list) else e for e in core.values]
                        target_type = wider
                        break
        checker.bind(core, wanted, target_type, value.word)
        return True
    lam = value
    while (isinstance(lam, inference.Core) and lam.closure is None and lam.pending is not None
           and len(lam.deferred) == 1 and lam.deferred[0][0] == lam.pending):
        lam = lam.deferred[0][1]
    if not (isinstance(lam, inference.Core) and lam.closure is not None and "params" in lam.closure):
        return False
    forbids, base = qualifiers(resolved)
    head, args = split(base)
    params = lam.closure["params"]
    if head != split(lam.feature.result)[0] or len(args) - 1 != len(params):
        return False
    p_types = [wt if wt is not None else (None if core.unbound(ep) else ep)
               for (_, wt, _, _), ep in zip(params, args[1:])]
    if any(t is None for t in p_types):
        return False
    expected_r = None if core.unbound(args[0]) else args[0]
    if not resolve_lambda(checker, lam, expected_r, p_types, forbids, eager=(expected_r is None)):
        return False
    if lam is not value:
        checker.infer(value, lam.type)
    checker.bind(core, wanted, value.type, value.word)
    return True


def infer(checker, value: Core, expected_type: str) -> None:
    """Infers a deferred lambda or generic function value from its concrete expected type."""
    if value.pending is None:
        return
    forbids, base = qualifiers(expected_type)
    head, args = split(base)
    if head != split(value.feature.result)[0]:
        raise checker.unexpected(value, expected_type)
    if "params" in value.closure:
        if len(args) - 1 != len(value.closure["params"]):
            raise checker.unexpected(value, expected_type)
        resolve_lambda(checker, value, args[0], args[1:], forbids)
        return
    box = checker.language.box_effects if value.closure.get("no_box") else frozenset()
    if not covers(value.closure["forbids"] | box, forbids):
        raise checker.unexpected(value, expected_type)
    try:
        checker.bind(value, value.feature.result, base, value.word)
    except CheckError:
        raise checker.unexpected(value, expected_type) from None
    for name in value.closure["fn"].get("generics", {}):
        if name not in value.types:
            raise CheckError(value.word, "E0104", f"can't infer which type '{name.lstrip('$')}' is")
    value.type = qualify_type(value.closure["forbids"] | (forbids & box), value.resolve(value.feature.result)[1])
    value.pending = None


def settle(checker, value: Core, type: str) -> tuple | None:
    """Gives an expression that has no type yet the one that is expected, or one that a @coercion feature makes it
    from, which it then returns with its types."""
    if value.category is None or value.category in checker.types[type].categories or checker.other(value, type):
        checker.infer(value, type)
        return None
    if (found := checker.through(type, value.category, value.word)) is None:
        raise checker.unexpected(value, type)
    feature, types, source = found
    checker.infer(value, source)
    return feature, types


def own_call(checker, node: list, expansion) -> list:
    """A call of the program's own function or callable local where its name is also a word of a pattern."""
    grammar = checker.language.grammar
    name = grammar.word_calls.get(node[1])
    if name is None or expansion.feature is not None or not (
            name in checker.table.functions or shadows_callee(checker, Word(name, node[2], expansion))):
        return node
    return [node[0], grammar.call, *node[2:4], [[LEAF, node[2], name], [MANY, []], [MANY, node[4]]]]


def record_return(checker, core: Core) -> None:
    """Records a return statement inside an unannotated block lambda, rejecting void expressions."""
    v_i = next((i for i, p in enumerate(core.feature.parameters) if p.has("result") and p.takes == "value"), None)
    val = None if v_i is None else core.values[v_i]
    if val is not None and val.feature.named_argument:
        raise CheckError(val.word, "E0103", "named arguments are only for function calls")
    if val is not None and val.pending is None and checker.types[val.type].void:
        raise CheckError(val.word, "E0103", f"expected a value, found {checker.language.spell(val.type)}")
    checker.inferred_returns.append((core, val))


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
            else:
                if expr.pending is not None:
                    resolve_eager(checker, expr)
                if expr.pending is not None:
                    if eager:
                        return False
                    raise CheckError(expr.word, "E0104", "can't infer which type this is")
                r_type = checker.language.void_type if checker.types[expr.type].void else expr.type
            stmt_feat = checker.language.expr_stmt if checker.types[r_type].void else checker.language.return_stmt
            stmt = inference.Core(stmt_feat, [expr], expr.word)
            stmt.types = {stmt_feat.parameters[0].kind: expr.type}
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
    core.feature, core.values = bl, [body_core if p.has("body") else param_cores for p in bl.parameters]
    core.packs = {pack: p_names}
    core.generics = {**bl.generics, **{n: bl.generics[pack] for n in p_names}}
    core.types = {r_param: r_type, **dict(zip(p_names, param_types))}
    full_type = qualify_type(forbids, core.resolve(bl.result)[1])
    if full_type not in checker.types:
        raise CheckError(core.word, "E0102", checker.types.instance(full_type))
    core.type, core.pending = full_type, None
    info.update(kind="statements", forbids=forbids, return_type=r_type, param_locals=param_locals)
    return True


def disambiguate(checker, fits: list[Core], given: list) -> bool:
    """Resolves all-typed deferred lambdas when multiple overloads fit, passing shared `@forbids`."""
    changed = False
    for val in given:
        if (isinstance(val, inference.Core) and val.pending is not None and val.closure
                and "params" in val.closure and all(t is not None for _, t, _, _ in val.closure["params"])):
            fsets = [qualifiers(w)[0] for c in fits for w, v in c.deferred if v is val]
            changed = resolve_eager(checker, val, frozenset.intersection(*fsets) if fsets else frozenset()) or changed
    return changed


def check_arrow_result(checker, expr: Core, expected_r: str) -> tuple[str, Core]:
    """Checks an expression lambda's body expression against its expected return type."""
    if checker.types[expected_r].void:
        if expr.pending is not None:
            raise CheckError(expr.word, "E0104", "can't infer which type this is")
        if not checker.types[expr.type].void:
            raise checker.mismatch(expr.word, expected_r, expr.type)
        return expected_r, expr
    if expr.pending is not None:
        checker.infer(expr, expected_r)
    elif expr.type != expected_r:
        if (conv := checker.conversion(expr.type, expected_r, expr.word)) is None:
            raise checker.mismatch(expr.word, expected_r, expr.type)
        expr = inference.wrap_implicit(expr, conv)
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
        for _, v in val_rets:
            resolve_eager(checker, v)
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
            if through := settle(checker, v, r_type):
                rc.values = [inference.wrap_implicit(v, [through]) if each is v else each for each in rc.values]
        elif v.type != r_type:
            conv = checker.conversion(v.type, r_type, v.word)
            if conv is None:
                raise checker.mismatch(v.word, r_type, v.type)
            rc.values = [inference.wrap_implicit(v, conv) if each is v else each for each in rc.values]
        rc.types[rc.feature.parameters[0].kind] = r_type
    if not flow_analysis.ends(body_core):
        msg = f"closure returns {checker.language.spell(r_type)}, but it can reach its end without returning"
        raise CheckError(core.word, "E0109", msg)
    return r_type
