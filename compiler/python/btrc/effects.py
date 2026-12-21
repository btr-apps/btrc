"""Checked effects, contracts, and cross-module transitive effect verification.

Core features and declaration wrappers declare @effect tags and @forbids restrictions. Each
declaration's check summarizes its own direct effects and callees without reading other bodies;
`verify()` runs deterministic BFS over module summaries (including concrete generic instances and
per-parameter default helpers) to catch transitive violations across modules while preserving
incremental early cutoff.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from . import ownership
from .flow_analysis import every
from .inference import Core
from .symbol_table import CheckError, Local, TypeParameter, Word


def matching_forbid(forbids: Iterable[str], effect: str) -> str | None:
    """The first forbidden family covering `effect` (exact match or `family:detail`), or None."""
    return next((family for family in forbids if effect == family or effect.startswith(family + ":")), None)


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
                local.constant = True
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


def check_override(word: Word, own_forbids: Iterable[str], own_effects: Iterable[str],
                   base_forbids: Iterable[str], base_effects: Iterable[str], base_word: str) -> None:
    """Enforces Liskov subtyping on effects for overrides and interface implementations (`E0137`)."""
    own_forbid_set, base_list = set(own_forbids), list(base_effects)
    for required in base_forbids:
        if required not in own_forbid_set:
            raise CheckError(word, "E0137",
                             f"'{word.text}' must keep effect restriction '{required}' from '{base_word}'")
    for added in own_effects:
        if not any(added == allowed or added.startswith(allowed + ":") for allowed in base_list):
            raise CheckError(word, "E0137",
                             f"'{word.text}' adds effect '{added}', which '{base_word}' doesn't allow")


def summarize(checker, declaration: Core) -> dict:
    """Checks direct/virtual effect violations locally and returns a compact summary for BFS."""
    own, err_eff = checker.table.own, checker.language.error_effect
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
    keep_tok = bool(own_forbids)
    direct: dict[str, int] = {eff: origin(decl_word) for eff in own_effects}
    calls: dict[tuple, int] = {}
    if own.get("constructor") and checker.table.owner is not None:
        calls[(checker.table.module, checker.types[checker.table.owner].word, 0, False)] = origin(decl_word)
    vcalls: list[list] = []
    defaults: dict[tuple[str, int, int], dict] = {}
    inners: list[list] = []
    effect_kinds, op_cats = checker.language.effect_kinds, set(checker.language.operator_categories.values())
    op_feats = {f.name for p in checker.language.pattern_operators for f in checker.language.grammar.patterns[p]}
    cell_effs = checker.language.cell.effects if checker.language.cell is not None else ()
    box_effs = tuple(sorted(checker.language.box_effects))
    weak_effs = checker.language.weak_effects

    def collect(node, into_direct: dict, into_calls: dict, into_vcalls: list,
                enforced: list[str], caught: bool) -> None:
        def record(eff: str, word: Word, label: str, is_caught: bool) -> None:
            if is_caught and eff == err_eff:
                return
            into_direct.setdefault(eff, origin(word))
            if (forbid := matching_forbid(enforced, eff)) is not None:
                raise CheckError(word, "E0136", f"'{label}' has effect '{eff}', forbidden here ({forbid})")

        def walk(item, is_caught: bool) -> None:
            if isinstance(item, list):
                for each in item:
                    walk(each, is_caught)
                return
            if not isinstance(item, Core) or item.values is None or item.feature.table:
                return
            feat = item.feature
            if feat.callable == "statements" and item.closure is not None:
                if item.closure["captures"]:
                    for eff in cell_effs:
                        record(eff, item.word, feat.label, is_caught)
                lam_forbids = sorted(item.closure["forbids"])
                lam_dir, lam_calls, lam_vcalls = {}, {}, []
                if box_effs:
                    bad_cap = any(
                        c.boxed or (checker.language.closure_category in checker.types[c.type].categories
                                    and not set(box_effs).issubset(checker.types[c.type].forbids))
                        for c in item.closure["captures"])
                    if bad_cap:
                        for eff in box_effs:
                            lam_dir.setdefault(eff, origin(item.word))
                            if (forbid := matching_forbid(lam_forbids, eff)) is not None:
                                raise CheckError(item.word, "E0136",
                                                 f"'{feat.label}' has effect '{eff}', forbidden here ({forbid})")
                body = next(v for p, v in zip(feat.parameters, item.values) if p.has("body"))
                collect(body, lam_dir, lam_calls, lam_vcalls, lam_forbids, False)
                if lam_forbids and lam_calls:
                    inners.append([lam_forbids, sorted([[*k, t] for k, t in lam_calls.items()])])
                return
            if feat.default_value:
                fn_d = next(v for p, v in zip(feat.parameters, item.values)
                            if p.has("defaultValue") and isinstance(v, dict))
                idx_w = next(v for p, v in zip(feat.parameters, item.values)
                             if p.has("defaultValue") and p.takes == "Number")
                val_node = next(v for p, v in zip(feat.parameters, item.values) if p.takes == "value")
                d_dir, d_calls, d_vcalls = {}, {}, []
                collect(val_node, d_dir, d_calls, d_vcalls, enforced, False)
                sub = {k: v for k, v in (
                    ("direct", sorted(d_dir)), ("calls", sorted(list(k) for k in d_calls)),
                    ("vcalls", [[v[0], v[1], v[3]] for v in d_vcalls])) if v}
                if sub:
                    defaults[(fn_d["name"], fn_d["n"], int(idx_w.text))] = sub
                    if enforced:
                        edge = (checker.table.module, f"{fn_d['name']}#default#{idx_w.text}", fn_d["n"], False)
                        into_calls.setdefault(edge, origin(val_node.word))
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
            if cell_effs and any(p.has("declares") and isinstance(v, Local) and v.boxed
                                 for p, v in zip(feat.parameters, item.values)):
                for eff in cell_effs:
                    record(eff, item.word, feat.label, is_caught)
            if feat.kind not in effect_kinds and "Function" not in feat.declares and "TypeName" not in feat.declares:
                for eff in feat.effects:
                    record(eff, item.word, feat.label, is_caught)
            if weak_effs and feat.assigns and ownership.is_weak_expr(checker.types, item.values[feat.assigns[0][0]]):
                for eff in weak_effs:
                    record(eff, item.word, feat.label, is_caught)
            if feat.callable == "apply":
                target = next(v for p, v in zip(feat.parameters, item.values)
                              if p.takes == "value" and p.kind != feat.variadic)
                while isinstance(target, Core) and target.feature.cast:
                    target = target.values[0]
                t_forbids = sorted(checker.types[target.type].forbids)
                into_vcalls.append([feat.label, t_forbids, origin(item.word), is_caught])
                for forbid in enforced:
                    if not (is_caught and forbid == err_eff) and forbid not in t_forbids:
                        raise CheckError(item.word, "E0136",
                                         f"call to '{feat.label}' can't guarantee avoiding '{forbid}'")
            if (feat.name in op_feats and item.values and isinstance(item.values[0], Core)
                    and item.values[0].type and isinstance(tp := checker.types[item.values[0].type], TypeParameter)
                    and tp.reference_counted and not op_cats.isdisjoint(tp.categories)):
                into_vcalls.append([feat.label, [], origin(item.word), is_caught])
                for forbid in enforced:
                    if not (is_caught and forbid == err_eff):
                        raise CheckError(item.word, "E0136",
                                         f"call to '{feat.label}' can't guarantee avoiding '{forbid}'")
            is_raise = feat.annotation("ends") is not None and err_eff and err_eff in feat.effects
            if feat.callable in ("reference", "bound") and item.type:
                ref_forbids = sorted(checker.types[item.type].forbids)
                val = next((v for p, v in zip(feat.parameters, item.values)
                            if p.takes == "Function" and not p.has("declares") and isinstance(v, dict)), None)
                if val is not None:
                    for eff in val.get("effects", ()):
                        if matching_forbid(val.get("forbids", ()), eff) is not None:
                            raise CheckError(item.word, "E0136",
                                             f"'{val['name']}' has effect '{eff}', so it can't be called directly")
                if ref_forbids and val is not None and "names" not in val and val.get("module"):
                    is_virt = bool((val.get("virtual") or val.get("abstract")) and not val.get("inline")
                                   and val.get("access") != "private")
                    if is_virt:
                        for forbid in ref_forbids:
                            if forbid not in val.get("forbids", ()):
                                raise CheckError(item.word, "E0136",
                                                 f"'{val['name']}' can't guarantee avoiding '{forbid}'")
                    else:
                        c_types = tuple(item.resolve(g)[1] for g in val.get("generics", ()))
                        concrete = c_types and all(
                            t in checker.types and not isinstance(checker.types[t], TypeParameter) for t in c_types)
                        edge = (val["module"], val.get("declared_in", val["name"]), val["n"], False,
                                *(c_types if concrete else ()))
                        inners.append([ref_forbids, [[*edge, origin(item.word)]]])
            if feat.callable not in ("reference", "bound"):
                for param, val in zip(feat.parameters, item.values):
                    if (is_raise or param.takes != "Function" or param.has("declares") or param.has("defaultValue")
                            or not isinstance(val, dict)):
                        continue
                    fn_forbids = val.get("forbids", ())
                    is_virtual = bool((val.get("virtual") or val.get("abstract")) and not val.get("inline")
                                      and val.get("access") != "private" and not param.has("extended")
                                      and not feat.default_argument)
                    for eff in val.get("effects", ()):
                        if matching_forbid(fn_forbids, eff) is not None:
                            raise CheckError(item.word, "E0136",
                                             f"'{val['name']}' has effect '{eff}', so it can't be called directly")
                        record(eff, item.word, val["name"], is_caught)
                    if is_virtual:
                        into_vcalls.append([val["name"], list(fn_forbids), origin(item.word), is_caught])
                        for forbid in enforced:
                            if not (is_caught and forbid == err_eff) and forbid not in fn_forbids:
                                raise CheckError(item.word, "E0136",
                                                 f"call to '{val['name']}' can't guarantee avoiding '{forbid}'")
                    elif "names" not in val and val.get("module"):
                        if feat.default_argument:
                            idx_s = item.values[1].text
                            edge = (val["module"], f"{val['name']}#default#{idx_s}", val["n"], is_caught)
                            into_calls.setdefault(edge, origin(item.word))
                        elif "tag" not in val:
                            c_types = tuple(item.resolve(g)[1] for g in val.get("generics", ()))
                            concrete = c_types and all(
                                t in checker.types and not isinstance(checker.types[t], TypeParameter) for t in c_types)
                            target = (val["module"], val.get("declared_in", val["name"]), val["n"], is_caught,
                                      *(c_types if concrete else ()))
                            into_calls.setdefault(target, origin(item.word))
            for param, val in zip(feat.parameters, item.values):
                if isinstance(val, (Core, list)) and param.kind not in effect_kinds:
                    walk(val, is_caught)

        walk(node, caught)

    collect(declaration, direct, calls, vcalls, own_forbids, False)
    return {k: v for k, v in (
        ("forbids", own_forbids),
        ("direct", sorted([e, t] for e, t in direct.items()) if keep_tok else sorted(direct)),
        ("calls", sorted([[*k, t] for k, t in calls.items()] if keep_tok else [list(k) for k in calls],
                         key=lambda row: (len(row), row))),
        ("vcalls", vcalls if keep_tok else [[v[0], v[1], v[3]] for v in vcalls]),
        ("defaults", sorted([fn_n, n, idx, sub] for (fn_n, n, idx), sub in defaults.items())),
        ("inner", inners),
    ) if v}


def verify(modules: list[tuple[str, str, dict]], err_eff: str) -> list[tuple[str, str, int, int, str, str]]:
    """Deterministic BFS over module effect summaries for transitive `E0136` violations."""
    nodes: dict[tuple, dict] = {}
    roots: list[tuple] = []
    for path, mod, summary in modules:
        for lbl, n, ctypes, info in summary["items"]:
            nodes[(mod, lbl, n, *ctypes)] = info
            for fn_n, fn_i, d_idx, sub in info.get("defaults", ()):
                nodes[(mod, f"{fn_n}#default#{d_idx}", fn_i)] = sub
            if info.get("forbids") and not ctypes:
                roots.append((path, mod, lbl, n, info["forbids"], info.get("calls", ()), True))
            if not ctypes:
                for n_forbids, n_calls in info.get("inner", ()):
                    roots.append((path, mod, lbl, n, n_forbids, n_calls, False))
    found: list[tuple[str, str, int, int, str, str]] = []
    for path, mod_name, lbl, n, forbids, start_calls, is_decl in roots:
        start = (mod_name, lbl, n)
        for forbid in forbids:
            queue = deque()
            visited = {start} if is_decl else set()
            for call in start_calls:
                tok, body = call[-1], call[:-1]
                cm, cl, cn, caught, *ctypes = body
                if not (caught and forbid == err_eff):
                    nxt = (cm, cl, cn, *ctypes)
                    nxt = nxt if (nxt in nodes or not ctypes) else (cm, cl, cn)
                    if nxt not in visited:
                        visited.add(nxt)
                        step = cl.split("#default#")[0]
                        queue.append((nxt, [lbl] if step == lbl else [lbl, step], tok))
            hit = None
            while queue and hit is None:
                cur, chain, first_tok = queue.popleft()
                cur_info = nodes.get(cur) or {}
                cur_tok = bool(cur_info.get("forbids"))
                who = f"'{lbl}'" if is_decl else f"closure in '{lbl}'"
                for item in cur_info.get("direct", ()):
                    eff = item[0] if cur_tok else item
                    if matching_forbid((forbid,), eff) is not None:
                        hit = (first_tok or 0,
                               f"{who} forbids '{forbid}', reached '{eff}' via {' > '.join(chain)}")
                        break
                for v in () if hit else cur_info.get("vcalls", ()):
                    vname, vforbids, vcaught = (v[0], v[1], v[3]) if cur_tok else (v[0], v[1], v[2])
                    if not (vcaught and forbid == err_eff) and forbid not in vforbids:
                        via = " > ".join([*chain, vname])
                        hit = (first_tok or 0, f"{who} forbids '{forbid}', reached unguaranteed call via {via}")
                        break
                for call in () if hit else cur_info.get("calls", ()):
                    tok, body = (call[-1], call[:-1]) if cur_tok else (None, call)
                    cm, cl, cn, caught, *ctypes = body
                    if not (caught and forbid == err_eff):
                        nxt = (cm, cl, cn, *ctypes)
                        nxt = nxt if (nxt in nodes or not ctypes) else (cm, cl, cn)
                        if nxt not in visited:
                            visited.add(nxt)
                            step = cl.split("#default#")[0]
                            at = first_tok if first_tok is not None else tok
                            queue.append((nxt, chain if step == chain[-1] else [*chain, step], at))
            if hit is not None:
                found.append((path, lbl, n, hit[0], "E0136", hit[1]))
    return found
