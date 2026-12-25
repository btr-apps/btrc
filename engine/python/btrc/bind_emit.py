"""Safe `.btrc` binding source emitter driven exclusively by `spec/language/bindings.btrd` `@surface`."""

from __future__ import annotations

from . import bind_load, bind_memory as bmem, bind_report as brep
from .bind_const import check_c_sym, emit_const
from .bind_report import check_lit as _check_lit
from .bind_rec import valid_fnptr
from .bind_rules import format_c_abi
from .conventions import (C_ABI_RE, BindingError, BoundFunc, BoundParam, ClassifiedModule, Convention,
                          HandleSpec, RawUnit, Surface)

COPIES = ("text", "copy", "str_array")
ABI_PARAMS = {"const_ptr": "abiPtrParam", "in_union": "abiUnionParam", "out_valrec": "abiOutStructParam",
              "in_records": "abiArrayParam", "inout_records": "abiInoutArrayParam", "c_constant": "abiConstantParam"}


def _check_c_abi(val: str, what: str = "abi") -> str:
    if not (C_ABI_RE.match(val) or valid_fnptr(val)):
        raise BindingError("E0144", f"unsafe C {what} '{val}'")
    return val


def _emit_helper(surf: Surface, conv: Convention, reader_kind: str, sym: str, unit: RawUnit, raw_ret: str,
                 c_ret: str, raw_arg: str, c_arg: str, emitted: set[str], explicit_c_arg: bool = False) -> str | None:
    if not sym or sym in emitted:
        return None
    emitted.add(sym)
    hname, ap = brep.hlp_name(sym), surf.part("module", "abiParam")
    if reader_kind != "c":
        p_str = ap.format(c_type=_check_lit(raw_arg, "abi"), raw_type=raw_arg, name="h_raw")
        tpl = "jniHelperBridge" if reader_kind == "java" else "wasmHelperBridge"
        return surf.part("module", tpl).format(symbol=_check_lit(sym, "symbol"), raw_result=raw_ret,
                                               raw_name=hname, raw_params=p_str)
    fn = unit.functions.get(sym)
    actual_c_ret = fn.result.raw if fn is not None else c_ret
    actual_c_arg = (c_arg if (explicit_c_arg or fn is None or not fn.params)
                    else format_c_abi(fn.params[0].type.raw, fn.params[0].type.c_tag, conv.first_token("const_tok")))
    p_str = ap.format(c_type=_check_c_abi(actual_c_arg), raw_type=raw_arg, name="h_raw")
    return surf.part("module", "cBridge").format(symbol=check_c_sym(sym), c_result=_check_c_abi(actual_c_ret),
                                                 raw_result=raw_ret, raw_name=hname, raw_params=p_str)


def _abi_order(fn: BoundFunc, unit: RawUnit) -> list[tuple[int, BoundParam | str, str, str, bool]]:
    orig = unit.functions.get(fn.sym_key) or unit.functions.get(fn.name)
    slots: list[tuple[int, BoundParam | str, str, str, bool]] = [
        (p.orig_idx, p, p.c_type, "", False) for p in fn.params if p.role != "objc_self"
    ]
    for p in fn.params:
        if p.role in ("buffer", "inout_buffer") and p.paired_idx >= 0:
            lc = p.len_c_type or (orig.params[p.paired_idx].type.raw
                                  if orig and p.paired_idx < len(orig.params) else "")
            if lc:
                slots.append((p.paired_idx, p.name, lc, p.len_type, p.role == "inout_buffer"))
    slots.sort(key=lambda item: item[0])
    return slots


def _where(fn: BoundFunc) -> dict[str, str]:
    return {k: (_check_c_abi(v) if k in ("object", "functions") else _check_lit(v, k)) for k, v in fn.method.items()}


def emit_extern(surf: Surface, conv: Convention, fn: BoundFunc, unit: RawUnit) -> str:
    ap, ptr = surf.part("module", "abiParam"), surf.part("module", "rawPtr")
    raw_params = [surf.part("library", "atParam")] if fn.table else []
    if fn.kind == "objc_msg":
        o_id, o_sel = conv.first_token("objc_id"), conv.first_token("objc_sel")
        raw_params.append(ap.format(c_type=_check_c_abi(o_id) if o_id else ptr, raw_type=ptr, name="recv_obj"))
        raw_params.append(ap.format(c_type=_check_c_abi(o_sel) if o_sel else ptr, raw_type=ptr, name="cmd_sel"))
    is_c = fn.kind in ("c_fn", "objc_msg")
    chk_abi = _check_c_abi if is_c else (lambda v: _check_lit(v, "abi"))
    ordered = (_abi_order(fn, unit) if is_c
               else [(p.orig_idx, p, p.c_type, "", False) for p in fn.params])
    raw_i64, addr_t = surf.part("module", "rawI64"), surf.part("module", "addrType")
    for _, item, c_type, len_btrc, is_inout in ordered:
        if isinstance(item, BoundParam):
            plain = "abiInoutParam" if item.role in ("inout_scalar", "out_scalar") else "abiParam"
            raw_params.append(surf.part("module", ABI_PARAMS.get(item.check, plain)).format(
                c_type=chk_abi(item.c_type), raw_type=item.raw_type, name=item.name, count=item.count))
        else:
            len_t = (addr_t.format(elem=len_btrc) if is_inout
                     else ((len_btrc or raw_i64) if fn.kind == "objc_msg" else raw_i64))
            tpl = surf.part("module", "abiInoutParam") if is_inout else ap
            raw_params.append(tpl.format(c_type=chk_abi(c_type), raw_type=len_t, name=f"{item}_len"))
    jni_tpl = "jniCtorBridge" if fn.name == "<init>" else ("jniClsBridge" if fn.is_static else "jniInstBridge")
    bridges = {"c_fn": "cBridge", "objc_msg": "objcBridge", "jvm_fn": jni_tpl}
    sym_s = check_c_sym(fn.name) if fn.kind == "c_fn" else _check_lit(fn.name, "symbol")
    bridge = "pointerBridge" if fn.table else "methodBridge" if fn.method else bridges.get(fn.kind, "wasmBridge")
    return surf.part("module", bridge).format(
        **_where(fn),
        owner=_check_lit(fn.owner, "owner"), symbol=sym_s, sig=_check_lit(fn.jni_sig, "sig"),
        c_result=chk_abi(fn.c_result), raw_result=fn.raw_result, raw_name=fn.raw_name,
        raw_params=", ".join(raw_params),
    )


def emit_func(surf: Surface, fn: BoundFunc, handles: dict[str, HandleSpec], float_types: frozenset[str],
               type_ranges: dict[str, tuple[int, int]] | None = None,
               valrec_types: frozenset[str] = frozenset(), loaded: RawUnit | None = None) -> str:
    wp = lambda k: surf.part("wrapper", k)
    raw_i64, raw_ptr = surf.part("module", "rawI64"), surf.part("module", "rawPtr")
    closes_ps = [p for p in fn.params if p.role == "handle" and p.ownership == "consumed"
                 and handles[p.handle].closes and handles[p.handle].ownership == "unique"]
    has_c = bool(closes_ps)
    safe_params, decls, preps, commits, outs, arg_by_idx = [], [], [], [], [], {}
    str_arrs, jni_refs, rt_guards, objc_recv = [], [], [], ""
    for p in fn.params:
        if p.role == "left_out":
            arg_by_idx[p.orig_idx] = wp("zeroPtr")
            continue
        if p.role in ("out_scalar", "out_handle", "out_view"):
            zero = (surf.part("cb", "valRecZeroStruct").format(type=p.elem_type) if p.check == "out_valrec"
                    else brep.zero_literal(surf, p.elem_type, float_types))
            decls.append(wp("outInit").format(raw_type=p.elem_type, name=p.name, zero=zero))
            arg_by_idx[p.orig_idx] = wp("outArg").format(name=p.name)
            outs.append(p)
            continue
        if p.role == "out_array":
            if has_c:
                decls.append(wp("outArrDecl").format(elem=p.elem_type, name=p.name))
                preps.append(wp("outArrFill").format(elem=p.elem_type, name=p.name, count=p.count))
                arg_by_idx[p.orig_idx] = wp("outArrRawArg").format(name=p.name)
            else:
                preps.append(wp("outArrInit").format(elem=p.elem_type, name=p.name, count=p.count))
                arg_by_idx[p.orig_idx] = wp("outArrArg").format(name=p.name)
            outs.append(p)
            continue
        if p.role != "callback_fn" or not p.elem_type:  # else its context is the parameter that takes it
            safe_params.append(wp("paramCloses" if p in closes_ps else "param").format(type=p.btrc_type, name=p.name))
        if p.check == "nonNegative":
            preps.append(wp("nonNegCheck").format(name=p.name, op=fn.name))
        elif p.check.startswith("choice_elem:"):
            preps.append(wp("choiceElemCheck").format(c_elem=_check_c_abi(p.check[12:]), elem=p.elem_type))
        if p.role == "text":
            if fn.kind == "jvm_fn":
                decls.append(wp("jniRefDecl").format(name=p.name))
                preps.append(wp("jniOptStrFill" if p.nullable else "jniStrFill").format(name=p.name, op=fn.name))
                arg_by_idx[p.orig_idx] = wp("jniRefArg").format(name=p.name)
                jni_refs.append(p.name)
            elif has_c or p.nullable:
                decls.append(wp("strDecl").format(name=p.name))
                preps.append(wp("optStrFill" if p.nullable else "strFill").format(name=p.name))
                arg_by_idx[p.orig_idx] = wp("optStrArg").format(name=p.name)
            else:
                preps.append(wp("strPrep").format(name=p.name))
                arg_by_idx[p.orig_idx] = wp("strArg").format(name=p.name)
        elif p.role == "jni_bytes":
            decls.append(wp("jniRefDecl").format(name=p.name))
            preps.append(wp("jniOptBytesFill" if p.nullable else "jniBytesFill").format(name=p.name, op=fn.name))
            arg_by_idx[p.orig_idx] = wp("jniRefArg").format(name=p.name)
            jni_refs.append(p.name)
        elif p.role == "wide_text":
            if p.nullable:
                decls.append(wp("optWideDecl").format(name=p.name))
                preps.append(wp("optWideFill").format(name=p.name, op=fn.name))
                arg_by_idx[p.orig_idx] = wp("optWideArg").format(name=p.name)
            else:
                preps.append(wp("wideCheck").format(name=p.name, op=fn.name))
                arg_by_idx[p.orig_idx] = wp("rangeArg").format(name=p.name)
        elif p.role == "str_array":
            decls.append(wp("strArrDecl").format(name=p.name))
            preps.append(wp("optStrArrFill" if p.nullable else "strArrFill").format(name=p.name))
            arg_by_idx[p.orig_idx] = wp("strArrArg").format(name=p.name)
            str_arrs.append(p.name)
        elif brep.emit_xplat_param(surf, fn, p, decls, preps, outs, arg_by_idx, type_ranges, rt_guards):
            pass
        elif p.role == "buffer":
            arg_by_idx[p.orig_idx] = wp("rangeArg").format(name=p.name)
            if p.paired_idx >= 0:
                if type_ranges and p.len_type:
                    lr = type_ranges.get(p.len_type)
                    if lr is not None and lr[1] < (1 << 63) - 1:
                        preps.append(wp("lenMaxCheck").format(name=p.name, max_val=lr[1], op=fn.name))
                len_t = (p.len_type or raw_i64) if fn.kind == "objc_msg" else raw_i64
                arg_by_idx[p.paired_idx] = (wp("rangeLenCast").format(len_type=len_t, name=p.name)
                                            if len_t != raw_i64 else wp("rangeLen").format(name=p.name))
        elif p.role in ("handle", "objc_self"):
            h = handles[p.handle]
            decls.append(wp("handleDecl").format(raw_type=h.raw_type, name=p.name,
                                                 zero=brep.zero_literal(surf, h.raw_type, float_types)))
            hk = ("optHandleValRt" if p.nullable else "handleValRt") if fn.realtime else (
                "optHandleVal" if p.nullable else "handleVal")
            preps.append(wp(hk).format(name=p.name))
            if fn.realtime and not p.nullable and h.raw_type == raw_ptr:
                rt_guards.append(wp("nullArg").format(name=p.name))
            if p.role == "objc_self":
                if p.ownership == "consumed" and h.ownership == "rc" and h.retain:
                    commits.append(wp("handleRetain").format(name=p.name, retain_fn=brep.hlp_name(h.retain)))
                objc_recv = wp("handleArg").format(name=p.name)
            else:
                if p.ownership == "consumed":
                    if h.ownership == "rc" and h.retain:
                        tpl = "optHandleRetain" if p.nullable else "handleRetain"
                        commits.append(wp(tpl).format(name=p.name, retain_fn=brep.hlp_name(h.retain)))
                    else:
                        commits.append(wp("optHandleTake" if p.nullable else "handleTake").format(name=p.name))
                arg_by_idx[p.orig_idx] = wp("handleArg").format(name=p.name)
        else:
            arg_by_idx[p.orig_idx] = p.name
    if fn.table or loaded is not None and fn.kind == "c_fn" and not fn.method:
        preps.insert(0, bind_load.check(surf, loaded, fn, outs, float_types, valrec_types))
    u_handles = [p for p in fn.params if p.role == "handle" and handles[p.handle].ownership == "unique"]
    for idx_a, pa in enumerate(u_handles):
        for pb in u_handles[idx_a + 1:]:
            if pa.handle == pb.handle and "consumed" in (pa.ownership, pb.ownership):
                if handles[pa.handle].raw_type == raw_ptr:
                    cond = wp("aliasPtrCond").format(a=pa.name, b=pb.name)
                else:
                    pfx = "".join(wp("aliasOpt").format(opt=x.name) for x in (pa, pb) if x.nullable)
                    cond = pfx + wp("aliasEqCond").format(a=pa.name, b=pb.name)
                preps.append(wp("aliasCheck").format(cond=cond, op=fn.name))
    args = [surf.part("library", "at").format(name=fn.safe_name)][:bool(fn.table)] + [
        arg_by_idx[idx] for idx in sorted(arg_by_idx)]
    if fn.kind == "objc_msg":
        recv = objc_recv or wp("objcClassRecv").format(owner=_check_lit(fn.owner, "owner"))
        args = [recv, wp("objcSel").format(selector=_check_lit(fn.name, "symbol")), *args]
    if fn.method:
        missing = wp("noMethod").format(**_where(fn), of=args[0])
        rt_guards.append(missing) if fn.realtime else preps.append(wp("mustHave").format(missing=missing, op=fn.name))
    lines = list(decls)
    body_lines: list[str] = []
    if has_c and preps:
        ind = "\n".join("\t" + ln for blk in preps for ln in blk.splitlines())
        cl_lines = "\n".join(wp("closeOptParam" if cp.nullable else "closeParam").format(name=cp.name)
                             for cp in closes_ps)
        body_lines.append(wp("guardBlock").format(body=ind, closes=cl_lines))
    else:
        body_lines.extend(preps)
    if rt_guards:
        zr = brep.rt_zero_return(surf, fn.ret_role, fn.ret_type, fn.ret_handle, outs, float_types, valrec_types)
        body_lines.extend(wp("rtGuard").format(missing=each, ret_zero=zr) for each in rt_guards)
    body_lines.extend(commits)
    if fn.status.get("check") == "endErrno":
        body_lines.append(wp("clearErrno"))
    if fn.raw_result == surf.part("module", "rawVoid"):
        body_lines.append(wp("callVoid").format(raw_name=fn.raw_name, args=", ".join(args)))
    else:
        body_lines.append(wp("callAssign").format(raw_result=fn.raw_result, raw_name=fn.raw_name,
                                                  args=", ".join(args)))
    pre_wrapped, pre_closes = set(), []
    for o in outs:
        if o.role == "out_handle":
            oh = handles[o.handle]
            if oh.raw_type == raw_ptr and oh.release and o.ownership != "borrowed":
                body_lines.append(brep.wrap_opt_handle(surf, oh.name, True, oh.retain,
                                                       f"{o.name}_out", f"{o.name}_wrap", False,
                                                       fn.length if oh.memory else ""))
                pre_wrapped.add(o.name)
                if oh.closes:
                    pre_closes.append(f"{o.name}_wrap")
    st_kinds = set(wp("statusKinds").split(","))
    if fn.status and (chk := fn.status.get("check", "")) in st_kinds:
        failed = (wp("nullRes") if fn.raw_result == raw_ptr else wp("failRes").format(
            fail_val=fn.status.get("fail", "-1")))
        st_blk = wp(f"status_{chk}").format(fail_val=fn.status.get("fail", "-1"), ok_val=fn.status.get("ok", "0"),
                                            op=fn.name, failed=failed)
        body_lines.append(wp("guardBlock").format(
            body="\n".join("\t" + ln for ln in st_blk.splitlines()),
            closes="\n".join(wp("closeOptParam").format(name=nm) for nm in pre_closes)) if pre_closes else st_blk)
    if has_c:
        body_lines.extend(wp("outArrGuard").format(name=o.name, op=fn.name) for o in outs if o.role == "out_array")
    ret_type, ret_lines = _emit_return(surf, fn, outs, handles, pre_wrapped)
    body_lines.extend(ret_lines)
    if str_arrs or jni_refs:
        ind = "\n".join("\t" + ln for blk in body_lines for ln in blk.splitlines())
        frees = "\n".join([*(wp("strArrFree").format(name=nm) for nm in str_arrs),
                           *(wp("jniRefFree").format(name=nm) for nm in jni_refs)])
        lines.append(wp("finallyBlock").format(body=ind, cleanups=frees))
    else:
        lines.extend(body_lines)
    attrs = ((wp("attrRealtime") if fn.realtime else "")
             + (wp("attrUi") if fn.thread == "ui" else "")
             + (wp("attrBlocking").format(kind=fn.blocking) if fn.blocking else ""))
    body = ("\n".join(lines) + "\n") if lines else ""
    return surf.main("wrapper").format(attrs=attrs, ret_type=ret_type, name=fn.safe_name,
                                       params=", ".join(safe_params), body=body)


def _wrap_handle(surf: Surface, h: HandleSpec, expr: str, out: str, nullable: bool, needs_ret: bool,
                 force_local: bool, length: str) -> tuple[list[str], str]:
    wp, length = lambda k: surf.part("wrapper", k), length if h.memory else ""
    if nullable:
        return [brep.wrap_opt_handle(surf, h.name, h.raw_type == surf.part("module", "rawPtr"),
                                     h.retain, expr, out, needs_ret, length)], out
    pre = [wp("retainStmt").format(retain_fn=brep.hlp_name(h.retain), expr=expr)] if needs_ret else []
    if force_local:
        return [*pre, wp("wrapHandleLocal").format(type=h.name, out=out, expr=expr + length)], out
    return pre, wp("wrapHandle").format(type=h.name, expr=expr + length)


def _wrap_primary(surf: Surface, fn: BoundFunc, handles: dict[str, HandleSpec],
                  force_local: bool = False) -> tuple[str, list[str], str]:
    wp = lambda k: surf.part("wrapper", k)
    if fn.ret_role == "handle":
        h = handles[fn.ret_handle]
        needs_ret = fn.ret_ownership == "borrowed" and h.ownership == "rc" and bool(h.retain)
        pl, pe = _wrap_handle(surf, h, "raw_res", "res_out", fn.ret_nullable, needs_ret, force_local, fn.length)
        if (not fn.ret_nullable and h.raw_type == surf.part("module", "rawPtr")
                and (fn.kind == "jvm_fn" or (fn.ret_tier == "manifest" and not fn.status))):
            pl = [wp("nullResGuard").format(op=fn.name), *pl]
        return fn.ret_type, pl, pe
    if fn.ret_role == "view":
        return fn.ret_type, [], wp("wrapHandle").format(type=fn.ret_handle, expr="raw_res" + fn.length)
    if fn.ret_role == "copy":
        return fn.ret_type, [wp("wrapCopy").format(length=fn.length, op=fn.name)], "res_out"
    if fn.ret_role == "str_array":
        listed = "raw_res" if fn.c_result.count("*") == 2 else wp("listBehind").format(list="raw_res")
        return fn.ret_type, [wp("wrapStrArray").format(list=listed)], "res_out"
    if fn.ret_role == "text":
        k = (("wrapOptJniText" if fn.ret_nullable else "wrapJniText") if fn.kind == "jvm_fn"
             else ("wrapOptText" if fn.ret_nullable else "wrapText"))
        return fn.ret_type, [wp(k).format(out="str_out", expr="raw_res", op=fn.name)], "str_out"
    if fn.ret_role == "jni_bytes":
        k = "wrapOptJniBytes" if fn.ret_nullable else "wrapJniBytes"
        return fn.ret_type, [wp(k).format(out="str_out", expr="raw_res", op=fn.name)], "str_out"
    return fn.ret_type, [], "raw_res"


def _emit_return(surf: Surface, fn: BoundFunc, outs: list[BoundParam],
                 handles: dict[str, HandleSpec], pre_wrapped: set[str] = frozenset()) -> tuple[str, list[str]]:
    wp, raw_ptr = lambda k: surf.part("wrapper", k), surf.part("module", "rawPtr")
    status_consumes = brep.consumes_result(fn.status, bool(outs))
    if outs:
        r_types, r_exprs, handle_pre, guard_pre, text_pre = [], [], [], [], []
        has_throw_after = any(o.role == "out_handle" and not o.nullable
                              and (o.name in pre_wrapped or handles[o.handle].raw_type == raw_ptr) for o in outs)
        if fn.ret_role != "unit" and not status_consumes:
            has_throw_after = has_throw_after or fn.ret_role in COPIES
            pt, pl, pe = _wrap_primary(surf, fn, handles, force_local=has_throw_after)
            r_types.append(pt)
            (text_pre if fn.ret_role in COPIES else handle_pre).extend(pl)
            r_exprs.append(pe)
        for o in outs:
            if o.role == "out_array":
                r_types.extend([o.elem_type] * o.count)
                r_exprs.extend(wp("outArrElem").format(name=o.name, idx=k) for k in range(o.count))
            elif o.role == "out_handle":
                r_types.append(o.btrc_type)
                oh, out_v = handles[o.handle], f"{o.name}_wrap"
                is_opt = o.nullable or oh.raw_type == raw_ptr
                if o.name not in pre_wrapped:
                    pl, out_v = _wrap_handle(surf, oh, f"{o.name}_out", out_v, is_opt,
                                             o.ownership == "borrowed" and bool(oh.retain), has_throw_after, fn.length)
                    handle_pre.extend(pl)
                if not o.nullable and (o.name in pre_wrapped or oh.raw_type == raw_ptr):
                    guard_pre.append(wp("outHandleGuard").format(out=out_v, op=fn.name))
                r_exprs.append(out_v)
            elif o.role == "out_view":
                r_types.append(o.handle)
                r_exprs.append(wp("wrapHandle").format(type=o.handle, expr=f"{o.name}_out{fn.length}"))
            elif o.role == "inout_buffer":
                r_types.append(o.len_type)
                r_exprs.append(f"{o.name}_out")
            else:
                r_types.append(o.btrc_type)
                r_exprs.append(f"{o.name}_out")
        pre_lines = [*handle_pre, *guard_pre, *text_pre]
        if len(r_types) == 1:
            return r_types[0], [*pre_lines, wp("retStmt").format(expr=r_exprs[0])]
        pt = surf.part("module", "pairType")
        return pt.format(elems=", ".join(r_types)), [*pre_lines, wp("retStmt").format(
            expr=pt.format(elems=", ".join(r_exprs)))]
    if fn.ret_role == "unit" or status_consumes:
        return surf.part("module", "rawVoid"), []
    pt, pl, pe = _wrap_primary(surf, fn, handles)
    return pt, [*pl, wp("retStmt").format(expr=pe)]


def emit_module(surf: Surface, conv: Convention, mod: ClassifiedModule, unit: RawUnit,
                float_types: frozenset[str] = frozenset(),
                type_ranges: dict[str, tuple[int, int]] | None = None,
                skip_handles: frozenset[str] = frozenset(), extra_blocks: list[str] = ()) -> str:
    """Renders the complete safe `.btrc` source for `mod` using `@surface` templates."""
    hdrs = [surf.part("module", "sysHeader" if is_sdk else "localHeader").format(
                header=_check_lit(h, "header", "<>" if is_sdk else ""))
            for h, is_sdk in mod.headers if mod.reader == "c" and (h, is_sdk) not in unit.objc_headers
            and not unit.declared]
    for macro in sorted(conv.syntax_set("processors") & conv.syntax_set("predefined")):
        hdrs.insert(0, surf.part("module", "processor").format(macro=macro))
    if conv.foreign:
        hdrs.insert(0, surf.part("module", "otherSystem").format(system=conv.foreign))
    hdrs += [surf.part("module", "declared").format(text=_check_lit(each, "declaration")) for each in unit.declared
             if '"' not in each or not each.startswith("#")]  # a constant text is in the module itself
    blocks, emitted_hlp, preludes = [], set(), set()
    raw_void = surf.part("module", "rawVoid")
    given = {name.strip(): rule for rule in conv.rules_of("runtime_prelude") for name in rule["symbols"].split(",")}
    for h in sorted(mod.handles.values(), key=lambda x: x.name):
        if h.name in skip_handles:
            continue
        for sym in (h.retain, h.release):
            rule = given.get(sym, {})
            if (ln := _emit_helper(surf, conv, mod.reader, sym, unit, raw_void, raw_void, h.raw_type, h.c_type,
                                   emitted_hlp, h.explicit_c_type)):
                blocks.append(ln)
                if rule and rule["role"] not in preludes:
                    preludes.add(rule["role"])
                    hdrs.append(surf.part("module", rule["role"]))
    blocks.extend(emit_extern(surf, conv, fn, unit) for fn in mod.functions)
    blocks.extend(bmem.emit_foreign_views(surf, mod.used_views))
    blocks.extend(bmem.emit_handle_class(surf, h, brep.hlp_name, float_types)
                  for h in sorted(mod.handles.values(), key=lambda x: x.name)
                  if h.name not in skip_handles and not h.module)
    blocks.extend(extra_blocks)
    for ename, under, variants in mod.enums:
        vlines = ",\n".join(surf.part("choice_set", "variant").format(name=vn, value=vv) for vn, vv in variants)
        blocks.append(surf.main("choice_set").format(name=ename, underlying=under, variants=vlines))
    blocks.extend(emit_const(surf, "" if unit.declared and c.kind == "cstr" else mod.reader, c, mod.handles)
                  for c in mod.consts)
    valrec_types = frozenset(tm["to"] for tm in conv.type_maps.values() if tm.get("valueRecord"))
    blocks.extend(emit_func(surf, fn, mod.handles, float_types, type_ranges, valrec_types, unit if mod.load else None)
                  for fn in mod.functions)
    for entry, of in mod.tables:
        blocks.extend(emit_extern(surf, conv, fn, unit) for fn in of)
        made = [emit_func(surf, fn, mod.handles, float_types, type_ranges, valrec_types, unit) for fn in of]
        blocks.append(bind_load.table(surf, conv, mod, unit, entry, of, made))
    if mod.load:
        blocks = bind_load.library(surf, mod, unit, blocks)
    shared = sorted({h.module for h in mod.handles.values()} - {""})
    return surf.main("module").format(module=mod.module, body="\n\n".join(blocks), headers="\n".join(
        [*(surf.part("module", "sharedClass").format(module=each) for each in shared), *hdrs]))
