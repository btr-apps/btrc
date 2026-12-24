"""Expanded `[[native.bindings.com-calls]]` and direct callback-taking C call emitters."""

from __future__ import annotations

from . import bind_handles as bhand, bind_rec as brec, bind_report as brep, bind_rules as br
from .bind_report import check_bind
from .conventions import BindingError, BoundParam, ClassifiedModule, Convention, RawUnit, Surface

COM_PARAM_KEYS = frozenset({"name", "role", "c-type", "type", "handle", "view", "elem", "nullable"})
COM_FORBID = frozenset({"target", "target_raw", "raw_res", "err_code", "res_out", "e_prep"})
COM_RT_FORBID = frozenset({"cstr", "wstr", "out_handle"})
CALL_KEYS = frozenset({"name", "symbol", "fn", "ctx", "fn-c-type", "nullable"})


def _opt(surf: Surface, inner: str, is_null: bool) -> str:
    return surf.part("module", "optType").format(inner=inner) if is_null else inner


def emit_com_call(surf: Surface, conv: Convention, spec: dict, scalar_types: frozenset[str],
                  reserved: frozenset[str], handle_meta: dict[str, dict], valid_views: dict[str, str],
                  used_views: set[str], signed_types: frozenset[str], int_types: frozenset[str],
                  float_types: frozenset[str], used_top: set[str],
                  mod: ClassifiedModule, unit: RawUnit) -> tuple[list[str], dict]:
    """Emits a safe `@externComCall` vtable bridge and wrapper for one `[[native.bindings.com-calls]]`."""
    cp, wp, mp = (lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k), lambda k: surf.part("module", k))
    raw_void, raw_ptr, raw_u16, raw_byte = mp("rawVoid"), mp("rawPtr"), mp("rawU16"), mp("rawByte")
    ap, addr_t, rng_t = mp("abiParam"), mp("addrType"), mp("rangeType")
    valrec_map = {tm["to"]: tm["foreign"] for tm in conv.type_maps.values() if tm.get("valueRecord")}
    valrec_types = frozenset(valrec_map)
    c_tok = conv.first_token("const_tok")
    names_valrec = lambda ct, bt: conv.type_maps.get(brep.c_base_type(ct, c_tok), {}).get("to") == bt
    mat_h = lambda hn: bhand.materialize_conv_handle(hn, conv, mod, surf, handle_meta, unit, used_top, reserved)
    name, handle, slot = spec["name"], spec["handle"], spec["slot"]
    rt, res_null = bool(spec.get("realtime", False)), bool(spec.get("nullable", False))
    check_bind(name in reserved or name in used_top, f"com-call '{name}' collides with reserved or existing symbol")
    thm = mat_h(handle)
    check_bind(thm is None or not thm["is_ptr"],
               f"com-call '{name}' references unknown or non-pointer handle '{handle}'")
    used_top.add(name)
    rh, rv, res_s = spec.get("result-handle", ""), spec.get("result-view", ""), spec.get("result", "")
    check_bind(sum(bool(x) for x in (res_s, rh, rv)) > 1, f"com-call '{name}' specifies conflicting result kinds")
    if rh:
        hm_r = mat_h(rh)
        check_bind(rt or hm_r is None or hm_r["ownership"] == "rec_alloc",
                   f"com-call '{name}' has invalid result-handle '{rh}'")
        c_res = brec.norm_c_abi(spec.get("c-result", "") or hm_r["c_type"] or cp("cVoidPtr"), "com result")
        raw_res, ret_role, ret_h, ret_type = hm_r["raw_type"], "handle", rh, _opt(surf, rh, res_null)
    elif rv:
        check_bind(rv not in valid_views, f"com-call '{name}' references unknown result-view '{rv}'")
        used_views.add(rv)
        c_res = brec.norm_c_abi(spec.get("c-result", "") or cp("cVoidPtr"), "com result")
        r_stars, r_bc, _, _ = brep.c_ptr_info(c_res, conv.first_token("const_tok"))
        check_bind(r_stars != 1 or (valid_views[rv] == "rw" and r_bc),
                   f"com-call '{name}' result-view '{rv}' incompatible with '{c_res}'")
        raw_res, ret_role, ret_h, ret_type = raw_ptr, "view", rv, rv
    elif res_s in valrec_map:
        c_res = brec.norm_c_abi(spec.get("c-result", "") or valrec_map[res_s], "com result")
        check_bind("*" in c_res, f"com-call '{name}' pointer C type '{c_res}' invalid for value record")
        raw_res, ret_role, ret_h, ret_type = res_s, "scalar", "", res_s
    else:
        c_res, raw_res = brec.resolve_scalar_result(spec.get("c-result", ""), res_s, conv,
                                                    scalar_types, raw_void, f"com-call '{name}' result")
        ret_role, ret_h, ret_type = ("unit" if raw_res == raw_void else "scalar"), "", raw_res
    st, status = spec.get("status", ""), {}
    if st and st != "none":
        check_bind(rt or st not in set(wp("statusKinds").split(",")) or br.check_status_compat(
            st, "c_fn", ret_role, raw_res, raw_ptr, signed_types, int_types),
            f"com-call '{name}' status '{st}' incompatible")
        status = {"check": st, "ok": "0", "fail": "-1",
                  "consumes": "t" if st in ("negative", "nonZero", "winBool") else "f"}
    raw_in = spec.get("params", [])
    check_bind(not isinstance(raw_in, list), f"com-call '{name}' params must be a list of tables")
    raw_ps = [ap.format(c_type=cp("cVoidPtr"), raw_type=raw_ptr, name="target_raw")]
    safe_ps, args = [wp("param").format(type=handle, name="target")], ["target_raw"]
    decls, preps, outs, rep_ps, rt_h_guards, taken = [], [], [], [], [], set(reserved) | COM_FORBID
    for idx, p in enumerate(raw_in):
        check_bind(not isinstance(p, dict) or bool(set(p) - COM_PARAM_KEYS), f"com-call '{name}' invalid param entry")
        pn = p.get("name", f"arg{idx}")
        check_bind(not brec.is_id(pn) or pn in taken or any(f"{pn}_{s}" in taken for s in br.SYNTH_SUFFIXES),
                   f"com-call '{name}' invalid or colliding param '{pn}'")
        taken.update((pn, *(f"{pn}_{s}" for s in br.SYNTH_SUFFIXES)))
        role = p.get("role", "value")
        check_bind("nullable" in p and type(p["nullable"]) is not bool, f"com-call '{name}.{pn}' bad nullable")
        nl = bool(p.get("nullable", False))
        check_bind(rt and role in COM_RT_FORBID, f"realtime com-call '{name}' forbids role '{role}'")
        if role == "value":
            bt = p.get("type", "")
            ct_in = p.get("c-type", "") or (valrec_map[bt] if bt in valrec_map else "")
            ct = brec.norm_c_abi(ct_in, f"com-call '{name}.{pn}' type")
            bt = bt or conv.type_maps.get(ct, {}).get("to", "")
            if bt in valrec_map:
                check_bind(nl, f"com-call '{name}.{pn}' value record cannot be nullable")
                stars, bc, _, _ = brep.c_ptr_info(ct, c_tok)
                check_bind(stars > 1 or (stars == 1 and not bc) or not names_valrec(ct, bt),
                           f"com-call '{name}.{pn}' value record type '{ct}' mismatches '{valrec_map[bt]}'")
                tpl = mp("abiPtrParam") if stars == 1 else ap
                raw_ps.append(tpl.format(c_type=valrec_map[bt], raw_type=bt, name=pn))
            else:
                check_bind("*" in ct or ct == raw_void or nl or bt not in scalar_types or bt == raw_void,
                           f"com-call '{name}.{pn}' invalid scalar '{ct}'/'{bt}'")
                raw_ps.append(ap.format(c_type=ct, raw_type=bt, name=pn))
            safe_ps.append(wp("param").format(type=bt, name=pn))
            args.append(pn)
            rep_ps.append({"name": pn, "role": role, "c_type": ct, "type": bt})
            continue
        ct = brec.norm_c_abi(p.get("c-type", ""), f"com-call '{name}.{pn}' type")
        stars, bc, mc, _ = brep.c_ptr_info(ct, c_tok)
        if role == "handle":
            hm = mat_h(hn := p.get("handle", ""))
            exp_s = (hm["c_type"].count("*") or 1) if hm is not None else 1
            check_bind(hm is None or (hm["is_ptr"] and stars != exp_s and ct != hm["c_type"])
                       or (not hm["is_ptr"] and stars != 0),
                       f"com-call '{name}.{pn}' invalid handle '{hn}'/'{ct}'")
            raw_ps.append(ap.format(c_type=ct, raw_type=hm["raw_type"], name=pn))
            safe_ps.append(wp("param").format(type=_opt(surf, hn, nl), name=pn))
            decls.append(wp("handleDecl").format(raw_type=hm["raw_type"], name=pn,
                                                 zero=brep.zero_literal(surf, hm["raw_type"], float_types)))
            k = ("optHandleValRt" if nl else "handleValRt") if rt else ("optHandleVal" if nl else "handleVal")
            preps.append(wp(k).format(name=pn))
            if rt and not nl and hm["is_ptr"]:
                rt_h_guards.append(pn)
            args.append(f"{pn}_raw")
            rep_ps.append({"name": pn, "role": role, "c_type": ct, "handle": hn, "nullable": nl})
        elif role == "view":
            check_bind((vn := p.get("view", "")) not in valid_views or stars != 1
                       or (valid_views[vn] == "ro" and not bc),
                       f"com-call '{name}.{pn}' incompatible view '{vn}'/'{ct}'")
            used_views.add(vn)
            raw_ps.append(ap.format(c_type=ct, raw_type=raw_ptr, name=pn))
            safe_ps.append(wp("param").format(type=vn, name=pn))
            args.append(wp("viewArg").format(name=pn))
            rep_ps.append({"name": pn, "role": role, "c_type": ct, "view": vn})
        elif role == "buffer":
            check_bind((el := p.get("elem", raw_byte)) not in scalar_types or el == raw_void or stars != 1,
                       f"com-call '{name}.{pn}' invalid buffer elem '{el}'/'{ct}'")
            raw_ps.append(ap.format(c_type=ct, raw_type=addr_t.format(elem=el), name=pn))
            safe_ps.append(wp("param").format(type=_opt(surf, rng_t.format(elem=el), nl), name=pn))
            if nl:
                decls.append(wp("optBufDecl").format(elem=el, name=pn))
                preps.append(wp("optBufFill").format(name=pn))
                args.append(f"{pn}_raw")
            else:
                args.append(wp("rangeArg").format(name=pn))
            rep_ps.append({"name": pn, "role": role, "c_type": ct, "elem": el, "nullable": nl})
        elif role in ("cstr", "wstr"):
            is_c = role == "cstr"
            check_bind(stars != 1 or (is_c and not bc), f"com-call '{name}.{pn}' invalid {role} c-type '{ct}'")
            raw_ps.append(ap.format(c_type=ct, raw_type=raw_ptr if is_c else addr_t.format(elem=raw_u16), name=pn))
            safe_ps.append(wp("param").format(type=_opt(surf, mp("textType") if is_c else rng_t.format(elem=raw_u16),
                                                        nl), name=pn))
            if nl:
                decls.append(wp("strDecl" if is_c else "optWideDecl").format(name=pn))
                preps.append(wp("optStrFill" if is_c else "optWideFill").format(name=pn, op=name))
                args.append(wp("optStrArg" if is_c else "optWideArg").format(name=pn))
            else:
                preps.append(wp("strPrep" if is_c else "wideCheck").format(name=pn, op=name))
                args.append(wp("strArg" if is_c else "rangeArg").format(name=pn))
            rep_ps.append({"name": pn, "role": role, "c_type": ct, "nullable": nl})
        elif role in ("out_handle", "out_view", "out_scalar"):
            chk_o, tpl_o, abi_ct = "", ap, ct
            if role == "out_handle":
                hm = mat_h(hn := p.get("handle", ""))
                exp_s = ((hm["c_type"].count("*") + 1) if hm["is_ptr"] else 1) if hm is not None else 0
                check_bind(hm is None or hm["ownership"] == "rec_alloc" or stars != exp_s
                           or (stars == 2 and mc) or (stars == 1 and bc),
                           f"com-call '{name}.{pn}' invalid out_handle '{hn}'/'{ct}'")
                rt_el, bt_o, h_ref, r_x = hm["raw_type"], _opt(surf, hn, nl), hn, {"handle": hn, "nullable": nl}
            elif role == "out_view":
                check_bind((vn := p.get("view", "")) not in valid_views or stars != 2 or mc
                           or (valid_views[vn] == "rw" and bc),
                           f"com-call '{name}.{pn}' invalid out_view '{vn}'/'{ct}'")
                used_views.add(vn)
                rt_el, bt_o, h_ref, r_x = raw_ptr, vn, vn, {"view": vn}
            else:
                bt = p.get("type", "")
                check_bind(stars != 1 or bc, f"com-call '{name}.{pn}' invalid out_scalar c-type '{ct}'")
                if bt in valrec_map:
                    check_bind(not names_valrec(ct, bt),
                               f"com-call '{name}.{pn}' out_scalar '{ct}' mismatches '{valrec_map[bt]}'")
                    rt_el, bt_o, h_ref, r_x = bt, bt, "", {"type": bt}
                    chk_o, tpl_o, abi_ct = "out_valrec", mp("abiOutStructParam"), valrec_map[bt]
                else:
                    inner_c = brep.strip_one_ptr(ct)
                    check_bind(bt not in scalar_types or bt == raw_void or not inner_c
                               or "*" in inner_c or inner_c == raw_void,
                               f"com-call '{name}.{pn}' invalid out_scalar '{bt}'/'{ct}'")
                    rt_el, bt_o, h_ref, r_x = bt, bt, "", {"type": bt}
                    tpl_o, abi_ct = mp("abiInoutParam"), inner_c
            raw_ps.append(tpl_o.format(c_type=abi_ct, raw_type=addr_t.format(elem=rt_el), name=pn))
            z_o = (cp("valRecZeroStruct").format(type=rt_el) if chk_o == "out_valrec"
                   else brep.zero_literal(surf, rt_el, float_types))
            decls.append(wp("outInit").format(raw_type=rt_el, name=pn, zero=z_o))
            args.append(wp("outArg").format(name=pn))
            outs.append(BoundParam(pn, role, bt_o, addr_t.format(elem=rt_el), ct, ct, "manifest",
                                   nl if role == "out_handle" else False, handle=h_ref, elem_type=rt_el, check=chk_o))
            rep_ps.append({"name": pn, "role": role, "c_type": ct, **r_x})
        else:
            raise BindingError("E0144", f"com-call '{name}.{pn}' unknown role '{role}'")
    has_prim = ret_role != "unit" and not brep.consumes_result(status, bool(outs))
    check_bind(((1 if has_prim else 0) + len(outs)) > 1 and (
        (has_prim and ret_role == "handle" and handle_meta[ret_h]["closes"])
        or any(o.role == "out_handle" and handle_meta[o.handle]["closes"] for o in outs)),
        f"multi-value com-call '{name}' contains '@closes' handle")
    raw_name = f"raw_com_{name}"
    bridge = cp("comCallBridge").format(slot=slot, c_result=c_res, raw_result=raw_res, raw_name=raw_name,
                                        raw_params=", ".join(raw_ps))
    zr = brep.rt_zero_return(surf, ret_role, ret_type, ret_h, outs, float_types, valrec_types) if rt else ""
    body = ([wp("handleDecl").format(raw_type=raw_ptr, name="target", zero=wp("zeroPtr")),
             wp("handleValRt").format(name="target"),
             wp("rtNullGuard").format(name="target", ret_zero=zr)] if rt
            else [cp("handlePrep").format(raw_type=raw_ptr, name="target").rstrip("\n")])
    body.extend((*decls, *preps, *(wp("rtNullGuard").format(name=g, ret_zero=zr) for g in rt_h_guards)))
    body.append(wp("callVoid").format(raw_name=raw_name, args=", ".join(args)) if raw_res == raw_void
                else wp("callAssign").format(raw_result=raw_res, raw_name=raw_name, args=", ".join(args)))
    pre_wrapped, pre_closes = set(), []
    for o in outs:
        if o.role == "out_handle":
            hm = handle_meta[o.handle]
            if hm["is_ptr"] and hm["release"] and not hm["out_retain"]:
                body.append(brep.wrap_opt_handle(surf, o.handle, True, hm["retain"],
                                                 f"{o.name}_out", f"{o.name}_wrap", False))
                pre_wrapped.add(o.name)
                if hm["closes"]:
                    pre_closes.append(f"{o.name}_wrap")
    if status:
        sb = wp(f"status_{status['check']}").format(fail_val="-1", ok_val="0", op=name)
        body.append(wp("guardBlock").format(
            body="\n".join("\t" + ln for ln in sb.splitlines()),
            closes="\n".join(wp("closeOptParam").format(name=nm) for nm in pre_closes)) if pre_closes else sb)
    r_types, r_exprs, h_pre, g_pre = [], [], [], []
    has_throw_after = any(o.role == "out_handle" and not o.nullable for o in outs)
    if has_prim:
        r_types.append(ret_type)
        if ret_role == "view":
            r_exprs.append(wp("wrapHandle").format(type=ret_h, expr="raw_res"))
        elif ret_role == "handle":
            hm = handle_meta[ret_h]
            if res_null or (hm["is_ptr"] and st not in ("nullWin", "nullErrno", "invalidWin")):
                h_pre.append(brep.wrap_opt_handle(surf, ret_h, hm["is_ptr"], hm["retain"], "raw_res", "res_out", False))
                if not res_null:
                    g_pre.append(wp("outHandleGuard").format(out="res_out", op=name))
                r_exprs.append("res_out")
            elif has_throw_after:
                h_pre.append(wp("wrapHandleLocal").format(type=ret_h, out="res_out", expr="raw_res"))
                r_exprs.append("res_out")
            else:
                r_exprs.append(wp("wrapHandle").format(type=ret_h, expr="raw_res"))
        else:
            r_exprs.append("raw_res")
    for o in outs:
        if o.role == "out_view":
            r_types.append(o.handle)
            r_exprs.append(wp("wrapHandle").format(type=o.handle, expr=f"{o.name}_out"))
        elif o.role == "out_handle":
            r_types.append(o.btrc_type)
            hm, ov_n = handle_meta[o.handle], f"{o.name}_wrap"
            if o.name in pre_wrapped or o.nullable or hm["is_ptr"]:
                if o.name not in pre_wrapped:
                    h_pre.append(brep.wrap_opt_handle(surf, o.handle, hm["is_ptr"], hm["retain"],
                                                      f"{o.name}_out", ov_n, bool(hm["out_retain"] and hm["retain"])))
                if not o.nullable:
                    g_pre.append(wp("outHandleGuard").format(out=ov_n, op=name))
                r_exprs.append(ov_n)
            else:
                if hm["out_retain"] and hm["retain"]:
                    h_pre.append(wp("retainStmt").format(retain_fn=brep.hlp_name(hm["retain"]), expr=f"{o.name}_out"))
                r_exprs.append(wp("wrapHandle").format(type=o.handle, expr=f"{o.name}_out"))
        else:
            r_types.append(o.btrc_type)
            r_exprs.append(f"{o.name}_out")
    body.extend((*h_pre, *g_pre))
    pt = mp("pairType")
    emit_ret = raw_void if not r_types else (r_types[0] if len(r_types) == 1 else pt.format(elems=", ".join(r_types)))
    if r_types:
        body.append(wp("retStmt").format(expr=r_exprs[0] if len(r_exprs) == 1 else pt.format(elems=", ".join(r_exprs))))
    wrap = cp("comCallWrap").format(attrs=wp("attrRealtime") if rt else "", ret_type=emit_ret, name=name,
                                    params=", ".join(safe_ps), body="\n".join(body) + "\n")
    return [bridge, wrap], {"name": name, "handle": handle, "slot": slot, "c_result": c_res, "result": emit_ret,
                            "status": st, "params": rep_ps, **({"result_handle": rh} if rh else {}),
                            **({"result_view": rv} if rv else {}), **({"nullable": True} if res_null else {}),
                            **({"realtime": True} if rt else {})}


def emit_cb_call(surf: Surface, conv: Convention, cb_name: str, mode: str, call_spec: dict,
                 mod: ClassifiedModule, unit: RawUnit, reserved: frozenset[str],
                 type_ranges: dict[str, tuple[int, int]], used_top: set[str],
                 handle_meta: dict[str, dict] | None = None) -> tuple[list[str], dict]:
    """Emits a safe wrapper for a C function accepting a declared callback token `(fn, ctx)` or block."""
    check_bind(not isinstance(call_spec, dict) or bool(set(call_spec) - CALL_KEYS),
               f"callback '{cb_name}' call entry is invalid")
    nl_list = call_spec.get("nullable", ())
    check_bind(not isinstance(nl_list, (list, tuple)) or not all(isinstance(x, str) for x in nl_list),
               f"callback '{cb_name}' call 'nullable' must be string list")
    nl_names, used_nl, sym = set(nl_list), set(), call_spec.get("symbol", "")
    brec.check_c_helper(sym, f"callback '{cb_name}' call", unit)
    fn, fn_p, ctx_p = unit.functions[sym], call_spec.get("fn", ""), call_spec.get("ctx", "")
    check_bind(fn.variadic, f"callback call '{sym}' cannot target variadic C entry")
    cp, wp = lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k)
    raw_void, raw_ptr, rb = (surf.part("module", k) for k in ("rawVoid", "rawPtr", "rawBool"))
    c_tok, ap = conv.first_token("const_tok"), surf.part("module", "abiParam")
    hmeta = handle_meta if handle_meta is not None else {}
    has_h = lambda r, _ct="": bhand.has_pattern_handle(conv, r)
    abi_ps, safe_ps, call_args, preps, rep_ps = [], [wp("param").format(type=cb_name, name="cb_tok")], [], [], []
    seen_fn, seen_ctx, fn_c_used, taken = False, not bool(ctx_p), "", set(reserved) | {"cb_tok", "raw_res"}
    for idx, p in enumerate(fn.params):
        pname = p.name or f"arg{idx}"
        sname = br.safe_param_name(pname, idx, taken)
        if pname == fn_p:
            seen_fn = True
            if mode == "objcBlock":
                fn_c_used = cp("cVoidPtr")
                abi_ps.append(ap.format(c_type=fn_c_used, raw_type=raw_ptr, name=sname))
                call_args.append(cp("tokRawArg").format(name="cb_tok"))
            else:
                fct = call_spec.get("fn-c-type", "") or p.type.raw
                check_bind(not brec.valid_fnptr(fct), f"callback call '{sym}' has unsafe fn C type '{fct}'")
                fn_c_used = " ".join(fct.split())
                abi_ps.append(ap.format(c_type=fn_c_used, raw_type=cp("foreignFn"), name=sname))
                call_args.append(cp("tokFnArg").format(name="cb_tok"))
        elif ctx_p and pname == ctx_p:
            seen_ctx = True
            pr = br.resolve_alias(p.type, unit, conv, lambda _r, _ct="": False, type_ranges, rb)
            check_bind(pr.pointers < 1 or pr.array_len is not None,
                       f"callback call '{sym}' ctx '{pname}' requires pointer C type")
            abi_ps.append(ap.format(c_type=brec.norm_c_abi(br.format_c_abi(pr.raw, pr.c_tag, c_tok), "ctx"),
                                    raw_type=raw_ptr, name=sname))
            call_args.append(cp("tokSlotArg").format(name="cb_tok"))
        else:
            pr = br.resolve_alias(p.type, unit, conv, has_h, type_ranges, rb)
            ct = brec.norm_c_abi(br.format_c_abi(pr.raw, pr.c_tag, c_tok), "param")
            if (pr.pointers == 0 and not pr.c_tag and (tm := conv.type_maps.get(pr.raw))
                    and not tm.get("valueRecord") and (bt := tm["to"]) != raw_void):
                abi_ps.append(ap.format(c_type=ct, raw_type=bt, name=sname))
                safe_ps.append(wp("param").format(type=bt, name=sname))
                call_args.append(sname)
                rep_ps.append({"name": sname, "c_type": ct, "type": bt})
            elif (hm := bhand.match_conv_handle_c(ct, pr.raw, pr.c_tag, conv, mod, surf,
                                                  hmeta, unit, used_top, reserved)) is not None:
                is_nl = (pname in nl_names or sname in nl_names or pr.nullable is True
                         or (pr.nullable is not False and hm.get("nullable") and not pr.in_nonnull_region))
                used_nl.update(x for x in (pname, sname) if x in nl_names)
                bt = _opt(surf, hm["name"], is_nl)
                abi_ps.append(ap.format(c_type=hm.get("abi_type") or ct, raw_type=hm["raw_type"], name=sname))
                safe_ps.append(wp("param").format(type=bt, name=sname))
                preps.append((wp("handleDecl").format(raw_type=hm["raw_type"], name=sname,
                                                      zero=wp("zeroPtr" if hm["is_ptr"] else "zeroInt")) + "\n"
                              + wp("optHandleVal").format(name=sname) + "\n") if is_nl
                             else cp("handlePrep").format(raw_type=hm["raw_type"], name=sname))
                call_args.append(f"{sname}_raw")
                rep_ps.append({"name": sname, "c_type": ct, "type": bt, **({"nullable": True} if is_nl else {})})
            else:
                raise BindingError("E0144", f"callback call '{sym}' param '{pname}' ({p.type.raw}) not bindable")
    check_bind(not seen_fn or not seen_ctx or bool(nl_names - used_nl),
               f"callback call '{sym}' missing fn/ctx or unknown nullable parameter")
    rr = br.resolve_alias(fn.result, unit, conv, lambda _r, _ct="": False, type_ranges, rb)
    check_bind(rr.pointers > 0 or bool(rr.c_tag) or rr.raw not in conv.type_maps
               or bool(conv.type_maps[rr.raw].get("valueRecord")),
               f"callback call '{sym}' result '{fn.result.raw}' not bindable")
    r_ct, r_bt = brec.norm_c_abi(br.format_c_abi(rr.raw, rr.c_tag, c_tok), "result"), conv.type_maps[rr.raw]["to"]
    out_name = call_spec.get("name", sym)
    check_bind(not brec.is_id(out_name) or out_name in reserved or out_name in used_top,
               f"invalid or colliding callback call name '{out_name}'")
    used_top.add(out_name)
    raw_name = f"raw_cb_{out_name}"
    bridge = surf.part("module", "cBridge").format(symbol=sym, c_result=r_ct, raw_result=r_bt,
                                                   raw_name=raw_name, raw_params=", ".join(abi_ps))
    call_s = (wp("callVoid").format(raw_name=raw_name, args=", ".join(call_args)) + "\n" if r_bt == raw_void
              else wp("callAssign").format(raw_result=r_bt, raw_name=raw_name, args=", ".join(call_args)) + "\n"
              + wp("retStmt").format(expr="raw_res") + "\n")
    wrap = cp("comCallWrap").format(attrs="", ret_type=r_bt, name=out_name, params=", ".join(safe_ps),
                                    body="".join(preps) + call_s)
    return [bridge, wrap], {"name": out_name, "symbol": sym, "fn": fn_p, "ctx": ctx_p,
                            "fn_c_type": fn_c_used, "c_result": r_ct, "result": r_bt, "params": rep_ps}
