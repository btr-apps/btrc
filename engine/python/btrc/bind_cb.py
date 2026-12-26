"""Declarative C/realtime/block callbacks, Objective-C delegates/subclasses, and COM sinks.

All generated safe `.btrc` source is rendered exclusively from `@surface` templates in
`spec/language/bindings.btrd`.
"""

import re
from dataclasses import replace
from functools import partial

from . import bind_handles as bhand
from .bind_com import method_rules
from .bind_params import is_id, norm_c_abi, resolve_params, resolve_scalar_result
from .bind_shared import check_bind, dispatch_params, hlp_name, takes_context, zero_literal
from .bind_resources import with_resources
from .bind_rules import (checked, enum_scalar, format_c_abi, function_named, pascal_handle, resolve_alias,
                         ret_ownership)
from .bind_values import emit_value, tag_aliases, register_values
from .conventions import BindingError, ClassifiedModule, Convention, RawFunc, RawParam, RawTypeRef, RawUnit, Surface

SINK_ABOVE = ("sinkParent", "sinkFirst", "sinkOverride", "sinkRealtime")  # the parts of a class that extends another
CLOSED_VAL_RE = re.compile(r"\A(?:-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|0x[0-9A-Fa-f]+|)\Z")


def parse_guid_bytes(uuid: str) -> str:
    """The 16 bytes of a COM GUID, whose first three numbers are little-endian."""
    raw = bytes.fromhex(uuid.replace("-", ""))
    return ", ".join(map(str, (*raw[3::-1], *raw[5:3:-1], *raw[7:5:-1], *raw[8:])))


def _compile_pat(pat: str, name: str) -> None:
    try:
        re.compile(pat)
    except re.error as err:
        raise BindingError(f"invalid handle-pattern on '{name}': {err}") from None


def prepare_convention(conv: Convention, entry: dict, surf: Surface, unit: RawUnit) -> Convention:
    """Augments `conv` with synthetic handle rules for structs, arrays, delegates, and COM sinks, and with what the
    entry says of C types: its resources, which of their values are errors, and what never reports one."""
    extra_handles = []
    structs = entry.get("structs", ())
    ptr_t, c_vp = surf.part("module", "rawPtr"), surf.part("cb", "cVoidPtr")
    t_b, f_b = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")
    for name, ct, lent in [(each["name"], each["c-type"], "lent" in each) for each in structs if not each.get("value")]:
        keyword, tag = bhand.tag_of(conv, ct)
        base = {"name": name, "ownership": "borrowed" if lent else "allocated", "rawType": ptr_t, "noAggregate": f_b,
                "cType": f"{ct} *", "unify": t_b, "_synthetic": t_b, **dict.fromkeys(("nullable", "_lent") * lent, t_b)}
        names, c_tag = tag_aliases(tag, conv, unit) if keyword == "*" else ([tag], None)
        for alt, tag_kw in [("|".join(map(re.escape, names)), keyword),
                            *([(re.escape(c_tag[1]), c_tag[0])] if c_tag else [])]:
            extra_handles.append({**base, "pattern": bhand.pointer_to(conv, alt), "keyword": tag_kw})
    bhand.prepare_handle_arrays(conv, entry, surf, extra_handles, _compile_pat)
    for it in (x for k in ("delegates", "com-sinks") for x in entry.get(k, ())):
        kinds = [re.escape(each) for each in it.get("protocols", ()) if conv.reader == "java"]
        # In Java it's the class for its interfaces. Else, without a pattern, it's no type's: an override can name it.
        pat = it.get("handle-pattern", f"^L(?:{'|'.join(kinds)});$" if kinds else "(?!)")
        _compile_pat(pat, it["name"])
        extra_handles.append({"pattern": pat, "name": it["name"], "ownership": "allocated", "rawType": ptr_t,
                              "cType": norm_c_abi(it.get("handle-c-type", c_vp), "handle-c-type"),
                              "unify": t_b, "_synthetic": t_b, "_sink": t_b})
    handles = with_resources(conv, entry, unit, surf) if entry.get("resources") else conv.handles
    rules = [{"kind": "status", "types": each, **checked(check), "own": t_b}
             for each, check in entry.get("errors", {}).items()]
    rules += method_rules(entry)
    if "infallible" in entry:
        rules.append({"kind": "infallible", "symbols": ",".join(entry["infallible"])})
    return replace(conv, type_maps=register_values(conv, structs, unit), handles=[*extra_handles, *handles],
                   rules=[*rules, *conv.rules])


def _objc_encoding(surf: Surface, what: str, result: str, params: list[dict]) -> str:
    """The types of a method as Objective-C's runtime writes them. It gets its object and its selector first."""
    codes = dict(each.split(":", 1) for each in surf.part("cb", "objcEnc").split(","))
    check_bind(any(kind not in codes for kind in (result, *(p.get("raw_type", p["type"]) for p in params))),
               f"{what} has a structure by its value, so it needs an 'encoding'")
    pointer = codes[surf.part("module", "rawPtr")]
    return f"{codes.get(result, pointer)}@:" + "".join(
        codes.get(p["type"]) or codes.get(p["c_type"]) or pointer for p in params)


def _effects(surf: Surface, kind: str, spec: dict) -> tuple[str, dict[str, str]]:
    """What a closure promises, and how its class says which thread C calls it on, and whether its end waits."""
    said = spec.get("thread", "")
    check_bind(bool(said) == bool(spec.get("realtime")), f"{kind} '{spec['name']}' {surf.main('thread')}")
    waits, own = surf.part("cbEnd", said or "realtime"), surf.part("cbThread", said or "realtime")
    return surf.part("thread", said or "realtime"), {
        "waits": waits, "thread": own, "wait_flag": surf.part("wrapper", "trueBool" if waits else "zeroBool")}


def _norm_closed(val, is_void: bool, surf: Surface) -> str:
    text = "" if is_void else str(val).strip() or surf.part("wrapper", "zeroInt")
    check_bind(text not in (surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool"))
               and not CLOSED_VAL_RE.match(text), f"unsafe closed-value literal '{text}'")
    return text


def _from_raw_func(fn: RawFunc, conv: Convention, surf: Surface, unit: RawUnit, allow_ctx: bool, what: str,
                   gives: bool) -> tuple[str, str, list[dict]]:
    """What a manifest can say of a function that a header has: its result in C and in btrc, if it isn't an object that
    the manifest `gives` a class, and its parameters."""
    check_bind(fn.variadic or (not allow_ctx and fn.is_static),
               f"{what}: variadic or non-instance callable is not bindable")
    params, pointer = [], surf.part("cb", "cVoidPtr")

    def plain(ref: RawTypeRef) -> RawTypeRef:
        return resolve_alias(ref, unit, conv, lambda *_: False, surf)

    def number(found: RawTypeRef, place: str) -> tuple[str, str]:
        if whole := enum_scalar(found, conv, unit):
            return format_c_abi(found.raw, found.c_tag, ""), whole
        named = format_c_abi(found.raw, found.c_tag, "")
        known = conv.type_maps.get(named)
        check_bind(found.pointers > 0 or known is None, f"{what}: unbindable {place}")
        return known.get("c", named), known["to"]

    for at, p in enumerate(fn.params):
        name = p.name or f"arg{at}"
        ref = plain(p.type)
        if allow_ctx and ref.raw == pointer and not ref.is_const:
            allow_ctx = False
            params.append({"name": name, "c-type": pointer, "role": "context"})
        elif ref.pointers == 1 and ref.fn_ptr is None:  # C lends what it passes by its address
            view = next((h["name"] for h in conv.handles if "_lent" in h and re.match(h["pattern"], ref.raw)), "")
            memory = surf.part("cb", "readViewName" if ref.is_const else "writeViewName")
            params.append({"name": name, "c-type": format_c_abi(ref.raw, ref.c_tag, conv.first_token("const_tok")),
                           **({"role": "handle", "handle": view} if view else {"role": "view", "view": memory})})
        elif conv.reader == "java" and ref.raw not in conv.type_maps:
            named = next((h["name"] for h in conv.handles if "name" in h and re.match(h["pattern"], ref.raw)), "")
            params.append({"name": name, "c-type": pointer, "role": "handle",
                           "handle": named or pascal_handle(ref.raw, "")})
        else:
            c_type, kind = number(ref, f"parameter '{name}' ({p.type.raw})")
            params.append({"name": name, "c-type": c_type, "type": kind})
    return *(("", "") if gives else number(plain(fn.result), f"result type '{fn.result.raw}'")), params


def _given(surf: Surface, conv: Convention, mat_h, said: str, what: str, lends: str, fn: RawFunc) -> str:
    """What gives an object of the class `said`, which a closure gives to C, an owner for its caller. `lends` takes
    that away again later, if the name of the method or its header doesn't say that the caller does."""
    made = mat_h(said)
    check_bind(made is None or not lends or not made.is_ptr or made.is_synthetic or made.ownership == "unique",
               f"{what} can't give an object of '{said}': only Objective-C gets one, and 'resources' has to count it")
    keeps = [made.retain] * bool(made.retain)
    if keeps and ret_ownership(fn, made, {}, conv) == "borrowed":
        keeps.append(lends)
        made.lends = lends
    return "".join(surf.part("wrapper", "retainInd").format(retain_fn=hlp_name(each), expr="given_raw")
                   for each in keeps)


def _called(surf: Surface, conv: Convention, unit: RawUnit, used_views: set[str], mat_h, lends: str, what: str,
            said: dict, known: RawFunc | None, name: str, effects: str, holder: str, callee: str, first: dict[str, str],
            decl: str = "trampDecl", has_ctx: bool = False) -> tuple[str, list[str], str, list[dict]]:
    """The function that C calls, and the one that it calls to give a closure its arguments: the closure's type, both
    functions, their result, and the parameters. The types are those that the manifest has `said`, or
    those of `known` in the header. The closure is `callee`, in an object of the class `holder` if there are several.
    `first` has the names of what C gives before the parameters."""
    cp, raw_void = lambda k: surf.part("cb", k), surf.part("module", "rawVoid")
    c_result, result, params = said.get("c-result", ""), said.get("result", ""), said.get("params", ())
    form, _, held = result.partition(":")
    gives = bool(held) and form in ("handle", "nullable_handle")
    if known is not None:
        c_type, btrc_type, params = _from_raw_func(known, conv, surf, unit, has_ctx, what, gives)
        c_result, result = c_result or c_type, result or btrc_type
    if gives:
        keep = _given(surf, conv, mat_h, held, what, lends * bool(first), known or RawFunc(
            said.get("selector", ""), RawTypeRef("", ""), [], kind="objc_msg"))
        c_result, result = c_result or conv.first_token("objc_id"), surf.part("module", "rawPtr")
    else:
        c_result, result = resolve_scalar_result(c_result, result, conv, surf, f"{what} result")
    is_struct = "value" in conv.type_maps.get(c_result, {})
    check_bind(is_struct and "cbComSelf" in first, f"{what}: COM gets no structure by its value")
    own = callee.partition(".")[0]
    params = resolve_params(params, conv, surf, what if has_ctx else "", {own, *first.values()},
                            used_views, bool(said.get("realtime")), mat_h)
    closed = _norm_closed(said.get("closed-value", ""), result == raw_void, surf)
    check_bind((gives or is_struct) and closed != surf.part("wrapper", "zeroInt"),
               f"{what}: a closed one gives no object, and a structure of zeros")
    is_zero = closed == surf.part("wrapper", "zeroInt") and result not in surf.floats
    empty = cp("valueZero").format(type=result) if is_struct else zero_literal(surf, result) if is_zero else closed
    types, more, wraps, args = dispatch_params(surf, [p for p in params if p["role"] != "context"], empty)
    fn_type = cp("fnType").format(effects=effects, params=", ".join(types), ret=result if not gives else held
                                  if form == "handle" else surf.part("module", "optType").format(inner=held))
    c_params = [cp(kind).format(name=each) for kind, each in first.items()] + [
        cp("cbCtx" if p["role"] == "context" else "cbJavaObject" if conv.reader == "java" and p["role"] == "handle"
           else "cbParam").format(
            c_type=p["c_type"], raw_type=p.get("raw_type", p["type"]), name=p["name"]) for p in params]
    return fn_type, [
        cp("dispObject" if gives else "dispFn").format(
            attrs=effects, raw_result=result, name=f"_disp_{name}", ctx_type=holder or fn_type, ctx_name=own,
            extra_params=more, pre=wraps, callee=callee, args=args, type=held, keep=keep if gives else "",
            ret_pfx="" if result == raw_void else cp("dispRetPfx")),
        cp(decl).format(c_result=c_result, fallback=closed, dispatch=f"_disp_{name}", raw_result=result,
                        name=f"_tramp_{name}", params=", ".join(c_params)),
    ], c_result if gives else result, params


def _emit_callback(surf: Surface, cb: dict, unit: RawUnit, called) -> list[str]:
    name, mode, realtime = cb["name"], cb.get("mode", "c"), bool(cb.get("realtime"))
    what, no_ctx, is_block, known = f"callback '{name}'", bool(cb.get("contextless")), mode == "objcBlock", None
    check_bind(no_ctx and (mode != "c" or realtime),
               f"{what} has invalid mode, realtime, contextless or calls setting")
    if said := cb.get("sig-type", ""):
        check_bind("params" in cb, f"{what} cannot specify both 'sig-type' and 'params'")
        known = function_named(said, unit)
        check_bind(known is None, f"{what} sig-type '{said}' not found as function pointer")
    effects, waits = _effects(surf, "callback", cb)
    fn_type, blocks, *_ = called(
        what, cb, known, name, effects, "", "cb_handler", {"cbBlockCtx": "blk_ctx"} if is_block
        else {}, "staticTrampDecl" if no_ctx else "trampDecl", takes_context(cb))
    return [*blocks, surf.part("cb", "blkClass" if is_block else "cbStaticClass" if no_ctx else "cbClass").format(
        name=name, fn_type=fn_type, tramp=f"_tramp_{name}", **waits)]


def _emit_sink(surf: Surface, kind: str, spec: dict, rules: list[dict], unit: RawUnit, called,
               class_above) -> list[str]:
    """The class for objects of another language or of COM whose methods are closures of the program. What the names of
    a delegate can be stands in the convention. Its objects are also some of the module's class for the superclass."""
    cp, name, rule = lambda k: surf.part("cb", k), spec["name"], next(iter(rules), {}) if kind == "delegate" else {}
    (effects, waits), holder, factory = _effects(surf, kind, spec), f"_Hold_{name}", f"_mk_{name}"
    own_cp = lambda k: cp(rule.get("family", "com") + k)
    check_bind(kind == "delegate" and not rule, f"delegate '{name}': the convention has no classes for delegates")

    def fits(what: str, *texts: str) -> None:
        for text in texts:
            check_bind(kind == "delegate" and not re.fullmatch(rule.get(what, ""), text, re.ASCII),
                       f"delegate '{name}' can't have the {what} '{text}'")

    parent, protocols = spec.get("super", own_cp("Root")), list(spec.get("protocols", ()))
    cls_name = spec.get("objc-name", rule.get("own", "").format(name=name))
    fits("type", cls_name, parent, *protocols)
    own_type = f"L{parent};" if "made-by" in spec else ""  # the system's objects tell their methods which one it is
    first = dict(each.split(":") for each in own_cp("First").split(","))
    fields, blocks, methods = {}, [], ""
    for at, method in enumerate(spec.get("methods", ())):
        own, selector, known, code = method.get("name", f"m{at}"), method.get("selector", ""), None, ""
        what = f"{kind} '{name}.{own}'"
        check_bind(not is_id(own) or own in surf.names or own in fields or own == "cb_hold",
                   f"{kind} '{name}' has invalid or duplicate entry '{own}'")
        fits("selector", selector)
        if rule and "params" not in method:
            known = next(filter(None, (unit.message(f"-{each}.{selector}") for each in (*protocols, parent))), None)
            check_bind(known is None, f"delegate '{name}' selector '{selector}' not found in headers")
            code = known.jni_sig
            known = replace(known, params=[RawParam("own_object", RawTypeRef(own_type, "")), *known.params]
                            ) if own_type else known
        fields[own], made, result, params = called(what, method, known, f"{name}_{own}", effects, holder,
                                                   f"cb_hold.{own}", first)
        blocks += made
        if rule:
            code = code or method.get("encoding", "") or _objc_encoding(surf, what, result, params)
            fits("encoding", code)
        methods += ", " + own_cp("Method").format(selector=selector, encoding=code, how=method.get("super", ""),
                                                  tramp=f"_tramp_{name}_{own}")
    params = ", ".join(f"{fn_type} {own}" for own, fn_type in fields.items())
    blocks.insert(0, cp("holdClass").format(
        name=holder, params=params, assigns="\n".join(cp("holdAssign").format(name=own) for own in fields),
        fields="\n".join(cp("holdField").format(type=fn_type, name=own) for own, fn_type in fields.items())))
    above = class_above(parent) if rule and not own_type else None
    return [*blocks, own_cp("Decl").format(
        cls_name=cls_name, super_name=parent, factory=factory, methods=methods, own=own_type,
        made_by=spec.get("made-by", ""),
        protos="".join(f", {own_cp('Proto').format(name=each)}" for each in protocols),
        iids=", ".join(own_cp("Iid").format(bytes=parse_guid_bytes(each)) for each in spec.get("iids", ()))),
        cp("sinkClass").format(
            **{key: cp(key).format(parent=above.name) if above else "" for key in SINK_ABOVE}, name=name, params=params,
            holder=holder, args=", ".join(fields), **waits, factory=factory, release=own_cp("Release"))]


def emit_extras(surf: Surface, conv: Convention, entry: dict, mod: ClassifiedModule, unit: RawUnit) -> list[str]:
    """Emits safe btrc blocks for structs, callbacks, delegates, and COM."""
    blocks, handle_meta = [], bhand.build_handle_meta(entry, mod, surf, conv)
    used_top = ({f.safe_name for f in mod.functions} | {c.name for c in mod.consts}
                | {e[0] for e in mod.enums} | {h.name for h in mod.handles.values() if not h.is_synthetic})
    mat_h = lambda hn: bhand.materialize_conv_handle(hn, conv, mod, surf, handle_meta, unit, used_top)
    rules = conv.rules_of("delegate")
    lends = next((each["lends"] for each in rules if "lends" in each), "")
    called = partial(_called, surf, conv, unit, mod.used_views, mat_h, lends)
    class_above = partial(bhand.class_above, conv, mod, unit, surf, mat_h)
    structs = entry.get("structs", ())
    values = {each["name"] for each in structs if each.get("value")}
    for each in structs:
        check_bind(each["name"] in surf.names or each["name"] in used_top, f"'{each['name']}' is a structure of the "
                   "header, and another thing in the module: 'of' gives it a name of its own")
        used_top.add(each["name"])
        if each.get("value"):  # bind_structs and bind_views write the others
            blocks += emit_value(surf, each, values)
    for key in ("callbacks", "handle-arrays", "delegates", "com-sinks"):
        for it in entry.get(key, ()):
            if key == "handle-arrays":
                blocks += bhand.emit_handle_array(surf, it, mat_h, used_top)
            else:
                kind = key.removesuffix("s")
                check_bind(it["name"] in surf.names or it["name"] in used_top,
                           f"{kind} '{it['name']}' collides with reserved or existing symbol")
                used_top.add(it["name"])
                blocks += (_emit_callback(surf, it, unit, called) if key == "callbacks"
                           else _emit_sink(surf, kind, it, rules, unit, called, class_above))
    rv, wv = surf.part("cb", "readViewName"), surf.part("cb", "writeViewName")
    for vn in (rv, wv):
        check_bind(vn in used_top and bool(mod.used_views & {vn, wv}),
                   f"built-in view '{vn}' collides with existing symbol")
    return blocks
