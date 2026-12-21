"""Checked effects, contracts, and cross-module transitive effect verification.

Core features and declaration wrappers declare @effect tags and @forbids restrictions. Each
declaration's check summarizes its own direct effects and callees without reading other bodies;
`verify()` runs deterministic BFS over module summaries to catch transitive violations across
modules while keeping incremental early cutoff intact.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from .inference import Core
from .symbol_table import CheckError, Word


def forbids_effect(forbids: Iterable[str], effect: str) -> bool:
    """Whether any forbidden family in `forbids` covers `effect` (exact match or `family:detail`)."""
    return any(effect == family or effect.startswith(family + ":") for family in forbids)


def matching_forbid(forbids: Iterable[str], effect: str) -> str | None:
    """The first forbidden family covering `effect`, or None."""
    return next((family for family in forbids if effect == family or effect.startswith(family + ":")), None)


def check_contracts(checker) -> None:
    """Type-checks queued @requires/@ensures condition expressions once parameters are in scope."""
    queued = list(checker.contracts)
    checker.contracts.clear()
    for contract_core, cond_index in queued:
        feature = contract_core.feature
        if feature.contract != "postcondition":
            contract_core.values[cond_index] = checker.checked(*contract_core.values[cond_index])
            checker.late(contract_core, cond_index)
            checker.narrowed |= checker.facts(contract_core.values[cond_index], True)
            continue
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
    for eff in own_effects:
        if (forbid := matching_forbid(own_forbids, eff)) is not None:
            raise CheckError(decl_word, "E0136",
                             f"effect '{eff}' conflicts with restriction '{forbid}' on '{decl_word.text}'")
    direct: dict[str, int] = {eff: decl_word.token for eff in own_effects}
    calls: dict[tuple[str, str, int, bool], int] = {}
    if own.get("constructor") and checker.table.owner is not None:
        calls[(checker.table.module, checker.types[checker.table.owner].word, 0, False)] = decl_word.token
    vcalls: list[list] = []
    effect_kinds = checker.language.effect_kinds

    def record(eff: str, word: Word, label: str, caught: bool) -> None:
        if caught and eff == err_eff:
            return
        direct.setdefault(eff, word.token)
        if (forbid := matching_forbid(own_forbids, eff)) is not None:
            raise CheckError(word, "E0136", f"'{label}' has effect '{eff}', forbidden here ({forbid})")

    def walk(item, caught: bool) -> None:
        if isinstance(item, list):
            for each in item:
                walk(each, caught)
            return
        if not isinstance(item, Core) or item.values is None:
            return
        feat = item.feature
        if feat.handles is not None:
            eff_name, g_idx, h_idx, c_idx = feat.handles
            handlers = item.values[h_idx]
            all_err = any(isinstance(h, Core) and h.resolve(p.of)[1] == p.subtype
                          for h in handlers for p in h.feature.parameters if p.subtype is not None)
            walk(item.values[g_idx], caught or (eff_name == err_eff and all_err))
            walk(handlers, caught)
            walk(item.values[c_idx], caught)
            return
        if feat.kind not in effect_kinds and "Function" not in feat.declares and "TypeName" not in feat.declares:
            for eff in feat.effects:
                record(eff, item.word, feat.label, caught)
        if feat.table:
            return
        is_raise = feat.annotation("ends") is not None and err_eff and err_eff in feat.effects
        for param, val in zip(feat.parameters, item.values):
            if (is_raise or param.takes != "Function" or param.has("declares") or param.has("defaultValue")
                    or not isinstance(val, dict)):
                continue
            fn_forbids = val.get("forbids", ())
            is_virtual = bool((val.get("virtual") or val.get("abstract")) and not val.get("inline")
                              and val.get("access") != "private" and not param.has("extended"))
            for eff in val.get("effects", ()):
                record(eff, item.word, val["name"], caught)
            if is_virtual:
                vcalls.append([val["name"], list(fn_forbids), item.word.token, caught])
                for forbid in own_forbids:
                    if not (caught and forbid == err_eff) and forbid not in fn_forbids:
                        raise CheckError(item.word, "E0136",
                                         f"call to '{val['name']}' can't guarantee avoiding '{forbid}'")
            elif "names" not in val and "tag" not in val and val.get("module"):
                calls.setdefault((val["module"], val.get("declared_in", val["name"]), val["n"], caught),
                                 item.word.token)
        for param, val in zip(feat.parameters, item.values):
            if isinstance(val, (Core, list)) and param.kind not in effect_kinds:
                walk(val, caught)

    walk(declaration, False)
    summary: dict = {}
    if own_forbids:
        summary["forbids"] = own_forbids
    if direct:
        summary["direct"] = sorted([eff, tok] for eff, tok in direct.items())
    if calls:
        summary["calls"] = sorted([m, lbl, n, c, tok] for (m, lbl, n, c), tok in calls.items())
    if vcalls:
        summary["vcalls"] = vcalls
    return summary


def verify(modules: list[tuple[str, str, dict]], err_eff: str) -> list[tuple[str, str, int, int, str, str]]:
    """Deterministic BFS over module effect summaries for transitive `E0136` violations."""
    nodes = {(mod, lbl, n): info for _, mod, summary in modules for lbl, n, info in summary["items"]}
    roots = [(p, mod, lbl, n, info) for p, mod, summary in modules
             for lbl, n, info in summary["items"] if info.get("forbids")]
    found: list[tuple[str, str, int, int, str, str]] = []
    for path, mod_name, lbl, n, info in roots:
        start = (mod_name, lbl, n)
        for forbid in info["forbids"]:
            queue, visited, hit = deque([(start, [lbl], None)]), {start}, None
            while queue and hit is None:
                cur, chain, first_tok = queue.popleft()
                cur_info = nodes.get(cur) or {}
                if cur != start:
                    for eff, tok in cur_info.get("direct", ()):
                        if forbids_effect((forbid,), eff):
                            hit = (first_tok if first_tok is not None else tok,
                                   f"'{lbl}' forbids '{forbid}', reached '{eff}' via {' > '.join(chain)}")
                            break
                    for vname, vforbids, tok, vcaught in () if hit else cur_info.get("vcalls", ()):
                        if not (vcaught and forbid == err_eff) and forbid not in vforbids:
                            hit = (first_tok if first_tok is not None else tok,
                                   f"'{lbl}' forbids '{forbid}', reached unguaranteed call via "
                                   f"{' > '.join([*chain, vname])}")
                            break
                for cm, cl, cn, caught, tok in () if hit else cur_info.get("calls", ()):
                    if not (caught and forbid == err_eff) and (nxt := (cm, cl, cn)) not in visited:
                        visited.add(nxt)
                        queue.append((nxt, [*chain, cl], first_tok if first_tok is not None else tok))
            if hit is not None:
                found.append((path, lbl, n, hit[0], "E0136", hit[1]))
    return found
