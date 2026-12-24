"""Value-type layout computation, memberwise constructor synthesis,
lvalue root tracking, and constant-initializer emission helpers.
"""

import functools

from . import releases
from .inference import Core
from .interface import renumber
from .lexer import lex
from .loader import ACCESS, TYPE, VALUE, Language
from .parser import LEAF, MANY, NODE, Parser
from .symbol_table import CheckError, Local, UserType, Word, value_parts

LAYOUT_SLOTS = frozenset({"align", "stride", "fieldIndex", "fieldOffset", "fieldSize",
                          "fieldAlign", "paddedIndex", "tailPad", "tailPadDecl", "initStart", "args"})
FIELD_KEYS = {"fieldIndex": "index", "fieldOffset": "offset", "fieldSize": "size",
              "fieldAlign": "field_align", "paddedIndex": "padded_index"}


def member_call_parts(node: Core) -> tuple[int | None, int | None]:
    fi = next((i for i, p in enumerate(node.feature.parameters) if p.takes == "Function" and p.has("memberOf")), None)
    if fi is None:
        return None, None
    return fi, node.feature.by_name.get(str(node.feature.parameters[fi].annotation("memberOf").values[0]))


def _mut_recv_idx(core: Core) -> int | None:
    ri = member_call_parts(core)[1]
    return 0 if ri is None and core.feature.setter_for is not None else ri


def _check_local_mut(checker, local: Local, word: Word, verb: str) -> None:
    if local.immutable:
        raise CheckError(word, "E0108", f"'{local.text}' is a constant, so it can't be {verb}")
    lt = checker.types[local.type]
    is_val_struct = (not lt.heap and lt.shape is not None
                     and lt.shape.get("underlying") is None and not lt.shape.get("variants"))
    if local.borrowed and not local.by_ref and (lt.reference_counted or is_val_struct):
        noun = "object" if lt.reference_counted else "value"
        raise CheckError(word, "E0108", f"'{local.text}' borrows its {noun} from the caller, so it "
                                        f"can't be {verb}; copy it into a variable first")


def finish_enum_categories(backing, variants: dict, found: dict,
                           spare_cat: str | None, zero_cat: str | None) -> None:
    """Computes an integer-backed enum's spare value and attaches `@variant` spare/zero categories."""
    used = set(variants.values())
    spare = None
    if len(used) < backing.highest - backing.lowest + 1:
        ranges = (range(backing.highest, max(-1, backing.lowest - 1), -1),
                  range(min(-1, backing.highest), backing.lowest - 1, -1))
        spare = next((v for r in ranges for v in r if v not in used), None)
    found["spare"] = spare
    for ok, cat in ((spare is not None, spare_cat), (0 in used, zero_cat)):
        if ok and cat is not None and cat not in found["categories"]:
            found["categories"].append(cat)


def check_value_cycle(types, type, name: Word) -> None:
    """Rejects direct or indirect by-value containment cycles on non-heap types with `E0134`."""
    if type.heap:
        return
    seen: set[str] = set()

    def contains(target_name: str) -> bool:
        if target_name == type.name:
            return True
        if target_name in seen or (t := types.get(target_name)) is None or t.heap or t.native:
            return False
        seen.add(target_name)
        if t.instance_of is not None:
            return any(map(contains, releases.arguments(t)))
        return any(contains(e) for e in value_parts(t))

    if any(contains(e) for e in value_parts(type)):
        raise CheckError(name, "E0134", f"'{type.word}' contains itself by value")


def finish_member(interface: dict, outer: dict | None, counts: dict, again, first: int,
                  table: list | None, language: Language) -> None:
    """Deduplicates static fields and adjusts non-heap member signatures."""
    sf = []
    for sn, st, sa, sc, stok in interface.pop("static_fields", ()) or ():
        member = f"{interface['name']}.{sn}"
        counts[member] = counts.get(member, 0) + 1
        if counts[member] == 1:
            sf.append([sn, st, sa, sc])
        else:
            again(sn, interface["name"], first + (table[stok] if table else stok))
    if sf:
        interface["static_fields"] = sf
    owner_type = outer["declares"] if outer else None
    if owner_type is None or owner_type["reference_counted"] is True:
        return
    interface.pop("virtual", None)
    if interface.get("accessor") == "set":
        interface["mutating"] = True
    if interface.get("constructor") and len(ctors := [f for f in language.features if f.annotation("constructor")]) > 1:
        cats = set(owner_type["categories"])
        match = next((f for f in ctors if (c := next((f.generics.get(p.kind) for p in f.parameters
                                                      if p.has("self")), None)) is None or c in cats), ctors[0])
        if (drop := set(ctors[0].effects) - set(match.effects)) and "effects" in interface:
            kept = [e for e in interface["effects"] if e not in drop]
            if kept:
                interface["effects"] = kept
            else:
                interface.pop("effects")


def type_layout(types, name: str, visiting: set[str] | None = None) -> tuple[int, int] | None:
    """Canonical POD byte `(size, align)` for a type, driven by `@layout` and `layout_fields`."""
    vis = set() if visiting is None else visiting
    if name in vis or (t := types.get(name)) is None:
        return None
    if t.layout is not None:
        return t.layout[:2]
    if t.instance_of is not None and (gen := types.generic.get(t.instance_of)) and gen.layout:
        sub, (count, align) = type_layout(types, next(iter(t.arguments.values())), vis), gen.layout[:2]
        if count in t.arguments:
            return (sub[0] * int(t.arguments[count]), sub[1]) if sub else None
        return (sub[0] * count, sub[0] * align) if sub else None
    if isinstance(t, UserType) and t.shape is not None:
        if (under := t.shape.get("underlying")) is not None:
            return type_layout(types, under, vis)
        if not t.heap:
            info = aggregate_layout(types, t, vis | {name})
            return info["size"], info["align"]
    return None


def aggregate_layout(types, user: UserType, visiting: set[str] | None = None) -> dict:
    """Computes canonical byte offsets, alignment, stride, and padded field indices for a value type."""
    explicit = user.align or 1
    cur = 0
    max_align = 1
    p_idx = 0
    by_name: dict[str, dict] = {}
    for idx, (fname, ftype) in enumerate(user.layout_fields):
        fsize, falign = type_layout(types, ftype, visiting) or (0, 1)
        off = (cur + falign - 1) & ~(falign - 1) if falign > 1 else cur
        p_idx += int(off > cur)
        by_name[fname] = {"name": fname, "type": ftype, "index": idx, "offset": off, "size": fsize,
                          "align": falign, "pad_before": off - cur, "padded_index": p_idx, "field_align": falign}
        p_idx += 1
        max_align = max(max_align, falign)
        cur = off + fsize
    total_align = max(explicit, max_align)
    total_size = max(total_align, (cur + total_align - 1) & ~(total_align - 1)) if cur > 0 else explicit
    if by_name:
        first_k = next(iter(by_name))
        by_name[first_k]["field_align"] = max(by_name[first_k]["align"], total_align)
    return {"size": total_size, "align": total_align, "by_name": by_name, "tail_pad": max(0, total_size - cur)}


def size_of(types, name: str, inside: tuple[str, ...] = ()) -> int:
    """How many bytes a value takes at least: without what is between fields, and one for a type parameter. An enum
    takes what its number does, or its largest case."""
    type = types.get(name)
    if type is None or type.heap or type.native or name in inside:
        return 8
    generic = types.generic.get(type.instance_of)
    count = generic.layout[0] if generic is not None and generic.layout else 1
    times, shape = str(type.arguments.get(count, count)), type.shape or {}
    cases = [map(type.of, each["parameters"]) for functions in type.functions.values() for each in functions
             if "tag" in each] or [[shape["underlying"]] if "underlying" in shape else releases.inside(type)]
    return type.layout[0] if type.layout else (int(times) if times.isdecimal() else 0) * max(1, *(sum(
        size_of(types, each, (*inside, name)) for each in case if not each.isdecimal()) for case in cases))


def check_size(checker, word: Word, name: str, stored: bool,
               advice: str = "put it in an object's field, or use a MemoryRange") -> None:
    """Refuses a value that is too large: a type can have so many bytes, and a variable on a thread's stack far
    fewer. The numbers are in @layout of the type of an array. What an instance of a generic function has was
    written by someone who doesn't know its types, so it isn't refused there."""
    limits = next((each.layout[2:] for each in checker.language.generic.values()
                   if each.layout and each.layout[2]), (float("inf"),) * 2)
    size, limit = size_of(checker.types, name), limits[not stored]
    if size > limit and not checker.table.own.get("types"):
        what = f"'{word.text}'" if word.text.isidentifier() else "this"
        raise CheckError(word, "E0103", f"{what} takes {size} bytes, and {limit} is the most " + (
            "a type can have" if stored else f"on the stack: {advice}"))


def synthesize_memberwise_ctor(loaded: Language, whole: list, declared: dict) -> tuple[list, str]:
    """Builds a synthesized memberwise constructor AST for a non-heap type with no explicit constructor."""
    pats = loaded.grammar.patterns
    fields = []
    name = declared["name"]

    def scan(node: list, acc: str, outer_acc: str) -> None:
        if node[0] != NODE:
            return
        f = pats[node[1]][0]
        hit = next((a for a in ACCESS if f.annotation(a)), "")
        cur, next_outer = (hit, acc) if hit else (acc, outer_acc)
        if "Field" in f.declares and not f.annotation("variant"):
            ps = {f.parameters[i].takes: c for i, c in zip(f.order, node[4])}
            fn = next((c[2] for i, c in zip(f.order, node[4])
                       if f.parameters[i].has("declares") and f.parameters[i].kind == "Field"), "")
            if ps.get(TYPE) is not None and fn:
                if "." not in fn:
                    fields.append((cur, ps[TYPE], fn, fn, ps.get("value")))
                elif len(parts := fn.split(".")) == 3 and parts[0] == name:
                    fields.append((outer_acc, ps[TYPE], fn, parts[1], ps.get("value")))
            return
        for i, ch in zip(f.order, node[4]):
            if not f.parameters[i].has("body") and f.parameters[i].takes == "code":
                for e in (ch[1] if ch[0] == MANY else [ch]):
                    scan(e, cur, next_outer)

    scan(whole, "", "")
    cats = set(declared["categories"])
    acc = (ACCESS[1] if any(a == ACCESS[1] for a, *_ in fields) else ACCESS[0]
           if declared["access"] == ACCESS[0] and all(a == ACCESS[0] for a, *_ in fields) else "")
    c_pat = next((i for i, o in enumerate(pats) if any(
        f.annotation("constructor") and next((f.generics.get(p.kind) for p in f.parameters
                                              if p.has("self")), None) in cats for f in o)),
        loaded.default_constructor[1])
    ctor_f = pats[c_pat][0]
    p_kind = next((p.kind for p in ctor_f.parameters if p.takes == "code" and not p.has("body")
                   and any(f.kind == p.kind and "Variable" in f.declares for f in loaded.features)), None)
    if not fields or p_kind is None:
        return [NODE, c_pat, 0, 0, [[LEAF, 0, name] if ctor_f.parameters[pi].has("declares") else [MANY, []]
                                    for pi in ctor_f.order]], acc
    sk = next(p.kind for p in ctor_f.parameters if p.has("body"))

    def find(fn):
        return next((i for i, o in enumerate(pats) if fn(o[0])), None)

    def zero_tok(n: list) -> list:
        if n[0] == LEAF:
            return [LEAF, 0, n[2]]
        if n[0] == MANY:
            return [MANY, [zero_tok(e) for e in n[1]]]
        if n[0] == NODE:
            return [NODE, n[1], 0, 0, [zero_tok(c) for c in n[4]]]
        return list(n)

    p_pat = find(lambda f: len(f.order) == 2 and not f.default_value and f.kind == p_kind
                 and [f.parameters[j].takes for j in f.order] == [TYPE, "Variable"])
    dp_pat, rd = find(lambda f: f.default_value and f.kind == p_kind), find(lambda f: f is loaded.reads)
    as_p = find(lambda f: f.assigns and len(f.order) == 2 and f.kind == VALUE
                and f.parameters[f.order[0]].has("lvalue") and f.parameters[f.order[1]].has("retains"))
    es_p = find(lambda f: f.kind == sk and not f.annotation("extern") and len(f.order) == 1
                and f.parameters[f.order[0]].takes == "value" and f.parameters[f.order[0]].kind in f.generics)
    mb_p = find(lambda f: f.annotation("lvalue") and len(f.order) == 2 and not f.components
                and f.parameters[f.order[0]].takes == "value" and f.parameters[f.order[1]].takes == "Field"
                and f.parameters[f.order[1]].has("memberOf"))
    self_n = next(p.name for p in ctor_f.parameters if p.has("self"))
    fdef = next((i for i in range(len(fields), 0, -1) if fields[i - 1][4] is None), 0) if dp_pat else len(fields)
    params = [[NODE, dp_pat, 0, 0, [zero_tok(tn), [LEAF, 0, pn], zero_tok(vn)]] if idx >= fdef and vn and dp_pat
              else [NODE, p_pat, 0, 0, [zero_tok(tn), [LEAF, 0, pn]]] for idx, (_, tn, _, pn, vn) in enumerate(fields)]
    stmts = [[NODE, es_p, 0, 0, [[NODE, as_p, 0, 0, [
        [NODE, mb_p, 0, 0, [[NODE, rd, 0, 0, [[LEAF, 0, self_n]]], [LEAF, 0, fn]]],
        [NODE, rd, 0, 0, [[LEAF, 0, pn]]]]]]] for _, _, fn, pn, _ in fields]
    return [NODE, c_pat, 0, 0, [
        [LEAF, 0, name] if ctor_f.parameters[pi].has("declares") else [MANY, stmts] if ctor_f.parameters[pi].has("body")
        else [MANY, params] if ctor_f.parameters[pi].kind == p_kind else [MANY, []] for pi in ctor_f.order]], acc


def derived_members(language: Language, declared: dict, names: list[str]) -> list[list]:
    """The members that a type can get without declaring them, made from the type and its fields: see @derives."""
    feature, generics, made = language.by_name.get(declared.get("feature")), [n for n, _ in declared["generics"]], []
    for _, category, _, makes in feature.derives if feature is not None else ():
        if makes and all(language.operator_categories.get(name) != category for name in names):
            pattern = next(index for index, each in enumerate(language.grammar.patterns) if each[0].name == makes)
            written = lex(declared["name"] + f"<{','.join(generics)}>" * bool(generics), language.symbols)
            type = renumber(Parser(written, language.grammar).node(TYPE), lambda token: 0)
            made.append([NODE, pattern, 0, 0, [type, [MANY, [[LEAF, 0, name] for name, *_ in declared["fields"]]]]])
    return made


def root_value_local(types, expr) -> Local | None:
    """Root non-heap `Local` mutated by an lvalue projection chain, or None if heap/storage/rvalue."""
    cur = expr
    while isinstance(cur, Core) and cur.values is not None and cur.feature.annotation("lvalue") is not None:
        if len(cur.values) == 1 and isinstance(cur.values[0], Local):
            return cur.values[0]
        cur = projected(types, cur)
    return None


def length(types, name: str) -> int:
    """How many elements the values of a type with a length have."""
    return int(types[name].arguments[types.generic[types[name].instance_of].layout[0]])


def packed(types, name: str) -> list[tuple[str, str, int]]:
    """What a value has in it: the type of each field, its name, and how many bytes the ones before it have. All
    elements of an array are one field."""
    offset, found, owner = 0, [], types[name]
    for field, type in owner.layout_fields if isinstance(owner, UserType) else [
            ("", each) for each in releases.inside(owner)]:
        if not type.isdecimal():  # the length of an array
            found.append((type, field, offset))
            offset += size_of(types, type)
    return found


def check_packed(checker, word: Word) -> None:
    """Refuses a struct with a layout if one of its fields has no such layout."""
    types, owner = checker.types, checker.types[checker.owner]
    around = checker.language.by_name.get(owner.shape.get("layout"))
    needed = {category for needs, *_ in around.derives for category in needs} if around else set()
    parts = packed(types, checker.owner) if needed else []
    if parts and len(parts) > (most := around.annotation("derives").number("maxFields") or len(parts)):
        raise CheckError(word, "E0103", f"'{around.label}' is for at most {most} fields, not {len(parts)}")
    for type, name, _ in parts:
        if not needed <= types[type].categories:
            raise CheckError(word, "E0103", f"'{around.label}' is for {around.annotation('derives').named['fields']}, "
                                            f"and '{name}' is {types[type].word}")


def projected(types, core: Core) -> Core | None:
    """The value that this expression is a part of, as `pair` in `pair.left` and in `pair[0]`. None if it is
    a part of an object, or of nothing."""
    ps = core.feature.parameters
    if core.feature.otherwise or (any(p.has("memberOf") and p.takes == "Field" for p in ps)
                                  and not any(map(releases.calls, ps))):
        base = next((v for p, v in zip(ps, core.values) if p.takes == "value" and isinstance(v, Core)), None)
        if base is not None and base.type and (found := types.get(base.type)) is not None and not found.heap:
            return base
    return None


@functools.cache
def static_init_cat(language: Language, target=None) -> str | None:
    """Category required by mutable static member variables (for example `staticInit`), if supported."""
    kinds = {p.kind for f in language.features if "TypeName" in f.declares for p in f.parameters if p.takes == "code"}
    for each in language.features:
        value = next((p for p in each.parameters if p.takes == "value"), None)
        if value is not None and not each.effects and each.body is None and each.kind in kinds and "Variable" in each.declares and not any(
                p.has("declares") and p.takes == "Variable" and p.has("immutable") for p in each.parameters):
            missing = target is not None and all(emit.partial for emit in target.emits.get(each.name, ()))
            return None if missing else each.generics.get(value.kind)
    return None


def check_static(type: UserType, word: Word, name: str) -> None:
    """A static field is one value for the whole program, so its class has no type parameters (`E0118`)."""
    if type.shape["generics"]:
        raise CheckError(word, "E0118", f"'{name}' is one value for the whole program, and '{type.word}' has type "
                                        f"parameters: put it in a class without them")


def static_name(types, node: Core) -> tuple:
    """The type that a node reads a member of on its name, and the name of the member, if it does so."""
    parameters = node.feature.parameters
    name = next((value.text for each, value in zip(parameters, node.values)
                 if each.takes == "Field" and isinstance(value, Word)), "")
    return name and next((types.get(node.types.get(each.of)) for each in parameters if each.takes == "TypeName"),
                         None), name


def static_field(types, node: Core) -> list | None:
    """The static field that a node names on its type, as [type, who can use it, whether it is constant]."""
    owner, name = static_name(types, node)
    return owner.static_fields.get(name) if isinstance(owner, UserType) else None


def made_field(types, node: Core) -> bool:
    """Whether a node reads a static field that is made at its first use, because its type is no data."""
    named = static_field(types, node)
    return named is not None and not named[2] and static_init_cat(types.language) not in types[named[0]].categories


def check_assignable(checker, feature: Feature, target: Core, direct: bool = False) -> None:
    """Validates an assignment or `@mut` receiver target recursively through value-type projections."""
    ps = target.feature.parameters
    setter = checker.language.setters.get(target.feature.name)
    if direct and setter is not None and setter.part:
        return  # elements.py replaces it
    if target.feature.annotation("lvalue") is None or (direct and (
            setter is not None or any(map(releases.calls, ps)))):
        raise CheckError(target.word, "E0108", f"'{feature.label}' needs an expression that can be assigned to")
    if any(p.takes == "TypeName" for p in ps):
        if (named := static_field(checker.types, target)) is None:
            raise CheckError(target.word, "E0108", f"'{feature.label}' needs an expression that can be assigned to")
        if named[2] or checker.types[named[0]].reference_counted or made_field(checker.types, target):
            name = next(value for each, value in zip(ps, target.values) if each.takes == "Field")
            raise CheckError(target.word, "E0108", f"'{name.text}' is " + (
                "a constant, so it can't be assigned" if named[2] else
                "one value for all threads, so it can't be assigned: a field of an object can"))
    elif target.feature.otherwise or any(p.has("memberOf") and p.takes == "Field" for p in ps):
        base = next((v for p, v in zip(ps, target.values) if p.takes == "value" and isinstance(v, Core)), None)
        if base is not None and base.type and (bt := checker.types.get(base.type)):
            name = next((v.text for p, v in zip(ps, target.values) if p.takes == "Field"), "")
            if name in ((bt.shape or {}) if isinstance(bt, UserType) else {}).get("consts", ()) and not (
                    checker.table.own.get("constructor") and base.values[0] is checker.object
                    and checker.declared.text == checker.table.own["name"].rpartition(".")[2]):  # not in a closure
                raise CheckError(target.word, "E0108", f"'{name}' is const: only the constructors of '{bt.word}' "
                                                       f"can set it")
            if not bt.heap:
                check_assignable(checker, feature, base, True)
    else:
        for v in target.values:
            if isinstance(v, Local):
                _check_local_mut(checker, v, target.word, "assigned")


def check_mutating_call(checker, core: Core, function: dict, word: Word) -> None:
    """Enforces assignable receiver when calling a `@mut` method or value-type setter."""
    if function.get("mutating") and (ri := _mut_recv_idx(core)) is not None:
        r = core.values[ri]
        if isinstance(r, Local):
            _check_local_mut(checker, r, word, "mutated")
        elif isinstance(r, Core):
            check_assignable(checker, core.feature, r, True)


def is_mutating(core: Core) -> bool:
    """Whether `core` is a mutating member definition or a call to a mutating member."""
    if "Function" in core.feature.declares:
        return any(p.has("self") and isinstance(v, Local) and v.by_ref
                   for p, v in zip(core.feature.parameters, core.values or ()))
    return core.values is not None and bool(releases.called(core).get("mutating"))


def is_mut_receiver(core: Core, param) -> bool:
    """Whether `param` is the receiver slot of a mutating member call or setter."""
    ri = _mut_recv_idx(core)
    return is_mutating(core) and ri is not None and param is core.feature.parameters[ri]


def shape_extras(type_raw: dict, visible: dict, generic: dict, own: bool, full_fn) -> dict:
    """Computes `align`, `layout_fields`, and visible `static_fields` for `stages.shape`."""
    skip = type_raw.get("variants") or ()
    out = {}
    out.update({key: type_raw[key] for key in ("align", "layout") if type_raw.get(key)})
    if type_raw["reference_counted"] is not True:
        lf = [[n, full_fn(visible, w, generic)] for n, w, *_ in type_raw["fields"] if n not in skip]
        if lf:
            out["layout_fields"] = lf
    sf = {n: [full_fn(visible, w, generic), a, c]
          for n, w, a, c in type_raw.get("static_fields", ()) if own or a != ACCESS[1]}
    if sf:
        out["static_fields"] = sf
    return out


def mutated_locals(types, node, every, variable) -> set[Local]:
    """Every non-module `Local` mutated directly, through a value projection, or via a `@mut` call."""
    out: set[Local] = set()
    for n in every(node):
        for p, v in zip(n.feature.parameters, n.values):
            loc = None
            if p.has("lvalue"):
                if isinstance(v, Local):
                    loc = v
                elif isinstance(v, Core):
                    loc = root_value_local(types, v) or variable(v, True)
            elif is_mut_receiver(n, p) and "Function" not in n.feature.declares:
                loc = v if isinstance(v, Local) else root_value_local(types, v)
            if loc is not None and loc.module is None:
                out.add(loc)
    return out


def deref_by_ref(writer, type_name: str, base: str) -> str:
    """Fills the `deref` named template from the language's `@mutating` feature for a `by_ref` local."""
    feat = writer.target.language.mutating_feat
    e = writer.target.emits[feat.name][-1] if feat and feat.name in writer.target.emits else None
    if e is None or "deref" not in e.named:
        return base
    writer.includes.update(e.includes)
    return e.named["deref"].fill(lambda s: base if s.name == "name" else writer.type(type_name, s.named))


def struct_info_for(writer, core: Core) -> dict | None:
    """Computes `aggregate_layout` if `core` declares a non-heap `TypeName`, else `writer.struct_info`."""
    tp = (next((p for p in core.feature.parameters if p.has("declares") and p.takes == "TypeName"), None)
          if "TypeName" in core.feature.declares and core.values else None)
    ot = writer.types.get(core.types.get(tp.of)) if tp else None
    return aggregate_layout(writer.types, ot) if ot and not ot.heap and ot.shape is not None else writer.struct_info


def emit_const_ctor(writer, core: Core, called: tuple[int, int], brace: bool = False) -> str | None:
    """Emits a POD memberwise struct constructor call as a target struct literal when supported."""
    fn, args = core.values[called[0]], core.values[called[1]]
    if not (isinstance(fn, dict) and fn.get("memberwise") and core.type):
        return None
    rt = writer.types.get(core.type)
    if (not isinstance(rt, UserType) or rt.heap or rt.reference_counted and not brace
            or any(isinstance(a, Core) and a.feature.generated == "defaultArgument" for a in args)):
        return None
    se = writer.target.type_emit(rt, writer.types, core.word)
    key = "braceInit" if brace else "constInit"
    if key not in se.named:
        return None
    writer.includes.update(se.includes)
    writer.uses.add((rt.module, rt.word, 0, *rt.arguments.values()))
    sym = writer.symbol(rt)
    vals = [emit_init(writer, a) if brace and isinstance(a, Core) else writer.emit(a)[0] for a in args]
    return se.named[key].fill(lambda s: sym if s.name == "name"
                              else (s.separator.join(vals) or s.empty) if s.name == "args" else "")


def emit_init(writer, core: Core) -> str:
    """Emits a constant initializer expression, using `braceInit` / `init` where supported."""
    if (called := writer.target.calls.get(core.feature.name)) and (
            lit := emit_const_ctor(writer, core, called, True)) is not None:
        return lit
    if core.feature.name in writer.target.emits and "init" in writer.target.emit(core, writer.types).named:
        return writer.named(core, "init")
    return writer.emit(core)[0]


def _pad(writer, core: Core, n: int, key: str = "padType") -> str:
    e = writer.target.emit(core, writer.types).named
    return e[key].fill(lambda s: str(n) if s.name == "n" else writer.helper(s.named)) if n > 0 and key in e else ""


def _decl_field(writer, core: Core) -> dict | None:
    fw = (next((v for p, v in zip(core.feature.parameters, core.values)
                if p.has("declares") and p.takes == "Field"), None)
          if writer.struct_info is not None and "Field" in core.feature.declares else None)
    return writer.struct_info["by_name"].get(fw.text) if isinstance(fw, Word) else None


def slot_value(writer, core: Core, slot) -> str | None:
    """Computes layout-driven template slots (`align`, `stride`, `fieldOffset`, `initStart`, etc.)."""
    if (name := slot.name) not in LAYOUT_SLOTS:
        return None
    if name == "initStart":
        e = writer.target.emit(core, writer.types).named
        return "" if writer.own.get("memberwise") or "initStart" not in e else e["initStart"].fill(
            lambda s: writer.slot(core, s)[0])
    if name in ("align", "stride", "tailPad", "tailPadDecl"):
        tp = next((p for p in core.feature.parameters if p.has("declares") and p.takes == "TypeName"), None)
        if not isinstance(owner := writer.types.get(core.types.get(tp.of)) if tp else None, UserType):
            return ""
        info = aggregate_layout(writer.types, owner)
        return (_pad(writer, core, info["tail_pad"], "padType" if name == "tailPad" else "padDeclType")
                if name in ("tailPad", "tailPadDecl") else str(info["align" if name == "align" else "size"]))
    if (fm := _decl_field(writer, core)) is not None:
        return str(fm[FIELD_KEYS[name]])
    if name in ("fieldIndex", "paddedIndex"):
        fp = next((i for i, p in enumerate(core.feature.parameters) if p.takes == "Field" and p.has("memberOf")), None)
        ri = (core.feature.by_name.get(str(core.feature.parameters[fp].annotation("memberOf").values[0]))
              if fp is not None and isinstance(core.values[fp], Word) else None)
        rt = writer.types.get(core.values[ri].type) if ri is not None and isinstance(core.values[ri], Core) else None
        fm = (aggregate_layout(writer.types, rt)["by_name"].get(core.values[fp].text)
              if isinstance(rt, UserType) and not rt.heap else None)
        return str(fm[FIELD_KEYS[name]]) if fm is not None else ""
    return None


def padded_field_text(writer, core: Core, text: str, name: str = "paddedField") -> str:
    """Prepends a `padType` (or returns `padDeclType`) when a struct field has `pad_before > 0`."""
    if (fm := _decl_field(writer, core)) is None:
        return text
    if name == "padDecl":
        return _pad(writer, core, fm["pad_before"], "padDeclType")
    pad = _pad(writer, core, fm["pad_before"], "padType")
    return f"{pad} {text}" if pad else text
