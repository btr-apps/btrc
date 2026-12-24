"""Declarative C/realtime/block callbacks, Objective-C delegates/subclasses, and COM sinks.

All generated safe `.btrc` source is rendered exclusively from `@surface` templates in
`spec/language/bindings.btrd`, hashed into the module's decision report and `btrc.lock` digest.
"""

from __future__ import annotations

import re

from . import bind_handles as bhand
from .bind_com import emit_cb_call, emit_com_call
from .bind_rec import emit_record, is_id, norm_c_abi, resolve_params, resolve_scalar_result
from .bind_report import check_bind
from .bind_rules import format_c_abi, resolve_alias
from .bind_valrec import emit_value_record, order_records, rec_tag_aliases, register_value_records
from .conventions import C_ABI_RE, BindingError, ClassifiedModule, Convention, RawFunc, RawUnit, Surface

OBJC_SEL_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_:]*\Z")
OBJC_ENC_RE = re.compile(r"\A[vBcCsSiIqQfd@:#^*?:\[\]0-9]+\Z")
UUID_RE = re.compile(r"\A([0-9A-Fa-f]{8})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{12})\Z")
CLOSED_VAL_RE = re.compile(r"\A(?:-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|0x[0-9A-Fa-f]+|)\Z")
REC_KEYS = frozenset({"name", "c-type", "by-value", "alloc", "destroy", "release", "closes", "fields",
                      "handle-pattern", "handle-c-type", "view", "array", "array-handle-pattern",
                      "array-handle-c-type"})
HARR_KEYS = frozenset({"name", "handle", "c-type", "handle-pattern", "handle-c-type"})
CB_KEYS = frozenset({"name", "sig-type", "mode", "c-result", "result", "closed-value", "realtime", "thread",
                     "contextless", "params", "calls"})
DEL_KEYS = frozenset({"name", "objc-name", "super", "protocols", "thread", "handle-pattern", "handle-c-type",
                      "methods"})
COM_SINK_KEYS = frozenset({"name", "iids", "handle-pattern", "handle-c-type", "methods"})
COM_CALL_KEYS = frozenset({"name", "handle", "slot", "c-result", "result", "result-handle", "result-view",
                           "nullable", "status", "realtime", "params"})
DEL_M_KEYS = frozenset({"name", "selector", "c-result", "result", "closed-value", "encoding", "params"})
COM_M_KEYS = frozenset({"name", "c-result", "result", "closed-value", "params"})
THREAD_VALS = frozenset({"", "ui", "worker"})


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
    specs = (("records", REC_KEYS), ("handle-arrays", HARR_KEYS), ("callbacks", CB_KEYS), ("delegates", DEL_KEYS),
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
            if key in ("callbacks", "delegates") and it.get("thread", "") not in THREAD_VALS:
                return f"binding '{key}' entry '{it['name']}' has unknown thread '{it.get('thread')}'"
            if key == "records":
                if (not C_ABI_RE.match(str(it.get("c-type", ""))) or "*" in str(it.get("c-type", ""))
                        or any(k in it and type(it[k]) is not bool for k in ("view", "array", "alloc", "closes"))):
                    return f"record '{it['name']}' has invalid c-type/view/array/alloc/closes"
            if key == "handle-arrays" and (not is_id(it.get("handle", ""))
                                           or ("c-type" in it and not C_ABI_RE.match(str(it["c-type"])))):
                return f"handle-array '{it['name']}' requires valid 'handle' and optional C ABI 'c-type'"
            if key == "callbacks" and (
                    it.get("mode", "c") not in ("c", "objcBlock")
                    or ("realtime" in it and type(it["realtime"]) is not bool)
                    or ("contextless" in it and (type(it["contextless"]) is not bool
                                                 or (it["contextless"] and (it.get("mode", "c") != "c"
                                                                            or bool(it.get("realtime"))))))):
                return f"callback '{it['name']}' has invalid mode, realtime, or contextless setting"
            if key == "delegates" and (
                    not is_id(it.get("objc-name", ""))
                    or ("protocols" in it and (not isinstance(it["protocols"], list)
                                               or not all(isinstance(p, str) for p in it["protocols"])))):
                return f"delegate '{it['name']}' requires valid 'objc-name' and string-list 'protocols'"
            if key == "com-sinks" and (
                    not isinstance(iids := it.get("iids", []), list)
                    or not all(isinstance(u, str) and UUID_RE.match(u) for u in iids)):
                return f"com-sink '{it['name']}' requires valid UUID 'iids' list"
            if key == "com-calls" and (
                    type(it.get("slot")) is not int or it["slot"] < 0 or not is_id(it.get("handle", ""))
                    or any(k in it and type(it[k]) is not bool for k in ("realtime", "nullable"))
                    or any(k in it and not is_id(it[k]) for k in ("result-handle", "result-view"))):
                return f"com-call '{it['name']}' has invalid slot/handle/result/flag"
    return None


def _compile_pat(pat: str, name: str) -> None:
    try:
        re.compile(pat)
    except re.error as err:
        raise BindingError("E0144", f"invalid handle-pattern on '{name}': {err}") from None


def collect_views_and_cbs(entry: dict, surf: Surface) -> tuple[dict[str, str], frozenset[str]]:
    """Collects declared value-struct view names (`ro`/`rw`) and contextful C callback token names."""
    views = {surf.part("cb", "readViewName"): "ro", surf.part("cb", "writeViewName"): "rw"}
    for rec in entry.get("records", ()):
        if rec.get("view") and not rec.get("by-value"):
            flds = rec.get("fields", ()) if isinstance(rec.get("fields"), (list, tuple)) else ()
            is_rw = any(
                isinstance(f, dict) and f.get("kind", "scalar") in ("scalar", "view")
                and not bool(f.get("read-only", f.get("kind") == "view" and not f.get("write-only")))
                for f in flds
            )
            views[f"{rec['name']}View"] = "rw" if is_rw else "ro"
    cbs = frozenset(c["name"] for c in entry.get("callbacks", ())
                    if c.get("mode", "c") == "c" and not c.get("contextless"))
    return views, cbs


def prepare_convention(conv: Convention, entry: dict, surf: Surface,
                       unit: RawUnit | None = None) -> tuple[Convention, set[str]]:
    """Augments `conv` with synthetic handle rules for declared records, arrays, delegates, and COM sinks."""
    extra_handles = []
    skip = set()
    tmaps, has_valrec = register_value_records(conv, entry, unit)
    ptr_t, c_vp = surf.part("module", "rawPtr"), surf.part("cb", "cVoidPtr")
    t_b, f_b = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")
    st_kw, un_kw, c_tok = conv.first_token("struct_kw"), conv.first_token("union_kw"), conv.first_token("const_tok")
    c_pfx = f"(?:{re.escape(c_tok)}\\s+)?" if c_tok else ""
    for rec in entry.get("records", ()):
        if rec.get("by-value"):
            continue
        name, ct = rec["name"], " ".join(rec["c-type"].split())
        skip.add(name)
        kw = next((k for k in (st_kw, un_kw) if k and ct.startswith(k + " ")), "")
        tag, rtag = (ct[len(kw) + 1:].strip(), kw) if kw else (ct, "*")
        rel, alloc = rec.get("release", ""), bool(rec.get("alloc", not bool(rec.get("release", ""))))
        own = "unique" if rel else ("rec_alloc" if alloc else "borrowed")
        base = {"name": name, "ownership": own, "release": rel, "closes": t_b if rec.get("closes") else f_b,
                "rawType": ptr_t, "noAggregate": f_b, "unify": t_b, "_synthetic": t_b}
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
        alt = "|".join(re.escape(n) for n in rec_tag_aliases(tag, unit))
        extra_handles.append({**base, "pattern": f"^{c_pfx}(?:{alt})\\s*\\*$", "cType": f"{ct} *", "recTag": rtag})
        if pat := rec.get("handle-pattern", ""):
            _compile_pat(pat, name)
            hc = norm_c_abi(rec.get("handle-c-type", f"{ct} *"), "handle-c-type")
            extra_handles.append({**base, "pattern": pat, "cType": hc})
    bhand.prepare_handle_arrays(conv, entry, surf, extra_handles, skip, _compile_pat)
    for it in (x for k in ("delegates", "com-sinks") for x in entry.get(k, ())):
        skip.add(it["name"])
        if pat := it.get("handle-pattern", ""):
            _compile_pat(pat, it["name"])
            extra_handles.append({"pattern": pat, "name": it["name"], "ownership": "rec_alloc", "rawType": ptr_t,
                                  "cType": norm_c_abi(it.get("handle-c-type", c_vp), "handle-c-type"),
                                  "unify": t_b, "_synthetic": t_b})
    if not extra_handles and not has_valrec and not skip:
        return conv, skip
    return Convention(conv.name, conv.reader, conv.parent, conv.syntax, tmaps,
                      [*extra_handles, *conv.handles], conv.rules), skip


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


def _from_raw_func(fn: RawFunc, conv: Convention, surf: Surface, unit: RawUnit,
                   type_ranges: dict[str, tuple[int, int]], allow_ctx: bool,
                   what: str) -> tuple[str, str, list[dict]]:
    check_bind(fn.variadic or (not allow_ctx and fn.is_static),
               f"{what}: variadic or non-instance callable is not bindable")
    c_tok, rb = conv.first_token("const_tok"), surf.part("module", "rawBool")
    c_vp = surf.part("cb", "cVoidPtr")
    res_r = resolve_alias(fn.result, unit, conv, lambda _r, _ct="": False, type_ranges, rb)
    check_bind(res_r.pointers > 0 or bool(res_r.c_tag) or res_r.raw not in conv.type_maps
               or bool(conv.type_maps[res_r.raw].get("valueRecord")),
               f"{what}: unbindable result type '{fn.result.raw}'")
    r_raw, r_bt, ps, ctx_set = format_c_abi(res_r.raw, res_r.c_tag, c_tok), conv.type_maps[res_r.raw]["to"], [], False
    for i, p in enumerate(fn.params):
        pr = resolve_alias(p.type, unit, conv, lambda _r, _ct="": False, type_ranges, rb)
        pname = p.name or f"arg{i}"
        if allow_ctx and not ctx_set and pr.raw == c_vp:
            ctx_set = True
            ps.append({"name": pname, "c-type": c_vp, "role": "context"})
            continue
        check_bind(pr.pointers > 0 or bool(pr.c_tag) or pr.raw not in conv.type_maps
                   or bool(conv.type_maps[pr.raw].get("valueRecord")),
                   f"{what}: unbindable parameter '{pname}' ({p.type.raw})")
        ps.append({"name": pname, "c-type": format_c_abi(pr.raw, pr.c_tag, c_tok),
                   "type": conv.type_maps[pr.raw]["to"]})
    return r_raw, r_bt, ps


def _emit_callback(surf: Surface, conv: Convention, cb: dict, mod: ClassifiedModule, unit: RawUnit,
                   reserved: frozenset[str], scalar_types: frozenset[str], type_ranges: dict[str, tuple[int, int]],
                   used_top: set[str], valid_views: dict[str, str], handle_meta: dict[str, dict],
                   used_views: set[str], mat_h=None) -> tuple[list[str], dict]:
    cp, wp = lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k)
    raw_void = surf.part("module", "rawVoid")
    name, mode, ctxless = cb["name"], cb.get("mode", "c"), bool(cb.get("contextless", False))
    check_bind(name in reserved or name in used_top, f"callback '{name}' collides with reserved or existing symbol")
    used_top.add(name)
    rt, thread = bool(cb.get("realtime")), cb.get("thread", "")
    c_res, res_t, raw_ps = cb.get("c-result", ""), cb.get("result", ""), cb.get("params")
    if td := cb.get("sig-type", ""):
        check_bind(raw_ps is not None, f"callback '{name}' cannot specify both 'sig-type' and 'params'")
        u_td = unit.types.get(td)
        check_bind(u_td is None or u_td.kind != "callable_sig" or u_td.target is None or u_td.target.fn_ptr is None,
                   f"callback '{name}' sig-type '{td}' not found as function pointer")
        dc, db, raw_ps = _from_raw_func(u_td.target.fn_ptr, conv, surf, unit, type_ranges,
                                        mode == "c" and not ctxless, f"callback '{name}'")
        c_res, res_t = c_res or dc, res_t or db
    c_res, res_t = resolve_scalar_result(c_res, res_t, conv, scalar_types, raw_void, f"callback '{name}' result")
    ps = resolve_params(raw_ps or [], conv, surf, mode == "c" and not ctxless, scalar_types, reserved,
                        frozenset({"cb_handler", "blk_ctx"}), valid_views, handle_meta, used_views, rt, True, mat_h)
    check_bind(mode == "c" and not ctxless and not any(p["role"] == "context" for p in ps),
               f"callback '{name}' requires one parameter with role = 'context'")
    val_ps, eff = [p for p in ps if p["role"] != "context"], _eff_prefix(surf, rt, thread)
    opt_t = surf.part("module", "optType")
    fn_ps = [opt_t.format(inner=p["type"]) if p["role"] == "handle" else p["type"] for p in val_ps]
    fn_type = cp("fnType").format(effects=eff, ret=res_t, params=", ".join(fn_ps))
    extra_p = "".join(f", {p.get('raw_type', p['type'])} {p['name']}" for p in val_ps)
    pre_h, disp_args_l = [], []
    for p in val_ps:
        if p["role"] == "value":
            disp_args_l.append(p["name"])
        elif p["role"] == "view":
            disp_args_l.append(wp("wrapHandle").format(type=p["type"], expr=p["name"]))
        else:
            cond = wp("condNonNull" if p.get("is_ptr", True) else "condNonZero").format(expr=p["name"])
            pre_h.append(cp("cbWrapHandle").format(type=p["type"], name=p["name"], cond=cond))
            disp_args_l.append(f"{p['name']}_h")
    disp_n, tramp_n = f"_disp_{name}", f"_tramp_{name}"
    disp = cp("dispFn").format(attrs=eff, raw_result=res_t, name=disp_n, ctx_type=fn_type, ctx_name="cb_handler",
                               extra_params=extra_p, pre="".join(pre_h),
                               ret_pfx="" if res_t == raw_void else cp("dispRetPfx"),
                               callee="cb_handler", args=", ".join(disp_args_l))
    t_ps = ([cp("cbBlockCtx").format(name="blk_ctx")] if mode == "objcBlock" else []) + [
        (cp("cbCtx").format(c_type=p["c_type"], name=p["name"]) if p["role"] == "context"
         else cp("cbParam").format(c_type=p["c_type"], raw_type=p.get("raw_type", p["type"]), name=p["name"]))
        for p in ps
    ]
    closed_r = _norm_closed(cb.get("closed-value", ""), res_t == raw_void, surf)
    tramp = cp("staticTrampDecl" if ctxless else "trampDecl").format(
        c_result=c_res, fallback=closed_r, dispatch=disp_n, raw_result=res_t, name=tramp_n, params=", ".join(t_ps))
    rt_flag = wp("trueBool" if rt else "zeroBool")
    cls_k = "blkClass" if mode == "objcBlock" else ("cbStaticClass" if ctxless else "cbClass")
    cls = cp(cls_k).format(name=name, fn_type=fn_type, rt_flag=rt_flag, tramp=tramp_n)
    blocks, rep_calls = [disp, tramp, cls], []
    raw_calls = cb.get("calls", ())
    if not isinstance(raw_calls, (list, tuple)):
        raise BindingError("E0144", f"callback '{name}' calls must be a list of tables")
    for cs in raw_calls:
        check_bind(ctxless and isinstance(cs, dict) and bool(cs.get("ctx")),
                   f"contextless callback '{name}' call cannot specify 'ctx'")
        cb_blks, rc = emit_cb_call(surf, conv, name, mode, cs, mod, unit, reserved, type_ranges, used_top, handle_meta)
        blocks.extend(cb_blks)
        rep_calls.append(rc)
    return blocks, {"name": name, "mode": mode, "c_result": c_res, "result": res_t, "closed_value": closed_r,
                    "realtime": rt, "thread": thread, **({"contextless": True} if ctxless else {}),
                    "params": [{"name": p["name"], "role": p["role"], "c_type": p["c_type"], "type": p["type"]}
                               for p in ps], "calls": rep_calls}


def _emit_multi_sink(surf: Surface, conv: Convention, kind: str, spec: dict, unit: RawUnit,
                     reserved: frozenset[str], scalar_types: frozenset[str],
                     type_ranges: dict[str, tuple[int, int]], used_top: set[str]) -> tuple[list[str], dict]:
    cp, raw_void, raw_ptr = lambda k: surf.part("cb", k), surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    name, is_objc = spec["name"], kind == "objc"
    check_bind(name in reserved or name in used_top, f"{kind} '{name}' collides with reserved or existing symbol")
    used_top.add(name)
    thread, eff = spec.get("thread", ""), _eff_prefix(surf, False, spec.get("thread", ""))
    enc = _enc_map(surf) if is_objc else {}
    sup = spec.get("super", cp("objcRoot")) if is_objc else ""
    protos = list(spec.get("protocols", ())) if is_objc else []
    check_bind(is_objc and (not is_id(sup) or not all(is_id(p) for p in protos)),
               f"delegate '{name}' has invalid super/protocol identifier")
    holder, factory, m_keys = f"_Hold_{name}", f"_mk_{name}", (DEL_M_KEYS if is_objc else COM_M_KEYS)
    h_fields, h_params, h_assigns, h_args, blocks, m_entries, rep_ms, seen_m = [], [], [], [], [], [], [], set()
    raw_ms = spec.get("methods", ())
    check_bind(not isinstance(raw_ms, (list, tuple)), f"{kind} '{name}' methods must be a list of tables")
    for idx, m in enumerate(raw_ms):
        check_bind(not isinstance(m, dict), f"{kind} '{name}' entry must be a table")
        if extra := sorted(set(m) - m_keys):
            raise BindingError("E0144", f"{kind} '{name}' entry has unknown key '{extra[0]}'")
        mname = m.get("name", f"m{idx}")
        check_bind(not is_id(mname) or mname in reserved or mname in seen_m or mname == "cb_hold",
                   f"{kind} '{name}' has invalid or duplicate entry '{mname}'")
        seen_m.add(mname)
        sel = m.get("selector", "") if is_objc else ""
        check_bind(is_objc and not OBJC_SEL_RE.match(sel), f"delegate '{name}.{mname}' requires valid ObjC 'selector'")
        c_res, res_t, raw_ps = m.get("c-result", ""), m.get("result", ""), m.get("params")
        if is_objc and raw_ps is None:
            pfn = next((unit.protocols[pr][sel] for pr in protos if sel in unit.protocols.get(pr, {})), None)
            pfn = pfn or unit.functions.get(f"{sup}.{sel}")
            if pfn is None:
                raise BindingError("E0144", f"delegate '{name}' selector '{sel}' not found in headers")
            dc, db, raw_ps = _from_raw_func(pfn, conv, surf, unit, type_ranges, False, f"delegate '{name}.{mname}'")
            c_res, res_t = c_res or dc, res_t or db
        c_res, res_t = resolve_scalar_result(c_res, res_t, conv, scalar_types, raw_void,
                                             f"{kind} '{name}.{mname}' result")
        ps = resolve_params(raw_ps or [], conv, surf, False, scalar_types, reserved,
                            frozenset({"cb_hold", "self_obj", "cmd_sel"}))
        fn_t = cp("fnType").format(effects=eff, ret=res_t, params=", ".join(p["type"] for p in ps))
        h_fields.append(cp("holdField").format(type=fn_t, name=mname))
        h_params.append(f"{fn_t} {mname}")
        h_assigns.append(cp("holdAssign").format(name=mname))
        h_args.append(mname)
        disp_n, tramp_n = f"_disp_{name}_{mname}", f"_tramp_{name}_{mname}"
        extra_p = "".join(f", {p['type']} {p['name']}" for p in ps)
        blocks.append(cp("dispFn").format(attrs=eff, raw_result=res_t, name=disp_n, ctx_type=holder,
                                          ctx_name="cb_hold", extra_params=extra_p, pre="",
                                          ret_pfx="" if res_t == raw_void else cp("dispRetPfx"),
                                          callee=f"cb_hold.{mname}", args=", ".join(p["name"] for p in ps)))
        t_head = ([cp("cbObjcSelf").format(name="self_obj"), cp("cbObjcCmd").format(name="cmd_sel")] if is_objc
                  else [cp("cbComSelf").format(name="self_obj")])
        t_ps = t_head + [cp("cbParam").format(c_type=p["c_type"], raw_type=p["type"], name=p["name"]) for p in ps]
        closed_r = _norm_closed(m.get("closed-value", ""), res_t == raw_void, surf)
        blocks.append(cp("trampDecl").format(c_result=c_res, fallback=closed_r, dispatch=disp_n, raw_result=res_t,
                                             name=tramp_n, params=", ".join(t_ps)))
        rep_ps = [{"name": p["name"], "c_type": p["c_type"], "type": p["type"]} for p in ps]
        if is_objc:
            e_str = m.get("encoding", "") or _objc_encoding(res_t, ps, enc, raw_ptr)
            if not isinstance(e_str, str) or not OBJC_ENC_RE.match(e_str):
                raise BindingError("E0144", f"delegate '{name}.{mname}' has unsafe ObjC encoding '{e_str}'")
            m_entries.append(cp("objcMethod").format(selector=sel, encoding=e_str, tramp=tramp_n))
            rep_ms.append({"name": mname, "selector": sel, "encoding": e_str, "c_result": c_res,
                           "result": res_t, "closed_value": closed_r, "params": rep_ps})
        else:
            m_entries.append(cp("comMethod").format(tramp=tramp_n))
            rep_ms.append({"name": mname, "c_result": c_res, "result": res_t,
                           "closed_value": closed_r, "params": rep_ps})
    blocks.insert(0, cp("holdClass").format(name=holder, fields="\n".join(h_fields),
                                            params=", ".join(h_params), assigns="\n".join(h_assigns)))
    m_suffix = "".join(f", {e}" for e in m_entries)
    hp, hc = spec.get("handle-pattern", ""), spec.get("handle-c-type", "")
    if is_objc:
        p_suffix = "".join(f", {cp('objcProto').format(name=p)}" for p in protos)
        blocks.append(cp("objcDecl").format(cls_name=spec["objc-name"], super_name=sup, protos=p_suffix,
                                            factory=factory, methods=m_suffix))
    else:
        iid_s = ", ".join(cp("comIid").format(bytes=parse_guid_bytes(u)) for u in spec.get("iids", ()))
        blocks.append(cp("comDecl").format(iids=iid_s, factory=factory, methods=m_suffix))
    blocks.append(cp("sinkClass").format(name=name, params=", ".join(h_params), holder=holder,
                                         args=", ".join(h_args), factory=factory,
                                         release=cp("objcRelease" if is_objc else "comRelease")))
    if is_objc:
        return blocks, {"name": name, "objc_name": spec["objc-name"], "super": sup, "protocols": protos,
                        "thread": thread, "handle_pattern": hp, "handle_c_type": hc, "methods": rep_ms}
    return blocks, {"name": name, "iids": list(spec.get("iids", ())),
                    "handle_pattern": hp, "handle_c_type": hc, "methods": rep_ms}


def emit_extras(surf: Surface, conv: Convention, entry: dict, mod: ClassifiedModule, unit: RawUnit,
                reserved: frozenset[str], scalar_types: frozenset[str],
                type_ranges: dict[str, tuple[int, int]], signed_types: frozenset[str] = frozenset(),
                int_types: frozenset[str] = frozenset(), float_types: frozenset[str] = frozenset(),
                valid_views: dict[str, str] | None = None) -> tuple[list[str], dict]:
    """Emits safe btrc blocks and canonical report data for records, callbacks, delegates, and COM."""
    blocks, emitted_hlp = [], {}
    views, _ = (valid_views, frozenset()) if valid_views is not None else collect_views_and_cbs(entry, surf)
    handle_meta = bhand.build_handle_meta(entry, mod, surf, conv)
    used_top = ({f.safe_name for f in mod.functions} | {c.name for c in mod.consts}
                | {e[0] for e in mod.enums} | {h.name for h in mod.handles.values() if not h.is_synthetic})
    mat_h = lambda hn: bhand.materialize_conv_handle(hn, conv, mod, surf, handle_meta, unit, used_top, reserved)
    val_recs = {x["name"]: norm_c_abi(x["c-type"], "record type")
                for x in entry.get("records", ()) if x.get("by-value")}
    cb_names = {c["name"] for c in entry.get("callbacks", ()) if c.get("mode", "c") == "c"}
    cb_ctx_names = {c["name"] for c in entry.get("callbacks", ())
                    if c.get("mode", "c") == "c" and not c.get("contextless")}
    rep = {"records": [], "handle_arrays": [], "callbacks": [], "delegates": [], "com_sinks": [], "com_calls": []}
    for key in ("callbacks", "handle-arrays", "records", "delegates", "com-sinks", "com-calls"):
        items = order_records(list(entry.get(key, ()))) if key == "records" else entry.get(key, ())
        for it in items:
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
                bs, r = bhand.emit_handle_array(surf, conv, it, mod, unit, handle_meta, used_top, reserved, float_types)
            else:
                bs, r = (_emit_callback(surf, conv, it, mod, unit, reserved, scalar_types, type_ranges, used_top,
                                        views, handle_meta, mod.used_views, mat_h)
                         if key == "callbacks" else _emit_multi_sink(
                             surf, conv, "objc" if key == "delegates" else "com", it, unit, reserved, scalar_types,
                             type_ranges, used_top) if key in ("delegates", "com-sinks") else emit_com_call(
                             surf, conv, it, scalar_types, reserved, handle_meta, views, mod.used_views,
                             signed_types, int_types, float_types, used_top, mod, unit))
            blocks.extend(bs)
            rep[key.replace("-", "_")].append(r)
    rv, wv = surf.part("cb", "readViewName"), surf.part("cb", "writeViewName")
    all_views = (set(mod.used_views) | {rv for h in mod.handles.values() if h.memory in ("readOnly", "readWrite")}
                 | {wv for h in mod.handles.values() if h.memory == "readWrite"})
    if wv in all_views:
        all_views.add(rv)
    for vn in (rv, wv):
        check_bind(vn in all_views and vn in used_top, f"built-in view '{vn}' collides with existing symbol")
    return blocks, {k: v for k, v in rep.items() if v}
