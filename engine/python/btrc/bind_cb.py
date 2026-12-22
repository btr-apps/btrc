"""Declarative C/realtime/block callbacks, Objective-C delegates/subclasses, and COM sinks.

All generated safe `.btrc` source is rendered exclusively from `@surface` templates in
`spec/language/bindings.btrd`, hashed into the module's decision report and `btrc.lock` digest.
"""

from __future__ import annotations

import re

from .bind_rec import emit_cb_call, emit_com_call, emit_record, is_id, norm_c_abi, resolve_params
from .bind_rules import format_c_abi
from .conventions import C_ABI_RE, BindingError, ClassifiedModule, Convention, RawFunc, RawUnit, Surface

OBJC_SEL_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_:]*\Z")
UUID_RE = re.compile(r"\A([0-9A-Fa-f]{8})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{12})\Z")
CLOSED_VAL_RE = re.compile(r"\A(?:-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|0x[0-9A-Fa-f]+|)\Z")
REC_KEYS = frozenset({"name", "c-type", "alloc", "destroy", "release", "closes", "fields"})
CB_KEYS = frozenset({"name", "sig-type", "mode", "c-result", "result", "closed-value", "realtime", "thread",
                     "params", "calls"})
DEL_KEYS = frozenset({"name", "objc-name", "super", "protocols", "thread", "handle-pattern", "handle-c-type",
                      "methods"})
COM_SINK_KEYS = frozenset({"name", "iids", "handle-pattern", "handle-c-type", "methods"})
COM_CALL_KEYS = frozenset({"name", "handle", "slot", "c-result", "result", "status", "params"})


def parse_guid_bytes(raw: str) -> str:
    """Converts a standard UUID string into a 16-byte little-endian COM GUID initializer."""
    m = UUID_RE.match(raw)
    if m is None:
        raise BindingError("E0144", f"invalid COM IID '{raw}'")
    d1, d2, d3 = int(m.group(1), 16), int(m.group(2), 16), int(m.group(3), 16)
    tail = bytes.fromhex(m.group(4) + m.group(5))
    bs = [*d1.to_bytes(4, "little"), *d2.to_bytes(2, "little"), *d3.to_bytes(2, "little"), *tail]
    return ", ".join(str(b) for b in bs)


def validate_entry(entry: dict) -> str | None:
    """Validates optional `records`, `callbacks`, `delegates`, `com-sinks`, and `com-calls` tables."""
    specs = (("records", REC_KEYS), ("callbacks", CB_KEYS), ("delegates", DEL_KEYS),
             ("com-sinks", COM_SINK_KEYS), ("com-calls", COM_CALL_KEYS))
    for key, allowed in specs:
        if key not in entry:
            continue
        items = entry[key]
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            return f"binding field '{key}' must be a list of tables"
        for it in items:
            if extra := sorted(set(it) - allowed):
                return f"binding '{key}' entry has unknown field '{extra[0]}'"
            if not is_id(it.get("name", "")):
                return f"binding '{key}' entry requires valid identifier 'name'"
            if key == "records" and not C_ABI_RE.match(str(it.get("c-type", ""))):
                return f"record '{it['name']}' requires valid C type 'c-type'"
            if key == "callbacks" and it.get("mode", "c") not in ("c", "objcBlock"):
                return f"callback '{it['name']}' has unknown mode '{it.get('mode')}'"
            if key == "delegates" and not is_id(it.get("objc-name", "")):
                return f"delegate '{it['name']}' requires valid identifier 'objc-name'"
            if key == "com-sinks":
                iids = it.get("iids", [])
                if not isinstance(iids, list) or not all(isinstance(u, str) and UUID_RE.match(u) for u in iids):
                    return f"com-sink '{it['name']}' requires valid UUID 'iids' list"
            if key == "com-calls" and (not isinstance(it.get("slot"), int) or it["slot"] < 0
                                       or not is_id(it.get("handle", ""))):
                return f"com-call '{it['name']}' requires non-negative integer 'slot' and identifier 'handle'"
    return None


def prepare_convention(conv: Convention, entry: dict, surf: Surface) -> tuple[Convention, set[str]]:
    """Augments `conv` with synthetic handle rules for declared records, delegates, and COM sinks."""
    extra_handles, skip = [], set()
    ptr_t, c_vp = surf.part("module", "rawPtr"), surf.part("cb", "cVoidPtr")
    t_b, f_b = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")
    st_kw, c_tok = conv.first_token("struct_kw"), conv.first_token("const_tok")
    c_pfx = f"(?:{re.escape(c_tok)}\\s+)?" if c_tok else ""
    for rec in entry.get("records", ()):
        name, ct = rec["name"], " ".join(rec["c-type"].split())
        skip.add(name)
        tag = ct[len(st_kw) + 1:].strip() if (st_kw and ct.startswith(st_kw + " ")) else ct
        rel = rec.get("release", "")
        extra_handles.append({
            "pattern": f"^{c_pfx}{re.escape(tag)}\\s*\\*$", "name": name,
            "ownership": "unique" if rel else "borrowed", "release": rel,
            "closes": t_b if rec.get("closes") else f_b,
            "rawType": ptr_t, "cType": f"{ct} *", "noAggregate": f_b, "isRecord": t_b,
        })
    for key in ("delegates", "com-sinks"):
        for it in entry.get(key, ()):
            skip.add(it["name"])
            if pat := it.get("handle-pattern", ""):
                try:
                    re.compile(pat)
                except re.error as err:
                    raise BindingError("E0144", f"invalid handle-pattern on '{it['name']}': {err}") from None
                hc = norm_c_abi(it.get("handle-c-type", c_vp), "handle-c-type")
                extra_handles.append({"pattern": pat, "name": it["name"], "ownership": "borrowed",
                                      "rawType": ptr_t, "cType": hc})
    if not extra_handles:
        return conv, skip
    aug = Convention(conv.name, conv.reader, conv.parent, conv.syntax, conv.type_maps,
                     [*extra_handles, *conv.handles], conv.rules)
    return aug, skip


def _enc_map(surf: Surface) -> dict[str, str]:
    return {k.strip(): v.strip() for pair in surf.part("cb", "objcEnc").split(",")
            if ":" in pair for k, v in [pair.split(":", 1)]}


def _objc_encoding(ret_t: str, params: list[dict], enc: dict[str, str], raw_ptr: str) -> str:
    r = enc.get(ret_t, enc.get(raw_ptr, "@"))
    return f"{r}@:{''.join(enc.get(p['type'], enc.get(raw_ptr, '@')) for p in params)}"


def _eff_prefix(surf: Surface, realtime: bool, thread: str) -> str:
    return (surf.part("cb", "effRealtime") if realtime
            else (surf.part("cb", "effUi") if thread == "ui" else surf.part("cb", "effNoThrow")))


def _norm_closed(val, is_void: bool, surf: Surface) -> str:
    if is_void:
        return ""
    s = str(val).strip() if val is not None else ""
    if not s:
        return surf.part("wrapper", "zeroInt")
    if s in (surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")) or CLOSED_VAL_RE.match(s):
        return s
    raise BindingError("E0144", f"unsafe closed-value literal '{s}'")


def _from_raw_func(fn: RawFunc, conv: Convention, surf: Surface) -> tuple[str, str, list[dict]]:
    ptr_t, c_tok = surf.part("module", "rawPtr"), conv.first_token("const_tok")
    r_raw = format_c_abi(fn.result.raw, fn.result.c_tag, c_tok)
    r_bt = conv.type_maps.get(fn.result.raw, {}).get("to", ptr_t if fn.result.pointers > 0 else "")
    ps = [{"name": p.name or f"arg{i}", "c-type": format_c_abi(p.type.raw, p.type.c_tag, c_tok),
           "type": conv.type_maps.get(p.type.raw, {}).get("to", ptr_t if p.type.pointers > 0 else "")}
          for i, p in enumerate(fn.params)]
    return r_raw, r_bt, ps


def _emit_callback(surf: Surface, conv: Convention, cb: dict, mod: ClassifiedModule, unit: RawUnit,
                   reserved: frozenset[str]) -> tuple[list[str], dict]:
    cp, raw_void = lambda k: surf.part("cb", k), surf.part("module", "rawVoid")
    name, mode = cb["name"], cb.get("mode", "c")
    rt, thread = bool(cb.get("realtime")), cb.get("thread", "")
    c_res, res_t, raw_ps = cb.get("c-result", ""), cb.get("result", ""), cb.get("params")
    if (td := cb.get("sig-type", "")) and raw_ps is None:
        if td not in unit.types or unit.types[td].kind != "callable_sig" or unit.types[td].target is None:
            raise BindingError("E0144", f"callback '{name}' sig-type '{td}' not found as function pointer")
        dc, db, raw_ps = _from_raw_func(unit.types[td].target.fn_ptr, conv, surf)
        c_res, res_t = c_res or dc, res_t or db
    c_res = norm_c_abi(c_res or raw_void, "callback result")
    res_t = res_t or conv.type_maps.get(c_res, {}).get("to", raw_void)
    ps = resolve_params(raw_ps or [], conv, surf, allow_ctx=(mode == "c"))
    if mode == "c" and not any(p["role"] == "context" for p in ps):
        raise BindingError("E0144", f"callback '{name}' requires one parameter with role = 'context'")
    val_ps, eff = [p for p in ps if p["role"] == "value"], _eff_prefix(surf, rt, thread)
    fn_type = cp("fnType").format(effects=eff, ret=res_t, params=", ".join(p["type"] for p in val_ps))
    extra_p = "".join(f", {p['type']} {p['name']}" for p in val_ps)
    call_s = cp("dispCallVoid" if res_t == raw_void else "dispCallRet").format(
        args=", ".join(p["name"] for p in val_ps))
    disp_n, tramp_n = f"_disp_{name}", f"_tramp_{name}"
    disp = cp("dispFn").format(attrs=eff, raw_result=res_t, name=disp_n, fn_type=fn_type,
                               extra_params=extra_p, call=call_s)
    t_ps = ([cp("cbBlockCtx").format(name="blk_ctx")] if mode == "objcBlock" else []) + [
        (cp("cbCtx").format(c_type=p["c_type"], name=p["name"]) if p["role"] == "context"
         else cp("cbParam").format(c_type=p["c_type"], raw_type=p["type"], name=p["name"])) for p in ps
    ]
    closed_r = _norm_closed(cb.get("closed-value", ""), res_t == raw_void, surf)
    tramp = cp("trampDecl").format(c_result=c_res, fallback=closed_r, dispatch=disp_n, raw_result=res_t,
                                   name=tramp_n, params=", ".join(t_ps))
    rt_flag = surf.part("wrapper", "trueBool" if rt else "zeroBool")
    cls = cp("blkClass" if mode == "objcBlock" else "cbClass").format(
        name=name, fn_type=fn_type, rt_flag=rt_flag, tramp=tramp_n)
    blocks, rep_calls = [disp, tramp, cls], []
    for cs in cb.get("calls", ()):
        cb_blks, rc = emit_cb_call(surf, conv, name, mode, cs, mod, unit, reserved)
        blocks.extend(cb_blks)
        rep_calls.append(rc)
    return blocks, {"name": name, "mode": mode, "result": res_t, "realtime": rt, "thread": thread,
                    "params": [{"name": p["name"], "role": p["role"], "type": p["type"]} for p in ps],
                    "calls": rep_calls}


def _emit_multi_sink(surf: Surface, conv: Convention, kind: str, spec: dict, unit: RawUnit) -> tuple[list[str], dict]:
    cp, raw_void, raw_ptr = lambda k: surf.part("cb", k), surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    name, is_objc = spec["name"], kind == "objc"
    thread, eff = spec.get("thread", ""), _eff_prefix(surf, False, spec.get("thread", ""))
    enc = _enc_map(surf) if is_objc else {}
    sup, protos = (spec.get("super", "NSObject"), list(spec.get("protocols", ()))) if is_objc else ("", [])
    if is_objc and (not is_id(sup) or not all(is_id(p) for p in protos)):
        raise BindingError("E0144", f"delegate '{name}' has invalid super/protocol identifier")
    holder, factory = f"_Hold_{name}", f"_mk_{name}"
    h_fields, h_params, h_assigns, h_args, blocks, m_entries, rep_ms = [], [], [], [], [], [], []
    for idx, m in enumerate(spec.get("methods", ())):
        mname = m.get("name", f"m{idx}")
        if not is_id(mname):
            raise BindingError("E0144", f"{kind} '{name}' entry has invalid name '{mname}'")
        sel = m.get("selector", "") if is_objc else ""
        if is_objc and not OBJC_SEL_RE.match(sel):
            raise BindingError("E0144", f"delegate '{name}.{mname}' requires valid ObjC 'selector'")
        c_res, res_t, raw_ps = m.get("c-result", ""), m.get("result", ""), m.get("params")
        if is_objc and raw_ps is None:
            pfn = next((unit.protocols[pr][sel] for pr in protos if sel in unit.protocols.get(pr, {})), None)
            pfn = pfn or unit.functions.get(f"{sup}.{sel}")
            if pfn is None:
                raise BindingError("E0144", f"delegate '{name}' selector '{sel}' not found in headers")
            dc, db, raw_ps = _from_raw_func(pfn, conv, surf)
            c_res, res_t = c_res or dc, res_t or db
        c_res = norm_c_abi(c_res or raw_void, "entry result")
        res_t = res_t or conv.type_maps.get(c_res, {}).get("to", raw_void)
        ps = resolve_params(raw_ps or [], conv, surf, allow_ctx=False)
        fn_t = cp("fnType").format(effects=eff, ret=res_t, params=", ".join(p["type"] for p in ps))
        h_fields.append(cp("holdField").format(type=fn_t, name=mname))
        h_params.append(f"{fn_t} {mname}")
        h_assigns.append(cp("holdAssign").format(name=mname))
        h_args.append(mname)
        disp_n, tramp_n = f"_disp_{name}_{mname}", f"_tramp_{name}_{mname}"
        extra_p = "".join(f", {p['type']} {p['name']}" for p in ps)
        call_s = cp("dispHoldCallVoid" if res_t == raw_void else "dispHoldCallRet").format(
            field=mname, args=", ".join(p["name"] for p in ps))
        blocks.append(cp("dispHoldFn").format(attrs=eff, raw_result=res_t, name=disp_n, holder=holder,
                                              extra_params=extra_p, call=call_s))
        t_head = ([cp("cbObjcSelf").format(name="self_obj"), cp("cbObjcCmd").format(name="cmd_sel")] if is_objc
                  else [cp("cbComSelf").format(name="self_obj")])
        t_ps = t_head + [cp("cbParam").format(c_type=p["c_type"], raw_type=p["type"], name=p["name"]) for p in ps]
        closed_r = _norm_closed(m.get("closed-value", ""), res_t == raw_void, surf)
        blocks.append(cp("trampDecl").format(c_result=c_res, fallback=closed_r, dispatch=disp_n, raw_result=res_t,
                                             name=tramp_n, params=", ".join(t_ps)))
        if is_objc:
            e_str = m.get("encoding", "") or _objc_encoding(res_t, ps, enc, raw_ptr)
            m_entries.append(cp("objcMethod").format(selector=sel, encoding=e_str, tramp=tramp_n))
            rep_ms.append({"name": mname, "selector": sel, "encoding": e_str, "result": res_t})
        else:
            m_entries.append(cp("comMethod").format(tramp=tramp_n))
            rep_ms.append({"name": mname, "result": res_t})
    blocks.insert(0, cp("holdClass").format(name=holder, fields="\n".join(h_fields),
                                            params=", ".join(h_params), assigns="\n".join(h_assigns)))
    m_suffix = "".join(f", {e}" for e in m_entries)
    if is_objc:
        p_suffix = "".join(f", {cp('objcProto').format(name=p)}" for p in protos)
        blocks.append(cp("objcDecl").format(cls_name=spec["objc-name"], super_name=sup, protos=p_suffix,
                                            factory=factory, methods=m_suffix))
        blocks.append(cp("objcClass").format(name=name, params=", ".join(h_params), holder=holder,
                                             args=", ".join(h_args), factory=factory))
        return blocks, {"name": name, "objc_name": spec["objc-name"], "super": sup, "protocols": protos,
                        "thread": thread, "methods": rep_ms}
    iid_s = ", ".join(cp("comIid").format(bytes=parse_guid_bytes(u)) for u in spec.get("iids", ()))
    blocks.append(cp("comDecl").format(iids=iid_s, factory=factory, methods=m_suffix))
    blocks.append(cp("comClass").format(name=name, params=", ".join(h_params), holder=holder,
                                        args=", ".join(h_args), factory=factory))
    return blocks, {"name": name, "iids": list(spec.get("iids", ())), "methods": rep_ms}


def emit_extras(surf: Surface, conv: Convention, entry: dict, mod: ClassifiedModule, unit: RawUnit,
                reserved: frozenset[str]) -> tuple[list[str], dict]:
    """Emits safe btrc blocks and canonical report data for records, callbacks, delegates, and COM."""
    blocks, emitted_hlp = [], set()
    cb_names = {c["name"] for c in entry.get("callbacks", ())}
    rep = {"records": [], "callbacks": [], "delegates": [], "com_sinks": [], "com_calls": []}
    for cb in entry.get("callbacks", ()):
        bs, r = _emit_callback(surf, conv, cb, mod, unit, reserved)
        blocks.extend(bs)
        rep["callbacks"].append(r)
    for rec in entry.get("records", ()):
        bs, r = emit_record(surf, rec, cb_names, emitted_hlp)
        blocks.extend(bs)
        rep["records"].append(r)
    for d in entry.get("delegates", ()):
        bs, r = _emit_multi_sink(surf, conv, "objc", d, unit)
        blocks.extend(bs)
        rep["delegates"].append(r)
    for cs in entry.get("com-sinks", ()):
        bs, r = _emit_multi_sink(surf, conv, "com", cs, unit)
        blocks.extend(bs)
        rep["com_sinks"].append(r)
    for cc in entry.get("com-calls", ()):
        bs, r = emit_com_call(surf, conv, cc)
        blocks.extend(bs)
        rep["com_calls"].append(r)
    return blocks, {k: v for k, v in rep.items() if v}
