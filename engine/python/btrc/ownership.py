"""Ownership checks and codegen helpers: `@weak` validation and emission, cycle-edge analysis,
`by_ref` capture guards, non-escaping value-to-interface box devirtualization, delegation to
`closes.py`, and borrowed-local ARC elision.

Knows no target syntax and no btrc keywords: reads `@weak` and `@closes` directly from the
language's `.btrd` definitions and fills named templates from the language's `@weak` feature.
"""

from . import closes, layout, releases
from .flow_analysis import every, in_order, operands, variable
from .inference import Core
from .intervals import may_mutate_props
from .loader import ACCESS, HELPER, VALUE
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


def check_weak_type(checker, type_name: str | None, category: str | None, label: str, word: Word) -> None:
    """Validates that a `@weak` variable or field has an optional heap-object type (`E0140`)."""
    inner_name = unwrap_opt(checker, type_name, word) if type_name else None
    inner = checker.types.get(inner_name) if inner_name else None
    ok = inner is not None and (category in inner.categories if category else inner.heap)
    if not ok:
        found = checker.language.spell(type_name) if type_name else "this type"
        want = f"an optional {category} type" if category else "an optional heap type"
        raise CheckError(word, "E0140", f"'{label}' requires {want}, found {found}")


def check_capture_by_ref(declaration: Core) -> None:
    """Rejects closures capturing a `by_ref` receiver (`E0108`), preventing stack-pointer escape."""
    for n in every(declaration):
        for c in ((n.closure or {}).get("captures", ()) if n.feature.callable == "statements" else ()):
            if c.by_ref:
                raise CheckError(n.word, "E0108",
                                 f"can't capture mutable '{c.text}' in a closure; copy it into a variable first")


def own_method(type: UserType, base: UserType, fn: dict) -> dict | None:
    """The method that a call of `fn` of a base type or an interface runs for an object of `type`."""
    if set(fn.get("generics", ())) - set(base.arguments):
        return None
    return next((f for f in type.functions.get(fn["name"].rpartition(".")[2], ())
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
        escaped.update(c for c in (n.closure or {}).get("captures", ()) if c in decls)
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
    """Validates `@weak` (`E0140`), `@closes` (`E0141`), and `by_ref` capture safety (`E0108`)."""
    check_capture_by_ref(declaration)
    all_nodes = every(declaration)
    for node in all_nodes:
        feat = node.feature
        if not feat.weak:
            continue
        if "Variable" in feat.declares:
            local = next(v for p, v in zip(feat.parameters, node.values)
                         if p.has("declares") and isinstance(v, Local))
            check_weak_type(checker, local.type, feat.weak_category, feat.label, node.word)
        else:
            inner = next((v for p, v in zip(feat.parameters, node.values)
                          if p.takes == "code" and isinstance(v, Core)), None)
            while inner is not None and any(inner.feature.annotation(a) is not None for a in ACCESS):
                inner = next((v for p, v in zip(inner.feature.parameters, inner.values)
                              if p.takes == "code" and isinstance(v, Core)), None)
            fparam = (next((p for p in inner.feature.parameters if p.has("declares") and p.takes == "Field"), None)
                      if inner is not None and inner.values is not None else None)
            if fparam is None:
                raise CheckError(node.word, "E0140", f"'{feat.label}' only goes on a field or local variable")
            if checker.owner and not checker.types[checker.owner].heap:
                raise CheckError(node.word, "E0140", f"'{feat.label}' fields are only allowed on heap types")
            check_weak_type(checker, inner.resolve(fparam.of)[1], feat.weak_category, feat.label, node.word)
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


def changeable(types: Types, core: Core, mutated: set[Local]) -> bool:
    """Whether an operand reads something that other code can change, or calls a function."""
    def part(node: Core) -> bool:
        """Whether a node is a variable, or a field of a value, which changes with the variable that has the value."""
        value = node.values[0]
        return isinstance(value, Local) or isinstance(value, Core) and not types[value.type].heap and any(
            parameter.takes == "Field" for parameter in node.feature.parameters)

    return any(releases.called(node) or node.feature.callable == "apply"
               or node.feature.annotation("lvalue") and not part(node) or any(isinstance(value, Local) and (
                   value.boxed or value.weak or value.by_ref or value.module is not None or value in mutated)
                   for value in node.values)
               for node in every(core))


def indexes(place: Core) -> list[tuple[Parameter, Core]]:
    """The operands that a place is found with, after the object or the variable that it is in."""
    given = operands(place)
    return indexes(given[0][1]) + given[1:] if given else []


def first(writer, core: Core) -> tuple[str, Core] | None:
    """What a node has to find before the rest of it, with a name for the variable that it goes in: the object that it
    writes to, and each operand that the code in another one can change. Those run in the order that they are written
    in, while C chooses an order of its own, and a call that can throw is written before its statement."""
    feature, changed, itself = core.feature, layout._mut_recv_idx(core), layout.is_mutating(core)

    def runs(code) -> bool:
        return any(may_mutate_props(node, writer) for node in every(code))

    if changed is not None and (itself or feature.setter_for is not None):
        places = [releases.owner(writer.types, core, changed)]
    else:
        places = [releases.owner(writer.types, core, place, False) for place, _ in feature.assigns]
    kept = next((each for each in places if each and id(each[1]) not in writer.held), None)
    if kept is not None and (runs(core if itself else core.values[1:]) or every(core).count(kept[1]) > 1):
        return kept
    written = [each for given in in_order(core) for each in (indexes(given[1]) if given[0].has("lvalue") else [given])]
    if not itself:  # the variable whose object or value a method is called on is an operand too
        written = [(parameter, value if isinstance(value, Core) else reading(writer, value, core.word))
                   for parameter, value in zip(feature.parameters, core.values) if parameter.takes == "Variable"
                   and not parameter.has("declares")] + written
    if len(written) < 2 or feature.condition is not None or feature.loops or feature.generated:
        return None
    ran = [runs(each) for _, each in written]
    mutated = layout.mutated_locals(writer.types, [each for _, each in written], every, variable) if any(ran) else ()
    reads = [any(ran) and changeable(writer.types, each, mutated) for _, each in written]
    found = [each for at, (_, each) in enumerate(written)
             if ran[at] and any(reads[at + 1:]) or reads[at] and any(ran[at + 1:])]
    while found and in_order(core) == operands(core) and writer.throws(writer.source(found[-1])):
        found.pop()  # it goes before the statement by itself
    for parameter, each in written:
        if each in found and id(each) not in writer.held and not (itself and each is core.values[changed]):
            if parameter.takes == "Variable":
                core.values[feature.parameters.index(parameter)] = each
            return parameter.name, each
    return None


def reading(writer, local: Local, word: Word) -> Core:
    """A node that reads a variable."""
    made = Core(writer.target.language.reads, [local], word)
    made.type, made.types = local.type, {made.feature.result: local.type}
    return made


def hold(writer, core: Core, name: str, owner: Core) -> tuple[str, int, str]:
    """A node inside a temporary for something that it has to find first, which lasts until the statement ends."""
    feature, kept = writer.target.language.temporary, Core(owner.feature, owner.values, owner.word)
    kept.become(owner)
    local = Local(name, owner.type, False, True)
    writer.held[id(owner)] = reading(writer, local, owner.word)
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
    return fill_weak(writer, "store", left_core.type or "", expr=raw_left, value=val_text)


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
