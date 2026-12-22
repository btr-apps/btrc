"""Declarative C records, direct callback-taking C calls, and COM vtable calls.

Companion to `bind_cb.py`: renders safe `.btrc` record classes and call bridges exclusively from
`@surface` templates in `spec/language/bindings.btrd`.
"""

from __future__ import annotations

import re

from .bind_rules import check_status_compat, format_c_abi, resolve_alias, safe_param_name
from .conventions import C_ABI_RE, BindingError, ClassifiedModule, Convention, RawUnit, Surface

C_FIELD_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\Z")
C_FNPTR_TYPEDEF_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
C_FNPTR_ABS_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_ *]*\(\s*\*\s*\)\s*\([A-Za-z0-9_ *,.]*\)\Z")
PARAM_KEYS = frozenset({"name", "c-type", "type", "role"})
FIELD_KEYS = frozenset({"name", "btrc", "kind", "type", "c-type", "read-only", "max-len",
                        "callback", "ctx-field", "fn-c-type"})
CALL_KEYS = frozenset({"name", "symbol", "fn", "ctx", "fn-c-type"})
STATUS_TPL = {"errno": "checkErrno", "nonZero": "checkNonZero", "negative": "checkNeg",
              "winBool": "checkWinBool", "nullErrno": "checkNullErr", "wsa": "checkWsa",
              "nullWin": "checkNullWin", "invalidWin": "checkInvalidWin"}


def is_id(s: str) -> bool:
    return isinstance(s, str) and s.isascii() and s.isidentifier()


def is_pos_int(v) -> bool:
    return type(v) is int and v > 0


def valid_fnptr(s: str) -> bool:
    if not isinstance(s, str):
        return False
    norm = " ".join(s.split())
    return bool(C_FNPTR_TYPEDEF_RE.match(norm) or C_FNPTR_ABS_RE.match(norm))


def norm_c_abi(val: str, what: str) -> str:
    s = " ".join(str(val).split())
    if not C_ABI_RE.match(s):
        raise BindingError("E0144", f"unsafe C {what} '{val}'")
    return s


def check_c_helper(sym: str, owner: str, unit: RawUnit) -> None:
    if not is_id(sym):
        raise BindingError("E0144", f"{owner} has invalid C helper '{sym}'")
    hfn = unit.functions.get(sym)
    if (hfn is None or hfn.header_path is None or hfn.header_path in unit.objc_paths
            or hfn.header_path not in unit.c_included_paths):
        raise BindingError("E0144", f"{owner} helper '{sym}' is not declared in any C11-included header")


def check_scalar_type(bt: str, scalar_types: frozenset[str], raw_void: str, allow_void: bool, what: str) -> str:
    if not isinstance(bt, str) or bt not in scalar_types or (not allow_void and bt == raw_void):
        raise BindingError("E0144", f"invalid btrc scalar type '{bt}' on {what}")
    return bt


def resolve_scalar_result(c_raw: str, b_raw: str, conv: Convention, scalar_types: frozenset[str],
                          raw_void: str, what: str) -> tuple[str, str]:
    c_res = norm_c_abi(c_raw or raw_void, what)
    if "*" in c_res:
        raise BindingError("E0144", f"pointer C type '{c_res}' not allowed for scalar {what}")
    res_t = b_raw or (raw_void if c_res == raw_void else conv.type_maps.get(c_res, {}).get("to", ""))
    check_scalar_type(res_t, scalar_types, raw_void, True, what)
    if (c_res == raw_void) != (res_t == raw_void):
        raise BindingError("E0144", f"type mismatch between '{c_res}' and '{res_t}' on {what}")
    return c_res, res_t


def resolve_params(raw_ps: list, conv: Convention, surf: Surface, allow_ctx: bool,
                   scalar_types: frozenset[str], reserved: frozenset[str],
                   forbid_names: frozenset[str] = frozenset()) -> list[dict]:
    """Validates and normalizes parameter tables for callbacks, delegates, and COM entries."""
    if not isinstance(raw_ps, list):
        raise BindingError("E0144", "parameter list must be an array of tables")
    out, ctx_seen, seen_names, raw_void = [], False, set(), surf.part("module", "rawVoid")
    for idx, p in enumerate(raw_ps):
        if not isinstance(p, dict):
            raise BindingError("E0144", "entry parameter must be a table")
        if extra := sorted(set(p) - PARAM_KEYS):
            raise BindingError("E0144", f"unknown parameter field '{extra[0]}'")
        pname = p.get("name", f"arg{idx}")
        if not is_id(pname) or pname in reserved or pname in forbid_names or pname in seen_names:
            raise BindingError("E0144", f"invalid or colliding parameter name '{pname}'")
        seen_names.add(pname)
        role = p.get("role", "value")
        if role == "context":
            if not allow_ctx or ctx_seen:
                raise BindingError("E0144", f"invalid or duplicate context parameter '{pname}'")
            ctx_c = norm_c_abi(p.get("c-type", ""), "type")
            if "*" not in ctx_c:
                raise BindingError("E0144", f"context parameter '{pname}' requires pointer C type, got '{ctx_c}'")
            ctx_seen = True
            out.append({"name": pname, "role": "context", "c_type": ctx_c, "type": surf.part("module", "rawPtr")})
            continue
        if role != "value":
            raise BindingError("E0144", f"unknown parameter role '{role}' on '{pname}'")
        ct = norm_c_abi(p.get("c-type", ""), "type")
        if "*" in ct or ct == raw_void:
            raise BindingError("E0144", f"invalid C type '{ct}' for scalar parameter '{pname}'")
        bt = p.get("type", "") or conv.type_maps.get(ct, {}).get("to", "")
        check_scalar_type(bt, scalar_types, raw_void, False, f"parameter '{pname}'")
        out.append({"name": pname, "role": "value", "c_type": ct, "type": bt})
    return out


def _pascal(s: str) -> str:
    return (s[:1].upper() + s[1:]) if s else "Value"


def _reverse_c_type(bt: str, conv: Convention) -> str:
    for c_t, tm in conv.type_maps.items():
        if tm.get("to") == bt and C_ABI_RE.match(c_t):
            return c_t
    return ""


def emit_record(surf: Surface, conv: Convention, rec: dict, cb_names: set[str],
                emitted_hlp: dict[tuple[str, str], str], unit: RawUnit, scalar_types: frozenset[str],
                reserved: frozenset[str]) -> tuple[list[str], dict]:
    """Emits a safe RC-managed btrc wrapper class for one C record (`[[native.bindings.records]]`)."""
    cp = lambda k: surf.part("cb", k)
    name, ct = rec["name"], norm_c_abi(rec["c-type"], "record type")
    rel, dest = rec.get("release", ""), rec.get("destroy", "")
    alloc = bool(rec.get("alloc", not bool(rel)))
    if rel and alloc:
        raise BindingError("E0144", f"record '{name}' cannot combine 'release' with alloc = true")
    blocks, pins, methods, rep_fields, used_m, used_pins = [], [], [], [], {"close", "rawHandle", "takeRaw"}, set()
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    hlp_for: dict[str, str] = {}
    for sym in (dest, rel):
        if sym:
            check_c_helper(sym, f"record '{name}'", unit)
            if (sym, ct) not in emitted_hlp:
                used_n = sum(1 for s, _ in emitted_hlp if s == sym)
                emitted_hlp[(sym, ct)] = f"hlp_cb_{sym}" if used_n == 0 else f"hlp_cb_{sym}_{used_n}"
                ap = surf.part("module", "abiParam").format(c_type=f"{ct} *", raw_type=raw_ptr, name="h_raw")
                blocks.append(surf.part("module", "cBridge").format(
                    symbol=sym, c_result=raw_void, raw_result=raw_void, raw_name=emitted_hlp[(sym, ct)], raw_params=ap))
            hlp_for[sym] = emitted_hlp[(sym, ct)]
    raw_fields = rec.get("fields", ())
    if not isinstance(raw_fields, (list, tuple)):
        raise BindingError("E0144", f"record '{name}' fields must be a list of tables")
    for f in raw_fields:
        if not isinstance(f, dict) or not C_FIELD_RE.match(str(f.get("name", ""))):
            raise BindingError("E0144", f"record '{name}' has invalid field entry")
        if extra := sorted(set(f) - FIELD_KEYS):
            raise BindingError("E0144", f"record '{name}' field has unknown key '{extra[0]}'")
        fname, kind = f["name"], f.get("kind", "scalar")
        btrc = f.get("btrc", fname.split(".")[-1])
        if not is_id(btrc) or btrc in reserved or btrc in used_m:
            raise BindingError("E0144", f"record '{name}.{fname}' has invalid or colliding btrc name '{btrc}'")
        used_m.add(btrc)
        ro = bool(f.get("read-only", False))
        if kind == "scalar":
            bt = check_scalar_type(f.get("type", ""), scalar_types, raw_void, False, f"record '{name}.{fname}'")
            methods.append(cp("recGetScalar").format(type=bt, btrc=btrc, c_type=ct, field=fname))
            fct = ""
            if not ro:
                sname = f"set{_pascal(btrc)}"
                if sname in reserved or sname in used_m:
                    raise BindingError("E0144", f"record '{name}.{fname}' setter '{sname}' collides")
                used_m.add(sname)
                raw_fc = f.get("c-type", "") or _reverse_c_type(bt, conv)
                if not raw_fc:
                    raise BindingError("E0144", f"record '{name}.{fname}' requires explicit 'c-type'")
                fct = norm_c_abi(raw_fc, "field type")
                if "*" in fct or fct == raw_void:
                    raise BindingError("E0144", f"invalid C type '{fct}' on scalar '{name}.{fname}'")
                methods.append(cp("recSetScalar").format(setter=sname, type=bt, c_type=ct, field=fname, field_c=fct))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "type": bt, "read_only": ro, "c_type": fct})
        elif kind == "cstr":
            methods.append(cp("recGetCstr").format(btrc=btrc, c_type=ct, field=fname))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind})
        elif kind in ("wstr", "bytes"):
            ml = f.get("max-len")
            if not is_pos_int(ml):
                raise BindingError("E0144", f"record '{name}.{fname}' requires positive integer 'max-len'")
            if kind == "wstr":
                methods.append(cp("recGetWstr").format(btrc=btrc, c_type=ct, field=fname, max_len=ml, min_bytes=ml * 2))
            else:
                methods.append(cp("recGetBytes").format(btrc=btrc, c_type=ct, field=fname, max_len=ml))
                if not ro:
                    sname = f"set{_pascal(btrc)}"
                    if sname in reserved or sname in used_m:
                        raise BindingError("E0144", f"record '{name}.{fname}' setter '{sname}' collides")
                    used_m.add(sname)
                    methods.append(cp("recSetBytes").format(setter=sname, c_type=ct, field=fname, max_len=ml))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "max_len": ml, "read_only": ro})
        elif kind == "callback":
            cb_t, fn_c, ctx_f = f.get("callback", ""), f.get("fn-c-type", ""), f.get("ctx-field", "")
            if cb_t not in cb_names or not valid_fnptr(fn_c) or (ctx_f and not C_FIELD_RE.match(ctx_f)):
                raise BindingError("E0144", f"record '{name}.{fname}' has invalid callback spec")
            pin_id = fname.replace(".", "_")
            if pin_id in used_pins:
                raise BindingError("E0144", f"record '{name}' colliding pin field '{pin_id}'")
            used_pins.add(pin_id)
            pins.append(cp("recPinField").format(cb_type=cb_t, field=pin_id))
            ctx_set = cp("recSetCbCtx").format(c_type=ct, ctx_field=ctx_f) if ctx_f else ""
            methods.append(cp("recSetCb").format(btrc=btrc, cb_type=cb_t, field=pin_id, c_type=ct,
                                                 fn_c=" ".join(fn_c.split()), ctx_set=ctx_set))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "callback": cb_t,
                               "ctx_field": ctx_f, "fn_c_type": " ".join(fn_c.split())})
        else:
            raise BindingError("E0144", f"record '{name}.{fname}' has unknown kind '{kind}'")
    if alloc:
        dcall = cp("recDestroyCall").format(destroy_fn=hlp_for[dest]) if dest else ""
        dtor = cp("recFreeDtor").format(destroy_call=dcall)
    elif rel:
        dtor = surf.part("handle", "rcRelease").format(release_fn=hlp_for[rel])
        cm = "consumeClosesMethod" if rec.get("closes") else "consumeMethod"
        methods.append(surf.part("handle", cm).format(raw_type=raw_ptr, name=name))
    else:
        dtor = ""
    if rec.get("closes"):
        methods.append(cp("recCloseMethod").format(close_body=dtor or surf.part("handle", "noopRelease")))
    ctor = cp("recAllocCtor").format(name=name, c_type=ct) if alloc else cp("recWrapCtor").format(name=name)
    blocks.append(cp("recClass").format(name=name, pins="".join(pins), ctor=ctor, dtor_body=dtor,
                                        methods="".join(methods)))
    return blocks, {"name": name, "c_type": ct, "alloc": alloc, "destroy": dest, "release": rel,
                    "closes": bool(rec.get("closes")), "fields": rep_fields}


def emit_cb_call(surf: Surface, conv: Convention, cb_name: str, mode: str, call_spec: dict,
                 mod: ClassifiedModule, unit: RawUnit, reserved: frozenset[str],
                 type_ranges: dict[str, tuple[int, int]], used_top: set[str]) -> tuple[list[str], dict]:
    """Emits a safe wrapper for a C function accepting a declared callback token `(fn, ctx)` or block."""
    if not isinstance(call_spec, dict):
        raise BindingError("E0144", f"callback '{cb_name}' call entry must be a table")
    if extra := sorted(set(call_spec) - CALL_KEYS):
        raise BindingError("E0144", f"callback '{cb_name}' call has unknown key '{extra[0]}'")
    sym = call_spec.get("symbol", "")
    check_c_helper(sym, f"callback '{cb_name}' call", unit)
    fn, fn_p, ctx_p = unit.functions[sym], call_spec.get("fn", ""), call_spec.get("ctx", "")
    if fn.variadic:
        raise BindingError("E0144", f"callback call '{sym}' cannot target variadic C entry")
    cp, wp = lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k)
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    rb = surf.part("module", "rawBool")
    c_tok, ap = conv.first_token("const_tok"), surf.part("module", "abiParam")
    abi_ps, safe_ps, call_args, preps, rep_ps = [], [wp("param").format(type=cb_name, name="cb_tok")], [], [], []
    seen_fn, seen_ctx, fn_c_used, taken = False, not bool(ctx_p), "", set(reserved) | {"cb_tok", "raw_res"}
    for idx, p in enumerate(fn.params):
        pname = p.name or f"arg{idx}"
        sname = safe_param_name(pname, idx, taken)
        if pname == fn_p:
            seen_fn = True
            if mode == "objcBlock":
                abi_ps.append(ap.format(c_type=cp("cVoidPtr"), raw_type=raw_ptr, name=sname))
                call_args.append(cp("tokRawArg").format(name="cb_tok"))
                fn_c_used = cp("cVoidPtr")
            else:
                fct = call_spec.get("fn-c-type", "") or p.type.raw
                if not valid_fnptr(fct):
                    raise BindingError("E0144", f"callback call '{sym}' has unsafe fn C type '{fct}'")
                fn_c_used = " ".join(fct.split())
                abi_ps.append(ap.format(c_type=fn_c_used, raw_type=cp("foreignFn"), name=sname))
                call_args.append(cp("tokFnArg").format(name="cb_tok"))
        elif ctx_p and pname == ctx_p:
            seen_ctx = True
            pr = resolve_alias(p.type, unit, conv, lambda _r, _ct="": False, type_ranges, rb)
            if pr.pointers < 1 or pr.array_len is not None:
                raise BindingError("E0144", f"callback call '{sym}' ctx '{pname}' requires pointer C type")
            abi_ps.append(ap.format(c_type=norm_c_abi(format_c_abi(pr.raw, pr.c_tag, c_tok), "ctx"),
                                    raw_type=raw_ptr, name=sname))
            call_args.append(cp("tokSlotArg").format(name="cb_tok"))
        else:
            pr = resolve_alias(p.type, unit, conv, lambda _r, _ct="": False, type_ranges, rb)
            ct = norm_c_abi(format_c_abi(pr.raw, pr.c_tag, c_tok), "param")
            if pr.pointers == 0 and not pr.c_tag and pr.raw in conv.type_maps and (
                    bt := conv.type_maps[pr.raw]["to"]) != raw_void:
                abi_ps.append(ap.format(c_type=ct, raw_type=bt, name=sname))
                safe_ps.append(wp("param").format(type=bt, name=sname))
                call_args.append(sname)
                rep_ps.append({"name": sname, "c_type": ct, "type": bt})
            elif (h := next((x for x in mod.handles.values() if x.c_type == ct), None)) is not None:
                abi_ps.append(ap.format(c_type=ct, raw_type=h.raw_type, name=sname))
                safe_ps.append(wp("param").format(type=h.name, name=sname))
                preps.append(cp("handlePrep").format(raw_type=h.raw_type, name=sname))
                call_args.append(f"{sname}_raw")
                rep_ps.append({"name": sname, "c_type": ct, "type": h.name})
            else:
                raise BindingError("E0144", f"callback call '{sym}' param '{pname}' ({p.type.raw}) not bindable")
    if not seen_fn or not seen_ctx:
        raise BindingError("E0144", f"callback call '{sym}' missing fn/ctx parameter")
    rr = resolve_alias(fn.result, unit, conv, lambda _r, _ct="": False, type_ranges, rb)
    if rr.pointers > 0 or rr.c_tag or rr.raw not in conv.type_maps:
        raise BindingError("E0144", f"callback call '{sym}' result '{fn.result.raw}' not bindable")
    r_ct, r_bt = norm_c_abi(format_c_abi(rr.raw, rr.c_tag, c_tok), "result"), conv.type_maps[rr.raw]["to"]
    out_name = call_spec.get("name", sym)
    if not is_id(out_name) or out_name in reserved or out_name in used_top:
        raise BindingError("E0144", f"invalid or colliding callback call name '{out_name}'")
    used_top.add(out_name)
    raw_name = f"raw_cb_{out_name}"
    bridge = surf.part("module", "cBridge").format(symbol=sym, c_result=r_ct, raw_result=r_bt,
                                                   raw_name=raw_name, raw_params=", ".join(abi_ps))
    if r_bt == raw_void:
        wrap = cp("comCallVoid").format(name=out_name, params=", ".join(safe_ps), preps="".join(preps),
                                        raw_name=raw_name, args=", ".join(call_args), checks="")
    else:
        wrap = cp("comCallRet").format(
            ret_type=r_bt, name=out_name, params=", ".join(safe_ps), preps="".join(preps), raw_result=r_bt,
            raw_name=raw_name, args=", ".join(call_args), checks="", ret=wp("retStmt").format(expr="raw_res") + "\n")
    return [bridge, wrap], {"name": out_name, "symbol": sym, "fn": fn_p, "ctx": ctx_p,
                            "fn_c_type": fn_c_used, "c_result": r_ct, "result": r_bt, "params": rep_ps}


def emit_com_call(surf: Surface, conv: Convention, spec: dict, scalar_types: frozenset[str],
                  reserved: frozenset[str], ptr_handles: set[str], signed_types: frozenset[str],
                  int_types: frozenset[str], used_top: set[str]) -> tuple[list[str], dict]:
    """Emits a safe `@externComCall` vtable bridge and wrapper for one `[[native.bindings.com-calls]]` entry."""
    cp, wp = lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k)
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    name, handle, slot = spec["name"], spec["handle"], spec["slot"]
    if name in reserved or name in used_top:
        raise BindingError("E0144", f"com-call '{name}' collides with reserved or existing symbol")
    if handle not in ptr_handles:
        raise BindingError("E0144", f"com-call '{name}' references unknown or non-pointer handle '{handle}'")
    used_top.add(name)
    c_res, res_t = resolve_scalar_result(spec.get("c-result", ""), spec.get("result", ""), conv, scalar_types,
                                         raw_void, f"com-call '{name}' result")
    ps = resolve_params(spec.get("params", []), conv, surf, False, scalar_types, reserved,
                        frozenset({"target", "target_raw", "raw_res", "err_code"}))
    ap = surf.part("module", "abiParam")
    raw_ps = [ap.format(c_type=cp("cVoidPtr"), raw_type=raw_ptr, name="target_raw")]
    safe_ps, args = [wp("param").format(type=handle, name="target")], ["target_raw"]
    preps = [cp("handlePrep").format(raw_type=raw_ptr, name="target")]
    for p in ps:
        raw_ps.append(ap.format(c_type=p["c_type"], raw_type=p["type"], name=p["name"]))
        safe_ps.append(wp("param").format(type=p["type"], name=p["name"]))
        args.append(p["name"])
    raw_name = f"raw_com_{name}"
    bridge = cp("comCallBridge").format(slot=slot, c_result=c_res, raw_result=res_t, raw_name=raw_name,
                                        raw_params=", ".join(raw_ps))
    st, chk = spec.get("status", ""), ""
    if st and st != "none":
        if st not in STATUS_TPL:
            raise BindingError("E0144", f"com-call '{name}' has unknown status '{st}'")
        ret_role = "unit" if res_t == raw_void else "scalar"
        if check_status_compat(st, "c_fn", ret_role, res_t, raw_ptr, signed_types, int_types):
            raise BindingError("E0144", f"com-call '{name}' status '{st}' incompatible with '{res_t}'")
        chk = wp(STATUS_TPL[st]).format(fail_val="-1", ok_val="0", op=name) + "\n"
    if res_t == raw_void:
        wrap = cp("comCallVoid").format(name=name, params=", ".join(safe_ps), preps="".join(preps),
                                        raw_name=raw_name, args=", ".join(args), checks=chk)
    else:
        consumes = st in ("negative", "nonZero", "winBool")
        ret_t = raw_void if consumes else res_t
        ret_s = "" if consumes else (wp("retStmt").format(expr="raw_res") + "\n")
        wrap = cp("comCallRet").format(ret_type=ret_t, name=name, params=", ".join(safe_ps), preps="".join(preps),
                                       raw_result=res_t, raw_name=raw_name, args=", ".join(args),
                                       checks=chk, ret=ret_s)
    return [bridge, wrap], {"name": name, "handle": handle, "slot": slot, "c_result": c_res, "result": res_t,
                            "status": st, "params": [{"name": p["name"], "c_type": p["c_type"], "type": p["type"]}
                                                     for p in ps]}
