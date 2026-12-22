"""Declarative C records, direct callback-taking C calls, and COM vtable calls.

Companion to `bind_cb.py`: renders safe `.btrc` record classes and call bridges exclusively from
`@surface` templates in `spec/language/bindings.btrd`.
"""

from __future__ import annotations

import re

from .bind_rules import format_c_abi, safe_ident
from .conventions import C_ABI_RE, BindingError, ClassifiedModule, Convention, RawUnit, Surface

C_FIELD_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\Z")
C_FNPTR_RE = re.compile(r"\A[A-Za-z0-9_ *(),]+\Z")
BTRC_T_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:<[A-Za-z0-9_]+>)?\Z")
STATUS_TPL = {"errno": "checkErrno", "nonZero": "checkNonZero", "negative": "checkNeg",
              "winBool": "checkWinBool", "nullErrno": "checkNullErr", "wsa": "checkWsa",
              "nullWin": "checkNullWin", "invalidWin": "checkInvalidWin"}


def is_id(s: str) -> bool:
    return isinstance(s, str) and s.isascii() and s.isidentifier()


def valid_fnptr(s: str) -> bool:
    if not isinstance(s, str) or not C_FNPTR_RE.match(s):
        return False
    depth = 0
    for ch in s:
        depth += (1 if ch == "(" else -1 if ch == ")" else 0)
        if depth < 0:
            return False
    return depth == 0


def norm_c_abi(val: str, what: str) -> str:
    s = " ".join(str(val).split())
    if not C_ABI_RE.match(s):
        raise BindingError("E0144", f"unsafe C {what} '{val}'")
    return s


def resolve_params(raw_ps: list, conv: Convention, surf: Surface, allow_ctx: bool) -> list[dict]:
    """Validates and normalizes parameter tables for callbacks, delegates, and COM entries."""
    out, ctx_seen = [], False
    for idx, p in enumerate(raw_ps):
        if not isinstance(p, dict):
            raise BindingError("E0144", "entry parameter must be a table")
        pname = p.get("name", f"arg{idx}")
        if not is_id(pname):
            raise BindingError("E0144", f"invalid parameter name '{pname}'")
        role = p.get("role", "value")
        if role == "context":
            if not allow_ctx or ctx_seen:
                raise BindingError("E0144", f"invalid or duplicate context parameter '{pname}'")
            ctx_seen = True
            out.append({"name": pname, "role": "context", "c_type": norm_c_abi(p.get("c-type", ""), "type"),
                        "type": surf.part("module", "rawPtr")})
            continue
        if role != "value":
            raise BindingError("E0144", f"unknown parameter role '{role}' on '{pname}'")
        ct = norm_c_abi(p.get("c-type", ""), "type")
        bt = p.get("type", "") or conv.type_maps.get(ct, {}).get("to", "")
        if not bt or not BTRC_T_RE.match(bt):
            raise BindingError("E0144", f"invalid parameter btrc type '{bt}' on '{pname}'")
        out.append({"name": pname, "role": "value", "c_type": ct, "type": bt})
    return out


def _pascal(s: str) -> str:
    return (s[:1].upper() + s[1:]) if s else "Value"


def emit_record(surf: Surface, rec: dict, cb_names: set[str], emitted_hlp: set[str]) -> tuple[list[str], dict]:
    """Emits a safe RC-managed btrc wrapper class for one C record (`[[native.bindings.records]]`)."""
    cp = lambda k: surf.part("cb", k)
    name, ct = rec["name"], norm_c_abi(rec["c-type"], "record type")
    rel, dest = rec.get("release", ""), rec.get("destroy", "")
    alloc = bool(rec.get("alloc", not bool(rel)))
    blocks, pins, methods, rep_fields = [], [], [], []
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    for sym in (dest, rel):
        if sym and sym not in emitted_hlp:
            if not is_id(sym):
                raise BindingError("E0144", f"record '{name}' has invalid helper '{sym}'")
            emitted_hlp.add(sym)
            ap = surf.part("module", "abiParam").format(c_type=f"{ct} *", raw_type=raw_ptr, name="h_raw")
            blocks.append(surf.part("module", "cBridge").format(
                symbol=sym, c_result=raw_void, raw_result=raw_void, raw_name=f"hlp_cb_{sym}", raw_params=ap))
    for f in rec.get("fields", ()):
        if not isinstance(f, dict) or not C_FIELD_RE.match(str(f.get("name", ""))):
            raise BindingError("E0144", f"record '{name}' has invalid field entry")
        fname, kind = f["name"], f.get("kind", "scalar")
        btrc = f.get("btrc", fname.split(".")[-1])
        if not is_id(btrc):
            raise BindingError("E0144", f"record '{name}.{fname}' has invalid btrc name '{btrc}'")
        if kind == "scalar":
            bt = f.get("type", "")
            if not bt or not BTRC_T_RE.match(bt):
                raise BindingError("E0144", f"record '{name}.{fname}' requires valid 'type'")
            methods.append(cp("recGetScalar").format(type=bt, btrc=btrc, c_type=ct, field=fname))
            if not f.get("read-only"):
                fct = norm_c_abi(f.get("c-type", bt), "field type")
                methods.append(cp("recSetScalar").format(
                    setter=f"set{_pascal(btrc)}", type=bt, c_type=ct, field=fname, field_c=fct))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "type": bt})
        elif kind == "cstr":
            methods.append(cp("recGetCstr").format(btrc=btrc, c_type=ct, field=fname))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind})
        elif kind in ("wstr", "bytes"):
            ml = f.get("max-len")
            if not isinstance(ml, int) or ml <= 0:
                raise BindingError("E0144", f"record '{name}.{fname}' requires positive integer 'max-len'")
            methods.append(cp("recGetWstr" if kind == "wstr" else "recGetBytes").format(
                btrc=btrc, c_type=ct, field=fname, max_len=ml))
            if kind == "bytes" and not f.get("read-only"):
                methods.append(cp("recSetBytes").format(
                    setter=f"set{_pascal(btrc)}", c_type=ct, field=fname, max_len=ml))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "max_len": ml})
        elif kind == "callback":
            cb_t, fn_c, ctx_f = f.get("callback", ""), f.get("fn-c-type", ""), f.get("ctx-field", "")
            if cb_t not in cb_names or not valid_fnptr(fn_c) or (ctx_f and not C_FIELD_RE.match(ctx_f)):
                raise BindingError("E0144", f"record '{name}.{fname}' has invalid callback spec")
            pin_id = fname.replace(".", "_")
            pins.append(cp("recPinField").format(cb_type=cb_t, field=pin_id))
            ctx_set = cp("recSetCbCtx").format(c_type=ct, ctx_field=ctx_f) if ctx_f else ""
            methods.append(cp("recSetCb").format(btrc=btrc, cb_type=cb_t, field=pin_id, c_type=ct,
                                                 fn_c=fn_c, ctx_set=ctx_set))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "callback": cb_t, "ctx_field": ctx_f})
        else:
            raise BindingError("E0144", f"record '{name}.{fname}' has unknown kind '{kind}'")
    if alloc:
        dcall = cp("recDestroyCall").format(destroy_fn=f"hlp_cb_{dest}") if dest else ""
        dtor = cp("recFreeDtor").format(destroy_call=dcall)
    elif rel:
        dtor = surf.part("handle", "rcRelease").format(release_fn=f"hlp_cb_{rel}")
    else:
        dtor = ""
    if rec.get("closes"):
        methods.append(surf.part("handle", "closeMethod").format(
            close_body=dtor or surf.part("handle", "noopRelease")))
    ctor = cp("recAllocCtor").format(name=name, c_type=ct) if alloc else cp("recWrapCtor").format(name=name)
    blocks.append(cp("recClass").format(name=name, pins="".join(pins), ctor=ctor, dtor_body=dtor,
                                        methods="".join(methods)))
    return blocks, {"name": name, "c_type": ct, "alloc": alloc, "destroy": dest, "release": rel,
                    "closes": bool(rec.get("closes")), "fields": rep_fields}


def emit_cb_call(surf: Surface, conv: Convention, cb_name: str, mode: str, call_spec: dict,
                 mod: ClassifiedModule, unit: RawUnit, reserved: frozenset[str]) -> tuple[list[str], dict]:
    """Emits a safe wrapper for a C function accepting a declared callback token `(fn, ctx)` or block."""
    sym = call_spec.get("symbol", "")
    if not is_id(sym) or sym not in unit.functions:
        raise BindingError("E0144", f"callback '{cb_name}' call symbol '{sym}' not found in headers")
    fn, fn_p, ctx_p = unit.functions[sym], call_spec.get("fn", ""), call_spec.get("ctx", "")
    cp, wp = lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k)
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    c_tok, ap = conv.first_token("const_tok"), surf.part("module", "abiParam")
    abi_ps, safe_ps, call_args, preps = [], [wp("param").format(type=cb_name, name="cb_tok")], [], []
    seen_fn, seen_ctx = False, not bool(ctx_p)
    for idx, p in enumerate(fn.params):
        pname = p.name or f"arg{idx}"
        if pname == fn_p:
            seen_fn = True
            if mode == "objcBlock":
                abi_ps.append(ap.format(c_type=cp("cVoidPtr"), raw_type=raw_ptr, name=pname))
                call_args.append(cp("tokRawArg").format(name="cb_tok"))
            else:
                fct = call_spec.get("fn-c-type", "") or p.type.raw
                if not valid_fnptr(fct):
                    raise BindingError("E0144", f"callback call '{sym}' has unsafe fn C type '{fct}'")
                abi_ps.append(ap.format(c_type=fct, raw_type=cp("foreignFn"), name=pname))
                call_args.append(cp("tokFnArg").format(name="cb_tok"))
        elif ctx_p and pname == ctx_p:
            seen_ctx = True
            abi_ps.append(ap.format(c_type=norm_c_abi(p.type.raw, "ctx"), raw_type=raw_ptr, name=pname))
            call_args.append(cp("tokSlotArg").format(name="cb_tok"))
        else:
            sname = safe_ident(pname, reserved, f"arg{idx}")
            ct = norm_c_abi(format_c_abi(p.type.raw, p.type.c_tag, c_tok), "param")
            if p.type.pointers == 0 and p.type.raw in conv.type_maps:
                bt = conv.type_maps[p.type.raw]["to"]
                abi_ps.append(ap.format(c_type=ct, raw_type=bt, name=sname))
                safe_ps.append(wp("param").format(type=bt, name=sname))
                call_args.append(sname)
            elif (h := next((x for x in mod.handles.values() if x.c_type == ct), None)) is not None:
                abi_ps.append(ap.format(c_type=ct, raw_type=h.raw_type, name=sname))
                safe_ps.append(wp("param").format(type=h.name, name=sname))
                preps.append(cp("handlePrep").format(raw_type=h.raw_type, name=sname))
                call_args.append(f"{sname}_raw")
            else:
                raise BindingError("E0144", f"callback call '{sym}' param '{pname}' ({p.type.raw}) not bindable")
    if not seen_fn or not seen_ctx:
        raise BindingError("E0144", f"callback call '{sym}' missing fn/ctx parameter")
    r_ct = norm_c_abi(format_c_abi(fn.result.raw, fn.result.c_tag, c_tok), "result")
    r_bt = conv.type_maps.get(fn.result.raw, {}).get("to", "")
    if not r_bt:
        raise BindingError("E0144", f"callback call '{sym}' result '{fn.result.raw}' not bindable")
    out_name = call_spec.get("name", sym)
    if not is_id(out_name):
        raise BindingError("E0144", f"invalid callback call name '{out_name}'")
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
    return [bridge, wrap], {"name": out_name, "symbol": sym, "result": r_bt}


def emit_com_call(surf: Surface, conv: Convention, spec: dict) -> tuple[list[str], dict]:
    """Emits a safe `@externComCall` vtable bridge and wrapper for one `[[native.bindings.com-calls]]` entry."""
    cp, wp = lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k)
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    name, handle, slot = spec["name"], spec["handle"], spec["slot"]
    c_res = norm_c_abi(spec.get("c-result", raw_void), "com-call result")
    res_t = spec.get("result", "") or conv.type_maps.get(c_res, {}).get("to", raw_void)
    ps = resolve_params(spec.get("params", []), conv, surf, allow_ctx=False)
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
    return [bridge, wrap], {"name": name, "handle": handle, "slot": slot, "result": res_t, "status": st}
