"""Safe `.btrc` binding source emitter driven exclusively by `spec/language/bindings.btrd` `@surface`."""

from . import bind_load, bind_memory as bmem, bind_shared as bshare
from .bind_const import check_c_sym, emit_const
from .bind_shared import check_bind, check_lit as _check_lit
from .bind_params import valid_fnptr
from .bind_rules import OUT_ROLES, format_c_abi
from .conventions import (C_ABI_RE, NULL_CHECKS, BoundFunc, BoundParam, ClassifiedModule, Convention,
                          HandleSpec, RawUnit, Surface)

COPIES = ("text", "copy", "str_array")
LENGTHS = ("copy", "str_array", "view", "scalar")  # results that can be null where they're empty, or a plain address
SHAPES = {"objc_self": "handle", "out_scalar": "out", "out_handle": "out", "out_view": "out"}
ABI_PARAMS = {"const_ptr": "abiPtrParam", "in_union": "abiUnionParam", "out_struct": "abiOutStructParam",
              "in_structs": "abiArrayParam", "inout_structs": "abiInoutArrayParam", "c_constant": "abiConstantParam",
              "inside": "abiInsideParam"}


def _indented(blocks: list[str]) -> str:
    return "\n".join("\t" + line for block in blocks for line in block.splitlines())


def _check_c_abi(val: str, what: str = "abi") -> str:
    check_bind(not (C_ABI_RE.match(val) or valid_fnptr(val)), f"unsafe C {what} '{val}'")
    return val


def _emit_helper(surf: Surface, conv: Convention, reader_kind: str, sym: str, unit: RawUnit, raw_ret: str,
                 c_ret: str, raw_arg: str, c_arg: str, emitted: set[str], explicit_c_arg: bool = False) -> str | None:
    if not sym or sym in emitted:
        return None
    emitted.add(sym)
    hname, ap = bshare.hlp_name(sym), surf.part("module", "abiParam")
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
        if p.role in ("buffer", "text", "utf16", "inout_buffer", "handle") and p.paired_idx >= 0:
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
               else [(p.orig_idx, p, p.c_type, "", False) for p in sorted(fn.params, key=lambda each: each.orig_idx)])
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
        c_result=chk_abi(fn.c_result) + "?" * (fn.kind == "idl_fn" and fn.ret_nullable),
        raw_result=fn.raw_result, raw_name=fn.raw_name, raw_params=", ".join(raw_params),
    )


def emit_func(surf: Surface, fn: BoundFunc, handles: dict[str, HandleSpec], struct_types: frozenset[str],
              loaded: RawUnit | None) -> str:
    wp = lambda k: surf.part("wrapper", k)
    raw_i64, raw_ptr = surf.part("module", "rawI64"), surf.part("module", "rawPtr")
    closes_ps = [p for p in fn.params if p.role == "handle" and p.ownership == "consumed"
                 and handles[p.handle].closes and handles[p.handle].ownership == "unique"]
    has_c = bool(closes_ps)
    outs = [p for p in fn.params if p.role in OUT_ROLES]
    safe_params, decls, preps, commits, arg_by_idx, frees, rt_guards, objc_recv = [], [], [], [], {}, [], [], ""
    for p in fn.params:
        shape = SHAPES.get(p.role, p.role)
        if not (shape in ("left_out", "out", "out_array") or p.role == "callback_fn" and p.elem_type):
            safe_params.append(wp("paramCloses" if p in closes_ps else "param").format(type=p.btrc_type, name=p.name))
            if p.check == "nonNegative":
                preps.append(wp("nonNegCheck").format(name=p.name, op=fn.name))
            elif p.check.startswith("choice_elem:"):
                preps.append(wp("choiceElemCheck").format(c_elem=_check_c_abi(p.check[12:]), elem=p.elem_type))
        most = surf.ranges.get(p.len_type, (0, 1 << 63))[1]
        cast = p.len_type != raw_i64 and (p.role == "inout_buffer" or bool(p.len_type) and fn.kind == "objc_msg")
        given = {"name": p.name, "op": fn.name, "elem": p.elem_type, "count": p.count, "raw_type": p.raw_type,
                 "max_val": most, "len_type": p.len_type,
                 "own": wp("trueBool" if p.check == "own text" else "zeroBool"),
                 "length": wp("rangeLenCast" if cast else "rangeLen").format(len_type=p.len_type, name=p.name),
                 "zero": surf.part("cb", "valueZero").format(type=p.elem_type) if p.check == "out_struct"
                 else bshare.zero_literal(surf, p.elem_type or p.raw_type)}
        flags = [flag for flag, on in (("Kept", has_c or p.nullable), ("Most", most < (1 << 63) - 1),
                                       ("Opt", p.nullable), ("Rt", fn.realtime), ("Jvm", fn.kind == "jvm_fn")) if on]
        decl, prep, arg, paired, free = (bshare.piece(surf, shape, flags, each).format(**given)
                                         for each in ("Decl", "Prep", "Arg", "Paired", "Free"))
        for lines, line in ((decls, decl), (preps, prep), (frees, free)):
            lines.extend([line] * bool(line))
        if paired and p.paired_idx >= 0:
            arg_by_idx[p.paired_idx] = paired
        if p.role == "callback_fn":
            k = "tokRawArg" if p.raw_type == raw_ptr else "tokFnArg"
            arg = p.check or surf.part("cb", k).format(name=p.elem_type or p.name)
        if p.role == "objc_self":
            objc_recv = arg
        else:
            arg_by_idx[p.orig_idx] = arg or p.name
        if fn.realtime and not p.nullable and p.raw_type == raw_ptr and shape in ("handle", "callback_ctx"):
            rt_guards.append(wp("nullArg").format(name=p.name))
        if p.ownership == "consumed":
            h, opt = handles[p.handle], "optHandle" if p.nullable else "handle"
            if h.ownership == "rc" and h.retain:
                commits.append(wp(f"{opt}Retain").format(name=p.name, retain_fn=bshare.hlp_name(h.retain)))
            elif p.role != "objc_self":
                commits.append(wp(f"{opt}Take").format(name=p.name))
    if fn.table or loaded is not None and fn.kind == "c_fn" and not fn.method:
        preps.insert(0, bind_load.check(surf, loaded, fn, outs, struct_types))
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
    elif fn.newer and fn.kind == "objc_msg":
        missing, why = wp("noSelector").format(of=args[0], selector=args[1]), surf.part("library", "tooOld")
        rt_guards.append(missing) if fn.realtime else preps.append(surf.part("library", "check").format(
            absent=missing, op=fn.name, why=why.format(system=fn.newer)))
    lines = list(decls)
    body_lines: list[str] = []
    if has_c and preps:
        cl_lines = "\n".join(wp("closeOptParam" if cp.nullable else "closeParam").format(name=cp.name)
                             for cp in closes_ps)
        body_lines.append(wp("guardBlock").format(body=_indented(preps), closes=cl_lines))
    else:
        body_lines.extend(preps)
    if rt_guards:
        zr = bshare.rt_zero_return(surf, fn, outs, struct_types)
        body_lines.extend(wp("rtGuard").format(missing=each, ret_zero=zr) for each in rt_guards)
    body_lines.extend([*commits, *(surf.part("cb", "runs").format(name=each) for each in fn.runs)])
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
                body_lines.append(bshare.wrap_opt_handle(surf, oh.name, True, oh.retain,
                                                       f"{o.name}_out", f"{o.name}_wrap", False,
                                                       fn.length if oh.memory else ""))
                pre_wrapped.add(o.name)
                if oh.closes:
                    pre_closes.append(f"{o.name}_wrap")
    st_kinds = set(wp("statusKinds").split(","))
    if fn.status and (chk := fn.status.get("check", "")) in st_kinds:
        failed = (wp("nullRes") if fn.raw_result == raw_ptr else wp("failRes").format(
            fail_val=fn.status.get("fail", "-1")))
        own = f"status_{chk}Own" if "own" in fn.status and surf.has_part("wrapper", f"status_{chk}Own") else ""
        st_blk = wp(own or f"status_{chk}").format(
            fail_val=fn.status.get("fail", "-1"), ok_val=fn.status.get("ok", "0"), op=fn.name, failed=failed,
            text=fn.status.get("text", ""))
        body_lines.append(wp("guardBlock").format(
            body=_indented([st_blk]),
            closes="\n".join(wp("closeOptParam").format(name=nm) for nm in pre_closes)) if pre_closes else st_blk)
    if has_c:
        body_lines.extend(wp("outArrGuard").format(name=o.name, op=fn.name) for o in outs if o.role == "out_array")
    ret_type, ret_lines = _emit_return(surf, fn, outs, handles, pre_wrapped)
    body_lines.extend(ret_lines)
    if frees:
        lines.append(wp("finallyBlock").format(body=_indented(body_lines), cleanups="\n".join(frees)))
    else:
        lines.extend(body_lines)
    attrs = ((wp("attrRealtime") if fn.realtime else "")
             + (wp("attrUi") if fn.thread == "ui" else "")
             + bshare.waits(surf, fn.blocking))
    body = ("\n".join(lines) + "\n") if lines else ""
    return surf.main("wrapper").format(attrs=attrs, ret_type=ret_type, name=fn.safe_name,
                                       params=", ".join(safe_params), body=body)


def _wrap_handle(surf: Surface, h: HandleSpec, expr: str, out: str, nullable: bool, needs_ret: bool,
                 force_local: bool, length: str) -> tuple[list[str], str]:
    wp, length = lambda k: surf.part("wrapper", k), length if h.memory or h.lent or h.closer else ""
    if nullable:
        return [bshare.wrap_opt_handle(surf, h.name, h.raw_type == surf.part("module", "rawPtr"),
                                     h.retain, expr, out, needs_ret, length)], out
    pre = [wp("retainStmt").format(retain_fn=bshare.hlp_name(h.retain), expr=expr)] if needs_ret else []
    if force_local:
        return [*pre, wp("wrapHandleLocal").format(type=h.name, out=out, expr=expr + length)], out
    return pre, wp("wrapHandle").format(type=h.name, expr=expr + length)


def _wrap_primary(surf: Surface, fn: BoundFunc, handles: dict[str, HandleSpec],
                  force_local: bool = False) -> tuple[list[str], str]:
    wp = lambda k: surf.part("wrapper", k)
    # The header or the manifest says that this is never null. A system that gives null all the same ends the call here.
    guard = [wp("nullResGuard").format(op=fn.name)] * (fn.raw_result == surf.part("module", "rawPtr") and not (
        fn.ret_nullable or fn.ret_role in LENGTHS or fn.status.get("check") in NULL_CHECKS))
    if fn.ret_role == "handle":
        h = handles[fn.ret_handle]
        needs_ret = fn.ret_ownership == "borrowed" and h.ownership == "rc" and bool(h.retain)
        length = surf.part("handle", "lentArgument") if h.closer and fn.ret_ownership == "borrowed" else fn.length
        pl, pe = _wrap_handle(surf, h, "raw_res", "res_out", fn.ret_nullable, needs_ret, force_local, length)
        return guard + pl, pe
    listed = "raw_res" if fn.c_result.count("*") == 2 else wp("listBehind").format(list="raw_res")
    given = {"type": fn.ret_handle, "length": fn.length, "op": fn.name, "list": listed,
             "out": "str_out", "expr": "raw_res"}
    flags = [flag for flag, on in (("Opt", fn.ret_nullable), ("Jvm", fn.kind == "jvm_fn")) if on]
    pre, expr = (bshare.piece(surf, f"{fn.ret_role}Result", flags, each).format(**given) for each in ("Pre", "Expr"))
    return guard + [pre] * bool(pre), expr or "raw_res"


def _emit_return(surf: Surface, fn: BoundFunc, outs: list[BoundParam],
                 handles: dict[str, HandleSpec], pre_wrapped: set[str] = frozenset()) -> tuple[str, list[str]]:
    wp, raw_ptr = lambda k: surf.part("wrapper", k), surf.part("module", "rawPtr")
    ret_type, status_consumes = fn.emitted_result, bshare.consumes_result(fn.status, bool(outs))
    if outs:
        r_exprs, handle_pre, guard_pre, text_pre = [], [], [], []
        has_throw_after = any(o.role == "out_handle" and not o.nullable
                              and (o.name in pre_wrapped or handles[o.handle].raw_type == raw_ptr) for o in outs)
        if fn.ret_role != "unit" and not status_consumes:
            has_throw_after = has_throw_after or fn.ret_role in COPIES
            pl, pe = _wrap_primary(surf, fn, handles, force_local=has_throw_after)
            (text_pre if fn.ret_role in COPIES else handle_pre).extend(pl)
            r_exprs.append(pe)
        for o in outs:
            if o.role == "out_array":
                r_exprs.extend(wp("outArrElem").format(name=o.name, idx=k) for k in range(o.count))
            elif o.role == "out_handle":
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
                r_exprs.append(wp("wrapHandle").format(type=o.handle, expr=f"{o.name}_out{fn.length}"))
            else:
                r_exprs.append(f"{o.name}_out")
        pre_lines = [*handle_pre, *guard_pre, *text_pre]
        return ret_type, [*pre_lines, wp("retStmt").format(expr=bshare.together(surf, r_exprs))]
    if fn.ret_role == "unit" or status_consumes:
        return ret_type, []
    pl, pe = _wrap_primary(surf, fn, handles)
    return ret_type, [*pl, wp("retStmt").format(expr=pe)]


def emit_module(surf: Surface, conv: Convention, mod: ClassifiedModule, unit: RawUnit,
                extra_blocks: list[str] = ()) -> str:
    """Renders the complete safe `.btrc` source for `mod` using `@surface` templates."""
    hdrs = [surf.part("module", "sysHeader" if is_sdk else "localHeader").format(
                header=_check_lit(h, "header", "<>" if is_sdk else ""))
            for h, is_sdk in mod.headers if mod.reader == "c" and (h, is_sdk) not in unit.objc_headers
            and not unit.declared]
    for macro in sorted(conv.syntax_union("processors") & conv.syntax_union("predefined")):
        hdrs.insert(0, surf.part("module", "processor").format(macro=macro))
    hdrs += [surf.part("module", "declared").format(text=_check_lit(each, "declaration")) for each in unit.declared
             if '"' not in each or not each.startswith("#")]  # a constant text is in the module itself
    blocks, emitted_hlp, preludes = [], set(), set()
    raw_void = surf.part("module", "rawVoid")
    given = {name: rule for rule in conv.rules_of("runtime_prelude") for name in bshare.listed(rule, "symbols")}
    classes = sorted((h for h in mod.handles.values() if not h.is_synthetic), key=lambda x: x.name)
    for h in classes:
        ends = () if h.module else (h.closer, h.release)  # the module with the class ends an object
        for sym in (h.retain, *ends, h.lends):
            rule = given.get(sym, {})
            lends = bool(sym) and sym == h.lends
            if (ln := _emit_helper(surf, conv, mod.reader, sym, unit, raw_void, raw_void, h.raw_type,
                                   conv.first_token("objc_id") if lends else h.c_type,
                                   emitted_hlp, lends or h.explicit_c_type)):
                blocks.append(bshare.waits(surf, mod.waits.get(sym)) + ln)
                if rule and rule["role"] not in preludes:
                    preludes.add(rule["role"])
                    hdrs.append(surf.part("module", rule["role"]))
    blocks.extend(emit_extern(surf, conv, fn, unit) for fn in mod.functions)
    blocks += [surf.part("module", "respondsBridge")] * any(fn.newer and fn.kind == "objc_msg" for fn in mod.functions)
    blocks.extend(bmem.emit_foreign_views(surf, mod.used_views))
    blocks.extend(bmem.emit_handle_class(surf, h, mod.waits.get(h.release), conv.reader != "java") for h in classes
                  if not h.module)
    blocks.extend(extra_blocks)
    for ename, under, variants in mod.enums:
        vlines = ",\n".join(surf.part("choice_set", "variant").format(name=vn, value=vv) for vn, vv in variants)
        blocks.append(surf.main("choice_set").format(name=ename, underlying=under, variants=vlines))
    blocks.extend(emit_const(surf, "" if unit.declared and c.kind == "cstr" else mod.reader, c, mod.handles)
                  for c in mod.consts)
    struct_types = frozenset(tm["to"] for tm in conv.type_maps.values() if tm.get("value"))
    blocks.extend(emit_func(surf, fn, mod.handles, struct_types, unit if mod.load else None)
                  for fn in mod.functions)
    for entry, of in mod.tables:
        blocks.extend(emit_extern(surf, conv, fn, unit) for fn in of)
        made = [emit_func(surf, fn, mod.handles, struct_types, unit) for fn in of]
        blocks.append(bind_load.table(surf, conv, mod, unit, entry, of, made))
    if mod.load:
        blocks = bind_load.library(surf, mod, unit, blocks)
    shared = sorted({h.module for h in mod.handles.values()} - {""})
    return surf.main("module").format(module=mod.module, body="\n\n".join(blocks), headers="\n".join(
        [*(surf.part("module", "sharedClass").format(module=each) for each in shared), *hdrs]))
