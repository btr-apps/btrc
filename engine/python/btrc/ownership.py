"""Ownership checks and codegen helpers: `@weak` validation and emission, cycle-edge analysis,
`by_ref` capture guards, non-escaping value-to-interface box devirtualization, delegation to
`closes.py`, and borrowed-local ARC elision.

Knows no target syntax and no btrc keywords: reads `@weak` and `@closes` directly from the
language's `.btrd` definitions and fills named templates from the language's `@weak` feature.
"""

from . import closes, layout, releases
from .flow_analysis import every, variable, within
from .inference import Core
from .loader import HELPER, VALUE
from .reader import Parameter
from .symbol_table import CheckError, Local, Types, UserType, Word
from .templates import Slot


def closes_label(language) -> str:
    """The language's written label for `@closes`, for diagnostics."""
    return next((f.label for f in language.features if f.closes), "")


def check_override(language, word: Word, own: dict, base: dict, base_word: str) -> None:
    """Verifies `@closes` function and parameter agreement on overrides and interface impls (`E0141`)."""
    tag = closes_label(language)
    if bool(own.get("closes")) != bool(base.get("closes")):
        msg = (f"'{word.text}' must keep '{tag}' from '{base_word}'" if base.get("closes")
               else f"'{word.text}' adds '{tag}', which '{base_word}' doesn't have")
        raise CheckError(word, "E0141", msg)
    if list(own.get("closes_params", ())) != list(base.get("closes_params", ())):
        raise CheckError(word, "E0141", f"'{word.text}' must match '{tag}' parameters of '{base_word}'")


def unwrap_opt(checker, type_name: str, word: Word) -> str | None:
    """Unwraps an optional type via `@coercion(narrowed)`, or returns None."""
    for feat in checker.language.narrowed:
        probe = Core(feat, [None], word)
        if checker.binds(probe, feat.parameters[0].kind, type_name, word):
            known, inner = probe.resolve(feat.result)
            if known:
                return inner
    return None


def closes_info(checker, type_name: str | None) -> tuple[bool, bool]:
    """Returns `(has_closes, is_optional)` for `type_name`."""
    if not type_name or type_name in checker.language.types:
        return False, False
    inner = unwrap_opt(checker, type_name, Word("", 0, checker.root_exp))
    target, opt = (inner, True) if inner is not None else (type_name, False)
    t_obj = checker.types.get(target)
    if not isinstance(t_obj, UserType):
        return False, False
    for each in (t_obj, *checker.types.inherited(t_obj.name)):
        if any(fn.get("closes") for fns in each.functions.values() for fn in fns):
            return True, opt
    return False, False


def check_weak_type(checker, type_name: str | None, category: str | None, label: str, word: Word, of: str = "") -> None:
    """Validates that a `@weak` variable or field has an optional heap-object type (`E0140`), or that a @weak expression
    is `of` a type with objects."""
    inner_name = unwrap_opt(checker, type_name, word) if type_name else None
    inner = checker.types.get(inner_name) if inner_name else None
    ok = inner is not None and (category in inner.categories if category else inner.heap)
    if not ok:
        found = checker.language.spell(of or type_name) if type_name else "this type"
        want = f"an {'' if of else 'optional '}{category or 'heap'} type"
        raise CheckError(word, "E0140", f"'{label}' requires {want}, found {found}")


def own_method(type: UserType, base: UserType, fn: dict) -> dict | None:
    """The method that a call of `fn` of a base type or an interface runs for an object of `type`: with `entry`, as
    the object's table has it."""
    if set(fn.get("generics", ())) - set(base.arguments):
        return None
    return next(({**f, "entry": True} for f in type.functions.get(fn["name"].rpartition(".")[2], ())
                 if f.get("accessor", "") == fn.get("accessor", "") and not f.get("constraints")
                 and not (set(f.get("generics", ())) - set(type.arguments))
                 and type.signature(f) == base.signature(fn)), None)


def elide_box_struct(body, checker) -> None:
    """Eliminates non-escaping value-to-interface boxing coercions before bounds and effect checks."""
    types = checker.types
    nodes = every(body)
    decls: dict[Local, tuple] = {}

    def box_of(nd):
        if (isinstance(nd, Core) and nd.values and nd.feature.cast and nd.feature.owns_result
                and isinstance(i := nd.values[0], Core) and i.type and nd.type
                and isinstance(s := types.get(i.type), UserType) and not s.heap
                and isinstance(t := types.get(nd.type), UserType) and t.heap):
            return i, s, t
        return None

    for n in nodes:
        fi, ri = layout.member_call_parts(n)
        if (fi is not None and ri is not None and isinstance(fn := n.values[fi], dict)
                and (bx := box_of(n.values[ri])) and (c := own_method(bx[1], bx[2], fn))
                and not c.get("mutating")):
            n.values[ri] = bx[0]
            n.values[fi] = c
            n.types[n.feature.parameters[ri].kind] = bx[1].name
            n.generics = {**n.generics, **c.get("generics", {})}
            n.types.update(bx[1].arguments)
        ps = n.feature.parameters
        if n.feature.generated == "temporary" and isinstance(n.values[0], Local):
            li, vi = 0, 1
        elif n.feature.kind != VALUE and not n.feature.weak:
            li = next((i for i, p in enumerate(ps) if p.has("declares") and p.takes == "Variable"
                       and isinstance(n.values[i], Local)), None)
            vi = next((i for i, p in enumerate(ps) if p.takes == "value" and p.has("retains")), None)
        else:
            li, vi = None, None
        if li is not None and vi is not None and (bx := box_of(n.values[vi])):
            decls[n.values[li]] = (n, vi, *bx)
    if not decls:
        return
    uses, escaped = {loc: [] for loc in decls}, set()
    read_of = {id(n): (n, rl) for n in nodes if (rl := variable(n, True)) in decls}
    for n in nodes:
        escaped.update(each for c in (n.closure or {}).get("captures", ()) for each in (c, c.source) if each in decls)
        fi, ri = layout.member_call_parts(n)
        for i, val in enumerate(n.values):
            is_list = isinstance(val, list)
            for v in (val if is_list else (val,)):
                if isinstance(v, Local) and v in decls and n is not decls[v][0] and id(n) not in read_of:
                    loc, rd = v, None
                elif isinstance(v, Core) and id(v) in read_of:
                    rd, loc = read_of[id(v)]
                else:
                    continue
                if not is_list and i == ri and fi is not None and isinstance(n.values[fi], dict):
                    uses[loc].append((n, fi, n.values[fi], rd))
                else:
                    escaped.add(loc)
    for loc, (decl, vi, inner, ct, ifc) in decls.items():
        if loc in escaped:
            continue
        rew = [(cn, fi, c, rd) for cn, fi, fn, rd in uses[loc]
               if (c := own_method(ct, ifc, fn)) and not c.get("mutating")]
        if len(rew) != len(uses[loc]):
            continue
        loc.type, decl.values[vi] = ct.name, inner
        for p in decl.feature.parameters:
            if p.takes == "Variable" and p.of in decl.types and (p.has("declares") or decl.feature.generated):
                decl.types[p.of] = ct.name
        for cn, fi, cand, rd in rew:
            cn.values[fi], rp = cand, cn.feature.parameters[layout.member_call_parts(cn)[1]]
            cn.generics = {**cn.generics, **cand.get("generics", {})}
            cn.types.update(ct.arguments)
            if (rk := rp.kind if rp.takes == "value" else rp.of) in cn.types:
                cn.types[rk] = ct.name
            if rd is not None:
                rd.type = rd.types[rd.feature.result] = ct.name


def check(checker, declaration: Core) -> None:
    """Validates `@weak` (`E0140`) and `@closes` (`E0141`)."""
    all_nodes = every(declaration)
    for node in all_nodes:
        feat = node.feature
        if not feat.weak:
            continue
        type_name = next((v.type for v in node.values if isinstance(v, Local)), None)
        if "Variable" not in feat.declares:
            inner = within(node, lambda parameter: parameter.has("declares") and parameter.takes == "Field")
            if inner is None:
                raise CheckError(node.word, "E0140", f"'{feat.label}' only goes on a field, on a local variable, "
                                                     f"or in a lambda, on a variable from outside it")
            if checker.owner and not checker.types[checker.owner].heap:
                raise CheckError(node.word, "E0140", f"'{feat.label}' fields are only allowed on heap types")
            type_name = inner.resolve(next(p.of for p in inner.feature.parameters if p.takes == "Field"))[1]
        check_weak_type(checker, type_name, feat.weak_category, feat.label, node.word)
    tag = closes_label(checker.language)
    closes_params: list[Local] = []
    has_closes = False
    for node in all_nodes:
        if node.feature.closes and node.values and isinstance(node.values[0], Core):
            inner = node.values[0]
            if "Variable" in inner.feature.declares:
                loc = next((v for p, v in zip(inner.feature.parameters, inner.values)
                            if p.has("declares") and isinstance(v, Local)), None)
                if loc is not None:
                    if not closes_info(checker, loc.type)[0]:
                        raise CheckError(node.word, "E0141",
                                         f"'{tag}' parameter '{loc.text}' must have a type with '{tag}' functions")
                    if loc not in closes_params:
                        closes_params.append(loc)
                    has_closes = True
        if not has_closes and (
                (node.type and closes_info(checker, node.type)[0])
                or any(isinstance(v, dict) and (v.get("closes") or v.get("closes_params")) for v in node.values)):
            has_closes = True
    if has_closes:
        closes.ClosesFlow(checker, closes_params, closes_info, tag).run(declaration)


def is_rc_passthrough(writer, core: Core, parameter) -> bool:
    """Whether an RC operand passes straight through without retain/temp-hold."""
    ce = writer.target.emit(core, writer.types)
    tpl = ce.named.get(writer.profile_tpl, ce.template) if writer.profile_tpl else ce.template
    return ((core.feature.cast and not core.feature.owns_result)
            or layout.is_mut_receiver(core, parameter)
            or (tpl.passthrough and tpl.slots[0].name == parameter.name))


def borrowed_locals(checker, declaration: Core) -> frozenset[Local]:
    """Identifies non-reassigned, non-weak, non-boxed RC locals initialized directly from a borrowed
    parameter or non-reassigned outer local so codegen skips redundant retain and release."""
    if not checker.table.has_rc:
        return frozenset()
    nodes = every(declaration)
    assigned = layout.mutated_locals(checker.types, declaration, every, variable)
    captured: set[Local] = set()
    for node in nodes:
        if node.closure and "captures" in node.closure:
            captured.update(node.closure["captures"])
    borrowed: set[Local] = set()
    for node in nodes:
        feat = node.feature
        if feat.kind == VALUE or feat.weak or feat.handles is not None:
            continue
        loc = next((v for p, v in zip(feat.parameters, node.values)
                    if p.has("declares") and p.takes == "Variable" and isinstance(v, Local)), None)
        if (loc is None or loc.borrowed or loc.module is not None or loc.weak or loc.boxed
                or loc in assigned or loc in captured or not checker.types[loc.type].reference_counted):
            continue
        inits = [v for p, v in zip(feat.parameters, node.values)
                 if p.takes == "value" and p.has("retains") and isinstance(v, Core)]
        if len(inits) != 1:
            continue
        cur = inits[0]
        while isinstance(cur, Core) and cur.values:
            if cur.feature.cast and not cur.feature.owns_result:
                cur = cur.values[0]
            elif (cur.feature in checker.language.narrowed and isinstance(cur.values[0], Core)
                  and checker.types[cur.values[0].type].heap):
                cur = cur.values[0]
            else:
                break
        src = variable(cur)
        if (src is not None and src.module is None and not src.boxed and not src.weak
                and src not in assigned and checker.types[src.type].reference_counted):
            borrowed.add(loc)
    return frozenset(borrowed)


class Given(str):
    """The line that releases the result of a call, when the statement gives that result away. The statement ends
    without it, and an error on the way there still runs it."""


def returned(writer, core: Core) -> Local | bool:
    """The variable whose object a return gives away as it is, if there is one: it would end with the function."""
    value = next((v for p, v in zip(core.feature.parameters, core.values) if p.has("result")), None)
    local = variable(writer.source(value)) if isinstance(value, Core) else None
    return bool(local) and not local.boxed and any(local in scope for scope in writer.scopes) and local


def moves(writer, core: Core, parameter: Parameter, source: Core) -> bool:
    """Whether what keeps this value takes over a reference that would end here, so that nothing is retained and
    released, and no code runs before the value is stored. That is the variable that a return ends, or the result of
    a call that a declaration, an assignment or a return keeps."""
    feature, line, after = core.feature, writer.hoisted.get(id(source)), writer.statements[-1][1]
    if (returns := parameter.has("result") and writer.moved is not None) and variable(source) is writer.moved:
        return True
    if line not in after:
        return False
    if feature.generated == "temporary":  # declared before the statement, where its own release is the next line
        after.remove(line)
        return parameter is feature.parameters[1]
    if not returns and (not (feature.declares or feature.assigns) or any(p.takes == "code" for p in feature.parameters)
                        or (feature.kind == VALUE and not writer.types[core.type].void)):
        return False
    after[after.index(line)] = Given(line)
    return True


def holder(types: Types, core: Core) -> tuple[str, Core] | None:
    """The object that a node writes to, if finding the value could end it, or if the node has to name it twice: to
    write there, and to share what it stores with whoever has the object."""
    place = layout._mut_recv_idx(core) if core.feature.setter_for or releases.called(core).get("mutating") else None
    pairs = [(place, core.values[place + 1:])] if place is not None else [
        (each, [core.values[value]]) for each, value in core.feature.assigns if value is not None]
    for index, given in pairs:
        found = releases.owner(types, core, index, place is not None)
        if found and (releases.may_end(given) or (releases.counted(types, core.values[index].type)
                                                  and found[1] is not core.values[index]
                                                  and not releases.simple(types, found[1]))):
            return found
    return None


def passes(writer, core: Core) -> bool:
    """Whether a node gives its values to a function that can run code of the program. One that the target supplies can't
    if it has a restriction, as @realtime is."""
    supplied = writer.target.supplies.get(core.feature.name)
    return (core.feature.callable == "apply" or any(map(releases.calls, core.feature.parameters)) if supplied is None
            else not supplied[2])


def place_owner(writer, place) -> str:
    """The object that a place is in, in the target's code. Whoever can reach it can reach what is stored in the place.
    Empty for a variable, which only its own thread can reach, and for a static field, which has no references."""
    while isinstance(place, Core):
        named = {each.takes: value for each, value in zip(place.feature.parameters, place.values)}
        inner = named.get("value", next((each for each in place.values if isinstance(each, Local)), None))
        if inner is None:
            return ""
        if "value" in named and writer.types[inner.type].heap:
            return writer.emit(inner)[0] if isinstance(inner, Core) else writer.local(inner)
        place = inner
    return (beside(writer, "inside") if place.by_ref else
            writer.raw_local(place) if place in writer.boxed_active else "")


def beside(writer, name: str) -> str:
    """One of the names that the target has for the object that a changed struct is in."""
    emit = writer.target.emits[writer.target.language.mutating_feat.name][-1]
    return emit.named[name].fill(lambda slot: writer.helper(slot.named))


def owner_slot(writer, core: Core, slot: Slot) -> str:
    """What an assignment, a method that changes a struct in place, or a call of one says of the object that the place
    is in. Nothing for a struct without references."""
    if core.feature.assigns:
        return place_owner(writer, core.values[core.feature.assigns[0][0]])
    declares = "Function" in core.feature.declares
    place = next(value for each, value in zip(core.feature.parameters, core.values) if each.has("self")
                 ) if declares else core.values[layout._mut_recv_idx(core)]
    if not releases.counted(writer.types, place.type):
        return ""
    return slot.separator + (beside(writer, "insideParameter") if declares
                             else place_owner(writer, place) or beside(writer, "nobody"))


def hold(writer, core: Core, name: str, owner: Core) -> tuple[str, int, str]:
    """A node inside a temporary for the object that it writes to: that is found before anything else runs, and lasts
    until the statement ends."""
    feature, kept = writer.target.language.temporary, Core(owner.feature, owner.values, owner.word)
    kept.become(owner)
    local = writer.held[id(owner)] = Local(name, owner.type, False, True)
    made = Core(feature, [local, kept, core], core.word)
    made.type, made.types = core.type, {feature.result: core.type, feature.parameters[0].of: owner.type}
    text = writer.emit_core(made)
    del writer.held[id(owner)]
    return text


def fill_weak(writer, named: str, type_name: str = "", **vals: str) -> tuple[str, int, str]:
    """Fills a named template (`load`, `store`, `release`) on the language's `@weak` declaration."""
    feat = writer.target.language.weak_declare
    if feat is None or feat.name not in writer.target.emits:
        label = feat.label if feat is not None else "this feature"
        raise CheckError(writer.current_word, "E0143", f"target '{writer.target.name}' doesn't support '{label}'")
    emit = writer.target.emits[feat.name][-1]
    writer.includes.update(emit.includes)
    tpl = emit.named[named]

    def sub(slot: Slot) -> str:
        if slot.name == HELPER:
            return writer.helper(slot.named)
        if slot.name in vals:
            return vals[slot.name]
        return writer.type(type_name, slot.named)

    return tpl.fill(sub), tpl.precedence, tpl.operator


def maybe_weak_load(writer, core: Core, result: tuple[str, int, str]) -> tuple[str, int, str]:
    """Wraps a raw `@weak` read expression with its target's atomic weak-load template."""
    if id(core) != writer.skip_weak_id and not writer.raw_cell and releases.is_weak_expr(writer.types, core):
        return fill_weak(writer, "load", core.type, expr=result[0])
    return result


def emit_weak_assign(writer, core: Core) -> tuple[str, int, str]:
    """Emits an assignment whose target is a `@weak` local or field without strong retention."""
    place_idx, val_idx = core.feature.assigns[0]
    left_core = core.values[place_idx]
    val_param, val_core = core.feature.parameters[val_idx], core.values[val_idx]
    saved_skip, saved_weak = writer.skip_weak_id, writer.in_weak
    writer.skip_weak_id = id(left_core)
    try:
        raw_left = writer.emit(left_core)[0]
    finally:
        writer.skip_weak_id = saved_skip
    writer.in_weak = True
    try:
        val_text = writer.value(core, val_param, val_core, Slot(val_param.name, None, None, None, None))[0]
    finally:
        writer.in_weak = saved_weak
    owner = place_owner(writer, left_core) or beside(writer, "nobody")
    return fill_weak(writer, "store", left_core.type or "", expr=raw_left, value=val_text, owner=owner)


def build_shape(type_raw: dict, ctors: list, module: str, package: str, word: str, visible: dict,
                named: bool, own: bool, native: bool, priv_rc: list, full_fn, qual_fn) -> dict:
    """Builds a qualified type shape dictionary for `stages.shape`."""
    generic = {name: f"${name}" for name, _ in type_raw["generics"]}
    return {"module": module, "package": package, "word": word, "access": type_raw["access"],
            **{name: type_raw[name] for name in ("categories", "reference_counted", "feature", "abstract")},
            **{name: type_raw[name] for name in ("underlying", "variants", "spare", "traced") if name in type_raw},
            **layout.shape_extras(type_raw, visible, generic, own, full_fn),
            **({"private_rc": priv_rc} if priv_rc else {}), **({"native": True} if native else {}),
            "extends": full_fn(visible, type_raw["extends"], generic),
            "implements": [full_fn(visible, each, generic) for each in type_raw["implements"]],
            "constructors": [{**qual_fn(module, visible, each, named), "package": package} for each in ctors],
            "generics": {generic[name]: category for name, category in type_raw["generics"]},
            "fields": {name: [full_fn(visible, written, generic), access, uninitialized, weak]
                       for name, written, access, uninitialized, weak in type_raw["fields"]
                       if own or access != "private"},
            "functions": {name: vis for name, signatures in type_raw["functions"].items()
                          if (vis := [qual_fn(module, visible, each, named) for each in signatures
                                      if own or each["access"] != "private"])}}


def build_own(module: str, package: str, label: str, n: int, types: tuple, iface: dict) -> dict:
    """Builds the `own` declaration metadata dictionary for `stages.check`."""
    return {
        "module": module, "package": package, "name": label, "n": n,
        "parameters": iface["parameters"], "generics": iface["generics"], "types": list(types),
        **{k: iface.get(k, []) for k in ("labels", "defaults", "closes_params", "constraints",
                                         "param_ranges", "proven", "effects", "forbids")},
        **{k: bool(iface.get(k)) for k in ("inline", "constructor", "closes", "mutating", "memberwise")},
        "accessor": iface.get("accessor", ""), "result": iface.get("result"),
        "result_range": iface.get("result_range"),
    }
