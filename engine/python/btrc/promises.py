"""What a function promises beyond its type: its contract, the handlers of its effects, and what an override keeps of
the restrictions and effects of the function that it stands in for."""

from .effects import plain
from .flow_analysis import every
from .reader import covers
from .symbol_table import CheckError, Word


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
            for caught in [handler.resolve(p.of)[1] for p in handler.feature.parameters if p.subtype is not None]:
                for prev in seen:
                    if caught == prev or checker.types.subtype(caught, prev):
                        what = checker.language.spell(caught)
                        msg = (f"duplicate handler for '{what}'" if caught == prev
                               else f"handler for '{what}' is already covered by '{checker.language.spell(prev)}'")
                        raise CheckError(handler.word, "E0138", msg)
                seen.append(caught)


def check_contracts(checker, body_raw: tuple | None) -> None:
    """Checks queued @requires (before parent/body) and @ensures (with body-unassigned narrowing)."""
    queued, posts = ([each for each in checker.contracts if (each[0].feature.contract == "postcondition") is post]
                     for post in (False, True))
    checker.contracts[:] = posts if body_raw is None else []
    for contract_core, cond_index in queued:
        contract_core.values[cond_index] = checker.checked(*contract_core.values[cond_index])
        checker.late(contract_core, cond_index)
        checker.preconditions.append(contract_core.values[cond_index])
        checker.narrowed |= checker.facts(contract_core.values[cond_index], True)
    if body_raw is None:
        return
    saved_narrowed = checker.narrowed
    checker.narrowed = checker.unassigned(saved_narrowed, *body_raw)
    try:
        for contract_core, cond_index in posts:
            feature = contract_core.feature
            res_idx, res_param = next((i, p) for i, p in enumerate(feature.parameters)
                                      if p.has("result") and p.takes == "Variable")
            contract_core.values[res_idx] = None
            contract_core.types[res_param.of] = checker.result or checker.language.void_type
            checker.table.open()
            if checker.result is not None:
                word = Word(res_param.name, contract_core.word.token, contract_core.word.expansion)
                local = contract_core.values[res_idx] = checker.table.declare(word, checker.result, True)
                local.immutable = True
            try:
                contract_core.values[cond_index] = checker.checked(*contract_core.values[cond_index])
                checker.late(contract_core, cond_index)
            finally:
                checker.table.close()
    finally:
        checker.narrowed = saved_narrowed


def check_override(language, word: Word, own: dict, base: dict, base_word: str) -> None:
    """Enforces Liskov subtyping on effects for overrides and interface implementations (`E0137`)."""
    for required in base.get("forbids", ()):
        if not covers(own.get("forbids", ()), (required,)):
            raise CheckError(word, "E0137",
                             f"'{word.text}' must keep effect restriction '{plain(required)}' from '{base_word}'")
    for added in own.get("effects", ()):
        if not covers(base.get("effects", ()), (added,)):
            raise CheckError(word, "E0137",
                             f"'{word.text}' adds effect '{plain(added)}', which '{base_word}' doesn't allow")
    # One effect has to forbid all that one of the base does: what forbids the same as @realtime isn't realtime code.
    kept = [language.by_name[each].forbids for each in own.get("promises", ())]
    for promised in (language.by_name[each] for each in base.get("promises", ())):
        if promised.forbids and not any({*promised.forbids} <= {*forbids} for forbids in kept):
            raise CheckError(word, "E0137", f"'{word.text}' must be '{promised.label}', as in '{base_word}'")
