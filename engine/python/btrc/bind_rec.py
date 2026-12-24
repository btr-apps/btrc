"""Declarative C records (with views, arrays, and rich pointer fields) and param validators."""

from __future__ import annotations

import re

from .bind_memory import field_length, lend_lengths
from .bind_report import c_ptr_info, check_bind, hlp_name, zero_literal
from .conventions import C_ABI_RE, BindingError, Convention, HandleSpec, RawUnit, Surface

C_FIELD_RE = re.compile(
    r"\A[A-Za-z_][A-Za-z0-9_]*(?:\[(?:0|[1-9][0-9]*)\])*(?:\.[A-Za-z_][A-Za-z0-9_]*(?:\[(?:0|[1-9][0-9]*)\])*)*\Z")
C_FNPTR_TYPEDEF_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
C_FNPTR_ABS_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_ *]*\(\s*\*\s*\)\s*\([A-Za-z0-9_ *,.]*\)\Z")
PARAM_KEYS = frozenset({"name", "c-type", "type", "role", "view", "handle", "length"})
FIELD_KEYS = frozenset({"name", "btrc", "kind", "type", "c-type", "read-only", "write-only", "take",
                        "max-len", "callback", "ctx-field", "fn-c-type", "handle", "view",
                        "length", "len-field", "len-c-type", "count-field", "count-c-type"})


def _pascal(s: str) -> str:
    return (s[:1].upper() + s[1:]) if s else "Value"


def _pin_id(fname: str, used_pins: set[str], owner: str) -> str:
    pid = re.sub(r"[^A-Za-z0-9_]+", "_", fname).strip("_")
    check_bind(not pid or pid in used_pins, f"record '{owner}' colliding pin '{pid}'")
    used_pins.add(pid)
    return pid


def _chk_m(mname: str, reserved: frozenset[str], used_m: set[str], owner: str) -> str:
    check_bind(not is_id(mname) or mname in reserved or mname in used_m, f"record '{owner}' member '{mname}' collides")
    used_m.add(mname)
    return mname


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
    check_bind(not C_ABI_RE.match(s), f"unsafe C {what} '{val}'")
    return s


def check_c_helper(sym: str, owner: str, unit: RawUnit) -> None:
    check_bind(not is_id(sym), f"{owner} has invalid C helper '{sym}'")
    hfn = unit.functions.get(sym)
    check_bind(hfn is None or hfn.header_path is None or hfn.header_path in unit.objc_paths
               or hfn.header_path not in unit.c_included_paths,
               f"{owner} helper '{sym}' is not declared in any C11-included header")


def check_scalar_type(bt: str, scalar_types: frozenset[str], raw_void: str, allow_void: bool, what: str) -> str:
    check_bind(not isinstance(bt, str) or bt not in scalar_types or (not allow_void and bt == raw_void),
               f"invalid btrc scalar type '{bt}' on {what}")
    return bt


def resolve_scalar_result(c_raw: str, b_raw: str, conv: Convention, scalar_types: frozenset[str],
                          raw_void: str, what: str) -> tuple[str, str]:
    c_res = norm_c_abi(c_raw or raw_void, what)
    check_bind("*" in c_res, f"pointer C type '{c_res}' not allowed for scalar {what}")
    res_t = b_raw or (raw_void if c_res == raw_void else conv.type_maps.get(c_res, {}).get("to", ""))
    check_scalar_type(res_t, scalar_types, raw_void, True, what)
    check_bind((c_res == raw_void) != (res_t == raw_void), f"type mismatch between '{c_res}' and '{res_t}' on {what}")
    return c_res, res_t


def resolve_params(raw_ps: list, conv: Convention, surf: Surface, allow_ctx: bool,
                   scalar_types: frozenset[str], reserved: frozenset[str],
                   forbid_names: frozenset[str] = frozenset(), valid_views: dict[str, str] = (),
                   handle_meta: dict[str, HandleSpec] = (), used_views: set[str] | None = None,
                   realtime: bool = False, allow_vh: bool = False, mat_h=None, int_types=()) -> list[dict]:
    """Validates and normalizes parameter tables for callbacks, delegates, and COM sinks."""
    check_bind(not isinstance(raw_ps, list), "parameter list must be an array of tables")
    out, ctx_seen, seen_names = [], False, set()
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    c_tok = conv.first_token("const_tok")
    for idx, p in enumerate(raw_ps):
        check_bind(not isinstance(p, dict) or bool(set(p) - PARAM_KEYS), "invalid parameter table")
        pname = p.get("name", f"arg{idx}")
        check_bind(not is_id(pname) or pname in reserved or pname in forbid_names or pname in seen_names,
                   f"invalid or colliding parameter name '{pname}'")
        seen_names.add(pname)
        role = p.get("role", "value")
        if role == "context":
            ctx_c = norm_c_abi(p.get("c-type", ""), "type")
            check_bind(not allow_ctx or ctx_seen or "*" not in ctx_c, f"invalid or duplicate context '{pname}'")
            ctx_seen = True
            out.append({"name": pname, "role": "context", "c_type": ctx_c, "type": raw_ptr})
        elif role == "view" and allow_vh:
            vn, ct = p.get("view", ""), norm_c_abi(p.get("c-type", ""), "type")
            stars, is_c, _, _ = c_ptr_info(ct, c_tok)
            check_bind(vn not in valid_views or stars != 1 or (valid_views[vn] == "rw" and is_c),
                       f"callback param '{pname}' has invalid view '{vn}'")
            if used_views is not None:
                used_views.add(vn)
            out.append({"name": pname, "role": "view", "c_type": ct, "type": vn, "raw_type": raw_ptr})
        elif role == "handle" and allow_vh:
            hn, ct = p.get("handle", ""), norm_c_abi(p.get("c-type", ""), "type")
            hm = mat_h(hn) if mat_h is not None else handle_meta.get(hn)
            stars, _, _, _ = c_ptr_info(ct, c_tok)
            exp_s = (hm.c_type.count("*") or 1) if hm is not None else 1
            bad_ptr = hm is not None and ((hm.is_ptr and stars != exp_s and ct != hm.c_type)
                                          or (not hm.is_ptr and stars != 0))
            lent = hm is not None and (bool(hm.retain) if hm.ownership == "rc"
                                       else hm.ownership == "borrowed" and not hm.release)
            check_bind(realtime or not lent or bad_ptr,
                       f"callback param '{pname}' needs a non-realtime borrowed or reference-counted handle")
            out.append({"name": pname, "role": "handle", "c_type": ct, "type": hn, "raw_type": hm.raw_type,
                        "is_ptr": hm.is_ptr, "retain": hm.retain if hm.ownership == "rc" else "",
                        "memory": hm.memory})
        elif role == "value":
            ct = norm_c_abi(p.get("c-type", ""), "type")
            check_bind("*" in ct or ct == raw_void, f"invalid C type '{ct}' for scalar parameter '{pname}'")
            bt = p.get("type", "") or conv.type_maps.get(ct, {}).get("to", "")
            check_scalar_type(bt, scalar_types, raw_void, False, f"parameter '{pname}'")
            out.append({"name": pname, "role": "value", "c_type": ct, "type": bt})
        else:
            raise BindingError("E0144", f"unknown or disallowed parameter role '{role}' on '{pname}'")
        out[-1]["length"] = p.get("length", "")
    lend_lengths(surf, conv, out, int_types)
    return out


def _reverse_c_type(bt: str, conv: Convention) -> str:
    return next((c_t for c_t, tm in conv.type_maps.items()
                 if tm.get("to") == bt and not tm.get("valueRecord") and C_ABI_RE.match(c_t)), "")


def _len_parts(cp, ct: str, lf: str, lct: str, setter: str, conv: Convention,
               tr: dict[str, tuple[int, int]], owner: str, raw_void: str) -> tuple[str, str, str, str]:
    check_bind(bool(lf) != bool(lct) or (bool(lf) and not C_FIELD_RE.match(lf)),
               f"record '{owner}' length/count field and c-type must be paired")
    if not lf:
        return "", "", "", ""
    lct_n = norm_c_abi(lct, "length c-type")
    check_bind("*" in lct_n or lct_n == raw_void, f"record '{owner}' invalid length c-type '{lct_n}'")
    bt = conv.type_maps.get(lct_n, {}).get("to", "")
    check_bind(bt not in tr, f"record '{owner}' length/count c-type '{lct_n}' must map to an integer type")
    rng = tr[bt]
    hi = rng[1] if rng[1] < (1 << 63) - 1 else None
    return (lct_n, cp("recLenZero").format(c_type=ct, len_field=lf, len_c=lct_n),
            cp("recLenMax").format(max_val=hi, setter=setter) if hi is not None else "",
            cp("recLenSet").format(c_type=ct, len_field=lf, len_c=lct_n))


def emit_record(surf: Surface, conv: Convention, rec: dict, cb_names: set[str],
                emitted_hlp: dict[tuple[str, str], str], unit: RawUnit, scalar_types: frozenset[str],
                reserved: frozenset[str], handle_meta: dict[str, HandleSpec] = (),
                valid_views: dict[str, str] = (), used_views: set[str] | None = None,
                float_types: frozenset[str] = frozenset(),
                type_ranges: dict[str, tuple[int, int]] | None = None,
                cb_ctx_names: set[str] | None = None, mat_h=None) -> tuple[list[str], dict]:
    """Emits a safe RC-managed btrc wrapper class (plus optional `{Rec}View` and `{Rec}Array`)."""
    cp, wp, mp = (lambda k: surf.part("cb", k), lambda k: surf.part("wrapper", k),
                  lambda k: surf.part("module", k))
    raw_void, raw_ptr = mp("rawVoid"), mp("rawPtr")
    name, ct = rec["name"], norm_c_abi(rec["c-type"], "record type")
    rel, dest, dtor = rec.get("release", ""), rec.get("destroy", ""), ""
    alloc = bool(rec.get("alloc", not bool(rel)))
    has_view, has_arr = bool(rec.get("view", False)), bool(rec.get("array", False))
    check_bind((bool(rel) and alloc) or (has_arr and (not alloc or bool(rel) or bool(dest) or bool(rec.get("closes")))),
               f"record '{name}' has invalid alloc/release/destroy/array/closes combination")
    blocks, pins, methods, v_methods, rep_fields, str_arr_pins = [], [], [], [], [], []
    used_m = {"close", "rawHandle", "rawHandleRt", "rawAddress", "byteSize", "takeRaw",
              *(("asView",) if has_view else ())}
    used_pins, seen_fields, aux_len, aux_ctx, wr_fields = set(), set(), set(), set(), set()
    hlp_for, tr = {}, type_ranges or {}
    ctx_cbs = cb_names if cb_ctx_names is None else cb_ctx_names
    for sym in (dest, rel):
        if sym:
            check_c_helper(sym, f"record '{name}'", unit)
            if (sym, ct) not in emitted_hlp:
                used_n = sum(1 for s, _ in emitted_hlp if s == sym)
                emitted_hlp[(sym, ct)] = f"hlp_cb_{sym}" if used_n == 0 else f"hlp_cb_{sym}_{used_n}"
                ap = mp("abiParam").format(c_type=f"{ct} *", raw_type=raw_ptr, name="h_raw")
                blocks.append(mp("cBridge").format(symbol=sym, c_result=raw_void, raw_result=raw_void,
                                                   raw_name=emitted_hlp[(sym, ct)], raw_params=ap))
            hlp_for[sym] = emitted_hlp[(sym, ct)]
    raw_fields = rec.get("fields", ())
    check_bind(not isinstance(raw_fields, (list, tuple)), f"record '{name}' fields must be a list of tables")
    for f in raw_fields:
        check_bind(not isinstance(f, dict) or not C_FIELD_RE.match(str(f.get("name", ""))) or bool(set(f) - FIELD_KEYS),
                   f"record '{name}' has invalid field entry")
        fname, kind = f["name"], f.get("kind", "scalar")
        check_bind(fname in seen_fields, f"record '{name}' duplicate C field '{fname}'")
        seen_fields.add(fname)
        btrc, owner = f.get("btrc", fname.split(".")[-1]), f"{name}.{fname}"
        check_bind(any(bk in f and type(f[bk]) is not bool for bk in ("read-only", "write-only", "take")),
                   f"record '{owner}' read-only/write-only/take must be boolean")
        wo, take = bool(f.get("write-only")), bool(f.get("take"))
        ro = bool(f.get("read-only", kind == "view" and not wo))
        check_bind((ro and wo) or (take and (ro or wo or kind != "handle")),
                   f"record '{owner}' conflicting read-only/write-only/take")
        if kind not in ("cstr", "wstr") and (not ro or take):
            wr_fields.add(fname)
        if kind == "scalar":
            _chk_m(btrc, reserved, used_m, owner)
            bt = check_scalar_type(f.get("type", ""), scalar_types, raw_void, False, f"record '{owner}'")
            methods.append(cp("recGetScalar").format(type=bt, btrc=btrc, c_type=ct, field=fname))
            if has_view:
                v_methods.append(cp("recViewGetScalar").format(
                    type=bt, btrc=btrc, zero=zero_literal(surf, bt, float_types), c_type=ct, field=fname))
            fct = ""
            if not ro:
                sn = _chk_m(f"set{_pascal(btrc)}", reserved, used_m, owner)
                fct = norm_c_abi(f.get("c-type", "") or _reverse_c_type(bt, conv), "field type")
                if "*" in fct or fct == raw_void:
                    raise BindingError("E0144", f"invalid C type '{fct}' on scalar '{owner}'")
                methods.append(cp("recSetScalar").format(setter=sn, type=bt, c_type=ct, field=fname, field_c=fct))
                if has_view:
                    v_methods.append(cp("recViewSetScalar").format(setter=sn, type=bt, c_type=ct, field=fname,
                                                                   field_c=fct))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "type": bt, "read_only": ro, "c_type": fct})
        elif kind == "cstr":
            _chk_m(btrc, reserved, used_m, owner)
            methods.append(cp("recGetCstr").format(btrc=btrc, c_type=ct, field=fname))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind})
        elif kind in ("wstr", "bytes"):
            _chk_m(btrc, reserved, used_m, owner)
            if not is_pos_int(ml := f.get("max-len")):
                raise BindingError("E0144", f"record '{owner}' requires positive integer 'max-len'")
            if kind == "wstr":
                methods.append(cp("recGetWstr").format(btrc=btrc, c_type=ct, field=fname, max_len=ml, min_bytes=ml * 2))
            else:
                methods.append(cp("recGetBytes").format(btrc=btrc, c_type=ct, field=fname, max_len=ml))
                if not ro:
                    sn = _chk_m(f"set{_pascal(btrc)}", reserved, used_m, owner)
                    methods.append(cp("recSetBytes").format(setter=sn, c_type=ct, field=fname, max_len=ml))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "max_len": ml, "read_only": ro})
        elif kind == "callback":
            check_bind("read-only" in f or "write-only" in f, f"record '{owner}' callback rejects read/write-only")
            _chk_m(btrc, reserved, used_m, owner)
            cb_t, fn_c, ctx_f = f.get("callback", ""), f.get("fn-c-type", ""), f.get("ctx-field", "")
            check_bind(cb_t not in cb_names or not valid_fnptr(fn_c) or (bool(ctx_f) and not C_FIELD_RE.match(ctx_f))
                       or (bool(ctx_f) and cb_t not in ctx_cbs), f"record '{owner}' has invalid callback spec")
            if ctx_f:
                check_bind(ctx_f in aux_ctx or ctx_f in aux_len or ctx_f == fname,
                           f"record '{owner}' colliding ctx-field '{ctx_f}'")
                aux_ctx.add(ctx_f)
            pid = _pin_id(fname, used_pins, name)
            pins.append(cp("recPinField").format(cb_type=cb_t, field=pid))
            ctx_set = cp("recSetCbCtx").format(c_type=ct, ctx_field=ctx_f) if ctx_f else ""
            methods.append(cp("recSetCb").format(btrc=btrc, cb_type=cb_t, field=pid, c_type=ct,
                                                 fn_c=" ".join(fn_c.split()), ctx_set=ctx_set))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "callback": cb_t,
                               "ctx_field": ctx_f, "fn_c_type": " ".join(fn_c.split())})
        elif kind == "view":
            vn = f.get("view", "")
            check_bind(vn not in valid_views, f"record '{owner}' references unknown view '{vn}'")
            if used_views is not None:
                used_views.add(vn)
            fct = norm_c_abi(f["c-type"], "field type") if f.get("c-type") else ""
            if fct:
                stars, is_c, _, _ = c_ptr_info(fct, conv.first_token("const_tok"))
                check_bind(stars != 1 or (not wo and valid_views[vn] == "rw" and is_c)
                           or (not ro and valid_views[vn] == "ro" and not is_c),
                           f"record '{owner}' view c-type '{fct}' incompatible with '{vn}'")
            length = field_length(surf, conv, unit, raw_fields, f, ct, tr, fct, vn)
            if not wo:
                _chk_m(btrc, reserved, used_m, owner)
                methods.append(cp("recGetView").format(view=vn, btrc=btrc, c_type=ct, field=fname, length=length,
                                                       get=cp(f"recGetR{valid_views[vn][1]}")))
                v_methods += methods[-1:] if has_view else []
            if not ro:
                check_bind(not fct or fct == raw_void, f"record '{owner}' writable view requires 'c-type'")
                sn = _chk_m(f"set{_pascal(btrc)}", reserved, used_m, owner)
                methods.append(cp("recSetView").format(setter=sn, view=vn, c_type=ct, field=fname, field_c=fct))
                if has_view:
                    v_methods.append(cp("recViewSetView").format(setter=sn, view=vn, c_type=ct, field=fname,
                                                                 field_c=fct))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "view": vn, "read_only": ro,
                               "write_only": wo, "c_type": fct, "length": length})
        elif kind == "handle":
            hn = f.get("handle", "")
            hm = mat_h(hn) if mat_h is not None else handle_meta.get(hn)
            check_bind(hm is None, f"record '{owner}' references unknown handle '{hn}'")
            fct = norm_c_abi(f.get("c-type", "") or hm.c_type, "field type")
            own, z_e = hm.ownership, zero_literal(surf, hm.raw_type, float_types)
            nc = cp("recNullPtr" if hm.is_ptr else "recNullScalar")
            check_bind("length" in f and (not hm.memory or wo or take), f"record '{owner}' has a length but no memory")
            length = field_length(surf, conv, unit, raw_fields, f, ct, tr, fct)
            if take:
                check_bind(own != "unique" or not hm.is_ptr,
                           f"record '{owner}' take = true requires unique pointer handle")
                tn = _chk_m(f"take{_pascal(btrc)}", reserved, used_m, owner)
                zc = z_e if hm.is_ptr else cp("castExpr").format(type=hm.raw_type, expr=z_e)
                methods.append(cp("recTakeHandle").format(handle=hn, taker=tn, raw_type=hm.raw_type, c_type=ct,
                                                          field=fname, field_c=fct, null_cond=nc, zero=zc))
            else:
                check_bind((own == "unique" and not wo) or (own == "rc" and not wo and not hm.retain),
                           f"record '{owner}' sound ownership check failed for '{hn}'")
                pid = _pin_id(fname, used_pins, name) if (own == "rec_alloc" or not ro) else ""
                if pid:
                    pins.append(cp("recPinField").format(cb_type=hn, field=pid))
                if not wo:
                    _chk_m(btrc, reserved, used_m, owner)
                    if own == "rec_alloc":
                        methods.append(cp("recGetPin").format(type=hn, btrc=btrc, field=pid))
                    else:
                        rs = cp("recHandleRetain").format(retain_fn=hlp_name(hm.retain)) if (
                            own == "rc" and hm.retain) else ""
                        methods.append(cp("recGetHandle").format(handle=hn, btrc=btrc, raw_type=hm.raw_type,
                                                                 c_type=ct, field=fname, null_cond=nc, retain=rs,
                                                                 length=length))
                if not ro:
                    sn = _chk_m(f"set{_pascal(btrc)}", reserved, used_m, owner)
                    methods.append(cp("recSetHandle").format(setter=sn, handle=hn, raw_type=hm.raw_type, zero=z_e,
                                                             pin_id=pid, c_type=ct, field=fname, field_c=fct))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "handle": hn, "c_type": fct,
                               "read_only": ro, "write_only": wo, "take": take, "length": length})
        elif kind in ("cstr_ptr", "wstr_ptr"):
            is_c = kind == "cstr_ptr"
            ml = 0 if is_c else f.get("max-len", 32768)
            check_bind(not is_c and not is_pos_int(ml), f"record '{owner}' requires positive integer 'max-len'")
            fct = norm_c_abi(f.get("c-type", "") or (cp("cConstCharPtr") if is_c else ""), "field type") if (
                is_c or f.get("c-type")) else ""
            check_bind(not ro and (not fct or fct == raw_void), f"record '{owner}' writable {kind} requires 'c-type'")
            if not wo:
                _chk_m(btrc, reserved, used_m, owner)
                methods.append(cp("recGetCstrPtr" if is_c else "recGetWstrPtr").format(
                    btrc=btrc, c_type=ct, field=fname, max_len=ml))
            if not ro:
                pid = _pin_id(fname, used_pins, name)
                pins.append(cp("recPinField").format(
                    cb_type=mp("rangeType").format(elem=mp("rawByte" if is_c else "rawU16")), field=pid))
                sn = _chk_m(f"set{_pascal(btrc)}", reserved, used_m, owner)
                methods.append(cp("recSetCstrPtr" if is_c else "recSetWstrPtr").format(
                    setter=sn, pin_id=pid, c_type=ct, field=fname, field_c=fct))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "c_type": fct, "read_only": ro,
                               "write_only": wo, **({"max_len": ml} if not is_c else {})})
        elif kind == "bytes_ptr":
            lf, lct = f.get("len-field", ""), f.get("len-c-type", "")
            check_bind(ro and not lf, f"record '{owner}' read-only bytes_ptr requires len-field")
            if lf:
                check_bind(lf in aux_len or lf in aux_ctx or lf == fname,
                           f"record '{owner}' colliding len-field '{lf}'")
                aux_len.add(lf)
            fct = norm_c_abi(f.get("c-type", "") or cp("cConstVoidPtr"), "field type")
            rt_b = mp("rangeType").format(elem=mp("rawByte"))
            pid = "" if ro else _pin_id(fname, used_pins, name)
            if pid:
                pins.append(cp("recPinField").format(cb_type=rt_b, field=pid))
            if not wo:
                _chk_m(btrc, reserved, used_m, owner)
                methods.append(cp("recGetBytesPtrLen").format(btrc=btrc, c_type=ct, field=fname, len_field=lf) if lf
                               else cp("recGetPin").format(type=rt_b, btrc=btrc, field=pid))
            sn = _chk_m(f"set{_pascal(btrc)}", reserved, used_m, owner) if not ro else ""
            lct_n, lz, lm, ls = _len_parts(cp, ct, lf, lct, sn, conv, tr, owner, raw_void)
            if not ro:
                methods.append(cp("recSetBytesPtr").format(
                    setter=sn, pin_id=pid, c_type=ct, field=fname, field_c=fct, len_zero=lz, len_max=lm, len_set=ls))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "c_type": fct, "read_only": ro,
                               "write_only": wo, "len_field": lf, "len_c_type": lct_n})
        elif kind == "str_array":
            check_bind(ro, f"record '{owner}' str_array cannot be read-only")
            cf, cct = f.get("count-field", ""), f.get("count-c-type", "")
            if cf:
                check_bind(cf in aux_len or cf in aux_ctx or cf == fname,
                           f"record '{owner}' colliding count-field '{cf}'")
                aux_len.add(cf)
            fct = norm_c_abi(f.get("c-type", "") or cp("cStrArrPtr"), "field type")
            pid = _pin_id(fname, used_pins, name)
            pins.append(cp("recStrArrPins").format(pin_id=pid))
            str_arr_pins.append(pid)
            sn = _chk_m(f"set{_pascal(btrc)}", reserved, used_m, owner)
            cct_n, cz, cm, cs = _len_parts(cp, ct, cf, cct, sn, conv, tr, owner, raw_void)
            methods.append(cp("recSetStrArr").format(
                setter=sn, pin_id=pid, c_type=ct, field=fname, field_c=fct, cnt_zero=cz, cnt_max=cm, cnt_set=cs))
            rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "c_type": fct,
                               "count_field": cf, "count_c_type": cct_n})
        else:
            raise BindingError("E0144", f"record '{owner}' has unknown kind '{kind}'")
    check_bind(bool(aux_ctx & seen_fields), f"record '{name}' cannot expose callback ctx-field")
    check_bind(bool(aux_len & wr_fields), f"record '{name}' cannot expose writable length/count field")
    if has_arr:
        pins.append(cp("recBackingField").format(name=name))
        dtor = cp("recArrFreeDtor")
    elif alloc:
        dc = cp("recDestroyCall").format(destroy_fn=hlp_for[dest]) if dest else ""
        dtor = cp("recFreeDtor").format(destroy_call=dc)
    elif rel:
        dtor = surf.part("handle", "rcRelease").format(release_fn=hlp_for[rel])
        methods.append(surf.part("handle", "consumeClosesMethod" if rec.get("closes") else "consumeMethod").format(
            raw_type=raw_ptr, name=name))
    sa_clean = "".join(cp("recStrArrClean").format(pin_id=pid) for pid in str_arr_pins)
    if rec.get("closes"):
        methods.append(cp("recCloseMethod").format(close_body=(dtor or surf.part("handle", "noopRelease")) + sa_clean))
    methods.extend((
        cp("recByteSize").format(c_type=ct), surf.part("handle", "rawAddrMethod"),
        surf.part("handle", "rawRtGetter").format(send="", raw_type=raw_ptr, zero=wp("zeroPtr")),
        *(cp("recAsView").format(name=name, count=cp("recAfter") if has_arr else 1) for _ in range(int(has_view))),
        cp("recRawOwned" if (rel or rec.get("closes")) else "recRawSend").format(name=name),
    ))
    ctor = (cp("recArrAllocCtor").format(name=name, c_type=ct) if has_arr
            else (cp("recAllocCtor").format(name=name, c_type=ct) if alloc else cp("recWrapCtor").format(name=name)))
    if has_arr:
        blocks.append(cp("recBackingClass").format(name=name))
    blocks.append(cp("recClass").format(name=name, pins="".join(pins), ctor=ctor,
                                        dtor_body=(dtor + sa_clean) if dtor else sa_clean.lstrip("\n\t"),
                                        methods="".join(methods)))
    if has_arr:
        blocks.append(cp("recArrayClass").format(name=name, c_type=ct))
    if has_view:
        blocks.append(cp("recViewStruct").format(name=name, c_type=ct, methods="".join(v_methods)))
    return blocks, {"name": name, "c_type": ct, "alloc": alloc, "destroy": dest, "release": rel,
                    "closes": bool(rec.get("closes")), **({"view": True} if has_view else {}),
                    **({"array": True} if has_arr else {}), "fields": rep_fields}
