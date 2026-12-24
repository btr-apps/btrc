"""Binding decision-report serialization, override validation, and view emission helpers.

Split from `conventions.py` and `bind_rules.py` to keep every module compact while hashing every
handle, record, callback, COM-call, and override capability into `btrc.lock` (`E0145`).
"""

from __future__ import annotations

import hashlib
import json
import re


class BindingError(RuntimeError):
    """Error raised when a binding symbol cannot be classified (`E0144`) or lock drifts (`E0145`)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


C_ABI_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:(?: +| *\*+ *)[A-Za-z_][A-Za-z0-9_]*)*(?: *\*)*\Z")
C_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

OV_VALUES = {
    "status": frozenset({"none", "errno", "nonZero", "negative", "winBool", "nullErrno", "jniException",
                         "wsa", "nullWin", "invalidWin"}),
    "result": frozenset({"retained", "borrowed", "owned", "text"}),
    "thread": frozenset({"", "ui", "worker"}),
}
PARAM_OV_VALUES = frozenset({"text", "nullable_text", "wide_text", "nullable_wide_text",
                             "str_array", "nullable_str_array", "out", "inout", "out_array", "in_array",
                             "raw_buffer", "nullable_raw_buffer",
                             "consumed", "nullable_consumed", "borrowed", "nonnull", "nullable"})
PARAM_OV_PREFIXES = ("view:", "out_view:", "out_handle:", "nullable_out_handle:",
                     "callback_ctx:", "nullable_callback_ctx:", "as:",
                     "buffer:", "inout_buffer:", "nullable_inout_buffer:")


def takes_context(cb: dict) -> bool:
    """Whether C passes a declared callback back its context, which says which callback it calls."""
    return cb.get("mode", "c") == "c" and not cb.get("contextless")


def is_ascii_id(val: str) -> bool:
    return isinstance(val, str) and val.isascii() and val.isidentifier()


def check_bind(bad: bool, msg: str) -> None:
    if bad:
        raise BindingError("E0144", msg)


def hlp_name(sym: str) -> str:
    clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", sym)).strip("_") or "fn"
    return f"hlp_{clean}"


def wrap_opt_handle(surf: Surface, hname: str, is_ptr: bool, retain_sym: str,
                    expr: str, out: str, needs_ret: bool) -> str:
    wp = lambda k: surf.part("wrapper", k)
    cond = wp("condNonNull" if is_ptr else "condNonZero").format(expr=expr)
    ret = wp("retainInd").format(retain_fn=hlp_name(retain_sym), expr=expr) if needs_ret else ""
    return wp("wrapOptHandle").format(type=hname, out=out, cond=cond, retain=ret, expr=expr)


def dispatch_params(surf: Surface, params: list[dict]) -> tuple[list[str], str, str, str]:
    """How a dispatch function passes foreign `params` on: `(handler types, raw parameters, wrapping code, arguments)`.

    A foreign caller lends each handle for the call, so a counted one is retained before it is wrapped.
    """
    types, wraps, args = [], [], []
    for p in params:
        if p["role"] == "handle":
            types.append(surf.part("module", "optType").format(inner=p["type"]))
            args.append(f"{p['name']}_h")
            wraps.append(wrap_opt_handle(surf, p["type"], p["is_ptr"], p["retain"], p["name"], args[-1],
                                         bool(p["retain"])) + "\n")
        else:
            types.append(p["type"])
            args.append(surf.part("wrapper", "wrapHandle").format(type=p["type"], expr=p["name"])
                        if p["role"] == "view" else p["name"])
    raw_ps = "".join(f", {p.get('raw_type', p['type'])} {p['name']}" for p in params)
    return types, raw_ps, "".join(wraps), ", ".join(args)


def valid_param_ov(pv) -> bool:
    if not isinstance(pv, str):
        return False
    if pv in PARAM_OV_VALUES:
        return True
    return any(pv.startswith(p) and is_ascii_id(pv[len(p):]) for p in PARAM_OV_PREFIXES)


def validate_override(sym: str, ov, blocking_kinds: frozenset[str] = frozenset()) -> str | None:
    """Validates one `[native.bindings.overrides.<sym>]` table; returns an error message or None."""
    if not isinstance(ov, dict):
        return f"override for '{sym}' must be a table"
    for k, v in ov.items():
        if k == "parameters":
            if not isinstance(v, dict):
                return f"override field '{sym}.parameters' must be a table"
            if bad := next((pk for pk, pv in v.items() if not valid_param_ov(pv)), ""):
                return f"override '{sym}.parameters.{bad}' has unknown value '{v[bad]}'"
        elif k == "variadic":
            if not isinstance(v, list) or not all(isinstance(x, str) and C_ABI_RE.match(x) for x in v):
                return f"override field '{sym}.variadic' must be a list of C ABI types"
        elif k == "realtime":
            if type(v) is not bool:
                return f"override field '{sym}.realtime' must be a boolean"
        elif k == "result":
            ok = isinstance(v, str) and (v in OV_VALUES["result"]
                                         or (v.startswith("view:") and is_ascii_id(v[5:])))
            if not ok:
                return f"override field '{sym}.result' has unknown value '{v}'"
        elif k not in OV_VALUES and k not in ("availability", "blocking"):
            return f"override for '{sym}' has unknown field '{k}'"
        elif (not isinstance(v, str) or (k == "blocking" and v and v not in blocking_kinds)
              or (k in OV_VALUES and v not in OV_VALUES[k])):
            return f"override field '{sym}.{k}' has unknown value '{v}'"
    return None


def consumes_result(status: dict[str, str], has_outs: bool) -> bool:
    """True when `status` consumes the foreign return value into a throw check."""
    mode = status.get("consumes", "")
    return mode.startswith("t") or (has_outs and mode == "withOuts")


def compute_emitted_result(ret_role: str, ret_type: str, status: dict[str, str],
                           outs: list, surf: Surface) -> str:
    """Computes the exact btrc return type emitted by `bind_emit` for `report.json` alignment."""
    sc = consumes_result(status, bool(outs))
    if outs:
        r_types = ([] if ret_role == "unit" or sc else [ret_type])
        for o in outs:
            if o.role == "out_array":
                r_types.extend([o.elem_type] * o.count)
            elif o.role == "inout_buffer":
                r_types.append(o.len_type)
            else:
                r_types.append(o.btrc_type)
        return r_types[0] if len(r_types) == 1 else surf.part("module", "pairType").format(elems=", ".join(r_types))
    return surf.part("module", "rawVoid") if (ret_role == "unit" or sc) else ret_type


def has_multi_closes(ret_role: str, ret_h: str, status: dict, outs: list,
                     handles: dict[str, HandleSpec]) -> bool:
    """True when a multi-value return combines >1 slot with a `@closes` handle."""
    has_prim = ret_role != "unit" and not consumes_result(status, True)
    slots = (1 if has_prim else 0) + sum(o.count if o.role == "out_array" else 1 for o in outs)
    return slots > 1 and ((has_prim and ret_role == "handle" and handles[ret_h].closes)
                          or any(o.role == "out_handle" and handles[o.handle].closes for o in outs))


def zero_literal(surf: Surface, btrc_type: str, float_types: frozenset[str]) -> str:
    """Zero-value expression for a scalar or raw-pointer btrc type."""
    if btrc_type == surf.part("module", "rawPtr"):
        return surf.part("wrapper", "zeroPtr")
    if btrc_type == surf.part("module", "rawBool"):
        return surf.part("wrapper", "zeroBool")
    return surf.part("wrapper", "zeroFloat" if btrc_type in float_types else "zeroInt")


def strip_one_ptr(c_abi: str) -> str:
    """Strips a single trailing `*` from a C pointer ABI type (for `@abiInout`)."""
    s = c_abi.rstrip()
    return s[:-1].rstrip() if s.endswith("*") else s


def c_ptr_info(ct: str, const_tok: str) -> tuple[int, bool, bool, bool]:
    """Returns `(stars, base_const, mid_const, top_const)` via identifier tokenization (handles `void const*`)."""
    stars = ct.count("*")
    has_c = lambda seg: bool(const_tok and const_tok in C_IDENT_RE.findall(seg))
    if stars == 0:
        return 0, has_c(ct), False, False
    parts = ct.split("*")
    return stars, has_c(parts[0]), (stars >= 2 and any(has_c(p) for p in parts[1:-1])), has_c(parts[-1])


def c_base_type(ct: str, const_tok: str) -> str:
    """Extracts the unqualified base C type before the first `*`."""
    return " ".join(t for t in C_IDENT_RE.findall(ct.split("*", 1)[0]) if t != const_tok)


def rt_zero_return(surf: Surface, ret_role: str, ret_type: str, ret_handle: str,
                   outs: list, float_types: frozenset[str],
                   valrec_types: frozenset[str] = frozenset()) -> str:
    """Early-return statement for `@realtime` null-target guards (scalar, view, valrec, unit, or tuple)."""
    wp = lambda k: surf.part("wrapper", k)
    zptr, vz = wp("zeroPtr"), surf.part("cb", "valRecZeroStruct")
    slots: list[str] = []
    if ret_role == "view":
        slots.append(wp("wrapHandle").format(type=ret_handle, expr=zptr))
    elif ret_role != "unit":
        slots.append(vz.format(type=ret_type) if ret_type in valrec_types
                     else zero_literal(surf, ret_type, float_types))
    for o in outs:
        if o.role == "out_view":
            slots.append(wp("wrapHandle").format(type=o.handle, expr=zptr))
        elif o.role == "inout_buffer":
            slots.append(zero_literal(surf, o.len_type, float_types))
        elif o.check == "out_valrec" or o.btrc_type in valrec_types:
            slots.append(vz.format(type=o.btrc_type))
        else:
            slots.append(zero_literal(surf, o.btrc_type, float_types))
    if not slots:
        return wp("retVoid")
    expr = slots[0] if len(slots) == 1 else surf.part("module", "pairType").format(elems=", ".join(slots))
    return wp("retStmt").format(expr=expr).lstrip()


def emit_foreign_views(surf: Surface, used_views: set[str]) -> list[str]:
    """Emits `ForeignReadView` and `ForeignWriteView` structs on demand when referenced."""
    rv, wv = surf.part("cb", "readViewName"), surf.part("cb", "writeViewName")
    out = []
    if rv in used_views or wv in used_views:
        out.append(surf.part("cb", "readViewStruct"))
    if wv in used_views:
        out.append(surf.part("cb", "writeViewStruct"))
    return out


def emit_handle_class(surf: Surface, h: HandleSpec, hlp_fn, float_types: frozenset[str]) -> str:
    """Emits one safe handle class with `rawHandle`, `rawHandleRt`, `rawAddress`, and optional memory views."""
    is_ptr = h.raw_type == surf.part("module", "rawPtr")
    body = (surf.part("handle", "rcRelease" if is_ptr else "scalarRelease").format(release_fn=hlp_fn(h.release))
            if h.release else "")
    send = surf.part("handle", "sendMark") if h.send else ""
    extra = (surf.part("handle", "rawGetter").format(send=send, raw_type=h.raw_type, name=h.name)
             + surf.part("handle", "rawRtGetter").format(send=send, raw_type=h.raw_type,
                                                         zero=zero_literal(surf, h.raw_type, float_types))
             + (surf.part("handle", "rawAddrMethod") if is_ptr else "")
             + (surf.part("handle", "memReadMethods") if h.memory in ("readOnly", "readWrite") else "")
             + (surf.part("handle", "memWriteMethods") if h.memory == "readWrite" else ""))
    if h.ownership == "unique":
        extra += surf.part("handle", "consumeClosesMethod" if h.closes else "consumeMethod").format(
            raw_type=h.raw_type, name=h.name)
    if h.closes:
        extra += surf.part("handle", "closeMethod").format(close_body=body or surf.part("handle", "noopRelease"))
    return surf.main("handle").format(name=h.name, raw_type=h.raw_type, dtor_body=body, extra=extra)


def emit_xplat_param(surf: Surface, fn, p, decls: list[str], preps: list[str], outs: list,
                     arg_by_idx: dict[int, str], type_ranges: dict[str, tuple[int, int]] | None,
                     rt_guards: list[str]) -> bool:
    """Emits prep and ABI argument wiring for `in_array`, `view`, `callback_ctx`, and `inout_buffer`."""
    wp, raw_i64 = lambda k: surf.part("wrapper", k), surf.part("module", "rawI64")
    if p.role == "in_array":
        preps.append(wp("inArrCheck").format(name=p.name, count=p.count, op=fn.name))
        arg_by_idx[p.orig_idx] = wp("rangeArg").format(name=p.name)
    elif p.role == "view":
        arg_by_idx[p.orig_idx] = wp("viewArg").format(name=p.name)
    elif p.role == "callback_fn":
        k = "tokRawArg" if p.raw_type == surf.part("module", "rawPtr") else "tokFnArg"
        arg_by_idx[p.orig_idx] = surf.part("cb", k).format(name=p.elem_type or p.name)
    elif p.role == "callback_ctx":
        decls.append(wp("handleDecl").format(raw_type=surf.part("module", "rawPtr"), name=p.name, zero=wp("zeroPtr")))
        ck = ("optCbCtxValRt" if p.nullable else "cbCtxValRt") if fn.realtime else (
            "optCbCtxVal" if p.nullable else "cbCtxVal")
        preps.append(wp(ck).format(name=p.name))
        if fn.realtime and not p.nullable:
            rt_guards.append(p.name)
        arg_by_idx[p.orig_idx] = wp("handleArg").format(name=p.name)
    elif p.role == "inout_buffer":
        decls.append(wp("outInit").format(raw_type=p.len_type, name=p.name, zero=wp("zeroInt")))
        le = (wp("rangeLenCast").format(len_type=p.len_type, name=p.name) if p.len_type != raw_i64
              else wp("rangeLen").format(name=p.name))
        lr = type_ranges.get(p.len_type) if (type_ranges and p.len_type) else None
        hi = lr[1] if (lr is not None and lr[1] < (1 << 63) - 1) else None
        if p.nullable:
            decls.append(wp("optBufDecl").format(elem=p.elem_type, name=p.name))
            mc = wp("optInoutMaxChk").format(name=p.name, max_val=hi, op=fn.name) if hi is not None else ""
            preps.append(wp("optInoutFill").format(name=p.name, max_chk=mc, len_expr=le))
            arg_by_idx[p.orig_idx] = f"{p.name}_raw"
        else:
            if hi is not None:
                preps.append(wp("lenMaxCheck").format(name=p.name, max_val=hi, op=fn.name))
            preps.append(wp("inoutSet").format(name=p.name, len_expr=le))
            arg_by_idx[p.orig_idx] = wp("rangeArg").format(name=p.name)
        arg_by_idx[p.paired_idx] = wp("outArg").format(name=p.name)
        outs.append(p)
    elif p.role == "inout_scalar":
        decls.append(wp("inoutScalarInit").format(raw_type=p.elem_type, name=p.name))
        arg_by_idx[p.orig_idx] = wp("outArg").format(name=p.name)
        outs.append(p)
    elif p.role == "raw_buffer":
        if p.nullable:
            decls.append(wp("optBufDecl").format(elem=p.elem_type, name=p.name))
            preps.append(wp("optBufFill").format(name=p.name))
            arg_by_idx[p.orig_idx] = f"{p.name}_raw"
        else:
            arg_by_idx[p.orig_idx] = wp("rangeArg").format(name=p.name)
    else:
        return False
    return True


def dedup_link_flags(flag_lists) -> list[str]:
    """Deduplicates linker flags while preserving paired flags such as `-framework Foo`."""
    out, seen = [], set()
    for toks in flag_lists:
        i = 0
        while i < len(toks):
            pair = (toks[i], toks[i + 1]) if i + 1 < len(toks) and not toks[i + 1].startswith("-") else (toks[i],)
            if pair not in seen:
                seen.add(pair)
                out.extend(pair)
            i += len(pair)
    return out


def collect_link_flags(conv: Convention, headers: list[tuple[str, bool]]) -> list[str]:
    """Derives deduplicated linker flags from declarative `link_flags` convention rules."""
    return dedup_link_flags([x.strip() for x in r.get("flags", "").split(",") if x.strip()]
                            for h_name, _ in headers for r in conv.rules_of("link_flags")
                            if h_name.startswith(r.get("prefix", "")))


def finalize_report(mod, conv: Convention, overrides: dict[str, dict], extra: dict | None = None) -> None:
    """Attaches declarative link flags, canonical path-free JSON report, and SHA-256 digest."""
    mod.link_flags = collect_link_flags(conv, mod.headers)
    mod.report = {
        "convention": mod.convention, "module": mod.module, "reader": mod.reader,
        "headers": [h for h, _ in mod.headers],
        "handles": [{"name": h.name, "ownership": h.ownership, "raw_type": h.raw_type,
                     "retain": h.retain, "release": h.release, "closes": h.closes,
                     **({"memory": h.memory} if h.memory else {})}
                    for h in sorted(mod.handles.values(), key=lambda x: x.name)],
        "functions": [{
            "name": f.sym_key, "kind": f.kind, "result": f.emitted_result or f.ret_type, "result_role": f.ret_role,
            "result_raw": f.c_result, "result_ownership": f.ret_ownership, "result_tier": f.ret_tier,
            "status": f.status.get("check", ""), "thread": f.thread, "blocking": f.blocking,
            "availability": f.availability, **({"realtime": True} if f.realtime else {}),
            "params": [{"name": p.name, "role": p.role, "type": p.btrc_type, "raw": p.raw_c,
                        "nullable": p.nullable, "ownership": p.ownership, "tier": p.tier} for p in f.params],
        } for f in mod.functions],
        "constants": [{"name": c.name, "kind": c.kind, "type": c.btrc_type} for c in mod.consts],
        "enums": [{"name": n, "underlying": u, "variants": [[vn, vv] for vn, vv in vs]} for n, u, vs in mod.enums],
        "overrides": {k: overrides[k] for k in sorted(overrides)},
        "link_flags": list(mod.link_flags),
        **(extra or {}),
    }
    mod.report_json = json.dumps(mod.report, sort_keys=True, indent=2) + "\n"
    mod.digest = hashlib.sha256(mod.report_json.encode("utf-8")).hexdigest()
