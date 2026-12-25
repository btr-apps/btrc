"""Checks of what a manifest says of the parameters and results of callbacks, delegates and COM sinks."""

from __future__ import annotations

import re

from .bind_memory import lend_lengths
from .bind_report import c_base_type, c_ptr_info, check_bind
from .conventions import C_ABI_RE, BindingError, Convention, HandleSpec, RawUnit, Surface

C_FIELD_RE = re.compile(
    r"\A[A-Za-z_][A-Za-z0-9_]*(?:\[(?:0|[1-9][0-9]*)\])*(?:\.[A-Za-z_][A-Za-z0-9_]*(?:\[(?:0|[1-9][0-9]*)\])*)*\Z")
C_FNPTR_TYPEDEF_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
C_FNPTR_ABS_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_ *]*\(\s*\*\s*\)\s*\([A-Za-z0-9_ *,.]*\)\Z")


def is_id(s: str) -> bool:
    return isinstance(s, str) and s.isascii() and s.isidentifier()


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
    check_bind(hfn is None or hfn.header_path not in unit.c_included_paths,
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
    out, ctx_seen, seen_names = [], False, set()
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    c_tok = conv.first_token("const_tok")
    for idx, p in enumerate(raw_ps):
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
            check_bind(realtime and not (hm and hm.lent) or not lent or bad_ptr,
                       f"callback param '{pname}' needs a non-realtime borrowed or reference-counted handle")
            out.append({"name": pname, "role": "handle", "c_type": ct, "type": hn, "raw_type": hm.raw_type,
                        "is_ptr": hm.is_ptr, "retain": hm.retain if hm.ownership == "rc" else "",
                        "memory": hm.memory})
        elif role in ("text", "texts") and allow_vh:
            ct, stars = norm_c_abi(p.get("c-type", ""), "type"), 1 + (role == "texts")
            made = conv.type_maps.get(c_base_type(ct, c_tok), {})
            check_bind(ct.count("*") != stars or made.get("element", made.get("to")) != surf.part("module", "rawByte"),
                       f"'{pname}' with role = '{role}' has the C type '{ct}'")
            check_bind(stars > 1 and not p.get("length"),
                       f"'{pname}' needs a 'length', the parameter with the number of texts")
            out.append({"name": pname, "role": role, "c_type": ct, "type": surf.part("cb", f"{role}Type"),
                        "raw_type": raw_ptr})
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
