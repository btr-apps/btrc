"""Ownership checks and codegen helpers: `@weak` validation and emission, cycle-edge analysis,
`by_ref` capture guards, non-escaping value-to-interface box devirtualization, delegation to
`closes.py`, and borrowed-local ARC elision.

Knows no target syntax and no btrc keywords: reads `@weak` and `@closes` directly from the
language's `.btrd` definitions and fills named templates from the language's `@weak` feature.
"""

from . import closes, exclusive, layout, releases
from .changes import call_parts, changes, named, runs_other_code
from .flow_analysis import declared, every, in_order, marked, operands, variable, within
from .inference import Core
from .intervals import assigned_locals, lasts
from .loader import VALUE
from .lowering import repeatable
from .reader import Parameter
from .symbol_table import CheckError, Local, Types, UserType, Word
from .templates import Emit, Slot


def closes_label(language) -> str:
    """The language's written label for `@closes`, for diagnostics."""
    return next((f.label for f in language.features if f.closes), "")


def check_override(language, word: Word, own: dict, base: dict, base_word: str) -> None:
    """A method that replaces another one says `@closes` (`E0141`) where that one does. It gives what that one gives
    with `@exclusive` (`E0148`), and takes over what it takes over."""
    for key, code, tag in (("closes", "E0141", f"'{closes_label(language)}'"),
                           ("exclusive", exclusive.CODE, exclusive.MARK)):
        for name, where in (key, ""), (f"{key}_params", " on a parameter"):
            mine, theirs = ({*has} if isinstance(has := each.get(name) or [], list) else {has} for each in (own, base))
            if theirs - mine:
                raise CheckError(word, code, f"'{word.text}' must keep {tag}{where}, from '{base_word}'")
            if mine - theirs and (key == "closes" or where):
                raise CheckError(word, code, f"'{word.text}' adds {tag}{where}, which '{base_word}' doesn't have")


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


def call_directly(node: Core, index: int, method: dict, type: UserType) -> None:
    """Makes a call through a base type or an interface one of the method that objects of `type` have."""
    node.values[index] = method
    node.generics = {**node.generics, **method.get("generics", {})}
    node.types.update(type.arguments)
    place = layout.member_call_parts(node)[1]
    parameter = node.feature.parameters[place]
    if (kind := parameter.kind if parameter.takes == "value" else parameter.of) in node.types:
        node.types[kind] = type.name
    if isinstance(object := node.values[place], Core) and variable(object, True) is not None:
        object.type = object.types[object.feature.result] = type.name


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
            call_directly(n, fi, c, bx[1])
        temporary = n.feature.generated == "temporary"
        loc = n.values[0] if temporary else next(iter(declared(n)), None) if (
            n.feature.kind != VALUE and not n.feature.weak) else None
        vi = 1 if temporary else next((i for i, p in enumerate(n.feature.parameters)
                                       if p.takes == "value" and p.has("retains")), None)
        if isinstance(loc, Local) and vi is not None and (bx := box_of(n.values[vi])):
            decls[loc] = (n, vi, *bx)
    if not decls:
        return
    uses, escaped = {loc: [] for loc in decls}, set()
    read_of = {n: (n, loc) for n in nodes if (loc := variable(n, True)) in decls}
    for n in nodes:
        escaped.update(each for c in (n.closure or {}).get("captures", ()) for each in (c, c.source) if each in decls)
        fi, ri = layout.member_call_parts(n)
        for i, val in enumerate(n.values):
            is_list = isinstance(val, list)
            for v in (val if is_list else (val,)):
                rd, loc = read_of.get(v, (None, v)) if isinstance(v, (Core, Local)) else (None, None)
                if not isinstance(loc, Local) or loc not in decls or rd is None and (
                        n is decls[loc][0] or n in read_of):
                    continue
                if not is_list and i == ri and fi is not None and isinstance(n.values[fi], dict):
                    uses[loc].append((n, fi))
                else:
                    escaped.add(loc)
    for loc, (decl, vi, inner, ct, ifc) in decls.items():
        if loc in escaped:
            continue
        rew = [(cn, fi, c) for cn, fi in uses[loc]
               if (c := own_method(ct, ifc, cn.values[fi])) and not c.get("mutating")]
        if len(rew) != len(uses[loc]):
            continue
        loc.type, decl.values[vi] = ct.name, inner
        for p in decl.feature.parameters:
            if p.takes == "Variable" and p.of in decl.types and (p.has("declares") or decl.feature.generated):
                decl.types[p.of] = ct.name
        for cn, fi, cand in rew:
            call_directly(cn, fi, cand, ct)


def check(checker, declaration: Core) -> None:
    """Validates `@weak` (`E0140`) and `@closes` (`E0141`)."""
    nodes = every(declaration)
    for node in nodes:
        feat = node.feature
        if not feat.weak:
            continue
        type_name = next((v.type for v in node.values if isinstance(v, Local)), None)
        if "Variable" not in feat.declares:
            inner = within(node, lambda parameter: parameter.has("declares") and parameter.takes == "Field")
            if inner is None:
                raise CheckError(node.word, "E0140", f"'{feat.label}' only goes on a field, on a local variable, "
                                                     f"or in a lambda, on a variable from outside it")
            type_name = inner.resolve(next(p.of for p in inner.feature.parameters if p.takes == "Field"))[1]
        check_weak_type(checker, type_name, feat.weak_category, feat.label, node.word)
    tag, parameters = closes_label(checker.language), []
    for node in nodes:
        if node.feature.closes and isinstance(node.values[0], Core) and "Variable" in node.values[0].feature.declares:
            parameters.append(local := marked(node.values[0], "declares"))
            if not closes_info(checker, local.type)[0]:
                raise CheckError(node.word, "E0141",
                                 f"'{tag}' parameter '{local.text}' must have a type with '{tag}' functions")
    if parameters or any(closes_info(checker, node.type)[0] or any(
            isinstance(value, dict) and (value.get("closes") or value.get("closes_params")) for value in node.values)
                         for node in nodes):
        closes.ClosesFlow(checker, parameters, closes_info, tag).run(declaration)


def is_rc_passthrough(writer, core: Core, parameter) -> bool:
    """Whether an RC operand passes straight through without retain/temp-hold."""
    ce = writer.target.emit(core, writer.types)
    tpl = ce.named.get(writer.profile_tpl, ce.template) if writer.profile_tpl else ce.template
    return ((core.feature.cast and not core.feature.owns_result)
            or layout.is_mut_receiver(core, parameter)
            or (tpl.passthrough and tpl.slots[0].name == parameter.name))


def borrowed_locals(checker, declaration: Core, taken: set[Core] = frozenset()) -> frozenset[Local]:
    """The variables that need no reference of their own, since what they start with stays in its place until they end:
    another variable that nothing assigns, or a field that no code after the declaration can change."""
    if not checker.table.has_rc:
        return frozenset()
    nodes, types = every(declaration), checker.types
    assigned = layout.mutated_locals(types, declaration, every) | {*map(variable, taken)}
    captured = {each for node in nodes for each in (node.closure or {}).get("captures", ())}
    after = {id(each): block[at + 1:] for node in nodes for block in node.values if isinstance(block, list)
             for at, each in enumerate(block) if isinstance(each, Core) and each.values
             and not any(isinstance(value, list) for value in each.values)}
    borrowed: set[Local] = set()
    for node in nodes:
        feat = node.feature
        if feat.kind == VALUE or feat.weak or feat.handles is not None:
            continue
        loc = next(iter(declared(node)), None)
        if (loc is None or loc.borrowed or loc.module is not None or loc.weak or loc.boxed
                or loc in assigned or loc in captured or not types[loc.type].reference_counted):
            continue
        inits = [v for p, v in zip(feat.parameters, node.values)
                 if p.takes == "value" and p.has("retains") and isinstance(v, Core)]
        if len(inits) != 1:
            continue
        cur = inits[0]
        while cur.values and isinstance(cur.values[0], Core) and (
                cur.feature.cast and not cur.feature.owns_result
                or cur.feature in checker.language.narrowed and types[cur.values[0].type].heap):
            cur = cur.values[0]
        if not cur.type or not types[cur.type].reference_counted:
            continue
        if not (stays := lasts(checker, cur, assigned)) and id(node) in after and lasts(checker, cur, assigned, set()):
            names = changes(types, after[id(node)])
            stays = names is not None and not names & named(types, loc.type) and lasts(checker, cur, assigned, names)
        if stays:
            borrowed.add(loc)
    return frozenset(borrowed)


class Given(str):
    """The line that releases the result of a call, when the statement gives that result away. The statement ends
    without it, and an error on the way there still runs it."""


def returned(writer, core: Core) -> Local | bool:
    """The variable whose object a return gives away as it is, if there is one: it would end with the function."""
    value = marked(core, "result")
    local = variable(writer.source(value)) if isinstance(value, Core) else None
    return bool(local) and not local.boxed and any(local in scope for scope in writer.scopes) and local


def place(writer, core: Core, emit) -> None:
    """Has a value that is stored be made in its place, if it has an `into` template and the place can be read twice.
    An array of equal elements would be on the stack twice before it is stored."""
    where = emit.named.get("place")
    value = writer.source(core.values[-1]) if where and where.slots and isinstance(core.values[-1], Core) else None
    if value is not None and value not in writer.held and (
            "into" in writer.target.emit(value, writer.types).named) and all(
            repeatable(writer.types, each) for each in core.values[:-1] if isinstance(each, Core)):
        writer.places[id(value)] = where.fill(lambda slot: writer.slot(core, slot)[0])


def stays(writer, core: Core) -> bool:
    """Whether what a return gives is in a variable of the function that nothing which ends there can change."""
    local = next((variable(v) for p, v in zip(core.feature.parameters, core.values) if p.has("result")), None)
    return bool(writer.moved) or local is not None and not (
        local.module or local.boxed or local.by_ref or writer.types[local.type].reference_counted)


def moves(writer, core: Core, parameter: Parameter, source: Core) -> bool:
    """Whether what keeps this value takes over a reference that would end here, so that nothing is retained and
    released, and no code runs before the value is stored. That is the variable that a return ends, or the result of
    a call that a declaration, an assignment or a return keeps."""
    feature, line, after = core.feature, writer.hoisted.get(source), writer.statements[-1][1]
    if (returns := parameter.has("result") and writer.moved is not None) and variable(source) is writer.moved:
        return True
    local = variable(taken) if (taken := closes.read(source)) in writer.taken else None
    if local and not local.boxed and any(local in scope for scope in writer.scopes) or line in after and any(
            writer.source(each) is source for each in exclusive.handed(core)):
        writer.gave.append(local or line)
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


def handed(writer, core: Core, value: Core | Local, text: str, kept: bool | None = None) -> str:
    """What a call gives a function that gets the address of a large value, or "" if this isn't such a value. The
    function reads the value where it is if that is a constant, or a variable that only the caller can reach and that
    this call doesn't change. `kept` says it of a value that isn't where the program has it any more."""
    large = writer.target.by_address(writer.types, value.type) if value.type else None
    if large is None or core.feature.callable or (parts := call_parts(core)) is None or "names" in parts[1] or not any(
            value is each for each in (*parts[3], None if parts[1].get("mutating") else parts[2])):
        return ""
    if kept is None:
        root = layout.root(writer.types, value)
        static = layout.static_field(writer.types, value) if isinstance(value, Core) else None
        kept = static.constant if static else root is not None and not (
            root.boxed or root.weak or root.by_ref or root in writer.env_map
            or root in layout.mutated_locals(writer.types, core, every))
    return writer.addressed(large, "address" if kept else "made", value.type, text)


def owner_slot(writer, core: Core, slot: Slot) -> str:
    """What an assignment, a method that changes a struct in place, or a call of one says of the object that the place
    is in. Nothing for a struct without references."""
    if core.feature.assigns:
        return place_owner(writer, core.values[core.feature.assigns[0][0]])
    declares = "Function" in core.feature.declares
    place = marked(core, "self") if declares else core.values[layout.receiver(core)]
    if not releases.counted(writer.types, place.type):
        return ""
    return slot.separator + (beside(writer, "inside" if slot.named else "insideParameter") if declares
                             else place_owner(writer, place) or beside(writer, "nobody"))


def changeable(writer, core: Core, mutated: set[Local]) -> bool:
    """Whether an operand reads something that other code can change, or calls a function."""
    types = writer.types

    def part(node: Core) -> bool:
        """Whether a node is a variable, or a field of a value, which changes with the variable that has the value."""
        value = node.values[0]
        return isinstance(value, Local) or isinstance(value, Core) and not types[value.type].heap and any(
            parameter.takes == "Field" for parameter in node.feature.parameters)

    return not lasts(writer, core, mutated) and any(
        releases.called(node) or node.feature.callable == "apply"
        or node.feature.annotation("lvalue") and not part(node) or any(isinstance(value, Local) and (
            value.boxed or value.weak or value.by_ref or value.module is not None or value in mutated)
            for value in node.values)
        for node in every(core))


def named_twice(types: Types, core: Core, owner: Core) -> bool:
    """Whether a node names the object that it writes to a second time, to share what it stores with whoever can reach
    that object, and finding the object runs code."""
    return any(releases.counted(types, core.values[place].type) and owner is not core.values[place]
               for place in releases.changed(core)) and not releases.simple(types, owner)


def in_place(types: Types, core: Core, parameter: Parameter, value: Core) -> bool:
    """Whether a node uses an operand where it is stored, so that a copy would be another one: it writes to it, takes
    its address or reads a part of it, or the operand is a cell. A part of what no variable or object has, as
    `cross(a, b).y`, is read from a copy."""
    return (parameter.has("lvalue") or layout.is_mut_receiver(core, parameter) or releases.is_place(types, value)
            or value is layout.projected(types, core) and value.feature.annotation("lvalue") is not None)


def values(types: Types, core: Core) -> list[tuple[Parameter, Core]]:
    """The operands of a node that can go in a variable before the rest of it, in the order that they run in. Each is a
    value that nobody writes through its place: a number, a structure or an array that is only read, or a reference,
    which finds the same object from anywhere. An operand that is used in its place is none, and has instead what that
    place is found with: the object that it is in, and the indexes."""
    return [each for parameter, value in in_order(core) for each in (
        values(types, value) if in_place(types, core, parameter, value) else [(parameter, value)])]


def first(writer, core: Core) -> tuple[str, Core] | None:
    """What a node has to find before the rest of it, with a name for the variable that it goes in: each of its values
    that the code in another one can change, and the object that a method changes a structure in. Those run in the order
    that they are written in, while C chooses an order of its own, and a call that can throw is written before its
    statement."""
    feature, types, itself = core.feature, writer.types, layout.is_mutating(core)

    def runs(code) -> bool:  # a method that changes only its own structure is no other code, but it changes that
        return any(runs_other_code(types, node) or layout.is_mutating(node) for node in every(code))

    changed = [layout.receiver(core)] if itself or feature.setter_for is not None else ()
    owners = [releases.owner(types, core, place) for place in changed if place is not None] or [
        releases.owner(types, core, place, False) for place, _ in feature.assigns]
    kept = next((each for each in owners if each and each[1] not in writer.held), None)
    if kept is not None and (itself and runs(core) or named_twice(types, core, kept[1]) or sum(
            bool(releases.called(node)) and kept[1] in node.values for node in every(core)) > 1):  # each would keep it
        return kept
    written = values(types, core)
    if not itself:  # the variable whose object or value a method is called on is an operand too
        written = [(parameter, value if isinstance(value, Core) else reading(writer, value, core.word))
                   for parameter, value in zip(feature.parameters, core.values) if parameter.takes == "Variable"
                   and not parameter.has("declares") and not parameter.has("result")] + written
    if len(written) < 2 or feature.condition is not None or feature.loops or feature.generated:
        return None
    ran = [runs(each) for _, each in written]
    mutated = assigned_locals([each for _, each in written], types) if any(ran) else ()
    reads = [any(ran) and changeable(writer, each, mutated) for _, each in written]
    found = [each for at, (_, each) in enumerate(written)
             if ran[at] and any(reads[at + 1:]) or reads[at] and any(ran[at + 1:])]
    while found and in_order(core) == operands(core) and writer.throws(writer.source(found[-1])):
        found.pop()  # it goes before the statement by itself
    for parameter, each in written:
        if each in found and each not in writer.held:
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
    if writer.types[owner.type].reference_counted and (lasting := writer.stays(core, owner)):
        writer.lasting[kept] = lasting
    local = Local(name, owner.type, False, True)
    writer.held[owner] = reading(writer, local, owner.word)
    made = Core(feature, [local, kept, core], core.word)
    made.type, made.types = core.type, {feature.result: core.type, feature.parameters[0].of: owner.type}
    text = writer.emit_core(made)
    del writer.held[owner]
    return text


def chosen(writer, core: Core, emit: Emit, slot: Slot) -> str:
    """What goes in a slot. What chooses a branch ends its temporaries before the branch starts, except an object
    that the branches read, and goes in a variable first if there are any."""
    index = core.feature.by_name.get(slot.name) if "hoisted" in emit.named else None
    if index is None or core.feature.parameters[index].takes != "value":
        return writer.slot(core, slot)[0]
    writer.statements.append(([], []))
    text, value = writer.slot(core, slot)[0], core.values[index]
    before, after = writer.statement()
    writer.statements[-1][0].extend(before)
    if after and writer.types[value.type].reference_counted:
        if releases.owns(writer.source(value).feature) or writer.source(value) in writer.hoisted:
            writer.statements[-1][1].append(after.pop())  # its own
        else:
            text = writer.hold_temp(value.type, text, True)
    if not after:
        return text
    writer.temporaries += 1
    texts, ends = {"n": str(writer.temporaries), slot.name: text}, {(slot.name, "after"): after}
    writer.statements[-1][0].append(writer.fill(emit.named["hoisted"], ends, core.types, **texts))
    return writer.fill(emit.named["hoistRef"], **texts)


def fill_weak(writer, named: str, type_name: str = "", **vals: str) -> tuple[str, int, str]:
    """Fills a named template (`load`, `store`, `release`) on the language's `@weak` declaration."""
    feat = writer.target.language.weak_declare
    if feat is None or feat.name not in writer.target.emits:
        label = feat.label if feat is not None else "this feature"
        raise CheckError(writer.current_word, "E0143", f"target '{writer.target.name}' doesn't support '{label}'")
    emit = writer.target.emits[feat.name][-1]
    writer.includes.update(emit.includes)
    tpl, types = emit.named[named], dict.fromkeys(feat.generics, type_name)
    return writer.fill(tpl, types=types, **vals), tpl.precedence, tpl.operator


def maybe_weak_load(writer, core: Core, result: tuple[str, int, str]) -> tuple[str, int, str]:
    """Wraps a raw `@weak` read expression with its target's atomic weak-load template."""
    if core is not writer.skip_weak and not writer.raw_cell and releases.is_weak_expr(writer.types, core):
        return fill_weak(writer, "load", core.type, expr=result[0])
    return result


def emit_weak_assign(writer, core: Core) -> tuple[str, int, str]:
    """Emits an assignment whose target is a `@weak` local or field without strong retention."""
    place_idx, val_idx = core.feature.assigns[0]
    left_core = core.values[place_idx]
    val_param, val_core = core.feature.parameters[val_idx], core.values[val_idx]
    saved_skip, saved_weak = writer.skip_weak, writer.in_weak
    writer.skip_weak = left_core
    raw_left = writer.emit(left_core)[0]
    writer.skip_weak, writer.in_weak = saved_skip, True
    val_text = writer.value(core, val_param, val_core, Slot(val_param.name, None, None, None, None))[0]
    writer.in_weak = saved_weak
    return fill_weak(writer, "store", left_core.type or "", expr=raw_left, value=val_text,
                     owner=place_owner(writer, left_core) or beside(writer, "nobody"))


def build_shape(type_raw: dict, ctors: list, module: str, package: str, word: str, visible: dict,
                named: bool, own: bool, native: bool, priv_rc: list, full_fn, qual_fn) -> dict:
    """Builds a qualified type shape dictionary for `stages.shape`."""
    generic = {name: f"${name}" for name, _ in type_raw["generics"]}
    consts, fixed = type_raw.get("consts", {}), type_raw.get("fixed", {})
    if not own:  # who can't see a private field
        consts = {name: consts[name] for name, _, access, *_ in type_raw["fields"]
                  if name in consts and access != "private"}
        fixed = {name: fixed[name] for name in consts if name in fixed}
    return {"module": module, "package": package, "word": word, "access": type_raw["access"],
            **{name: type_raw[name] for name in ("categories", "reference_counted", "feature", "abstract")},
            **{name: type_raw[name] for name in ("underlying", "variants", "spare", "traced", "immutable")
               if name in type_raw},
            **layout.shape_extras(type_raw, visible, generic, own, full_fn),
            **({"private_rc": priv_rc} if priv_rc else {}), **({"native": True} if native else {}),
            **({"consts": consts} if consts else {}), **({"fixed": fixed} if fixed else {}),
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


def build_own(module: str, package: str, label: str, n: int, types: tuple, declaration: dict) -> dict:
    """Builds the `own` declaration metadata dictionary for `stages.check`."""
    iface = declaration["declares"]
    return {
        "module": module, "package": package, "name": label, "n": n,
        "parameters": iface["parameters"], "generics": iface["generics"], "types": list(types),
        **{k: iface.get(k, []) for k in ("labels", "defaults", "closes_params", "exclusive_params", "constraints",
                                         "param_ranges", "proven", "effects", "forbids", "promises", "consts")},
        **{k: bool(iface.get(k)) for k in ("inline", "constructor", "closes", "mutating", "memberwise", "derived",
                                          "test")},
        "access": iface["access"], "accessor": iface.get("accessor", ""), "result": iface.get("result"),
        "exclusive": iface.get("exclusive", ""),
        "result_range": iface.get("result_range"),
        **({"contracts": declaration["contracts"]} if "contracts" in declaration else {}),
        **({"exported": iface["exported"]} if "exported" in iface else {}),
    }
