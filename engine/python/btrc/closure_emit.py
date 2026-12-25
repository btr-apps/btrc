"""Template-driven code generation for closures, function-value thunks, and mutable capture cells.

Knows no target syntax and no btrc names: every emitted fragment is filled from the target's
`@callable` and `@synthesized(cell)` templates.
"""

from collections import Counter

from . import flow_analysis, layout, releases, workgroups
from .inference import Core
from .flow_analysis import marked
from .intervals import assigned_locals
from .symbol_table import CheckError, Local
from .templates import Slot, Template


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
            text = writer.fill(tpl, types=dict.fromkeys(cell_feat.generics, base_name), cell=cell_id)
            writer.needs[section, text] = meta
    return emit, cell_id, base_name


def fill_cell(writer, type_name: str, named: str, register: bool = True, **vals: str) -> str:
    """Fills a named template on `@synthesized(cell)` for `type_name`."""
    emit, cell_id, base_name = cell_emit(writer, type_name, register)
    types = dict.fromkeys(writer.target.language.cell.generics, base_name)
    return writer.fill(emit.named[named], types=types, cell=cell_id, **vals)


def emit_local(writer, local: Local) -> str:
    """Emits a `Local` read/write expression, dereferencing active boxed capture cells or by-ref receivers."""
    base = writer.raw_local(local)
    if local.by_ref and not writer.raw_cell:
        return layout.deref_by_ref(writer, local.type, base)
    if (local in writer.fn_params or local in writer.renamed) and local not in writer.env_map and (
            local not in writer.boxed_active) and (large := writer.target.by_address(writer.types, local.type)):
        return writer.addressed(large, "read", local.type, base)
    if local in writer.boxed_active and not writer.raw_cell:
        return fill_cell(writer, local.type, "deref", register=not local.weak, value=base)
    return base


def box_params(writer, params: list[Local]) -> list[str]:
    """Boxes any mutated captured parameter `Local`s at function, constructor, or closure entry."""
    lines = []
    for local in params:
        if not local.boxed or local in writer.boxed_active:
            continue
        writer.saved_emitted.setdefault(local, writer.raw_local(local))
        given, boxed = emit_local(writer, local), writer.fresh_name(local.text)
        lines.append(fill_cell(writer, local.type, "makeParam", name=boxed, expr=given))
        local.emitted = boxed
        writer.boxed_active.add(local)
        if writer.scopes and local not in writer.scopes[-1]:
            writer.scopes[-1].append(local)
    return lines


def emit_boxed_stmt(writer, core: Core, emit) -> tuple[str, int, str] | None:
    """Emits a variable declaration or handler clause whose declared `Local` is boxed, or None. A constant
    that is set to a module's constant is no variable of its own: from here on it is that one."""
    decl_idx = next((i for i, p in enumerate(core.feature.parameters)
                     if p.has("declares") and p.takes == "Variable"
                     and isinstance(core.values[i], Local) and not core.values[i].borrowed), None)
    if decl_idx is None:
        return None
    local = core.values[decl_idx]
    if not local.boxed:
        if writer.types[local.type].reference_counted or not isinstance(core.values[-1], Core):
            return None
        source = flow_analysis.variable(core.values[-1])
        if source is None or source.module is None or not source.immutable or not local.immutable:
            return rename(writer, core, local)
        local.text, local.module = source.text, source.module
        return "", 0, ""
    val_idx = next((i for i, p in enumerate(core.feature.parameters) if p.takes == "value"), None)
    if val_idx is not None:
        val_text = writer.value(core, core.feature.parameters[val_idx], core.values[val_idx],
                                Slot(core.feature.parameters[val_idx].name, None, None, None, None))[0]
        raw = boxed_name(writer, local)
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
        entered = any(each.feature.forbids for each, _ in writer.fn_hooks) and core.values and (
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
    return emit.named.get(form) or emit.named.get(writer.profile_tpl, emit.template)


def hooks(writer, promised) -> dict[str, list[str]]:
    """The lines that code has first and last for the effects that it promises, such as raising the realtime depth."""
    found: dict[str, list[str]] = {"enter": [], "leave": []}
    for each in writer.target.language.features:
        if each.forbids and each.kind in writer.target.language.effect_kinds and promised(each):
            emit = writer.target.emits.get(each.name, [None])[-1]
            if emit is not None and found.keys() <= emit.named.keys():
                writer.includes.update(emit.includes)
                for name, lines in found.items():
                    lines.append(emit.named[name].fill(lambda s: writer.helper(s.named)))
    return found


def only_called(declaration: Core) -> frozenset[Local]:
    """The parameters of a function that it does nothing with but call them, itself and not in a lambda. What its caller
    gives for one ends with the call, so a lambda can stay in the caller's frame."""
    nodes, read = flow_analysis.every(declaration), Counter()
    for node in nodes:
        read.update(each for each in node.values or () if isinstance(each, Local))
        read.update((node.closure or {}).get("captures", ()))
        if node.feature.callable == "apply":
            read[flow_analysis.variable(releases.applied(node))] -= 1
    declares = {each for node in nodes for each in flow_analysis.declared(node)}
    return frozenset(each for each in declares if read[each] == 1)  # its declaration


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
    chosen = function.get("virtual") and not function.get("exclusive")
    if chosen and writer.reached is None:  # a method can be edited in a program that runs
        return
    for number, given in enumerate(core.values[called[1]]):
        source = releases.source(writer.types, given)
        if source.feature.callable == "statements" and (captures := source.closure["captures"]) and not any(
                each.weak for each in captures) and number not in function.get("defaults", ()) and (
                writer.target.language.closure_category in writer.types[given.type].categories):
            name = writer.value(core, core.feature.parameters[called[0]], function, Slot("", None, None, "", None))[0]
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
        given = {"env": [env], "params": param_texts, "body": body_lines, **extra}
        given["line"] = [writer.on_line(core, "\n")[:-1]]
        return template.fill(lambda slot: slot.joined([text for text in given[slot.name] if text])
                             if slot.name in given else writer.slot(core, slot)[0])

    def written(definition: Template, value: Template) -> tuple[str, int, str]:
        code, text = filled(definition), filled(value)
        writer.closures.append(writer.on_line(core, code))
        return text, value.precedence, value.operator

    if core.feature.callable in ("reference", "bound"):
        # A function raises the depth itself for what it promises, except an @inline one.
        function, asked = releases.called(core), writer.types[core.closure.get("given", core.type)].forbids
        before, after = hooks(writer, lambda each: (
            function.get("inline") if each.name in function.get("promises", ()) else {*each.forbids} <= asked)).values()
        extra = {"before": before, "after": after}
        return written(emit.named["thunk"], emit.template)
    captures: list[Local] = core.closure["captures"]
    body_core = marked(core, "body")
    param_cores = next(v for p, v in zip(core.feature.parameters, core.values) if not p.has("body"))
    param_locals: list[Local] = core.closure["param_locals"]
    r_type = core.closure["return_type"]
    inner = writer.nested()
    for loc in param_locals:
        loc.emitted = ""
    c_enter, inner.fn_leave = hooks(
        writer, lambda each: {*each.forbids} <= {*(core.closure.get("forbids") or ())}).values()
    inner.fn_entered = bool(c_enter)
    inner.return_type = None if writer.types[r_type].void else r_type
    inner.env_map = {cap: fill_cell(writer, cap.type, "envRead", register=False, name=f"c{sep}{i}")
                     for i, cap in enumerate(captures)}
    inner.boxed_active = {cap for cap in captures if cap.boxed}
    param_texts = [inner.emit(p)[0] for p in param_cores]
    inner.scopes = [[]]
    stmts = body_core.values[0]
    body_lines = list(box_params(inner, param_locals)) + c_enter
    for stmt in stmts:
        inner.statements.append(([], []))
        body_lines.append(inner.end_statement(stmt, inner.emit(stmt)[0]))
    if not flow_analysis.ends(stmts, "any"):
        body_lines += [inner.release(loc) for loc in reversed(inner.scopes[-1])]
        body_lines += list(reversed(inner.fn_leave))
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
        writer.raw_cell = cap.boxed
        extra["captureArgs"].append(emit_local(writer, cap.source if made else cap))
        writer.raw_cell = False
    made, *rest = written(emit.named["heapDef" if any(extra["drops"] + extra["visits"]) else "heapPlainDef"],
                          emit.named["heapExpr"])
    if core not in writer.lent:
        return made, *rest
    # In this frame it counts nothing: the variables that it takes are there until the statement ends.
    extra |= {"lent": [writer.lent[core]], "made": [writer.hold_temp(core.type, made, False)]}
    return filled(emit.named["lentExpr"]), 0, ""


def prepend_closures(writer, text: str) -> str:
    """Prepends and drains hoisted closure definitions ahead of `text`."""
    if not writer.closures:
        return text
    out = "\n\n".join([*writer.closures, *([text] if text else [])])
    writer.closures.clear()
    return out
