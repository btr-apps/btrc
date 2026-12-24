"""Checked effects, contracts, and cross-module transitive effect verification.

Core features and declaration wrappers declare @effect tags and @forbids restrictions. Each
declaration's check summarizes its own direct effects and callees without reading other bodies;
effect_graph.py then searches the summaries of the whole program, with its concrete generic instances
and its per-parameter default helpers, so an edit that changes no summary checks nothing else again.
"""

from collections.abc import Iterable

from . import layout, releases
from .flow_analysis import declared, every
from .inference import Core
from .loader import VALUE
from .symbol_table import CheckError, TypeParameter, UserType, Word


def matching_forbid(forbids: Iterable[str], effect: str) -> str | None:
    """The first forbidden family covering `effect` (exact match or `family:detail`), or None."""
    return next((family for family in forbids if effect == family or effect.startswith(family + ":")), None)


def applied(node: Core) -> Core:
    """The closure that a node calls, as it was before its type was widened."""
    closure = next(value for parameter, value in zip(node.feature.parameters, node.values)
                   if parameter.takes == "value" and parameter.kind != node.feature.variadic)
    while isinstance(closure, Core) and closure.feature.cast:
        closure = closure.values[0]
    return closure


def throws(types, node: Core) -> bool:
    """Whether a node calls a function or a closure that may have the language's error effect."""
    err = node.feature.language.error_effect
    if not err or node.feature.kind != VALUE or node.feature.callable in ("reference", "bound"):
        return False
    if node.feature.callable == "apply":
        return err not in types[applied(node).type].forbids
    if releases.runs_methods(node.feature):
        return any(err not in function.get("forbids", ()) for _, function in releases.methods(types, node))
    function = releases.called(node)
    if not function or "tag" in function and not node.feature.default_argument:
        return False
    return err not in function.get("forbids", ()) and ("names" not in function or err in function.get("effects", ()))


def origin(word: Word) -> int:
    """Source token index in the program file, unwinding any shorthand expansions."""
    while word.expansion.feature is not None:
        word = word.expansion.word
    return word.token


def check_handles(checker, body) -> None:
    """Checks every @handles statement for at least one handler/cleanup and non-shadowed handlers (`E0138`)."""
    for node in every(body):
        if node.feature.handles is None:
            continue
        _, _, h_idx, c_idx = node.feature.handles
        handlers, cleanup = node.values[h_idx], node.values[c_idx]
        if not handlers and not cleanup:
            raise CheckError(node.word, "E0138", f"'{node.feature.label}' needs at least one handler or cleanup block")
        seen: list[str] = []
        for handler in handlers:
            tp = next((p for p in handler.feature.parameters if p.subtype is not None), None)
            if tp is None:
                continue
            caught = handler.resolve(tp.of)[1]
            for prev in seen:
                if caught == prev or checker.types.subtype(caught, prev):
                    what = checker.language.spell(caught)
                    msg = (f"duplicate handler for '{what}'" if caught == prev
                           else f"handler for '{what}' is already covered by '{checker.language.spell(prev)}'")
                    raise CheckError(handler.word, "E0138", msg)
            seen.append(caught)


def check_contracts(checker, body_raw: tuple | None) -> None:
    """Checks queued @requires (before parent/body) and @ensures (with body-unassigned narrowing)."""
    queued = list(checker.contracts)
    checker.contracts.clear()
    posts: list[tuple[Core, int]] = []
    for contract_core, cond_index in queued:
        if contract_core.feature.contract == "postcondition":
            posts.append((contract_core, cond_index))
            continue
        contract_core.values[cond_index] = checker.checked(*contract_core.values[cond_index])
        checker.late(contract_core, cond_index)
        checker.preconditions.append(contract_core.values[cond_index])
        checker.narrowed |= checker.facts(contract_core.values[cond_index], True)
    if body_raw is None or not posts:
        if body_raw is None:
            checker.contracts.extend(posts)
        return
    saved_narrowed = checker.narrowed
    checker.narrowed = checker.unassigned(saved_narrowed, *body_raw)
    try:
        for contract_core, cond_index in posts:
            feature = contract_core.feature
            res_idx, res_param = next((i, p) for i, p in enumerate(feature.parameters)
                                      if p.has("result") and p.takes == "Variable")
            opened = checker.result is not None
            if opened:
                checker.table.open()
                word = Word(res_param.name, contract_core.word.token, contract_core.word.expansion)
                local = checker.table.declare(word, checker.result, True)
                local.immutable = True
                contract_core.values[res_idx] = local
                contract_core.types[res_param.of] = checker.result
            else:
                contract_core.values[res_idx] = None
                contract_core.types[res_param.of] = checker.language.void_type
            try:
                contract_core.values[cond_index] = checker.checked(*contract_core.values[cond_index])
                checker.late(contract_core, cond_index)
            finally:
                if opened:
                    checker.table.close()
    finally:
        checker.narrowed = saved_narrowed


def check_override(language, word: Word, own: dict, base: dict, base_word: str) -> None:
    """Enforces Liskov subtyping on effects for overrides and interface implementations (`E0137`)."""
    for required in base.get("forbids", ()):
        if required not in own.get("forbids", ()):
            raise CheckError(word, "E0137",
                             f"'{word.text}' must keep effect restriction '{required}' from '{base_word}'")
    for added in own.get("effects", ()):
        if not any(added == allowed or added.startswith(allowed + ":") for allowed in base.get("effects", ())):
            raise CheckError(word, "E0137",
                             f"'{word.text}' adds effect '{added}', which '{base_word}' doesn't allow")
    # One effect has to forbid all that one of the base does: what forbids the same as @realtime isn't realtime code.
    kept = [language.by_name[each].forbids for each in own.get("promises", ())]
    for promised in (language.by_name[each] for each in base.get("promises", ())):
        if promised.forbids and not any({*promised.forbids} <= {*forbids} for forbids in kept):
            raise CheckError(word, "E0137", f"'{word.text}' must be '{promised.label}', as in '{base_word}'")


def risky(type: str | None) -> str:
    return f": the closure has a '{type}', which another thread can change" if type else ""


def shares(checker, name: str, seen: tuple[str, ...] = ()) -> bool:
    """Whether code that is given a value of a type can reach something with it that other threads
    could change: an object, but for text and one that all it can do with is @send, or a closure
    that isn't. A type argument, and what such a function takes or returns, can be such a value too."""
    types, wanted = checker.types, checker.language.box_effects
    if name in seen or name in checker.language.texts or name not in types or not types[name].reference_counted:
        return False
    seen, given = (*seen, name), list(releases.arguments(types[name]))
    if isinstance(types[name], TypeParameter):
        return True
    for each in releases.objects(types, name):
        if not isinstance(types[each], UserType):
            if not wanted <= types[each].forbids:
                return True
            given += releases.arguments(types[each])
            continue
        for type in [types[each], *types.inherited(each)]:
            members = [(field, info[1], None) for field, info in type.fields.items()]
            members += [(function["name"], function["access"], function) for all in type.functions.values()
                        for function in all if function["object"] and not function.get("constructor")]
            for member, access, function in members:
                if checker.table.hidden(checker.declared, member, access, type.shape["package"], type.name) or (
                        function and function.get("abstract") and not types[each].shape["abstract"]):
                    continue  # no one can use it, or the type has another function with the code for it
                if function is None or not wanted <= set(function.get("forbids", ())):
                    return True
                given += type.signature(function)
    return any(shares(checker, each, seen) for each in given)


def summarize(checker, declaration: Core) -> dict:
    """Checks direct/virtual effect violations locally and returns a compact summary for BFS.

    `calls` are what it calls, each as [module, label, n, caught, token, type arguments...]. Some
    labels are more than a declaration: `Vector.push#` is whichever method a call of `Vector.push`
    can run, `Task#` a release of a `Task`, `Task.start$` a release of what `Task.start` returns,
    `Vector.resize@1` the default of a parameter, and `main'1` a closure that `main` makes. `nodes`
    are those that this declaration alone can describe, `inner` the closures with a restriction, each
    with the type of what it takes that other threads could change, or an empty string, and `under` pairs of one of
    those labels and one of the methods or types that it is."""
    own, err_eff, types = checker.table.own, checker.language.error_effect, checker.types
    own_forbids, own_effects = list(own.get("forbids", ())), list(own.get("effects", ()))
    decl_word = checker.declared or declaration.word
    decl_name = decl_word.text or own["name"]
    inner = declaration
    while "Function" not in inner.feature.declares and inner.values and (nxt := next(
            (v for p, v in zip(inner.feature.parameters, inner.values)
             if isinstance(v, Core) and p.kind == inner.feature.kind), None)) is not None:
        inner = nxt
    self_eff, self_forb = set(inner.feature.effects), list(inner.feature.forbids)
    for eff in own_effects:
        if (forbid := matching_forbid(own_forbids, eff)) is not None:
            if eff in self_eff and matching_forbid(self_forb, eff) is not None:
                continue
            raise CheckError(decl_word, "E0136",
                             f"effect '{eff}' conflicts with restriction '{forbid}' on '{decl_name}'")
    nodes: list[list] = []
    ending: list[tuple] = []
    inners: list[list] = []
    effect_kinds, op_cats = checker.language.effect_kinds, set(checker.language.operator_categories.values())
    op_feats = checker.language.op_feats
    cell_effs = checker.language.cell.effects if checker.language.cell is not None else ()
    box_effs = tuple(sorted(checker.language.box_effects))
    weak_effs = checker.language.weak_effects
    ends, results, moved = releases.lasts(checker, declaration)

    def target(module: str, label: str, n: int, arguments: Iterable[str], caught: bool = False) -> tuple:
        """The key of a call. A type argument that is a type parameter leaves the instance open."""
        given = [*releases.flat(arguments)]
        known = all(each in types and not isinstance(types[each], TypeParameter) for each in given)
        return module, label, n, caught, *(given if known else ())

    def release(name: str) -> tuple:
        type = types[name]
        return target(type.module, f"{type.word}#", 0, type.arguments.values()) if isinstance(type, UserType) else (
            "", f"{checker.language.spell(name)}#", 0, False)

    def callee(core: Core, function: dict, caught: bool = False, mark: str = "") -> tuple:
        """The key of a function that a node names, or of all the methods that can replace it."""
        mark = "#" * bool(function.get("virtual") and not function.get("inline") and function["access"] != "private"
                          and not any(each.has("super") for each in core.feature.parameters)) + mark
        return target(function["module"], function.get("declared_in", function["name"]) + mark, function["n"],
                      [core.resolve(each)[1] for each in function.get("generics", ())], caught)

    def dropped(each: Core | str) -> list[tuple]:
        """The keys of what losing the last reference to an object of a type, or to a call's result, runs."""
        if isinstance(each, str):
            return [release(each)]
        function = releases.called(each)
        if "tag" in function or "names" in function and releases.written(checker, each, "keep"):
            return []
        if (not function or "names" in function or function.get("abstract")
                or function.get("constructor") and types[each.type].heap):
            return [release(name) for name in releases.objects(types, each.type)]
        return [callee(each, function, mark="$")]

    def risk_of(item: Core, given: Iterable[str]) -> str:
        """The type of the first thing that a closure takes that other threads could change."""
        return next((checker.language.spell(each) for each in (*releases.taken(item), *given)
                     if shares(checker, each)), "")

    def summary(node, enforced: list[str], tokens: bool, risk: str | None = None) -> dict:
        """What some code does by itself, with each fact's first token, or 0 for all without `tokens`.
        `risk` is the type of what a closure takes that other threads could change: without one, it
        can change only objects that it made, and call only the closures that it made."""
        direct: dict[str, int] = {}
        calls: dict[tuple, int] = {}
        vcalls: list[list] = []

        def record(eff: str, word: Word, label: str, is_caught: bool) -> None:
            if is_caught and eff == err_eff:
                return
            direct.setdefault(eff, origin(word))
            if (forbid := matching_forbid(enforced, eff)) is not None:
                check = word.expansion.feature and word.expansion.feature.name
                if any(each.otherwise == check for each in checker.language.features if each.otherwise):
                    raise CheckError(word.expansion.word, "E0136", f"this index isn't proven to be in range, and its "
                                     f"check has effect '{eff}', forbidden here ({forbid}): compare it with the length")
                raise CheckError(word, "E0136", f"'{label}' has effect '{eff}', forbidden here ({forbid})")

        def unsure(name: str, forbids: Iterable[str], word: Word, is_caught: bool,
                   checked: Iterable[str] = enforced) -> None:
            if checked is enforced:
                vcalls.append([name, list(forbids), is_caught, origin(word) if tokens else 0])
            for forbid in checked:
                if forbid not in forbids and not (is_caught and forbid == err_eff) and not (
                        risk == "" and name[-1] in "'#" and forbid in box_effs):
                    raise CheckError(word, "E0136", "call to '{}' can't guarantee avoiding '{}'{}".format(
                        name.rstrip("'#"), forbid, risky(risk if forbid in box_effs else "")))

        def walk(item, is_caught: bool) -> None:
            if isinstance(item, list):
                for each in item:
                    walk(each, is_caught)
                return
            if not isinstance(item, Core) or item.values is None or item.feature.table:
                if isinstance(item, Core) and not item.feature.declares and any(
                        p.has("body") for p in item.feature.parameters):
                    ending.append(target(*item.use[:3], item.use[3:]))  # the code that ends an object of the type
                return
            feat, params = item.feature, item.feature.parameters
            if feat.callable == "statements" and item.closure is not None:
                if item.closure["captures"]:
                    for eff in cell_effs:
                        record(eff, item.word, feat.label, is_caught)
                lam_forbids = sorted(item.closure["forbids"])
                taken = risk_of(item, releases.arguments(types[item.type])) if lam_forbids else None
                made = summary(next(v for p, v in zip(params, item.values) if p.has("body")), lam_forbids,
                               bool(lam_forbids), taken)
                if any(c.boxed or (checker.language.closure_category in types[c.type].categories
                                   and not set(box_effs).issubset(types[c.type].forbids))
                       for c in item.closure["captures"]):
                    for eff in box_effs:
                        if (forbid := matching_forbid(lam_forbids, eff)) is not None:
                            raise CheckError(item.word, "E0136",
                                             f"'{feat.label}' has effect '{eff}', forbidden here ({forbid})")
                if lam_forbids and "calls" in made:
                    inners.append([lam_forbids, made["calls"], taken])
                elif made and not lam_forbids:
                    nodes.append([label := f"{own['name']}'{len(nodes)}", own["n"], made])
                    calls[target(checker.table.module, label, own["n"], own.get("types", ()))] = origin(item.word)
                return
            if feat.default_value:
                fn_d = next(v for p, v in zip(params, item.values) if p.has("defaultValue") and isinstance(v, dict))
                idx_w = next(v for p, v in zip(params, item.values) if p.has("defaultValue") and p.takes == "Number")
                val_node = next(v for p, v in zip(params, item.values) if p.takes == "value")
                if sub := summary(val_node, enforced, False):
                    nodes.append([label := f"{fn_d['name']}@{idx_w.text}", fn_d["n"], sub])
                    if enforced:
                        calls.setdefault((checker.table.module, label, fn_d["n"], False), origin(val_node.word))
                return
            if feat.handles is not None:
                eff_name, g_idx, h_idx, c_idx = feat.handles
                handlers = item.values[h_idx]
                all_err = any(isinstance(h, Core) and h.resolve(p.of)[1] == p.subtype
                              for h in handlers for p in h.feature.parameters if p.subtype is not None)
                walk(item.values[g_idx], is_caught or (eff_name == err_eff and all_err))
                walk(handlers, is_caught)
                walk(item.values[c_idx], is_caught)
                return
            if cell_effs and any(each.boxed for each in declared(item)):
                for eff in cell_effs:
                    record(eff, item.word, feat.label, is_caught)
            if feat.kind not in effect_kinds and "Function" not in feat.declares and "TypeName" not in feat.declares:
                for eff in () if releases.runs_methods(feat) else feat.effects:
                    record(eff, item.word, feat.label, is_caught)
            for has, function in releases.methods(types, item):
                calls.setdefault(target(function["module"], function.get("declared_in", function["name"]) + "#",
                                        function["n"], has.arguments.values(), is_caught), origin(item.word))
            if weak_effs and feat.assigns and releases.is_weak_expr(types, item.values[feat.assigns[0][0]]):
                for eff in weak_effs:
                    record(eff, item.word, feat.label, is_caught)
            if (named := layout.static_field(types, item)) is not None and not named[2]:
                for eff in box_effs:  # any thread can change it
                    record(eff, item.word, next(v.text for p, v in zip(params, item.values) if p.takes == "Field"),
                           is_caught)
            for each in ends.get(id(item), ()):
                calls.update((key, origin(item.word)) for key in dropped(each) if key not in calls)
            if feat.callable == "apply":
                unsure(f"{feat.label}'", sorted(types[applied(item).type].forbids), item.word, is_caught)
            if (feat.name in op_feats and item.values and isinstance(item.values[0], Core)
                    and item.values[0].type and isinstance(tp := types[item.values[0].type], TypeParameter)
                    and tp.reference_counted and not op_cats.isdisjoint(tp.categories)):
                unsure(feat.label, (), item.word, is_caught)
            is_raise = feat.annotation("terminates") is not None and err_eff and err_eff in feat.effects
            for param, val in zip(params, item.values):
                if (is_raise or param.takes != "Function" or param.has("declares") or param.has("defaultValue")
                        or not isinstance(val, dict)):
                    continue
                fn_forbids = val.get("forbids", ())
                if any(p.takes == "Arguments" for p in params) and set(feat.effects) - set(val.get("effects", ())):
                    raise CheckError(item.word, "E0136", f"'{feat.label}' takes a function with effect "
                                                         f"'{feat.effects[0]}', which '{val['name']}' doesn't have")
                for eff in val.get("effects", ()):
                    if eff in fn_forbids and eff not in feat.effects:  # only a feature with that effect names it
                        raise CheckError(item.word, "E0136",
                                         f"'{val['name']}' has effect '{eff}', so it can't be called directly")
                open_ = "names" not in val and val.get("module") and "tag" not in val
                if feat.callable in ("reference", "bound"):
                    forbids = sorted(types[item.type].forbids) if item.type and open_ else ()
                    if val.get("abstract") and (missing := next((f for f in forbids if f not in fn_forbids), None)):
                        raise CheckError(item.word, "E0136", f"'{val['name']}' can't guarantee avoiding '{missing}'")
                    if open_ and not forbids:
                        calls.setdefault(callee(item, val, mark="'"), origin(item.word))
                    if forbids and not val.get("abstract"):
                        key = callee(item, val)
                        inners.append([forbids, [[*key[:4], origin(item.word), *key[4:]]],
                                       risk_of(item, val["parameters"])])
                    continue
                for eff in val.get("effects", ()):
                    record(eff, item.word, val["name"], is_caught)
                if feat.default_argument and "names" not in val and val.get("module"):
                    calls.setdefault((val["module"], f"{val['name']}@{item.values[1].text}", val["n"], is_caught),
                                     origin(item.word))
                elif val.get("abstract") and not val.get("constructor"):
                    calls.setdefault(callee(item, val, is_caught), origin(item.word))
                    unsure(f"{val['name']}#", fn_forbids, item.word, is_caught)
                elif open_:
                    key = callee(item, val, is_caught)
                    calls.setdefault(key, origin(item.word))
                    if key[1].endswith("#") and risk != "":
                        unsure(val["name"], fn_forbids, item.word, is_caught, set(enforced) & set(box_effs))
            for param, val in zip(params, item.values):
                if isinstance(val, (Core, list)) and param.kind not in effect_kinds:
                    walk(val, is_caught)

        if node is declaration:
            direct.update((eff, origin(decl_word)) for eff in own_effects)
            if own.get("constructor") and checker.table.owner is not None:
                calls[(checker.table.module, types[checker.table.owner].word, 0, False)] = origin(decl_word)
        walk(node, False)
        return {k: v for k, v in (
            ("direct", sorted([e, t * tokens] for e, t in direct.items())),
            ("calls", sorted([[*k[:4], t * tokens, *k[4:]] for k, t in calls.items()],
                             key=lambda row: (len(row), row))), ("vcalls", vcalls)) if v}

    def rows(keys: Iterable[tuple]) -> dict:
        return {"calls": sorted(([*k[:4], 0, *k[4:]] for k in set(keys)), key=lambda row: (len(row), row))}

    made = summary(declaration, own_forbids, bool(own_forbids))
    under = {(release(to), release(each)) for to, each in moved}
    if results:
        nodes.append([own["name"] + "$", own["n"], rows(key for each in results for key in dropped(each))])
    if checker.owner is not None and types[checker.owner].heap:  # what a release of one of its objects runs
        ending += [release(name) for each, _ in releases.owned(types, checker.owner)
                   for name in releases.objects(types, each)]
        nodes.append([f"{types[checker.owner].word}#", 0, rows(ending)])
        under |= {(release(each.name), release(checker.owner)) for each in types.chain(checker.owner)[1:]}
    under |= {tuple(target(each["module"], each["name"] + mark, each["n"], type.arguments.values())
                    for type, each in pair) for pair in checker.replaced for mark in ("#", "#$")}
    return {**({"forbids": own_forbids} if own_forbids else {}), **made, **{k: v for k, v in (
        ("nodes", sorted(nodes, key=lambda row: row[:2])), ("inner", inners), ("under", sorted(
            [[[*k[:4], 0, *k[4:]] for k in pair] for pair in under], key=str))) if v}}
