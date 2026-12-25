"""Binding decision-report serialization, override validation, and view emission helpers.

Split from `conventions.py` and `bind_rules.py` to keep every module compact. The report names every handle, record,
callback, COM-call, and override capability.
"""

from __future__ import annotations

import json
import re


class BindingError(RuntimeError):
    """Error raised when a binding symbol cannot be classified (`E0144`)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def check_lit(val: str, what: str, forbid: str = "") -> str:
    """`val`, which has nothing that would end the literal that it goes into."""
    if any(ch in '"\\\n\r' + forbid or ord(ch) < 32 for ch in val):
        raise BindingError("E0144", f"unsafe character in emitted {what}")
    return val


class MissingHeader(BindingError):
    """An `#include` names a header that isn't there."""


C_ABI_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:(?: +| *\*+ *)[A-Za-z_][A-Za-z0-9_]*)*(?: *\*)*\Z")
C_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

STATUS = frozenset({"none", "errno", "nonZero", "negative", "winBool", "nullErrno", "jniException",
                    "wsa", "nullWin", "invalidWin", "invalidErrno", "endErrno"})


def takes_context(cb: dict) -> bool:
    """Whether C passes a declared callback back its context, which says which callback it calls."""
    return cb.get("mode", "c") == "c" and not cb.get("contextless")


def check_bind(bad: bool, msg: str) -> None:
    if bad:
        raise BindingError("E0144", msg)


def hlp_name(sym: str) -> str:
    clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", sym)).strip("_") or "fn"
    return f"hlp_{clean}"


def wrap_opt_handle(surf: Surface, hname: str, is_ptr: bool, retain_sym: str,
                    expr: str, out: str, needs_ret: bool, length: str = "") -> str:
    wp = lambda k: surf.part("wrapper", k)
    cond = wp("condNonNull" if is_ptr else "condNonZero").format(expr=expr)
    ret = wp("retainInd").format(retain_fn=hlp_name(retain_sym), expr=expr) if needs_ret else ""
    return wp("wrapOptHandle").format(type=hname, out=out, cond=cond, retain=ret, expr=expr, length=length)


def dispatch_params(surf: Surface, params: list[dict], closed: str) -> tuple[list[str], str, str, str]:
    """How a dispatch function passes foreign `params` on: `(handler types, raw parameters, wrapping code, arguments)`.

    A foreign caller lends each handle for the call, so a counted one is retained before it is wrapped. Without memory
    for the copy of a text C gets `closed`, as from a callback that is closed.
    """
    types, wraps, args = [], [], []
    for p in params:
        if p["role"] == "handle":
            types.append(surf.part("module", "optType").format(inner=p["type"]))
            args.append(f"{p['name']}_h")
            wraps.append(wrap_opt_handle(surf, p["type"], p["is_ptr"], p["retain"], p["name"], args[-1],
                                         bool(p["retain"]), p.get("length", "")) + "\n")
        elif p["role"] in ("text", "texts"):
            types.append(p["type"])
            args.append(f"{p['name']}_text")
            wraps.append(surf.part("cb", f"{p['role']}Copy").format(name=p["name"], length=p["length"], closed=closed))
        else:
            types.append(p["type"])
            args.append(surf.part("wrapper", "wrapHandle").format(type=p["type"], expr=p["name"] + p.get("length", ""))
                        if p["role"] == "view" else p["name"])
    raw_ps = "".join(f", {p.get('raw_type', p['type'])} {p['name']}" for p in params)
    return types, raw_ps, "".join(wraps), ", ".join(args)


def consumes_result(status: dict[str, str], has_outs: bool) -> bool:
    """True when `status` consumes the foreign return value into a throw check."""
    mode = status.get("consumes", "")
    return mode.startswith("t") or (has_outs and mode == "withOuts")


def given_back(role: str, kind: str, handle: str, status: dict[str, str], outs: list) -> list[tuple[str, str, str]]:
    """What a call gives back, each with its role, its type in btrc and its handle's class: the result if no check takes
    it, and then the out parameters. An array gives each of its elements."""
    found = [] if role == "unit" or consumes_result(status, bool(outs)) else [(role, kind, handle)]
    for o in outs:
        each = {"out_array": o.elem_type, "inout_buffer": o.len_type}.get(o.role, o.btrc_type)
        found += [(o.role, each, o.handle)] * (o.count if o.role == "out_array" else 1)
    return found


def together(surf: Surface, parts: list[str], none: str = "") -> str:
    """The types or values of what a function gives back as one, or `none` if there are no parts."""
    if len(parts) < 2:
        return parts[0] if parts else none
    return surf.part("module", "pairType").format(elems=", ".join(parts))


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


def piece(surf: Surface, shape: str, flags: list[str], name: str) -> str:
    """The template for a piece of a parameter or a result, by the most that is known about it: `textOptJvmPrep` goes
    before `textJvmPrep`, that before `textOptPrep`, and `textPrep` is last. It's empty if there is none to add."""
    names = (shape + "".join(flag for at, flag in enumerate(flags) if some >> at & 1) + name
             for some in range((1 << len(flags)) - 1, -1, -1))
    return next((surf.part("wrapper", each) for each in names if surf.has_part("wrapper", each)), "")


def rt_zero_return(surf: Surface, fn, outs: list, float_types: frozenset[str], valrec_types: frozenset[str]) -> str:
    """What a `@realtime` function returns where it can't make the call: zero for each value that it gives back."""
    def zero(role: str, kind: str) -> str:
        if kind.endswith(surf.part("module", "optType").format(inner="")):
            return surf.part("host", "leftOut")
        if role.endswith("view"):
            return surf.part("wrapper", "wrapHandle").format(type=kind, expr=surf.part("wrapper", "zeroPtr"))
        return (surf.part("cb", "valRecZeroStruct").format(type=kind) if kind in valrec_types
                else zero_literal(surf, kind, float_types))

    given = given_back(fn.ret_role, fn.ret_type, fn.ret_handle, fn.status, outs)
    expr = together(surf, [zero(role, kind) for role, kind, _ in given])
    return surf.part("wrapper", "retStmt").format(expr=expr).lstrip() if expr else surf.part("wrapper", "retVoid")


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


def listed(rule: dict[str, str], key: str) -> list[str]:
    """The words of a rule's field that has several, with commas between them."""
    return [word for each in rule.get(key, "").split(",") if (word := each.strip())]


def collect_link_flags(conv: Convention, headers: list[tuple[str, bool]]) -> list[str]:
    """Derives deduplicated linker flags from declarative `link_flags` convention rules."""
    return dedup_link_flags(listed(r, "flags") for h_name, _ in headers for r in conv.rules_of("link_flags")
                            if h_name.startswith(r.get("prefix", "")))


def finalize_report(mod, conv: Convention, overrides: dict[str, dict], extra: dict | None = None) -> None:
    """Attaches declarative link flags and the canonical path-free JSON report."""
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
            "availability": f.availability, **({"realtime": True} if f.realtime else {}), "length": f.length,
            **({"in_table": f.method} if f.method else {}),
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
