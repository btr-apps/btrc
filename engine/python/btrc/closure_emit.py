"""Template-driven code generation for closures, function-value thunks, and mutable capture cells.

Knows no target syntax and no btrc names: every emitted fragment is filled from the target's
`@callable` and `@synthesized(cell)` templates.
"""

from functools import partial

from . import flow_analysis, layout, releases, workgroups
from .inference import Core
from .intervals import assigned_locals
from .symbol_table import Local
from .templates import Slot, Template


def cell_emit(writer, type_name: str, register: bool = True):
    """The template of `@synthesized(cell)` for a type, and what fills its named ones. Adds what a box needs."""
    cell_feat = writer.target.language.cell
    t_obj = writer.types[type_name]
    base_name = t_obj.base_type or type_name
    cell_id = writer.target.identifier(base_name)
    emit = writer.target.first(writer.target.emits.get(cell_feat.name, ()), lambda e: all(
        e.takes(g, t_obj) for g in e.when), writer.current_word, lambda: f"'{cell_feat.label}'")
    fill = partial(writer.fill, types=dict.fromkeys(cell_feat.generics, base_name), cell=cell_id)
    if register:
        writer.need(emit, (fill(each) for _, each in emit.needs), after=[writer.value_dep(base_name)])
    writer.includes.update(emit.includes)
    return emit, fill


def fill_cell(writer, type_name: str, named: str, register: bool = True, **vals: str) -> str:
    """Fills a named template on `@synthesized(cell)` for `type_name`."""
    emit, fill = cell_emit(writer, type_name, register)
    return fill(emit.named[named], **vals)


def emit_local(writer, local: Local, named: str | None = None) -> str:
    """Emits a `Local` read/write expression, dereferencing active boxed capture cells or by-ref receivers."""
    base = writer.raw_local(local)
    if local.by_ref:
        return layout.deref_by_ref(writer, local.type, base, named or "deref")
    if (local in writer.fn_params or local in writer.renamed) and local not in writer.env_map and (
            local not in writer.boxed_active) and (large := writer.target.by_address(writer.types, local.type)):
        return writer.addressed(large, "value", local.type, base)
    if local in writer.boxed_active:
        return fill_cell(writer, local.type, "deref", register=not local.weak, value=base)
    return base


def box_params(writer, params: list[Local]) -> list[str]:
    """Boxes any mutated captured parameter `Local`s at function, constructor, or closure entry."""
    lines = []
    for local in params:
        if local in writer.owned and writer.scopes and not any(local in scope for scope in writer.scopes):
            writer.scopes[-1].append(local)
        if not local.boxed or local in writer.boxed_active:
            continue
        writer.saved_emitted.setdefault(local, writer.raw_local(local))
        given, local.emitted = emit_local(writer, local), writer.fresh_name(local.text)
        lines.append(fill_cell(writer, local.type, "makeParam", name=boxed_name(writer, local), expr=given))
    return lines


def emit_boxed_stmt(writer, core: Core, emit) -> tuple[str, int, str] | None:
    """Emits a variable declaration or handler clause whose declared `Local` is boxed, or None. A constant
    that is set to a module's constant is no variable of its own: from here on it is that one."""
    local = next((each for each in flow_analysis.declared(core) if not each.borrowed), None)
    if local is None:
        return None
    if not local.boxed:
        if writer.types[local.type].reference_counted or not isinstance(core.values[-1], Core):
            return None
        source = flow_analysis.variable(core.values[-1])
        if source is None or source.module is None or not source.immutable or not local.immutable:
            return rename(writer, core, local)
        local.text, local.module = source.text, source.module
        return "", 0, ""
    value = next((each.name for each in core.feature.parameters if each.takes == "value"), None)
    if value is not None:
        val_text, raw = writer.slot(core, Slot(value))[0], boxed_name(writer, local)
        return fill_cell(writer, local.type, "weakMakeLocal" if local.weak else "makeLocal",
                         register=not local.weak, name=raw, value=val_text), 0, ""
    if "boxed" in emit.named and "boxedVal" in emit.named:
        raw = writer.raw_local(local)
        val_text = emit.named["boxedVal"].fill(lambda s: writer.slot(core, s)[0])
        decl_line = fill_cell(writer, local.type, "makeOwned", name=raw, expr=val_text)
        writer.boxed_active.add(local)
        writer.scopes.append([local])
        text = emit.named["boxed"].fill(lambda s: decl_line if s.name == "expr" else writer.slot(core, s)[0])
        writer.scopes.pop()
        return text, 0, ""
    return None


def rename(writer, core: Core, local: Local) -> tuple[str, int, str] | None:
    """The declaration of a large variable that is never changed, as another name for the place that it is set to. Where
    something in the program can change that place while the variable is used, the name is for a copy."""
    large, (block, after) = writer.target.by_address(writer.types, local.type), writer.following.get(core, (None, 0))
    if large is None or block is None or local in assigned_locals(rest := block[after:], writer.types) or not (
            stays := writer.stays(rest, core.values[-1])):
        return None
    place = writer.emit(core.values[-1])[0]
    writer.renamed.add(local)
    made = writer.addressed(large, "either", local.type, place, check=stays, ret=place)
    return writer.addressed(large, "variable", local.type, writer.raw_local(local), expr=made), 0, ""


def boxed_name(writer, local: Local) -> str:
    """The name of a new boxed variable, which its scope releases at its end."""
    writer.boxed_active.add(local)
    if writer.scopes and local not in writer.scopes[-1] and local not in writer.pending_locals:
        (writer.pending_locals if writer.defer_locals else writer.scopes[-1]).append(local)
    return writer.raw_local(local)


def emit_boxed_bind(writer, core: Core, name: str, template) -> str | None:
    """Emits a boxed binding declaration (matching unadorned type-declaring generic slots only)."""
    if not any(s.name in core.feature.generics and s.named is None for s in template.slots):
        return None
    local = next((each for each in flow_analysis.declared(core) if each.boxed), None)
    if local is None:
        return None
    return fill_cell(writer, local.type, "declareBox", name=boxed_name(writer, local))


def chosen(writer, core: Core, emit, name: str = ""):
    """The template of a node: its main one or the one with this name, or the form of it that the node needs."""
    if name:  # what an object's table has for an @inline method raises the realtime depth, if that can matter
        entered = any(each.forbids for each in writer.fn_hooks) and core.values and (
            emit.named.get(f"{name}Entered"))
        body = next((value for each, value in zip(core.feature.parameters, core.values or ()) if each.has("body")), [])
        enters = entered and (writer.preconditions or writer.postconditions
                              or releases.may_release(writer.types, writer.borrowed_locals, body))
        return entered if enters else emit.named.get(name)
    function = releases.called(core)
    form = function.get("inline") and ("entry" if function.get("entry") else "inline")
    if "calling" in emit.named and any(map(releases.runs_functions, flow_analysis.every(core))):
        form = "calling"
    if "waiting" in emit.named and workgroups.marks(core):
        form = "waiting"
    elif "sharing" in emit.named and False in workgroups.marks(core):
        form = "sharing"
    elif "kept" in emit.named and not writer.env_map.keys().isdisjoint(flow_analysis.declared(core)):
        form = "kept"
    elif "apart" in emit.named and not writer.profile_tpl and any(
            "apart" in writer.target.emits[each.name][-1].named for each in writer.fn_hooks):
        form = "apart"
    return emit.named.get(form) or emit.named.get(writer.profile_tpl, emit.template)


def only_called(checker, declaration: Core) -> frozenset[Local]:
    """The parameters of a function that it does nothing with but call them, itself and not in a lambda. What its caller
    gives for one ends with the call, so a lambda can stay in the caller's frame."""
    nodes, given = flow_analysis.every(declaration), releases.receivers(checker, declaration)
    taken = {each for node in nodes for each in (node.closure or {}).get("captures", ())}
    return frozenset(each for node in nodes for each in flow_analysis.declared(node)
                     if each not in taken and given(each) == [])


def lent(writer, function: str, number: int | str) -> str:
    """The name in the target that says whether a function only calls the parameter with this number."""
    sep = writer.target.separator
    return f"{function}{sep}lent{sep}{number}{sep}"


def lend(writer, core: Core, called: tuple[int, int]) -> None:
    """Notes for each lambda that a call gives a function, and that keeps nothing by itself, the text that says whether
    the function only calls it, and whether no class has another method in its place."""
    function = core.values[called[0]]
    if function is None or core.feature.parameters[called[1]].annotation("without") or any(
            function.get(each) for each in ("abstract", "overrides", "constructor", "names")):
        return
    if writer.reached is None:  # any function can be edited in a program that runs
        return
    chosen = function.get("virtual") and not function.get("exclusive")
    for number, given in enumerate(core.values[called[1]]):
        source = releases.source(writer.types, given)
        if source.feature.callable == "statements" and (captures := source.closure["captures"]) and not any(
                each.weak for each in captures) and number not in function.get("defaults", ()) and (
                writer.target.language.closure_category in writer.types[given.type].categories):
            name = writer.value(core, core.feature.parameters[called[0]], function, Slot(""))[0]
            writer.lent[source] = lent(writer, name, number) if not chosen else "%s && %s" % (writer.asked((), [(
                function["module"], function.get("declared_in", function["name"]) + "#", function["n"])]), lent(
                    writer, name, number))


def emit_callable(writer, core: Core, emit) -> tuple[str, int, str]:
    """Emits a hoisted closure or function-value thunk and returns its expression."""
    sep = writer.target.separator
    env = f"{writer.enclosing}{sep}fn{sep}{writer.closure_count}{sep}"
    writer.closure_count += 1
    writer.includes.update(emit.includes)
    param_texts, body_lines, extra = [], [], {}

    def filled(template: Template) -> str:
        # What follows the body is on the line of the function value again.
        given = {"env": [env], "params": param_texts, "body": body_lines, **extra,
                 "line": [writer.on_line(core, "\n")[:-1]]}
        return template.fill(lambda slot: slot.joined([text for text in given[slot.name] if text])
                             if slot.name in given else writer.slot(core, slot)[0])

    def written(definition: Template, value: Template) -> tuple[str, int, str]:
        code, text = filled(definition), filled(value)
        writer.closures.append(writer.on_line(core, code))
        return text, value.precedence, value.operator

    effects = [each for each in writer.target.language.features
               if each.forbids and each.kind in writer.target.language.effect_kinds]
    if core.feature.callable in ("reference", "bound"):
        # A function raises the depth itself for what it promises, except an @inline one.
        function, asked = releases.called(core), writer.types[core.closure.get("given", core.type)].forbids
        extra = dict(zip(("before", "after"), writer.hooks(each for each in effects if (
            function.get("inline") if each.name in function.get("promises", ()) else {*each.forbids} <= asked))))
        return written(emit.named["thunk"], emit.template)
    captures: list[Local] = core.closure["captures"]
    param_cores = next(v for p, v in zip(core.feature.parameters, core.values) if not p.has("body"))
    parameter, block = next(each for each in zip(core.feature.parameters, core.values) if each[0].has("body"))
    r_type = core.closure["return_type"]
    inner = writer.nested()
    inner.by_value = core.closure["param_locals"]
    for loc in inner.by_value:
        loc.emitted = ""
    inner.fn_hooks = [each for each in effects if {*each.forbids} <= {*(core.closure.get("forbids") or ())}]
    inner.return_type = None if writer.types[r_type].void else r_type
    inner.env_map = {cap: fill_cell(writer, cap.type, "envRead", register=False, name=f"c{sep}{i}")
                     for i, cap in enumerate(captures)}
    inner.boxed_active = {cap for cap in captures if cap.boxed}
    param_texts = [inner.emit(p)[0] for p in param_cores]
    body_lines = [inner.items(core, parameter, block.values[0], Slot("body", separator="\n"))]
    writer.closure_count = inner.closure_count
    if not captures:
        return written(emit.named["staticDef"], emit.template)
    extra = {name: [] for name in ("fields", "drops", "visits", "envParams", "inits", "captureArgs")}
    for i, cap in enumerate(captures):
        kind = ("weakEnv" if cap.weak else "env") if cap.boxed else "weakPlain" if cap.weak else "plain"
        boxed, made = kind == "env", cap.source is not None and cap not in writer.env_map
        for part, texts in zip(("Field", "Drop", "Visit", "Param", "Init"), extra.values()):
            if part != "Visit" or f"{kind}Visit" in cell_emit(writer, cap.type, boxed)[0].named:
                named = {"Param": "plainParam", "Init": "weakPlainMake"}.get(part) if made else None
                texts.append(fill_cell(writer, cap.type, named or kind + part, register=boxed, name=f"c{sep}{i}"))
        extra["captureArgs"].append((writer.raw_local if cap.boxed else writer.local)(cap.source if made else cap))
    made, *rest = written(emit.named["heapDef" if any(extra["drops"] + extra["visits"]) else "heapPlainDef"],
                          emit.named["heapExpr"])
    if core not in writer.lent:
        return made, *rest
    # In this frame it counts nothing: the variables that it takes are there until the statement ends.
    extra |= {"lent": [writer.lent[core]], "made": [writer.hold_temp(core.type, made, False)]}
    return filled(emit.named["lentExpr"]), 0, ""


def prepend_closures(writer, text: str) -> str:
    """Prepends and drains hoisted closure definitions ahead of `text`."""
    out = "\n\n".join(filter(None, [*writer.closures, text]))
    writer.closures.clear()
    return out
