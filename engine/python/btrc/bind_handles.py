"""Convention handle metadata, on-demand materialization, pattern matching, and handle-arrays."""

import re

from . import bind_params as bparams, bind_shared as bshare, bind_rules as br
from .bind_shared import check_bind
from .conventions import ClassifiedModule, Convention, HandleSpec, RawUnit, Surface

BAD_TAG_KINDS = frozenset({"choice_set", "union_agg", "callable_sig"})


def tag_of(conv: Convention, c_type: str) -> tuple[str, str]:
    """The keyword before the name of a C type, or `*` for a name that has none, and the name."""
    keyword = next((each for each in map(conv.first_token, ("struct_kw", "union_kw"))
                    if each and c_type.startswith(f"{each} ")), "")
    return keyword or "*", c_type.removeprefix(keyword).strip()


def pointer_to(conv: Convention, pattern: str) -> str:
    """The pattern of a pointer to a type that `pattern` matches, const or not."""
    return f"^(?:{re.escape(conv.first_token('const_tok'))}\\s+)?(?:{pattern})\\s*\\*$"


def prepare_handle_arrays(conv: Convention, entry: dict, surf: Surface, extra_handles: list[dict],
                          compile_pat) -> None:
    """Adds the rules for the classes of `handle-arrays`: each is for a pointer to its elements, and for the types that
    its `handle-pattern` matches."""
    yes, no, const = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool"), conv.first_token("const_tok")
    known = {each["name"]: each["cType"] for each in reversed([*extra_handles, *conv.handles])
             if each.get("name") and each.get("cType")}
    for ha in entry.get("handle-arrays", ()):
        name, pattern = ha["name"], ha.get("handle-pattern", "")
        element = ha.get("c-type") or known.get(ha["handle"], "")
        check_bind(not element and not pattern, f"handle-array '{name}' requires 'c-type' or 'handle-pattern'")
        rule = {"name": name, "ownership": "allocated", "rawType": surf.part("module", "rawPtr"), "noAggregate": no,
                "unify": yes, "_synthetic": yes, "keyword": "*", "cType": surf.part("cb", "cVoidPtr")}
        if element:
            element = bparams.norm_c_abi(element, "handle-array c-type")
            stars, base_const, _, top_const = bshare.c_ptr_info(element, const)
            check_bind(top_const or base_const and not stars,
                       f"handle-array '{name}' c-type '{element}' cannot be top-level const")
            (tag, of), deep = tag_of(conv, element), element.endswith("*")
            of = f"{re.escape(of[:-1].rstrip())}\\s*\\*(?:\\s+{re.escape(const)})?" if deep else re.escape(of)
            rule["cType"] = f"{element}*" if deep else f"{element} *"
            extra_handles.append({**rule, "pattern": pointer_to(conv, of), "keyword": tag})
        if pattern:
            compile_pat(pattern, name)
            extra_handles.append({**rule, "pattern": pattern, "cType": bparams.norm_c_abi(
                ha.get("handle-c-type", rule["cType"]), "handle-c-type")})


def build_handle_meta(entry: dict, mod: ClassifiedModule, surf: Surface, conv: Convention) -> dict[str, HandleSpec]:
    """The classes that a declaration can name: the module's, and those of the entry's structs, arrays and sinks."""
    raw_ptr = surf.part("module", "rawPtr")
    meta = dict(mod.handles)
    can_set = lambda nm: nm not in mod.handles or mod.handles[nm].is_synthetic
    for name, c_type, lent in [(each["name"], each["c-type"], "lent" in each) for each in entry.get("structs", ())
                               if not each.get("value")]:
        if can_set(name):
            meta[name] = HandleSpec(name, "borrowed" if lent else "allocated", raw_ptr, f"{c_type} *", lent=lent)
    own = {each["name"]: each for key in ("handle-arrays", "delegates", "com-sinks") for each in entry.get(key, ())}
    for rule in conv.handles:
        if "_synthetic" in rule and (name := rule["name"]) in own and can_set(name):
            c_type = bparams.norm_c_abi(own[name].get("handle-c-type", rule["cType"]), "handle-c-type")
            meta[name] = HandleSpec(name, "allocated", raw_ptr, c_type, closes="_sink" in rule)
    return meta


def make_handle_spec(hname: str, spec: dict[str, str], raw: str, c_tag: str, conv: Convention, unit: RawUnit,
                     surf: Surface, used_views: set[str]) -> HandleSpec:
    """The class that a rule has for the C type `raw`, a tag's with `c_tag` as its keyword."""
    const = conv.first_token("const_tok")
    sig = ("", "", hname) if spec.get("unify", "").startswith("t") else (
        br.norm_handle_key(raw, const), c_tag, spec["pattern"])
    raw_ptr = surf.part("module", "rawPtr")
    raw_t, mem = spec.get("rawType", raw_ptr), spec.get("memory", "")
    if mem:
        check_bind(raw_t != raw_ptr, f"handle '{hname}' memory = '{mem}' requires pointer rawType")
        used_views.add(surf.part("cb", "readViewName" if mem == "readOnly" else "writeViewName"))
    ut = unit.types.get(raw) or unit.types.get(hname)
    closes, closeable = spec.get("closes", ""), spec.get("closeable", "") or "t" * bool(ut and ut.closeable)
    elem = br.pascal_handle(raw[1:], "") if "holds" in spec and "elem" not in spec else ""
    said = {"name": hname, "elem": spec.get("elem", elem), "java": raw[2:-1], "kind": raw[1:],
            "send": surf.part("handle", "sendMark") * spec.get("send", "").startswith("t"),
            "zero": bshare.zero_literal(surf, spec.get("elem", ""))}
    parts = ("elements", spec["holds"]) if "holds" in spec else ()
    holds = tuple(surf.part("handle", each).format(**said) for each in parts)
    return HandleSpec(hname, spec["ownership"], raw_t, spec.get("cType", br.format_c_abi(raw, c_tag, const)),
                      retain=spec.get("retain", ""), release=spec.get("release", ""), closes=closes.startswith("t"),
                      closer=spec.get("closer", "") * (closes or closeable).startswith("t"),
                      nullable=spec.get("nullable", "").startswith("t"), explicit_c_type="cType" in spec,
                      out_retain=spec.get("outRetain", "").startswith("t"), abi_type=spec.get("abiType", ""),
                      memory=mem, sig=sig, is_synthetic="_synthetic" in spec, is_ptr=raw_t == raw_ptr,
                      send=spec.get("send", "").startswith("t"), module=spec.get("module", ""), lent="_lent" in spec,
                      holds=holds, element=elem)


def spec_ok(spec: dict[str, str], raw: str, c_tag: str, conv: Convention, unit: RawUnit, surf: Surface) -> bool:
    """Whether a type that the pattern of a handle's rule matches is one that the rule means."""
    raw_ptr, raw_void = surf.part("module", "rawPtr"), surf.part("module", "rawVoid")
    rtag = spec.get("keyword", "")
    if rtag:
        return c_tag != conv.first_token("enum_kw") and (rtag == "*" or c_tag == rtag)
    return not br.is_non_handle_type(raw, c_tag, unit, conv, spec.get("rawType", raw_ptr), raw_ptr, raw_void,
                                     spec.get("noAggregate", "").startswith("t"),
                                     bool(spec.get("abiType") or "_synthetic" in spec),
                                     spec.get("noTag", "").startswith("t"))


def rule_of(conv: Convention, unit: RawUnit, surf: Surface, raw: str, tag: str = "") -> dict[str, str]:
    """The first rule with a class for the C type `raw`, or an empty one."""
    return next((h for h in conv.handles if not h.get("catchAll") and re.match(h["pattern"], raw)
                 and spec_ok(h, raw, tag, conv, unit, surf)), {})


def declared_handle(hname: str, conv: Convention, unit: RawUnit, surf: Surface,
                    used_views: set[str]) -> HandleSpec | None:
    """The class `hname` as the conventions declare it, for the first type of the headers that it can hold. A rule says
    its name, or makes it from the name of the type."""
    if not bparams.is_id(hname):
        return None
    struct, any_c = conv.first_token("struct_kw"), surf.part("cb", "cVoidPtr")

    def first(spec: dict[str, str], types: list[tuple[str, str]]) -> HandleSpec | None:
        fits = re.compile(spec["pattern"]).match
        return next((make_handle_spec(hname, spec, raw, c_tag, conv, unit, surf, used_views) for raw, c_tag in types
                     if fits(raw) and spec_ok(spec, raw, c_tag, conv, unit, surf)), None)

    for spec in conv.handles:
        if spec.get("name") == hname and ("_synthetic" not in spec or "_sink" in spec or "keyword" in spec):
            if found := first(spec, [
                    *((each, "") for name in sorted(unit.types) for each in (f"{name} *", name)),
                    *((f"{name} *", struct) for name, known in sorted(unit.tags.items())
                      if known.kind not in BAD_TAG_KINDS)]):
                return found
            if (c_type := spec.get("cType", "")) == any_c or c_type and spec_ok(spec, c_type, "", conv, unit, surf):
                return make_handle_spec(hname, spec, c_type, "", conv, unit, surf, used_views)
    is_type = conv.reader != "c" or hname in unit.types
    for spec in conv.handles if is_type or hname in unit.tags else ():
        if not spec.get("name") and not spec.get("catchAll", "").startswith("t"):
            if found := first(spec, [(each, "" if is_type else struct) for each in (
                    unit.types if conv.reader == "java" else (f"{hname} *", hname))
                                     if br.pascal_handle(each, spec.get("strip", "")) == hname]):
                return found
    return None


def materialize_conv_handle(hname: str, conv: Convention, mod: ClassifiedModule, surf: Surface,
                            handle_meta: dict[str, HandleSpec], unit: RawUnit,
                            used_top: set[str]) -> HandleSpec | None:
    """The class that a struct, a closure or an array names. The module gets it if it's one of the conventions."""
    if hname not in handle_meta and (h := declared_handle(hname, conv, unit, surf, mod.used_views)) is not None:
        check_bind(hname in surf.names or hname in used_top,
                   f"handle '{hname}' collides with reserved or existing symbol")
        br.check_helper_headers([h], conv, unit)
        used_top.add(hname)
        mod.handles[hname] = handle_meta[hname] = h
        if h.element:
            materialize_conv_handle(h.element, conv, mod, surf, handle_meta, unit, used_top)
    return handle_meta.get(hname)


def class_above(conv: Convention, mod: ClassifiedModule, unit: RawUnit, surf: Surface, mat_h,
                name: str) -> HandleSpec | None:
    """The class of the module for objects of `name`, a class of Objective-C that the manifest extends, or else for
    those of the nearest one that `name` extends. The new class is one of it, unless other threads use its objects or
    the program has to end each itself."""
    for raw in (f"{each} *" for each in unit.family(name)):
        rule = rule_of(conv, unit, surf, raw)
        held = mat_h(rule["name"]) if "name" in rule else mod.handles.get(br.pascal_handle(raw, rule.get("strip", "")))
        if held is not None:
            other = held.is_synthetic or held.send or held.closes or held.ownership == "unique" or not held.is_ptr
            return None if other else held
    return None


def materialize_in_classifier(cls, hname: str) -> HandleSpec | None:
    """The class that an override names, as `[nullable_]out_handle:<H>` does."""
    if hname not in cls.handles and hname not in cls.reserved and (
            h := declared_handle(hname, cls.conv, cls.unit, cls.surf, cls.used_views)) is not None:
        cls.handles[hname] = h
    return cls.handles.get(hname)


def emit_handle_array(surf: Surface, ha: dict, mat_h, used_top: set[str]) -> list[str]:
    """Emits a safe typed native handle array class (`[[native.bindings.handle-arrays]]`)."""
    cp, raw_void = lambda k: surf.part("cb", k), surf.part("module", "rawVoid")
    name, hname = ha["name"], ha["handle"]
    check_bind(name == hname or name in surf.names or name in used_top,
               f"handle-array '{name}' collides with element handle, reserved, or existing symbol")
    hm = mat_h(hname)
    check_bind(hm is None, f"handle-array '{name}' references unknown handle '{hname}'")
    used_top.add(name)
    ct = bparams.norm_c_abi(ha.get("c-type", "") or hm.c_type, "handle-array c-type")
    check_bind(not ct or ct == raw_void or (not hm.is_ptr and "*" in ct),
               f"handle-array '{name}' has incompatible c-type '{ct}' for '{hname}'")
    zero = bshare.zero_literal(surf, hm.raw_type)
    at_body = cp("harrAtPin")
    if hm.ownership == "borrowed" or (hm.ownership == "rc" and hm.retain):
        nc = cp("nullPointerCheck" if hm.is_ptr else "nullNumberCheck")
        ret = cp("handleArrayRetain").format(retain_fn=bshare.hlp_name(hm.retain)) if hm.ownership == "rc" else ""
        at_body = cp("harrAtRaw").format(raw_type=hm.raw_type, c_type=ct, null_cond=nc, retain=ret, handle=hname)
    numbers = {key: cp(key).format(c_type=ct) if ct == cp("cVoidPtr") else ""
               for key in ("harrNumber", "harrNumberAt", "harrNumberSet")}
    return [cp("harrClass").format(name=name, handle=hname, c_type=ct, raw_type=hm.raw_type, zero=zero,
                                   at_body=at_body, **numbers)]
