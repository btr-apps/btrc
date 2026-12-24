"""Template-driven code generation for closures, function-value thunks, and mutable capture cells.

Knows no target syntax and no btrc names: every emitted fragment is filled from the target's
`@callable` and `@synthesized(cell)` templates.
"""

from __future__ import annotations

from . import flow_analysis, layout
from .inference import Core
from .loader import HELPER
from .symbol_table import CheckError, Local
from .templates import Slot


def cell_emit(writer, type_name: str, register: bool = True):
    """Returns `(emit, cell_id, base_type)` for `@synthesized(cell)`, registering needs when boxing."""
    cell_feat = writer.target.language.cell
    t_obj = writer.types[type_name]
    base_name = t_obj.base_type or type_name
    cell_id = writer.target.identifier(base_name)
    emits = writer.target.emits.get(cell_feat.name)
    if not emits:
        raise CheckError(writer.current_word, "E0143",
                         f"target '{writer.target.name}' doesn't support '{cell_feat.label}'")
    emit = next((e for e in emits[:-1] if all(e.takes(g, t_obj) for g in e.when)), emits[-1])
    writer.includes.update(emit.includes)
    if register and emit.needs:
        dep = writer.value_dep(base_name)
        meta = ("", (dep,)) if dep else None
        for section, tpl in emit.needs:
            text = tpl.fill(lambda s: fill_cell_slot(writer, s, base_name, cell_id, {}))
            writer.needs[section, text] = meta
    return emit, cell_id, base_name


def fill_cell_slot(writer, slot: Slot, type_name: str, cell_id: str, vals: dict[str, str]) -> str:
    """Fills one slot inside a `@synthesized(cell)` template."""
    if slot.name == HELPER:
        return writer.helper(slot.named)
    if slot.name == "cell":
        return cell_id
    if slot.name in vals:
        return vals[slot.name]
    return writer.type(type_name, slot.named)


def fill_cell(writer, type_name: str, named: str, register: bool = True, **vals: str) -> str:
    """Fills a named template on `@synthesized(cell)` for `type_name`."""
    emit, cell_id, base_name = cell_emit(writer, type_name, register)
    return emit.named[named].fill(lambda s: fill_cell_slot(writer, s, base_name, cell_id, vals))


def emit_local(writer, local: Local) -> str:
    """Emits a `Local` read/write expression, dereferencing active boxed capture cells or by-ref receivers."""
    base = writer.raw_local(local)
    if local.by_ref and not writer.raw_cell:
        return layout.deref_by_ref(writer, local.type, base)
    if local in writer.boxed_active and not writer.raw_cell:
        return fill_cell(writer, local.type, "deref", register=not local.weak, value=base)
    return base


def box_params(writer, params: list[Local]) -> list[str]:
    """Boxes any mutated captured parameter `Local`s at function, constructor, or closure entry."""
    lines = []
    for local in params:
        if not local.boxed or local in writer.boxed_active:
            continue
        raw = writer.raw_local(local)
        writer.saved_emitted.setdefault(local, raw)
        boxed = writer.fresh_name(local.text)
        lines.append(fill_cell(writer, local.type, "makeParam", name=boxed, expr=raw))
        local.emitted = boxed
        writer.boxed_active.add(local)
        if writer.scopes and local not in writer.scopes[-1]:
            writer.scopes[-1].append(local)
    return lines


def emit_boxed_stmt(writer, core: Core, emit) -> tuple[str, int, str] | None:
    """Emits a variable declaration or handler clause whose declared `Local` is boxed, or None."""
    decl_idx = next((i for i, p in enumerate(core.feature.parameters)
                     if p.has("declares") and p.takes == "Variable"
                     and isinstance(core.values[i], Local) and core.values[i].boxed
                     and not core.values[i].borrowed), None)
    if decl_idx is None:
        return None
    local = core.values[decl_idx]
    val_idx = next((i for i, p in enumerate(core.feature.parameters) if p.takes == "value"), None)
    if val_idx is not None:
        val_text = writer.value(core, core.feature.parameters[val_idx], core.values[val_idx],
                                Slot(core.feature.parameters[val_idx].name, None, None, None, None))[0]
        raw = writer.raw_local(local)
        writer.boxed_active.add(local)
        if writer.scopes and local not in writer.scopes[-1] and local not in writer.pending_locals:
            (writer.pending_locals if writer.defer_locals else writer.scopes[-1]).append(local)
        return fill_cell(writer, local.type, "weakMakeLocal" if local.weak else "makeLocal",
                         register=not local.weak, name=raw, value=val_text), 0, ""
    if "boxed" in emit.named and "boxedVal" in emit.named:
        raw = writer.raw_local(local)
        val_text = emit.named["boxedVal"].fill(lambda s: writer.slot(core, s)[0])
        decl_line = fill_cell(writer, local.type, "makeOwned", name=raw, expr=val_text)
        writer.boxed_active.add(local)
        writer.scopes.append([local])
        try:
            text = emit.named["boxed"].fill(
                lambda s: decl_line if s.name == "expr" else writer.slot(core, s)[0])
        finally:
            writer.scopes.pop()
        return text, 0, ""
    return None


def emit_boxed_bind(writer, core: Core, name: str, template) -> str | None:
    """Emits a boxed binding declaration (matching unadorned type-declaring generic slots only)."""
    if not any(s.name in core.feature.generics and s.named is None for s in template.slots):
        return None
    local = next((v for p, v in zip(core.feature.parameters, core.values)
                  if p.has("declares") and isinstance(v, Local) and v.boxed), None)
    if local is None:
        return None
    raw = writer.raw_local(local)
    writer.boxed_active.add(local)
    if writer.scopes and local not in writer.scopes[-1] and local not in writer.pending_locals:
        (writer.pending_locals if writer.defer_locals else writer.scopes[-1]).append(local)
    emit = writer.target.emit(core, writer.types)
    has_index = any(s.name in core.feature.by_name and core.feature.parameters[core.feature.by_name[s.name]].takes
                    == "Number" for s in template.slots)
    if has_index and "payloadExpr" in emit.named:
        expr = emit.named["payloadExpr"].fill(lambda s: writer.slot(core, s)[0])
        return fill_cell(writer, local.type, "makeParam", name=raw, expr=expr)
    return fill_cell(writer, local.type, "declareBox", name=raw)


def emit_callable(writer, core: Core, emit) -> tuple[str, int, str]:
    """Emits a hoisted closure or function-value thunk and returns its expression."""
    sep = writer.target.separator
    env = f"{writer.enclosing}{sep}fn{sep}{writer.closure_count}{sep}"
    writer.closure_count += 1
    writer.includes.update(emit.includes)
    if core.feature.callable in ("reference", "bound"):
        thunk = emit.named["thunk"].fill(lambda s: env if s.name == "env" else writer.slot(core, s)[0])
        writer.closures.append(thunk)
        text = emit.template.fill(lambda s: env if s.name == "env" else writer.slot(core, s)[0])
        return text, emit.template.precedence, emit.template.operator
    captures: list[Local] = core.closure["captures"]
    body_core = next(v for p, v in zip(core.feature.parameters, core.values) if p.has("body"))
    param_cores = next(v for p, v in zip(core.feature.parameters, core.values) if not p.has("body"))
    param_locals: list[Local] = core.closure["param_locals"]
    r_type = core.closure["return_type"]
    saved = (writer.counts, writer.scopes, writer.statements, writer.loops, writer.return_type, writer.temporaries,
             writer.hoisted, writer.handlers, writer.preconditions, writer.postconditions, writer.pre_done,
             writer.pending_locals, writer.defer_locals, writer.env_map, writer.boxed_active, writer.fn_params,
             writer.saved_emitted, writer.fn_hooks, writer.fn_leave, writer.fn_entered)
    saved_emitted = {loc: loc.emitted for loc in param_locals}
    for loc in param_locals:
        loc.emitted = ""
    writer.counts, writer.scopes, writer.statements = {}, [], [([], [])]
    writer.loops, writer.temporaries, writer.hoisted, writer.handlers = [(0, 0, False)], 0, set(), []
    writer.preconditions, writer.postconditions, writer.pre_done = [], [], False
    writer.pending_locals, writer.defer_locals, writer.fn_params, writer.saved_emitted = [], False, [], {}
    writer.fn_hooks, writer.fn_leave, writer.fn_entered = [], [], False
    c_enter: list[str] = []
    if c_forbids := core.closure.get("forbids"):
        for ef in writer.target.language.features:
            if (ef.forbids and ef.kind in writer.target.language.effect_kinds and frozenset(ef.forbids) <= c_forbids
                    and ef.name in writer.target.emits):
                e_emit = writer.target.emits[ef.name][-1]
                if "enter" in e_emit.named and "leave" in e_emit.named:
                    writer.includes.update(e_emit.includes)
                    c_enter.append(e_emit.named["enter"].fill(lambda s: writer.helper(s.named)))
                    writer.fn_leave.append(e_emit.named["leave"].fill(lambda s: writer.helper(s.named)))
    writer.fn_entered = bool(c_enter)
    writer.return_type = None if writer.types[r_type].void else r_type
    writer.env_map = {cap: fill_cell(writer, cap.type, "envRead", register=False, name=f"c{sep}{i}")
                      for i, cap in enumerate(captures)}
    writer.boxed_active = {cap for cap in captures if cap.boxed}
    try:
        param_texts = [writer.emit(p)[0] for p in param_cores]
        writer.scopes = [[]]
        stmts = body_core.values[0]
        body_lines = list(box_params(writer, param_locals)) + c_enter
        for stmt in stmts:
            writer.statements.append(([], []))
            line = writer.emit(stmt)[0]
            before, after = writer.statements.pop()
            body_lines.append("\n".join([*before, line, *after]) if line else "")
            if writer.pending_locals and writer.scopes:
                writer.scopes[-1].extend(writer.pending_locals)
                writer.pending_locals.clear()
        if not flow_analysis.ends(stmts, "any"):
            body_lines += [writer.release(loc) for loc in reversed(writer.scopes[-1])]
            body_lines += list(reversed(writer.fn_leave))
        body_lines = [line for line in body_lines if line]
    finally:
        for loc, old in saved_emitted.items():
            loc.emitted = old
        (writer.counts, writer.scopes, writer.statements, writer.loops, writer.return_type, writer.temporaries,
         writer.hoisted, writer.handlers, writer.preconditions, writer.postconditions, writer.pre_done,
         writer.pending_locals, writer.defer_locals, writer.env_map, writer.boxed_active, writer.fn_params,
         writer.saved_emitted, writer.fn_hooks, writer.fn_leave, writer.fn_entered) = saved
    if not captures:
        static_def = emit.named["staticDef"].fill(
            lambda s: fill_lambda_slot(writer, core, s, env, param_texts, body_lines, {}))
        writer.closures.append(static_def)
        text = emit.template.fill(lambda s: env if s.name == "env" else writer.slot(core, s)[0])
        return text, emit.template.precedence, emit.template.operator
    fields, drops, visits, env_params, inits, cap_args = [], [], [], [], [], []
    for i, cap in enumerate(captures):
        cname = f"c{sep}{i}"
        if cap.boxed:
            pfx, reg = ("weakEnv", False) if cap.weak else ("env", True)
            c_emit = cell_emit(writer, cap.type, reg)[0]
            fields.append(fill_cell(writer, cap.type, f"{pfx}Field", register=reg, name=cname))
            env_params.append(fill_cell(writer, cap.type, f"{pfx}Param", register=reg, name=cname))
            inits.append(fill_cell(writer, cap.type, f"{pfx}Init", register=reg, name=cname))
            drops.append(fill_cell(writer, cap.type, f"{pfx}Drop", register=reg, name=cname))
            if f"{pfx}Visit" in c_emit.named and (vis := fill_cell(writer, cap.type, f"{pfx}Visit", register=reg,
                                                                  name=cname)):
                visits.append(vis)
            writer.raw_cell = True
            cap_args.append(emit_local(writer, cap))
            writer.raw_cell = False
        else:
            pfx = "weakPlain" if cap.weak else "plain"
            c_emit = cell_emit(writer, cap.type, False)[0]
            fields.append(fill_cell(writer, cap.type, f"{pfx}Field", register=False, name=cname))
            env_params.append(fill_cell(writer, cap.type, f"{pfx}Param", register=False, name=cname))
            inits.append(fill_cell(writer, cap.type, f"{pfx}Init", register=False, name=cname))
            if drop := fill_cell(writer, cap.type, f"{pfx}Drop", register=False, name=cname):
                drops.append(drop)
            if f"{pfx}Visit" in c_emit.named and (vis := fill_cell(writer, cap.type, f"{pfx}Visit", register=False,
                                                                  name=cname)):
                visits.append(vis)
            cap_args.append(emit_local(writer, cap))
    extra = {"fields": fields, "drops": drops, "visits": visits, "envParams": env_params, "inits": inits,
             "captureArgs": cap_args}
    tpl_key = "heapDef" if drops or visits else "heapPlainDef"
    heap_def = emit.named[tpl_key].fill(
        lambda s: fill_lambda_slot(writer, core, s, env, param_texts, body_lines, extra))
    writer.closures.append(heap_def)
    expr_tpl = emit.named["heapExpr"]
    text = expr_tpl.fill(lambda s: fill_lambda_slot(writer, core, s, env, param_texts, body_lines, extra))
    return text, expr_tpl.precedence, expr_tpl.operator


def fill_lambda_slot(writer, core: Core, slot: Slot, env: str, params: list[str], body: list[str],
                     extra: dict[str, list[str]]) -> str:
    """Fills one slot inside a closure definition or expression template."""
    if slot.name == "env":
        return env
    if slot.name == "params":
        joined = "".join(slot.separator + p for p in params) if slot.prefix else slot.separator.join(params)
        return joined or slot.empty
    if slot.name == "body":
        return slot.separator.join(body) or slot.empty
    if slot.name in extra:
        items = [x for x in extra[slot.name] if x]
        joined = "".join(slot.separator + x for x in items) if slot.prefix else slot.separator.join(items)
        return joined or slot.empty
    return writer.slot(core, slot)[0]


def prepend_closures(writer, text: str) -> str:
    """Prepends and drains hoisted closure definitions ahead of `text`."""
    if not writer.closures:
        return text
    out = "\n\n".join([*writer.closures, *([text] if text else [])])
    writer.closures.clear()
    return out
