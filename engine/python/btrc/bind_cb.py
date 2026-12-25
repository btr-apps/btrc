"""Declarative C/realtime/block callbacks, Objective-C delegates/subclasses, and COM sinks.

All generated safe `.btrc` source is rendered exclusively from `@surface` templates in
`spec/language/bindings.btrd`, and named in the module's decision report.
"""

from __future__ import annotations

import re
from dataclasses import replace
from functools import partial

from . import bind_handles as bhand
from .bind_com import method_rules
from .bind_rec import emit_record, is_id, norm_c_abi, resolve_params, resolve_scalar_result
from .bind_report import check_bind, dispatch_params, takes_context, zero_literal
from .bind_resources import with_resources
from .bind_rules import checked, enum_scalar, format_c_abi, function_named, resolve_alias
from .bind_valrec import emit_value_record, order_records, rec_tag_aliases, register_value_records
from .conventions import (BindingError, ClassifiedModule, Convention, HandleSpec, RawFunc, RawTypeRef, RawUnit,
                          Surface)

OBJC_SEL_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_:]*\Z")
OBJC_ENC_RE = re.compile(r"\A[vBcCsSiIqQfd@:#^*?:\[\]0-9]+\Z")
CLOSED_VAL_RE = re.compile(r"\A(?:-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|0x[0-9A-Fa-f]+|)\Z")


def parse_guid_bytes(uuid: str) -> str:
    """The 16 bytes of a COM GUID, whose first three numbers are little-endian."""
    raw = bytes.fromhex(uuid.replace("-", ""))
    return ", ".join(map(str, (*raw[3::-1], *raw[5:3:-1], *raw[7:5:-1], *raw[8:])))


def _compile_pat(pat: str, name: str) -> None:
    try:
        re.compile(pat)
    except re.error as err:
        raise BindingError("E0144", f"invalid handle-pattern on '{name}': {err}") from None


def collect_views(entry: dict, surf: Surface) -> dict[str, str]:
    """The names of the declared views, each `ro` or `rw`."""
    views = {surf.part("cb", "readViewName"): "ro", surf.part("cb", "writeViewName"): "rw"}
    for rec in entry.get("records", ()):
        if rec.get("view") and not rec.get("by-value"):
            is_rw = any(f.get("kind", "scalar") in ("scalar", "view")
                        and not f.get("read-only", f.get("kind") == "view" and not f.get("write-only"))
                        for f in rec.get("fields", ()))
            views[f"{rec['name']}View"] = "rw" if is_rw else "ro"
    return views


def prepare_convention(conv: Convention, entry: dict, surf: Surface,
                       unit: RawUnit | None = None) -> tuple[Convention, set[str]]:
    """Augments `conv` with synthetic handle rules for declared records, arrays, delegates, and COM sinks, and with what
    the entry says of C types: its resources, which of their values are errors, and what never reports one."""
    extra_handles = []
    skip = set()
    tmaps, has_valrec = register_value_records(conv, entry, unit)
    ptr_t, c_vp = surf.part("module", "rawPtr"), surf.part("cb", "cVoidPtr")
    t_b, f_b = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")
    for rec in entry.get("records", ()):
        if rec.get("by-value"):
            continue
        name, ct = rec["name"], " ".join(rec["c-type"].split())
        skip.add(name)
        keyword, tag = bhand.tag_of(conv, ct)
        rel, alloc = rec.get("release", ""), bool(rec.get("alloc", not bool(rec.get("release", ""))))
        own = "unique" if rel else ("rec_alloc" if alloc else "borrowed")
        base = {"name": name, "ownership": own, "release": rel or rec.get("destroy", ""),
                "closes": t_b if rec.get("closes") else f_b, "rawType": ptr_t, "noAggregate": f_b,
                "unify": t_b, "_synthetic": t_b, **({"nullable": t_b, "_lent": t_b} if "lent" in rec else {})}
        if rec.get("array"):
            aname = f"{name}Array"
            skip.add(aname)
            if apat := rec.get("array-handle-pattern", ""):
                _compile_pat(apat, aname)
                ahc = norm_c_abi(rec.get("array-handle-c-type", f"{ct} *"), "array-handle-c-type")
                extra_handles.append({"pattern": apat, "name": aname, "ownership": "rec_alloc", "rawType": ptr_t,
                                      "cType": ahc, "noAggregate": f_b, "unify": t_b, "_synthetic": t_b})
        elif rec.get("array-handle-pattern") or rec.get("array-handle-c-type"):
            raise BindingError("E0144", f"record '{name}' array-handle-* requires array = true")
        names, c_tag = rec_tag_aliases(tag, conv, unit) if keyword == "*" else ([tag], None)
        pats = [("|".join(map(re.escape, names)), keyword)] + ([(re.escape(c_tag[1]), c_tag[0])] if c_tag else [])
        for alt, tag_kw in pats:
            extra_handles.append({**base, "pattern": bhand.pointer_to(conv, alt), "cType": f"{ct} *",
                                  "recTag": tag_kw})
        if pat := rec.get("handle-pattern", ""):
            _compile_pat(pat, name)
            hc = norm_c_abi(rec.get("handle-c-type", f"{ct} *"), "handle-c-type")
            extra_handles.append({**base, "pattern": pat, "cType": hc})
    bhand.prepare_handle_arrays(conv, entry, surf, extra_handles, skip, _compile_pat)
    for it in (x for k in ("delegates", "com-sinks") for x in entry.get(k, ())):
        skip.add(it["name"])
        pat = it.get("handle-pattern", "(?!)")  # without one it's no type's class, and an override can name it
        _compile_pat(pat, it["name"])
        extra_handles.append({"pattern": pat, "name": it["name"], "ownership": "rec_alloc", "rawType": ptr_t,
                              "cType": norm_c_abi(it.get("handle-c-type", c_vp), "handle-c-type"),
                              "unify": t_b, "_synthetic": t_b, "_sink": t_b})
    handles = with_resources(conv, entry, unit, surf) if entry.get("resources") else conv.handles
    rules = [{"kind": "status", "types": each, **checked(check), "own": t_b}
             for each, check in entry.get("errors", {}).items()]
    rules += method_rules(entry)
    if "infallible" in entry:
        rules.append({"kind": "infallible", "symbols": ",".join(entry["infallible"])})
    if not extra_handles and handles is conv.handles and not has_valrec and not skip and not rules:
        return conv, skip
    return replace(conv, type_maps=tmaps, handles=[*extra_handles, *handles], rules=[*rules, *conv.rules]), skip


def _objc_encoding(surf: Surface, result: str, params: list[dict]) -> str:
    """The types of a method as Objective-C's runtime writes them. It gets its object and its selector first."""
    codes = dict(each.split(":", 1) for each in surf.part("cb", "objcEnc").split(","))
    pointer = codes[surf.part("module", "rawPtr")]
    return f"{codes.get(result, pointer)}@:" + "".join(
        codes.get(p["type"]) or codes.get(p["c_type"]) or pointer for p in params)


def _effects(surf: Surface, kind: str, spec: dict) -> tuple[str, str]:
    """What a closure promises, and what its end says, by the thread that C calls it on."""
    said = spec.get("thread", "")
    check_bind(bool(said) == bool(spec.get("realtime")), f"{kind} '{spec['name']}' {surf.main('thread')}")
    return surf.part("thread", said or "realtime"), surf.part("cbEnd", said or "realtime")


def _norm_closed(val, is_void: bool, surf: Surface) -> str:
    text = "" if is_void else str(val).strip() or surf.part("wrapper", "zeroInt")
    check_bind(text not in (surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool"))
               and not CLOSED_VAL_RE.match(text), f"unsafe closed-value literal '{text}'")
    return text


def _from_raw_func(fn: RawFunc, conv: Convention, surf: Surface, unit: RawUnit, type_ranges: dict[str, tuple[int, int]],
                   allow_ctx: bool, what: str) -> tuple[str, str, list[dict]]:
    """What a manifest can say of a function that a header has: its result in C and in btrc, and its parameters."""
    check_bind(fn.variadic or (not allow_ctx and fn.is_static),
               f"{what}: variadic or non-instance callable is not bindable")
    params, pointer = [], surf.part("cb", "cVoidPtr")

    def plain(ref: RawTypeRef) -> RawTypeRef:
        return resolve_alias(ref, unit, conv, lambda *_: False, type_ranges, surf.part("module", "rawBool"))

    def number(ref: RawTypeRef, place: str) -> tuple[str, str]:
        found = plain(ref)
        if whole := enum_scalar(found, conv, unit):
            return format_c_abi(found.raw, found.c_tag, ""), whole
        known = conv.type_maps.get(found.raw)
        check_bind(found.pointers > 0 or bool(found.c_tag) or known is None or "valueRecord" in known,
                   f"{what}: unbindable {place}")
        return found.raw, known["to"]

    for at, p in enumerate(fn.params):
        name = p.name or f"arg{at}"
        ref = plain(p.type)
        if allow_ctx and ref.raw == pointer and not ref.is_const and "context" not in [
                each.get("role") for each in params]:
            params.append({"name": name, "c-type": pointer, "role": "context"})
        elif ref.pointers == 1 and ref.fn_ptr is None:  # C lends what it passes by its address
            view = next((h["name"] for h in conv.handles if "_lent" in h and re.match(h["pattern"], ref.raw)), "")
            memory = surf.part("cb", "readViewName" if ref.is_const else "writeViewName")
            params.append({"name": name, "c-type": format_c_abi(ref.raw, ref.c_tag, conv.first_token("const_tok")),
                           **({"role": "handle", "handle": view} if view else {"role": "view", "view": memory})})
        else:
            c_type, kind = number(p.type, f"parameter '{name}' ({p.type.raw})")
            params.append({"name": name, "c-type": c_type, "type": kind})
    return *number(fn.result, f"result type '{fn.result.raw}'"), params


def _called(surf: Surface, conv: Convention, unit: RawUnit, reserved: frozenset[str], scalar_types: frozenset[str],
            type_ranges: dict[str, tuple[int, int]], valid_views: dict[str, str], handle_meta: dict[str, HandleSpec],
            used_views: set[str], mat_h, what: str, said: dict, known: RawFunc | None, name: str, effects: str,
            holder: str, callee: str, first: dict[str, str], decl: str = "trampDecl",
            has_ctx: bool = False) -> tuple[str, list[str], dict[str, str], list[dict]]:
    """The function that C calls, and the one that it calls to give a closure its arguments: the closure's type, both
    functions, their result for the report, and the parameters. The types are those that the manifest has `said`, or
    those of `known` in the header. The closure is `callee`, in an object of the class `holder` if there are several.
    `first` has the names of what C gives before the parameters."""
    cp, raw_void = lambda k: surf.part("cb", k), surf.part("module", "rawVoid")
    c_result, result, params = said.get("c-result", ""), said.get("result", ""), said.get("params", ())
    if known is not None:
        c_type, btrc_type, params = _from_raw_func(known, conv, surf, unit, type_ranges, has_ctx, what)
        c_result, result = c_result or c_type, result or btrc_type
    c_result, result = resolve_scalar_result(c_result, result, conv, scalar_types, raw_void, f"{what} result")
    own = callee.partition(".")[0]
    params = resolve_params(params, conv, surf, has_ctx, scalar_types, reserved, frozenset({own, *first.values()}),
                            valid_views, handle_meta, used_views, bool(said.get("realtime")), True, mat_h, type_ranges)
    check_bind(has_ctx and not any(p["role"] == "context" for p in params),
               f"{what} requires one parameter with role = 'context'")
    closed = _norm_closed(said.get("closed-value", ""), result == raw_void, surf)
    zeros = {surf.part("wrapper", "zeroInt"): zero_literal(surf, result, frozenset())}
    types, more, wraps, args = dispatch_params(surf, [p for p in params if p["role"] != "context"],
                                               zeros.get(closed, closed))
    fn_type = cp("fnType").format(effects=effects, ret=result, params=", ".join(types))
    c_params = [cp(kind).format(name=each) for kind, each in first.items()] + [
        cp("cbCtx" if p["role"] == "context" else "cbParam").format(
            c_type=p["c_type"], raw_type=p.get("raw_type", p["type"]), name=p["name"]) for p in params]
    return fn_type, [
        cp("dispFn").format(attrs=effects, raw_result=result, name=f"_disp_{name}", ctx_type=holder or fn_type,
                            ctx_name=own, extra_params=more, pre=wraps, callee=callee, args=args,
                            ret_pfx="" if result == raw_void else cp("dispRetPfx")),
        cp(decl).format(c_result=c_result, fallback=closed, dispatch=f"_disp_{name}", raw_result=result,
                        name=f"_tramp_{name}", params=", ".join(c_params)),
    ], {"c_result": c_result, "result": result, "closed_value": closed}, params


def _emit_callback(surf: Surface, cb: dict, unit: RawUnit, called) -> tuple[list[str], dict]:
    name, mode, realtime = cb["name"], cb.get("mode", "c"), bool(cb.get("realtime"))
    what, no_ctx, is_block, known = f"callback '{name}'", bool(cb.get("contextless")), mode == "objcBlock", None
    check_bind(no_ctx and (mode != "c" or realtime),
               f"{what} has invalid mode, realtime, contextless or calls setting")
    if said := cb.get("sig-type", ""):
        check_bind("params" in cb, f"{what} cannot specify both 'sig-type' and 'params'")
        known = function_named(said, unit)
        check_bind(known is None, f"{what} sig-type '{said}' not found as function pointer")
    effects, waits = _effects(surf, "callback", cb)
    fn_type, blocks, result, params = called(
        what, cb, known, name, effects, "", "cb_handler", {"cbBlockCtx": "blk_ctx"} if is_block
        else {}, "staticTrampDecl" if no_ctx else "trampDecl", takes_context(cb))
    blocks.append(surf.part("cb", "blkClass" if is_block else "cbStaticClass" if no_ctx else "cbClass").format(
        name=name, fn_type=fn_type, tramp=f"_tramp_{name}", waits=waits,
        rt_flag=surf.part("wrapper", "trueBool" if realtime else "zeroBool")))
    return blocks, {
        "name": name, "mode": mode, **result, "realtime": realtime, "thread": cb.get("thread", ""),
        **({"contextless": True} if no_ctx else {}),
        "params": [{key: p[key] for key in ("name", "role", "c_type", "type")} for p in params]}


def _emit_sink(surf: Surface, kind: str, spec: dict, unit: RawUnit, reserved: frozenset[str],
               called) -> tuple[list[str], dict]:
    """The class for objects of Objective-C or COM whose methods are closures of the program."""
    cp, name, is_objc = lambda k: surf.part("cb", k), spec["name"], kind == "delegate"
    (effects, waits), holder, factory = _effects(surf, kind, spec), f"_Hold_{name}", f"_mk_{name}"
    parent, protocols = spec.get("super", cp("objcRoot")), list(spec.get("protocols", ()))
    check_bind(is_objc and not all(map(is_id, (parent, *protocols))),
               f"delegate '{name}' has invalid super/protocol identifier")
    first = {"cbObjcSelf": "self_obj", "cbObjcCmd": "cmd_sel"} if is_objc else {"cbComSelf": "self_obj"}
    fields, blocks, methods, reports = {}, [], "", []
    for at, method in enumerate(spec.get("methods", ())):
        own, selector, known, code = method.get("name", f"m{at}"), method.get("selector", ""), None, ""
        what = f"{kind} '{name}.{own}'"
        check_bind(not is_id(own) or own in reserved or own in fields or own == "cb_hold",
                   f"{kind} '{name}' has invalid or duplicate entry '{own}'")
        check_bind(is_objc and not OBJC_SEL_RE.match(selector), f"{what} requires valid ObjC 'selector'")
        if is_objc and "params" not in method:
            known = next(filter(None, (unit.message(f"-{each}.{selector}") for each in (*protocols, parent))), None)
            check_bind(known is None, f"delegate '{name}' selector '{selector}' not found in headers")
        fields[own], made, result, params = called(what, method, known, f"{name}_{own}", effects, holder,
                                                   f"cb_hold.{own}", first)
        blocks += made
        reports.append({"name": own, **result, "params": [
            {key: p[key] for key in ("name", "c_type", "type")} for p in params]})
        if is_objc:
            code = method.get("encoding", "") or _objc_encoding(surf, result["result"], params)
            check_bind(not OBJC_ENC_RE.match(code), f"{what} has unsafe ObjC encoding '{code}'")
            reports[-1] |= {"selector": selector, "encoding": code}
        methods += ", " + cp("objcMethod" if is_objc else "comMethod").format(
            selector=selector, encoding=code, tramp=f"_tramp_{name}_{own}")
    params = ", ".join(f"{fn_type} {own}" for own, fn_type in fields.items())
    blocks.insert(0, cp("holdClass").format(
        name=holder, params=params, assigns="\n".join(cp("holdAssign").format(name=own) for own in fields),
        fields="\n".join(cp("holdField").format(type=fn_type, name=own) for own, fn_type in fields.items())))
    report = {"name": name, "handle_pattern": spec.get("handle-pattern", ""),
              "handle_c_type": spec.get("handle-c-type", ""), "methods": reports}
    if is_objc:
        blocks.append(cp("objcDecl").format(cls_name=spec["objc-name"], super_name=parent, factory=factory,
                                            methods=methods, protos="".join(
                                                f", {cp('objcProto').format(name=each)}" for each in protocols)))
        report |= {"objc_name": spec["objc-name"], "super": parent, "protocols": protocols,
                   "thread": spec.get("thread", "")}
    else:
        iids = list(spec.get("iids", ()))
        blocks.append(cp("comDecl").format(factory=factory, methods=methods, iids=", ".join(
            cp("comIid").format(bytes=parse_guid_bytes(each)) for each in iids)))
        report["iids"] = iids
    blocks.append(cp("sinkClass").format(name=name, params=params, holder=holder, args=", ".join(fields),
                                         waits=waits, factory=factory, release=cp("objcRelease" if is_objc else "comRelease")))
    return blocks, report


def emit_extras(surf: Surface, conv: Convention, entry: dict, mod: ClassifiedModule, unit: RawUnit,
                reserved: frozenset[str], scalar_types: frozenset[str],
                type_ranges: dict[str, tuple[int, int]], signed_types: frozenset[str] = frozenset(),
                int_types: frozenset[str] = frozenset(), float_types: frozenset[str] = frozenset(),
                valid_views: dict[str, str] | None = None) -> tuple[list[str], dict]:
    """Emits safe btrc blocks and canonical report data for records, callbacks, delegates, and COM."""
    blocks, emitted_hlp = [], {}
    views = valid_views if valid_views is not None else collect_views(entry, surf)
    handle_meta = bhand.build_handle_meta(entry, mod, surf, conv)
    used_top = ({f.safe_name for f in mod.functions} | {c.name for c in mod.consts}
                | {e[0] for e in mod.enums} | {h.name for h in mod.handles.values() if not h.is_synthetic})
    mat_h = lambda hn: bhand.materialize_conv_handle(hn, conv, mod, surf, handle_meta, unit, used_top, reserved)
    called = partial(_called, surf, conv, unit, reserved, scalar_types, type_ranges, views, handle_meta, mod.used_views,
                     mat_h)
    val_recs = {x["name"]: norm_c_abi(x["c-type"], "record type")
                for x in entry.get("records", ()) if x.get("by-value")}
    cb_names = {c["name"] for c in entry.get("callbacks", ()) if c.get("mode", "c") == "c"}
    cb_ctx_names = {c["name"] for c in entry.get("callbacks", ()) if takes_context(c)}
    rep = {"records": [], "handle_arrays": [], "callbacks": [], "delegates": [], "com_sinks": []}
    for key in ("callbacks", "handle-arrays", "records", "delegates", "com-sinks"):
        items = order_records(list(entry.get(key, ()))) if key == "records" else entry.get(key, ())
        for it in items:
            if key == "records" and it.get("whole") and not it.get("by-value"):
                rep["records"].append({"name": it["name"], "c_type": it["c-type"]})  # bind_structs writes its class
                continue
            if key == "records":
                extras_n = ([f"{it['name']}View"] if it.get("view") and not it.get("by-value") else []) + (
                    [f"{it['name']}Array", f"{it['name']}ArrayBacking"]
                    if it.get("array") and not it.get("by-value") else [])
                for nm in (it["name"], *extras_n):
                    check_bind(nm in reserved or nm in used_top, f"record '{nm}' collides with reserved/existing")
                    used_top.add(nm)
                bs, r = (emit_value_record(surf, conv, it, val_recs, scalar_types, int_types, reserved)
                         if it.get("by-value")
                         else emit_record(surf, conv, it, cb_names, emitted_hlp, unit, scalar_types, reserved,
                                          handle_meta, views, mod.used_views, float_types, type_ranges,
                                          cb_ctx_names, mat_h))
            elif key == "handle-arrays":
                bs, r = bhand.emit_handle_array(surf, it, mat_h, used_top, reserved, float_types)
            else:
                kind = key.removesuffix("s")
                check_bind(it["name"] in reserved or it["name"] in used_top,
                           f"{kind} '{it['name']}' collides with reserved or existing symbol")
                used_top.add(it["name"])
                bs, r = (_emit_callback(surf, it, unit, called) if key == "callbacks"
                         else _emit_sink(surf, kind, it, unit, reserved, called))
            blocks.extend(bs)
            rep[key.replace("-", "_")].append(r)
    rv, wv = surf.part("cb", "readViewName"), surf.part("cb", "writeViewName")
    for vn in (rv, wv):
        check_bind(vn in used_top and bool(mod.used_views & {vn, wv}),
                   f"built-in view '{vn}' collides with existing symbol")
    return blocks, {k: v for k, v in rep.items() if v}
