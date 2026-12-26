"""Checks of what a manifest says of the parameters and results of callbacks, delegates and COM sinks."""

import re

from .bind_memory import lend_lengths
from .bind_shared import c_base_type, c_ptr_info, check_bind
from .conventions import C_ABI_RE, Convention, RawUnit, Surface

C_FIELD_RE = re.compile(
    r"\A[A-Za-z_][A-Za-z0-9_]*(?:\[(?:0|[1-9][0-9]*)\])*(?:\.[A-Za-z_][A-Za-z0-9_]*(?:\[(?:0|[1-9][0-9]*)\])*)*\Z")
C_FNPTR_ABS_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_ *]*\(\s*\*\s*\)\s*\([A-Za-z0-9_ *,.]*\)\Z")


def is_id(s: str) -> bool:
    return isinstance(s, str) and s.isascii() and s.isidentifier()


def valid_fnptr(s: str) -> bool:
    if not isinstance(s, str):
        return False
    norm = " ".join(s.split())
    return is_id(norm) or bool(C_FNPTR_ABS_RE.match(norm))


def norm_c_abi(val: str, what: str) -> str:
    s = " ".join(str(val).split())
    check_bind(not C_ABI_RE.match(s), f"unsafe C {what} '{val}'")
    return s


def check_c_helper(sym: str, owner: str, unit: RawUnit) -> None:
    check_bind(not all(map(is_id, str(sym).split("."))), f"{owner} has invalid C helper '{sym}'")
    hfn = unit.functions.get(sym)
    check_bind(hfn is None or hfn.kind != "idl_fn" and hfn.header_path not in unit.c_included_paths,
               f"{owner} helper '{sym}' is not declared in any C11-included header")


def check_scalar_type(surf: Surface, bt: str, what: str, *more: str) -> str:
    check_bind(not isinstance(bt, str) or bt not in (*surf.scalars, surf.part("module", "rawBool"), *more),
               f"invalid btrc scalar type '{bt}' on {what}")
    return bt


def resolve_scalar_result(c_raw: str, b_raw: str, conv: Convention, surf: Surface, what: str) -> tuple[str, str]:
    raw_void = surf.part("module", "rawVoid")
    c_res = norm_c_abi(c_raw or raw_void, what)
    check_bind("*" in c_res, f"pointer C type '{c_res}' not allowed for scalar {what}")
    known = conv.type_maps.get(c_res, {})
    res_t = b_raw or (raw_void if c_res == raw_void else known.get("to", ""))
    check_scalar_type(surf, res_t, what, raw_void, *[known.get("to")] * ("value" in known))
    check_bind((c_res == raw_void) != (res_t == raw_void), f"type mismatch between '{c_res}' and '{res_t}' on {what}")
    return c_res, res_t


def resolve_params(raw_ps: list, conv: Convention, surf: Surface, needs_context: str, seen_names: set[str],
                   used_views: set[str], realtime: bool, mat_h) -> list[dict]:
    """Normalizes callback parameters. A nonempty needs_context names the callback requiring one context."""
    out = []
    raw_void, raw_ptr = surf.part("module", "rawVoid"), surf.part("module", "rawPtr")
    c_tok = conv.first_token("const_tok")
    for idx, p in enumerate(raw_ps):
        pname = p.get("name", f"arg{idx}")
        check_bind(not is_id(pname) or pname in surf.names or pname in seen_names,
                   f"invalid or colliding parameter name '{pname}'")
        seen_names.add(pname)
        role = p.get("role", "value")
        check_bind(role not in ("value", "context", "view", "handle", "text", "texts"),
                   f"unknown or disallowed parameter role '{role}' on '{pname}'")
        ct = norm_c_abi(p.get("c-type", ""), "type")
        param = {"name": pname, "role": role, "c_type": ct, "length": p.get("length", ""), "lent": ""}
        if role == "context":
            check_bind(not needs_context or "*" not in ct, f"invalid or duplicate context '{pname}'")
            needs_context = ""
            param["type"] = raw_ptr
        elif role == "view":
            vn = p.get("view", "")
            stars, is_c, _, _ = c_ptr_info(ct, c_tok)
            check_bind(vn not in surf.views or stars != 1 or (surf.views[vn] == "rw" and is_c),
                       f"callback param '{pname}' has invalid view '{vn}'")
            used_views.add(vn)
            param.update(type=vn, raw_type=raw_ptr)
        elif role == "handle":
            hn = p.get("handle", "")
            hm = mat_h(hn)
            problem = f"callback param '{pname}' needs a non-realtime borrowed or reference-counted handle"
            check_bind(hm is None or realtime and not hm.lent, problem)
            stars = ct.count("*")
            bad_ptr = (ct != hm.c_type and stars != (hm.c_type.count("*") or 1)) if hm.is_ptr else stars != 0
            retain = hm.retain if hm.ownership == "rc" else ""
            check_bind(bad_ptr or not (retain or conv.reader == "java"  # which gives the callback a reference
                                       or hm.ownership == "borrowed" and not hm.release), problem)
            param.update(type=hn, raw_type=hm.raw_type, is_ptr=hm.is_ptr, retain=retain, memory=hm.memory,
                         lent=surf.part("handle", "lentArgument") if hm.closer else "")
        elif role in ("text", "texts"):
            stars = 1 + (role == "texts")
            made = conv.type_maps.get(c_base_type(ct, c_tok), {})
            check_bind(ct.count("*") != stars or made.get("element", made.get("to")) != surf.part("module", "rawByte"),
                       f"'{pname}' with role = '{role}' has the C type '{ct}'")
            check_bind(stars > 1 and not param["length"],
                       f"'{pname}' needs a 'length', the parameter with the number of texts")
            param.update(type=surf.part("cb", f"{role}Type"), raw_type=raw_ptr)
        else:
            check_bind("*" in ct or ct == raw_void, f"invalid C type '{ct}' for scalar parameter '{pname}'")
            known = conv.type_maps.get(ct, {})  # a number, or a struct that btrc has as a value
            param["type"] = check_scalar_type(surf, p.get("type", "") or known.get("to", ""), f"parameter '{pname}'",
                                              *[known.get("to")] * ("value" in known))
        out.append(param)
    lend_lengths(surf, conv, out)
    check_bind(bool(needs_context), f"{needs_context} requires one parameter with role = 'context'")
    return out
