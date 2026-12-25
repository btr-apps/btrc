"""Value-type layout computation, lvalue root tracking, and constant-initializer emission helpers."""

import functools
from collections import namedtuple

from . import releases
from .inference import Core
from .loader import ACCESS, Language
from .reader import Feature
from .symbol_table import CheckError, Local, UserType, Word, value_parts

LAYOUT_SLOTS = frozenset({"align", "stride", "fieldIndex", "fieldOffset", "fieldSize",
                          "fieldAlign", "paddedIndex", "tailPad", "tailPadDecl", "initStart", "args"})
Static = namedtuple("Static", "owner name type constant made")  # `made` is one that is made at its first use
FIELD_KEYS = {"fieldIndex": "index", "fieldOffset": "offset", "fieldSize": "size",
              "fieldAlign": "field_align", "paddedIndex": "padded_index"}


def member_call_parts(node: Core) -> tuple[int | None, int | None]:
    fi = next((i for i, p in enumerate(node.feature.parameters) if p.takes == "Function" and p.has("memberOf")), None)
    if fi is None:
        return None, None
    return fi, node.feature.by_name.get(str(node.feature.parameters[fi].annotation("memberOf").values[0]))


def receiver(core: Core) -> int | None:
    """Which value of a call of a method, or of a setter, is the one that has the method."""
    place = member_call_parts(core)[1]
    return 0 if place is None and core.feature.setter_for is not None else place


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


def type_layout(types, name: str, packed: bool = False, inside: tuple[str, ...] = ()) -> tuple[int, int]:
    """How many bytes a value takes, and what its address is a multiple of, which is 1 if all of it is `packed`. An enum
    takes what its number does, or its largest case, and an array nothing while its length isn't known. The numbers are
    exact for what `@layout` gives, and the least for the rest."""
    type = types.get(name)
    if type is None or type.heap or type.native or name in inside:
        return 8, 1
    if type.layout is not None:
        return type.layout[0], 1 if packed else type.layout[1]
    generic, inside = types.generic.get(type.instance_of), (*inside, name)
    if generic is not None and generic.layout:
        (count, align), of = generic.layout[:2], next(iter(type.arguments.values()))
        size, one = type_layout(types, of, packed, inside)
        times = str(type.arguments.get(count, count))
        return size * int(times) if times.isdecimal() else 0, one if count in type.arguments else size * align
    if (under := (type.shape or {}).get("underlying")) is not None:
        return type_layout(types, under, packed, inside)
    cases = [map(type.of, each["parameters"]) for functions in type.functions.values() for each in functions
             if "tag" in each] or [releases.inside(type)]
    found = [aggregate_layout(types, [*enumerate(case)], type.align, packed, inside) for case in cases]
    return max(each["size"] for each in found), max(each["align"] for each in found)


def aggregate_layout(types, fields: list, align: int = 0, packed: bool = False, inside: tuple[str, ...] = ()) -> dict:
    """The place of each field of a value, given as its name and its type, and what is empty between them."""
    cur, p_idx, max_align = 0, 0, 1
    by_name: dict[str, dict] = {}
    for idx, (fname, ftype) in enumerate(fields):
        fsize, falign = type_layout(types, ftype, packed, inside)
        off = -(-cur // falign) * falign
        p_idx += int(off > cur)
        by_name[fname] = {"name": fname, "type": ftype, "index": idx, "offset": off, "size": fsize,
                          "align": falign, "pad_before": off - cur, "padded_index": p_idx, "field_align": falign}
        p_idx += 1
        max_align = max(max_align, falign)
        cur = off + fsize
    total_align = max_align if packed else max(align, max_align)
    total_size = max(1, -(-cur // total_align)) * total_align
    if by_name:
        next(iter(by_name.values()))["field_align"] = total_align
    return {"size": total_size, "align": total_align, "by_name": by_name, "tail_pad": total_size - cur}


def check_size(checker, word: Word, name: str, stored: bool,
               advice: str = "put it in an object's field, or use a MemoryRange") -> None:
    """Refuses a value that is too large: a type can have so many bytes, and a variable on a thread's stack far
    fewer. The numbers are in @layout of the type of an array. What an instance of a generic function has was
    written by someone who doesn't know its types, so it isn't refused there."""
    limits = next((each.layout[2:] for each in checker.language.generic.values()
                   if each.layout and each.layout[2]), (float("inf"),) * 2)
    size, limit = type_layout(checker.types, name)[0], limits[not stored]
    if size > limit and not checker.table.own.get("types"):
        what = f"'{word.text}'" if word.text.isidentifier() else "this"
        raise CheckError(word, "E0103", f"{what} takes {size} bytes, and {limit} is the most " + (
            "a type can have" if stored else f"on the stack: {advice}"))


def root(types, place) -> Local | None:
    """The variable that a place is, or is a part of. None for a part of an object, and for a new value."""
    while isinstance(place, Core) and place.feature.annotation("lvalue") is not None:
        place = place.values[0] if len(place.values) == 1 and isinstance(place.values[0], Local) else projected(
            types, place)
    return place if isinstance(place, Local) else None


def length(types, name: str) -> int:
    """How many elements the values of a type with a length have."""
    return int(types[name].arguments[types.generic[types[name].instance_of].layout[0]])


def packed(types, name: str) -> list[tuple[str, str, int]]:
    """What a value has in it: the type of each field, its name, and how many bytes the ones before it have. All
    elements of an array are one field."""
    owner = types[name]
    fields = owner.layout_fields if isinstance(owner, UserType) else [
        ("", each) for each in releases.inside(owner) if not each.isdecimal()]  # one is the length of an array
    return [(each["type"], each["name"], each["offset"])
            for each in aggregate_layout(types, fields, packed=True)["by_name"].values()]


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
    """What a static field that a program can assign to needs of its type. None if a target has no such fields."""
    kinds = {p.kind for f in language.features if "TypeName" in f.declares for p in f.parameters if p.takes == "code"}
    return next((category for each in language.features if each.kind in kinds and "Variable" in each.declares
                 for category in each.generics.values() if category and (
                     target is None or not all(emit.partial for emit in target.emits.get(each.name, ())))), None)


def check_static(type: UserType, word: Word, name: str) -> None:
    """A static field is one value for the whole program, so its class has no type parameters (`E0118`)."""
    if type.shape["generics"]:
        raise CheckError(word, "E0118", f"'{name}' is one value for the whole program, and '{type.word}' has type "
                                        f"parameters: put it in a type without them")


def static_field(types, node: Core) -> Static | None:
    """The static field that a node names on its type."""
    parameters = node.feature.parameters
    owner = next((types.get(node.types.get(each.of)) for each in parameters if each.takes == "TypeName"), None)
    name = isinstance(owner, UserType) and next((value.text for each, value in zip(parameters, node.values)
                                                 if each.takes == "Field" and isinstance(value, Word)), "")
    if not name or name not in owner.static_fields:
        return None
    type, _, constant = owner.static_fields[name]
    return Static(owner, name, type, constant,
                  not constant and static_init_cat(types.language) not in types[type].categories)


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
        if named.constant or named.made or checker.types[named.type].reference_counted:
            raise CheckError(target.word, "E0108", f"'{named.name}' is " + (
                "a constant, so it can't be assigned" if named.constant else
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
    if function.get("mutating") and (index := receiver(core)) is not None:
        if isinstance(place := core.values[index], Local):
            _check_local_mut(checker, place, word, "mutated")
        else:
            check_assignable(checker, core.feature, place, True)


def is_mutating(core: Core) -> bool:
    """Whether `core` is a mutating member definition or a call to a mutating member."""
    if "Function" in core.feature.declares:
        return any(p.has("self") and isinstance(v, Local) and v.by_ref
                   for p, v in zip(core.feature.parameters, core.values or ()))
    return core.values is not None and bool(releases.called(core).get("mutating"))


def is_mut_receiver(core: Core, param) -> bool:
    """Whether `param` is the receiver slot of a mutating member call or setter."""
    return is_mutating(core) and (index := receiver(core)) is not None and param is core.feature.parameters[index]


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
            **shape_extras(type_raw, visible, generic, own, full_fn),
            **({"private_rc": priv_rc} if priv_rc else {}), **({"native": True} if native else {}),
            **({"consts": consts} if consts else {}), **({"fixed": fixed} if fixed else {}),
            **({"asked": asked} if (asked := [name for name in type_raw.get("asked", ()) if name in fixed]) else {}),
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


def mutated_locals(types, node, every) -> set[Local]:
    """Every non-module `Local` mutated directly, through a value projection, or via a `@mut` call."""
    out: set[Local | None] = set()
    for n in every(node):
        for p, v in zip(n.feature.parameters, n.values):
            if p.has("lvalue") or is_mut_receiver(n, p) and "Function" not in n.feature.declares:
                out.add(root(types, v))
    return {each for each in out if each is not None and each.module is None}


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
    return (aggregate_layout(writer.types, ot.layout_fields, ot.align) if ot and not ot.heap and ot.shape is not None
            else writer.struct_info)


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
        info = aggregate_layout(writer.types, owner.layout_fields, owner.align)
        return (_pad(writer, core, info["tail_pad"], "padType" if name == "tailPad" else "padDeclType")
                if name in ("tailPad", "tailPadDecl") else str(info["align" if name == "align" else "size"]))
    if (fm := _decl_field(writer, core)) is not None:
        return str(fm[FIELD_KEYS[name]])
    if name in ("fieldIndex", "paddedIndex"):
        fp = next((i for i, p in enumerate(core.feature.parameters) if p.takes == "Field" and p.has("memberOf")), None)
        ri = (core.feature.by_name.get(str(core.feature.parameters[fp].annotation("memberOf").values[0]))
              if fp is not None and isinstance(core.values[fp], Word) else None)
        rt = writer.types.get(core.values[ri].type) if ri is not None and isinstance(core.values[ri], Core) else None
        fm = (aggregate_layout(writer.types, rt.layout_fields, rt.align)["by_name"].get(core.values[fp].text)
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
