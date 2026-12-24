"""By-value C/ObjC foreign record bindings (`by-value = true` on `[[native.bindings.records]]`).

Emits value type declarations and field-mapping converter blocks exclusively via `@surface`
templates in `spec/language/bindings.btrd`, with zero heap allocation or `NSInvocation`.
"""

from __future__ import annotations

from . import bind_rules as br
from .bind_rec import C_FIELD_RE, _reverse_c_type, check_scalar_type, is_id, norm_c_abi
from .conventions import BindingError, BoundParam, Convention, RawParam, RawTypeRef, Surface

VALREC_FORBID = ("alloc", "destroy", "release", "closes", "handle-pattern", "handle-c-type")
VALREC_FIELD_KEYS = frozenset({"name", "btrc", "kind", "type", "c-type"})


def _valrec_lookup(conv: Convention, ref: RawTypeRef) -> dict[str, str] | None:
    key = f"{ref.c_tag} {ref.base}" if ref.c_tag else ref.base
    tm = conv.type_maps.get(key)
    return tm if tm and tm.get("valueRecord") else None


def type_map_for(conv: Convention, ref: RawTypeRef) -> dict[str, str] | None:
    """Looks up a scalar or `by-value` struct `typeMap` entry, including `const` and tagged structs."""
    if ref.pointers != 0:
        return None
    if not ref.c_tag and (tm := conv.type_maps.get(ref.raw)) is not None:
        return tm
    return _valrec_lookup(conv, ref)


def _check_valrec_ptr(cls, ref: RawTypeRef, p: RawParam, pname: str, po: str, sym_key: str,
                      nxt: RawParam | None) -> None:
    """Rejects `_Nullable` and `(T*, count)` array-pair patterns on by-value foreign record pointers."""
    if ref.nullable is True or p.optional or po == "nullable":
        raise cls._err(f"nullable by-value pointer '{p.name or pname}' of '{sym_key}' is not supported")
    if nxt is not None and cls._int_len_type(nxt):
        unnamed = {x.strip() for r in cls.conv.rules_of("buffer_unnamed")
                   for x in r.get("lenTypes", "").split(",") if x.strip()}
        is_size_t = not nxt.name and cls.conv.type_maps.get(nxt.type.raw, {}).get("check") == "nonNegative"
        if (nxt.name and nxt.name.lower() in cls._len_names) or nxt.type.raw in unnamed or is_size_t:
            raise cls._err(f"array of by-value records '{p.name or pname}' of '{sym_key}' is not supported")


def classify_out_value(cls, ref: RawTypeRef, p: RawParam, pname: str, tier: str,
                       sym_key: str, orig_idx: int, nxt: RawParam | None) -> BoundParam | None:
    """Classifies a non-const `T *` out-parameter targeting a `by-value` foreign record or scalar."""
    if ref.pointers != 1 or ref.is_const or ref.array_len is not None or ref.fn_ptr is not None:
        return None
    if (tm := _valrec_lookup(cls.conv, ref)) is not None:
        _check_valrec_ptr(cls, ref, p, pname, "", sym_key, nxt)
        to_t = tm["to"]
        return BoundParam(pname, "out_scalar", to_t, cls._mp("addrType").format(elem=to_t),
                          tm["foreign"], ref.raw, tier, elem_type=to_t, check="out_valrec", orig_idx=orig_idx)
    if (not ref.c_tag and (tm := cls.conv.type_maps.get(ref.base))
            and not tm.get("valueRecord") and (sc := tm["to"]) != cls._mp("rawVoid")):
        return BoundParam(pname, "out_scalar", sc, cls._mp("addrType").format(elem=sc),
                          cls._c_abi(ref), ref.raw, tier, elem_type=sc, orig_idx=orig_idx)
    return None


def classify_value_param(cls, ref: RawTypeRef, pname: str, p: RawParam, po: str,
                         sym_key: str, idx: int, fn_kind: str, raw_void: str,
                         nxt: RawParam | None = None) -> BoundParam | None:
    """Classifies a scalar, enum, by-value struct (`T` / `const T`), or `const T *` struct parameter."""
    if (ref.pointers == 1 and ref.is_const and ref.array_len is None and ref.fn_ptr is None
            and fn_kind in ("c_fn", "objc_msg") and (ptm := _valrec_lookup(cls.conv, ref)) is not None):
        _check_valrec_ptr(cls, ref, p, pname, po, sym_key, nxt)
        if po:
            raise cls._err(f"incompatible override '{po}' on by-value pointer '{p.name or pname}' of '{sym_key}'")
        to_t = ptm["to"]
        return BoundParam(pname, "scalar", to_t, to_t, ptm["foreign"], ref.raw,
                          "convention", check="const_ptr", orig_idx=idx)
    tm = type_map_for(cls.conv, ref)
    es = "" if tm or ref.pointers != 0 or ref.c_tag else br.enum_scalar(ref, cls.conv, cls.unit)
    if not tm and not es:
        return None
    to_t, chk_s = (tm["to"], tm.get("check", "")) if tm else (es, "")
    is_null = bool(ref.nullable is True or p.optional or po == "nullable")
    if to_t == raw_void or (po and po != "nullable") or (is_null and fn_kind in ("c_fn", "objc_msg")):
        raise cls._err(f"invalid scalar parameter '{p.name or pname}' of '{sym_key}'")
    bt = cls._opt(to_t, is_null)
    c_abi = tm["foreign"] if (tm and tm.get("valueRecord")) else cls._c_abi(ref)
    return BoundParam(pname, "scalar", bt, bt if fn_kind in ("jvm_fn", "idl_fn") else to_t,
                      c_abi, ref.raw, "manifest" if po else "convention", is_null, check=chk_s, orig_idx=idx)


def order_records(records: list[dict]) -> list[dict]:
    """Validates `by-value` record dependency cycles (`E0144`) and orders nested records cleanly."""
    val_map = {r["name"]: r for r in records if r.get("by-value")}
    if not val_map:
        return list(records)
    deps: dict[str, list[str]] = {}
    for name, rec in val_map.items():
        raw_f = rec.get("fields")
        fields = raw_f if isinstance(raw_f, (list, tuple)) else ()
        deps[name] = [f.get("type", "") for f in fields if isinstance(f, dict) and f.get("type", "") in val_map]
    state, ordered_vals = {}, []

    def visit(name: str) -> None:
        if state.get(name) == 2:
            return
        if state.get(name) == 1:
            raise BindingError("E0144", f"by-value record '{name}' has a cyclic dependency")
        state[name] = 1
        for dep in deps[name]:
            visit(dep)
        state[name] = 2
        ordered_vals.append(val_map[name])

    for name in val_map:
        visit(name)
    return [*ordered_vals, *(r for r in records if not r.get("by-value"))]


def register_value_records(conv: Convention, entry: dict) -> tuple[dict[str, dict[str, str]], bool]:
    """Validates `by-value` records and registers each C type in `type_maps` with `valueRecord`."""
    tmaps, has_valrec = dict(conv.type_maps), False
    recs = entry.get("records", ())
    for rec in recs:
        if "by-value" in rec and type(rec["by-value"]) is not bool:
            raise BindingError("E0144", f"record '{rec['name']}' field 'by-value' must be boolean")
        if not rec.get("by-value"):
            continue
        if conv.reader != "c":
            raise BindingError("E0144", f"by-value record '{rec['name']}' is only supported for C/ObjC conventions")
        name, ct = rec["name"], norm_c_abi(rec["c-type"], "record type")
        bad = next((k for k in VALREC_FORBID if k in rec), "")
        if bad or ct in tmaps:
            msg = (f"by-value record '{name}' cannot specify '{bad}'" if bad
                   else f"by-value record '{name}' collides with C type '{ct}'")
            raise BindingError("E0144", msg)
        tmaps[ct] = {"foreign": ct, "to": name, "valueRecord": "t"}
        has_valrec = True
    if has_valrec:
        order_records(list(recs))
    return tmaps, has_valrec


def emit_value_record(surf: Surface, conv: Convention, rec: dict, val_recs: dict[str, str],
                      scalar_types: frozenset[str], int_types: frozenset[str],
                      reserved: frozenset[str]) -> tuple[list[str], dict]:
    """Emits a by-value record declaration and field-mapping block via `@surface` templates."""
    name, ct = rec["name"], norm_c_abi(rec["c-type"], "record type")
    raw_void = surf.part("module", "rawVoid")
    raw_bool = surf.part("module", "rawBool")
    raw_fields = rec.get("fields")
    if not isinstance(raw_fields, (list, tuple)) or not raw_fields:
        raise BindingError("E0144", f"by-value record '{name}' requires a non-empty 'fields' list")
    f_lines: list[str] = []
    m_lines: list[str] = []
    rep_fields: list[dict] = []
    used_f: set[str] = set()
    for f in raw_fields:
        if not isinstance(f, dict) or not C_FIELD_RE.match(str(f.get("name", ""))) or (set(f) - VALREC_FIELD_KEYS):
            raise BindingError("E0144", f"by-value record '{name}' has invalid field entry")
        fname = f["name"]
        btrc = f.get("btrc", fname.split(".")[-1])
        bt = f.get("type", "")
        if not is_id(btrc) or btrc in reserved or btrc in used_f:
            raise BindingError("E0144", f"by-value record '{name}.{fname}' has invalid or colliding name '{btrc}'")
        used_f.add(btrc)
        kind = f.get("kind", "record" if bt in val_recs else "scalar")
        if kind == "record":
            if bt not in val_recs or bt == name:
                raise BindingError("E0144", f"by-value record '{name}.{fname}' references unknown record '{bt}'")
            raw_fc, init = f.get("c-type", "") or val_recs[bt], surf.part("cb", "valRecZeroStruct").format(type=bt)
        elif kind == "scalar":
            check_scalar_type(bt, scalar_types, raw_void, False, f"by-value record '{name}.{fname}'")
            raw_fc = f.get("c-type", "") or _reverse_c_type(bt, conv)
            zk = "zeroBool" if bt == raw_bool else ("zeroInt" if bt in int_types else "zeroFloat")
            init = surf.part("wrapper", zk)
        else:
            raise BindingError("E0144", f"by-value record '{name}.{fname}' does not support kind '{kind}'")
        fct = norm_c_abi(raw_fc, "field type") if raw_fc else ""
        if not fct or "*" in fct or fct == raw_void:
            raise BindingError("E0144", f"invalid C type '{fct}' on '{name}.{fname}'")
        f_lines.append(surf.part("cb", "valRecField").format(type=bt, name=btrc, init=init))
        m_lines.append(surf.part("cb", "valRecMapField").format(
            c_field=fname, c_field_type=fct, owner=name, field=btrc))
        rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "type": bt, "c_type": fct})
    return ([surf.part("cb", "valRecStruct").format(name=name, fields="\n".join(f_lines)),
             surf.part("cb", "valRecMap").format(c_type=ct, name=name, fields="\n".join(m_lines))],
            {"name": name, "c_type": ct, "by_value": True, "fields": rep_fields})
