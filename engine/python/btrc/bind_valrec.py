"""By-value C/ObjC foreign record bindings (`by-value = true` on `[[native.bindings.records]]`).

Emits value type declarations and field-mapping converter blocks exclusively via `@surface`
templates in `spec/language/bindings.btrd`, with zero heap allocation or `NSInvocation`.
"""

from __future__ import annotations

from dataclasses import replace

from . import bind_handles as bhand, bind_report as brep, bind_rules as br
from .bind_rec import _reverse_c_type, check_scalar_type, is_id, norm_c_abi
from .bind_report import check_bind
from .conventions import (ANON_TAG, BindingError, BoundParam, Convention, HandleSpec, RawParam, RawTypeRef, RawUnit,
                          Surface)

VALREC_FORBID = ("alloc", "destroy", "release", "closes", "handle-pattern", "handle-c-type",
                 "view", "array", "array-handle-pattern", "array-handle-c-type")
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
    if po == "nullable" or (po != "out" and (ref.nullable is True or p.optional)):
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
        _check_valrec_ptr(cls, ref, p, pname, "out" if tier == "manifest" else "", sym_key, nxt)
        to_t = tm["to"]
        return BoundParam(pname, "out_scalar", to_t, cls._mp("addrType").format(elem=to_t),
                          tm["foreign"], ref.raw, tier, elem_type=to_t, check="out_valrec", orig_idx=orig_idx)
    if (not ref.c_tag and (tm := cls.conv.type_maps.get(ref.base))
            and not tm.get("valueRecord") and (sc := tm["to"]) != cls._mp("rawVoid")):
        inner_c = cls._c_abi(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag))
        return BoundParam(pname, "out_scalar", sc, cls._mp("addrType").format(elem=sc),
                          inner_c, ref.raw, tier, elem_type=sc, orig_idx=orig_idx)
    return None


def classify_value_param(cls, ref: RawTypeRef, pname: str, p: RawParam, po: str,
                         sym_key: str, idx: int, fn_kind: str, raw_void: str,
                         nxt: RawParam | None = None) -> BoundParam | None:
    """Classifies a scalar, enum, by-value struct (`T` / `const T`), or `const T *` struct parameter."""
    if (ref.pointers == 1 and ref.is_const and ref.array_len is None and ref.fn_ptr is None
            and fn_kind in ("c_fn", "objc_msg") and (ptm := _valrec_lookup(cls.conv, ref)) is not None
            and not cls.has_handle(ref)):
        _check_valrec_ptr(cls, ref, p, pname, po, sym_key, nxt)
        if po:
            raise cls._err(f"incompatible override '{po}' on by-value pointer '{p.name or pname}' of '{sym_key}'")
        to_t = ptm["to"]
        return BoundParam(pname, "scalar", to_t, to_t, ptm["foreign"], ref.raw,
                          "convention", check="const_ptr", orig_idx=idx)
    tm = type_map_for(cls.conv, ref)
    es = "" if tm or ref.pointers != 0 else br.enum_scalar(ref, cls.conv, cls.unit)
    es = es if es in cls.int_types else ""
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
    ordered: dict[str, dict] = {}

    def visit(name: str, inside: tuple[str, ...]) -> None:
        check_bind(name in inside, f"by-value record '{name}' has a cyclic dependency")
        if name not in ordered:
            for field in val_map[name].get("fields", ()):
                if field.get("type") in val_map:
                    visit(field["type"], (*inside, name))
            ordered[name] = val_map[name]

    for name in val_map:
        visit(name, ())
    return [*ordered.values(), *(r for r in records if not r.get("by-value"))]


def rec_tag_aliases(name: str, conv: Convention, unit: RawUnit | None) -> tuple[list[str], tuple[str, str] | None]:
    """Follows typedef `name` to the record it names: `(typedef names, (keyword, tag) or None)`.

    A tag is in a namespace of its own (C11 6.2.3), so it is never one of the typedef names.
    """
    names, cur = [name], name
    while unit is not None and (td := unit.types.get(cur)) is not None:
        if td.kind in ("aggregate", "union_agg", "ptr_union"):
            kw = conv.first_token("struct_kw" if td.kind == "aggregate" else "union_kw")
            return names, ((kw, td.c_tag) if kw and td.c_tag else None)
        tgt = td.target
        if td.kind != "type_alias" or tgt is None or tgt.pointers or tgt.array_len is not None or tgt.fn_ptr:
            break
        if tgt.c_tag:
            named = tgt.c_tag != conv.first_token("enum_kw") and not tgt.base.startswith(ANON_TAG)
            return names, ((tgt.c_tag, tgt.base) if named else None)
        if tgt.base in conv.type_maps or tgt.base in names:
            break
        names.append(tgt.base)
        cur = tgt.base
    return names, None


def register_value_records(conv: Convention, entry: dict,
                           unit: RawUnit | None = None) -> tuple[dict[str, dict[str, str]], bool]:
    """Validates `by-value` records and registers each C type in `type_maps` with `valueRecord`."""
    tmaps, has_valrec = dict(conv.type_maps), False
    recs = entry.get("records", ())
    for rec in recs:
        check_bind("by-value" in rec and type(rec["by-value"]) is not bool,
                   f"record '{rec['name']}' field 'by-value' must be boolean")
        if not rec.get("by-value"):
            continue
        check_bind(conv.reader != "c", f"by-value record '{rec['name']}' is only supported for C/ObjC conventions")
        name, ct = rec["name"], norm_c_abi(rec["c-type"], "record type")
        bad = next((k for k in VALREC_FORBID if k in rec), "")
        check_bind(bool(bad) or ct in tmaps, (f"by-value record '{name}' cannot specify '{bad}'" if bad
                                              else f"by-value record '{name}' collides with C type '{ct}'"))
        vr_ent = {"foreign": ct, "to": name, "valueRecord": "t"}
        tmaps[ct] = vr_ent
        names, tag = rec_tag_aliases(ct, conv, unit)
        for alias in (*names[1:], *((" ".join(tag),) if tag else ())):
            tmaps.setdefault(alias, vr_ent)
        has_valrec = True
    if has_valrec:
        order_records(list(recs))
    return tmaps, has_valrec


def emit_value_record(surf: Surface, conv: Convention, rec: dict, val_recs: dict[str, str],
                      scalar_types: frozenset[str], int_types: frozenset[str],
                      reserved: frozenset[str]) -> tuple[list[str], dict]:
    """Emits a by-value record declaration and field-mapping block via `@surface` templates."""
    name, ct = rec["name"], norm_c_abi(rec["c-type"], "record type")
    raw_void, raw_bool, raw_fields = surf.part("module", "rawVoid"), surf.part("module", "rawBool"), rec.get("fields")
    check_bind(not raw_fields, f"by-value record '{name}' requires a non-empty 'fields' list")
    f_lines, m_lines, rep_fields, used_f, seen_c = [], [], [], set(), set()
    for f in raw_fields:
        check_bind(not rec.get("whole") and bool(set(f) - VALREC_FIELD_KEYS),
                   f"by-value record '{name}' has invalid field entry")
        fname, bt = f["name"], f.get("type", "")
        check_bind(fname in seen_c, f"by-value record '{name}' duplicate C field '{fname}'")
        seen_c.add(fname)
        btrc = f.get("btrc", fname.split(".")[-1])
        check_bind(not is_id(btrc) or btrc in reserved or btrc in used_f,
                   f"by-value record '{name}.{fname}' has invalid or colliding name '{btrc}'")
        used_f.add(btrc)
        kind = f.get("kind", "record" if bt in val_recs else "scalar")
        if kind == "record":
            check_bind(bt not in val_recs or bt == name,
                       f"by-value record '{name}.{fname}' references unknown record '{bt}'")
            raw_fc, init = f.get("c-type", "") or val_recs[bt], surf.part("cb", "valRecZeroStruct").format(type=bt)
        elif kind == "scalar":
            check_scalar_type(bt, scalar_types, raw_void, False, f"by-value record '{name}.{fname}'")
            raw_fc = f.get("c-type", "") or _reverse_c_type(bt, conv)
            zk = "zeroBool" if bt == raw_bool else ("zeroInt" if bt in int_types else "zeroFloat")
            init = surf.part("wrapper", zk)
        else:
            raise BindingError("E0144", f"by-value record '{name}.{fname}' does not support kind '{kind}'")
        fct = norm_c_abi(raw_fc, "field type") if raw_fc else ""
        check_bind(not fct or "*" in fct or fct == raw_void, f"invalid C type '{fct}' on '{name}.{fname}'")
        for length in reversed(dims := f.get("dims", ())):
            init = surf.part("struct_class", "filled").format(value=init, length=length)
        f_lines.append(surf.part("cb", "valRecField").format(
            type=bt + "".join(f"[{length}]" for length in dims), name=btrc, init=init))
        m_lines.append(surf.part("cb", "valRecMapField").format(
            c_field=fname, c_field_type=fct, owner=name, field=btrc))
        rep_fields.append({"name": fname, "btrc": btrc, "kind": kind, "type": bt, "c_type": fct})
    return ([surf.part("cb", "valRecStruct").format(name=name, c_type=ct, fields="\n".join(f_lines)),
             surf.part("cb", "structMap" if rec.get("whole") else "valRecMap").format(
                 c_type=ct, name=name, fields="\n".join(m_lines))],
            {"name": name, "c_type": ct, "by_value": True, "fields": rep_fields})


def inout_len_type(cls, p: RawParam) -> str:
    """Returns integer btrc type if `p` is a non-const 1-pointer integer length out/inout param."""
    lref = cls._resolve_alias(p.type)
    if lref.c_tag or lref.pointers != 1 or lref.is_const or lref.array_len is not None or lref.sal_count:
        return ""
    tm = cls.conv.type_maps.get(lref.base, {})
    bt = "" if tm.get("valueRecord") else tm.get("to", "")
    return bt if bt in cls.int_types else ""


def prepass_buf_pairs(cls, raw_params: list[RawParam], pnames: list[str], by_name: dict[str, int],
                      p_ov: dict[str, str], skip: set[int], sym_key: str) -> dict[int, tuple[str, int]]:
    """Pre-pass pairing non-adjacent `buffer:<len>` and `[nullable_]inout_buffer:<len>` overrides."""
    pairs: dict[int, tuple[str, int]] = {}
    for i, p in enumerate(raw_params):
        if i in skip:
            continue
        okey = next((k for k in (p.name, pnames[i], f"arg{i}") if k in p_ov), "")
        po = p_ov.get(okey, "")
        if not po.startswith(("buffer:", "nullable_buffer:", "inout_buffer:", "nullable_inout_buffer:")):
            continue
        if p.type.sal_count:
            raise cls._err(f"buffer override conflicts with SAL count on '{p.name or pnames[i]}' in '{sym_key}'")
        mode, lname = po.split(":", 1)
        if lname not in by_name:
            raise cls._err(f"buffer override on '{p.name or pnames[i]}' names unknown length '{lname}' in '{sym_key}'")
        lidx = by_name[lname]
        if lidx == i or lidx in skip:
            raise cls._err(f"invalid paired length parameter '{lname}' in '{sym_key}'")
        if mode in ("buffer", "nullable_buffer"):
            if not cls._int_len_type(raw_params[lidx]):
                raise cls._err(f"buffer length parameter '{lname}' must be integer in '{sym_key}'")
        elif not inout_len_type(cls, raw_params[lidx]):
            raise cls._err(f"inout_buffer length '{lname}' must be non-const integer pointer in '{sym_key}'")
        skip.add(lidx)
        pairs[i] = (mode, lidx)
    return pairs


def buffer_elem(cls, ref: RawTypeRef) -> str | None:
    """What a pointer can go to several of: numbers, or structs that are values."""
    rec = _valrec_lookup(cls.conv, ref)
    return rec["to"] if rec else cls._buf_elem(ref)


def classify_xplat_param(cls, pname: str, ref: RawTypeRef, p: RawParam, po: str, sym_key: str, idx: int,
                         raw_void: str, ov_buf_pairs: dict[int, tuple[str, int]],
                         raw_params: list[RawParam]) -> BoundParam | None:
    """Classifies `buffer:`, `inout_buffer:`, `as:`, `inout`, `view:`, `out_view:`, `callback_ctx:`, `raw_buffer`."""
    if idx in ov_buf_pairs:
        mode, lidx = ov_buf_pairs[idx]
        len_p = raw_params[lidx]
        elem = buffer_elem(cls, ref) if (ref.pointers == 1 and ref.array_len is None and ref.fn_ptr is None) else None
        if elem is None and "inout" not in mode and (h := cls._match_handle(ref.raw, ref.c_tag)) is not None:
            is_null = mode.startswith("nullable_")  # several structs or handles in one object, which knows how many
            return BoundParam(pname, "handle", cls._opt(h.name, is_null), h.raw_type, cls._c_abi(ref), ref.raw,
                              "manifest", is_null, "borrowed", h.name, paired_idx=lidx, orig_idx=idx,
                              len_type=cls._int_len_type(len_p), len_c_type=cls._c_abi(len_p.type))
        if elem is None or (mode != "buffer" and ref.is_const):
            raise cls._err(f"{mode} override on incompatible '{p.name or pname}' of '{sym_key}'")
        if mode == "buffer":
            made = cls._buf_param(pname, ref, elem, "manifest", idx, lidx, len_p)
            return made if elem == cls._buf_elem(ref) else replace(made, check="")  # a struct has its own checks
        is_null = mode.startswith("nullable_")
        rt = cls._opt(cls._mp("rangeType").format(elem=elem), is_null)
        at = cls._mp("addrType").format(elem=elem)
        len_c = brep.strip_one_ptr(cls._c_abi(cls._resolve_alias(len_p.type)))
        return BoundParam(pname, "inout_buffer", rt, at, cls._c_abi(ref), ref.raw, "manifest", is_null,
                          elem_type=elem, check=cls._buf_elem_check(ref), paired_idx=lidx, orig_idx=idx,
                          len_type=inout_len_type(cls, len_p), len_c_type=len_c)
    if po.startswith("as:"):
        tm, new, ranges = type_map_for(cls.conv, ref) or {}, po[3:], cls.type_ranges
        old = tm.get("to") or ("" if ref.pointers else br.enum_scalar(ref, cls.conv, cls.unit))
        if (h := cls._match_handle(ref.raw, ref.c_tag)) and h.ownership == "borrowed" and ranges.get(new) == (
                0, (1 << 64) - 1):
            old = new  # the number of a window or a module, which the program has as a number only
        if not {old, new} <= cls.int_types or ranges[new][1] - ranges[new][0] > ranges[old][1] - ranges[old][0]:
            raise cls._err(f"override '{po}' needs an integer type that fits in '{p.name or pname}' of '{sym_key}' "
                           f"(type '{ref.raw}')")
        return BoundParam(pname, "scalar", new, new, cls._c_abi(ref), ref.raw, "manifest",
                          check=tm.get("check", "") if ranges[new][0] < 0 else "", orig_idx=idx)
    if po == "inout":
        if ref.pointers != 1 or ref.is_const or ref.array_len is not None or ref.fn_ptr is not None or ref.sal_count:
            raise cls._err(f"inout override on incompatible '{p.name or pname}' of '{sym_key}'")
        tm = {} if ref.c_tag else cls.conv.type_maps.get(ref.base, {})
        sc = "" if tm.get("valueRecord") else tm.get("to", "")
        chk_s = tm.get("check", "") if sc else ""
        if not sc:
            es = br.enum_scalar(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag), cls.conv, cls.unit)
            sc = es if es in cls.int_types else ""
        if not sc or sc == raw_void:
            raise cls._err(f"inout override on non-scalar '{p.name or pname}' of '{sym_key}'")
        inner_c = cls._c_abi(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag))
        return BoundParam(pname, "inout_scalar", sc, cls._mp("addrType").format(elem=sc), inner_c, ref.raw,
                          "manifest", elem_type=sc, check=chk_s, orig_idx=idx)
    if po.startswith("view:"):
        vn = po[5:]
        if (vn not in cls.valid_views or ref.pointers != 1 or ref.array_len is not None
                or ref.fn_ptr is not None or ref.sal_count or (cls.valid_views[vn] == "ro" and not ref.is_const)):
            raise cls._err(f"view override '{po}' on incompatible '{p.name or pname}' of '{sym_key}'")
        cls.used_views.add(vn)
        return BoundParam(pname, "view", vn, cls._mp("rawPtr"), cls._c_abi(ref), ref.raw, "manifest",
                          handle=vn, orig_idx=idx)
    if po.startswith("out_view:"):
        vn = po[9:]
        if (vn not in cls.valid_views or ref.pointers != 2 or ref.mid_const or ref.array_len is not None
                or ref.fn_ptr is not None or ref.sal_count or (cls.valid_views[vn] == "rw" and ref.is_const)):
            raise cls._err(f"out_view override '{po}' on incompatible '{p.name or pname}' of '{sym_key}'")
        cls.used_views.add(vn)
        rp = cls._mp("rawPtr")
        return BoundParam(pname, "out_view", vn, cls._mp("addrType").format(elem=rp), cls._c_abi(ref), ref.raw,
                          "manifest", handle=vn, elem_type=rp, orig_idx=idx)
    if po.startswith(("out_handle:", "nullable_out_handle:")):
        is_null, hn = po.startswith("nullable_"), po.split(":", 1)[1]
        bh = None if ref.is_const else bhand.materialize_in_classifier(cls, hn) if _void_stars(cls, ref) == 2 else (
            cls._match_handle(f"{ref.base} *", ref.c_tag) if ref.pointers == 2 else None)
        if bh is None or bh.name != hn or bh.ownership == "rec_alloc" or bh.raw_type != cls._mp("rawPtr"):
            raise cls._err(f"out_handle override '{po}' on incompatible '{p.name or pname}' of '{sym_key}'")
        at = cls._mp("addrType").format(elem=bh.raw_type)
        return BoundParam(pname, "out_handle", cls._opt(bh.name, is_null), at, cls._c_abi(ref), ref.raw,
                          "manifest", is_null, br.out_ownership(ref, bh), bh.name, elem_type=bh.raw_type, orig_idx=idx)
    if h := named_handle(cls, po, ref, sym_key, ""):
        is_null = po.startswith("nullable_")
        return BoundParam(pname, "handle", cls._opt(h.name, is_null), h.raw_type, cls._c_abi(ref), ref.raw, "manifest",
                          is_null, "borrowed", h.name, orig_idx=idx)
    if po.startswith(("callback_ctx:", "nullable_callback_ctx:")):
        is_null, cbn = po.startswith("nullable_"), po.split(":", 1)[1]
        cb = next((c for c in cls.callbacks if c["name"] == cbn and brep.takes_context(c)), None)
        own = [q["c-type"] for q in (cb or {}).get("params", ()) if isinstance(q, dict) and q.get("role") == "context"]
        if cb is None or not (_void_stars(cls, ref) == 1 or cls._c_abi(ref) in own):
            raise cls._err(f"callback_ctx override '{po}' on incompatible '{p.name or pname}' of '{sym_key}'")
        return BoundParam(pname, "callback_ctx", cls._opt(cbn, is_null), cls._mp("rawPtr"), cls._c_abi(ref), ref.raw,
                          "manifest", is_null, handle=cbn, orig_idx=idx)
    if po in ("raw_buffer", "nullable_raw_buffer"):
        elem = buffer_elem(cls, ref)
        if elem is None or ref.pointers != 1 or ref.array_len is not None or ref.fn_ptr is not None or ref.sal_count:
            raise cls._err(f"{po} override on incompatible '{p.name or pname}' of '{sym_key}'")
        is_null = po.startswith("nullable_")
        check = cls._buf_elem_check(ref) if elem == cls._buf_elem(ref) else ""
        return BoundParam(pname, "raw_buffer", cls._opt(cls._mp("rangeType").format(elem=elem), is_null),
                          cls._mp("addrType").format(elem=elem), cls._c_abi(ref), ref.raw, "manifest",
                          is_null, elem_type=elem, check=check, orig_idx=idx)
    return None


def classify_array_param(cls, pname: str, ref: RawTypeRef, p: RawParam, po: str, sym_key: str,
                         idx: int, raw_void: str) -> BoundParam:
    """Classifies fixed-size C array parameters as `in_array` or `out_array`."""
    if (rec := _valrec_lookup(cls.conv, ref)) and not (po or ref.pointers or ref.sal_count) and ref.array_len:
        return BoundParam(pname, "in_array", cls._mp("rangeType").format(elem=rec["to"]),
                          cls._mp("addrType").format(elem=rec["to"]), rec["foreign"], ref.raw, "convention",
                          count=ref.array_len, check="in_records" if ref.is_const else "inout_records", orig_idx=idx)
    if br.is_valid_in_array(ref, po, cls.conv, raw_void):
        elem = cls.conv.element_type(ref.base)
        ctok = cls.conv.first_token("const_tok")
        c_abi = f"{ctok} {ref.base} *" if (ref.is_const and ctok) else f"{ref.base} *"
        return BoundParam(pname, "in_array", cls._mp("rangeType").format(elem=elem),
                          cls._mp("addrType").format(elem=elem), c_abi, ref.raw, "manifest",
                          elem_type=elem, count=ref.array_len, orig_idx=idx)
    if not br.is_valid_out_array(ref, po, cls.conv, raw_void):
        raise cls._err(f"fixed-size array '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
    elem = cls.conv.element_type(ref.base)
    return BoundParam(pname, "out_array", elem, cls._mp("addrType").format(elem=elem),
                      f"{ref.base} *", ref.raw, "manifest" if po else "convention",
                      elem_type=elem, count=ref.array_len, orig_idx=idx)


def classify_left_out(cls, fn: RawFunc, p: RawParam, ref: RawTypeRef, pname: str, sym_key: str,
                      idx: int, constant: str) -> BoundParam:
    """Classifies a pointer that the btrc function doesn't have. C gets null or a constant, whatever it points to."""
    name, takes_fn = p.name or pname, br.is_callback_ref(ref, cls.unit)
    pointed = br.resolve_alias(ref, cls.unit, cls.conv, lambda *_: False).pointers
    if fn.kind not in ("c_fn", "objc_msg") or not (pointed or takes_fn or ref.array_len is not None):
        raise cls._err(f"only a pointer of a C function can be left out, not '{name}' of '{sym_key}'")
    if constant:
        check_bind(constant not in cls.unit.macros,
                   f"override '{sym_key}.parameters.{name}' names '{constant}', which no header defines")
        return BoundParam(pname, "left_out", "", cls._mp("rawPtr"), constant, p.type.raw, "manifest",
                          check="c_constant", orig_idx=idx)
    if idx in fn.never_null or ref.nullable is False or (
            ref.nullable is None and (ref.in_nonnull_region or ref.sal_dir)):
        raise cls._err(f"parameter '{name}' of '{sym_key}' is never null, so it can't be left out")
    c_type = cls.surf.part("cb", "cVoidPtr")
    if p.type.fn_ptr is not None and fn.kind == "c_fn":
        c_type = " ".join(t for t in p.type.raw.split() if t != p.type.fn_ptr.name)
    elif takes_fn:
        c_type = cls._c_abi(p.type)
    return BoundParam(pname, "left_out", "", cls._mp("rawPtr"), c_type, p.type.raw, "manifest", orig_idx=idx)


def _void_stars(cls, ref: RawTypeRef) -> int:
    """1 for a `void *` and 2 for a `void **`, but 0 for any other type. A typedef counts as the type it stands for."""
    ref = br.resolve_alias(ref, cls.unit, cls.conv, lambda *_: False)
    plain = not (ref.c_tag or ref.mid_const or ref.fn_ptr or ref.sal_count) and ref.array_len is None
    return ref.pointers if plain and cls.conv.type_maps.get(ref.base, {}).get("to") == cls._mp("rawVoid") else 0


def named_handle(cls, said: str, ref: RawTypeRef, sym_key: str, of: str = "result ") -> HandleSpec | None:
    """The class that the manifest names for a `void *` or an `id` of C, or that the type has anyway."""
    if not (name := said.partition("handle:")[2]):
        return None
    any_object = ref.raw == cls.conv.first_token("objc_id") or (
        _void_stars(cls, ref) == 1 and not ref.is_const or cls.stands_for(name, ref))
    h = bhand.materialize_in_classifier(cls, name) if any_object else cls._match_handle(ref.raw, ref.c_tag)
    if h is None or h.name != name or h.raw_type != cls._mp("rawPtr") or (
            h.ownership == "rec_alloc" and of):
        raise cls._err(f"{of}override '{said}' is incompatible with '{sym_key}'")
    return h


def classify_memory_result(cls, ov_res: str, rref: RawTypeRef, sym_key: str) -> tuple[str, str, str, str, str]:
    """Validates and classifies a result that is a view, a `copy` or, as a `str_array`, a copy of a list of texts.

    A function can also give the address of the variable with such a list, as `_NSGetEnviron` does."""
    vn, raw_ptr, texts = ov_res[5:], cls._mp("rawPtr"), ov_res == "str_array"
    if rref.pointers not in ((2, 3) if texts else (1,)) or rref.array_len is not None or (
            cls._buf_elem(rref) not in cls.byte_types if not vn or texts
            else vn not in cls.valid_views or (cls.valid_views[vn] == "rw" and rref.is_const)):
        raise cls._err(f"result override '{ov_res}' is incompatible with '{sym_key}'")
    if texts or not vn:
        return ov_res, "", raw_ptr, (cls._mp("vecType").format(elem=cls._mp("textType")) if texts else
                                     cls._mp("rangeType").format(elem=cls._mp("rawByte"))), "manifest"
    cls.used_views.add(vn)
    return "view", vn, raw_ptr, vn, "manifest"


def validate_realtime_func(cls, fn, sym_key: str, ret_role: str, status: dict, blocking: str,
                           params: list[BoundParam]) -> None:
    """Enforces strict `@realtime` safety on C functions marked `realtime = true`."""
    ref = cls._resolve_alias(fn.result)
    lent = ret_role == "handle" and cls._match_handle(ref.raw, ref.c_tag).lent
    if fn.kind != "c_fn" or status or blocking or not lent and ret_role not in ("unit", "scalar", "view"):
        raise cls._err(f"realtime override on '{sym_key}' forbids status checks, blocking, or heap/text results")
    ok_roles = ("scalar", "view", "out_view", "buffer", "inout_buffer", "raw_buffer",
                "out_scalar", "inout_scalar", "handle", "callback_ctx", "left_out")
    for p in params:
        if p.role not in ok_roles or p.ownership == "consumed" or p.check == "nonNegative":
            raise cls._err(f"realtime override on '{sym_key}' forbids parameter '{p.name}' ({p.role})")
        most = cls.type_ranges.get(p.len_type, (0, 1 << 63))[1]
        if p.role in ("buffer", "inout_buffer") and p.paired_idx >= 0 and most < (1 << 63) - 1:
            raise cls._err(f"realtime override on '{sym_key}' forbids throwing length check on '{p.name}'")


def classify_text_like(cls, pname: str, ref: RawTypeRef, p: RawParam, po: str, sym_key: str,
                       idx: int) -> BoundParam | None:
    """Classifies `text`, `wide_text`, and `str_array` parameters via overrides or conventions."""
    kind = (po.removeprefix("nullable_") if po in ("text", "nullable_text", "wide_text", "nullable_wide_text",
                                                   "str_array", "nullable_str_array")
            else ("str_array" if not po and cls._has_rule("str_array", ref, "inp") else ""))
    if not kind:
        return None
    u16, rp = cls._mp("rawU16"), cls._mp("rawPtr")
    ok = (cls._has_rule(kind, ref, "inp")
          or (kind == "text" and ref.pointers == 1 and not cls._has_handle(ref.raw, c_tag=ref.c_tag)
              and cls._buf_elem(ref) in cls.byte_types)
          or (kind == "wide_text" and ref.pointers == 1 and cls._buf_elem(ref) == u16)
          or (kind == "str_array" and ref.pointers == 2 and cls._buf_elem(ref) in cls.byte_types))
    if not ok:
        raise cls._err(f"{kind} override on incompatible '{p.name or pname}' of '{sym_key}'")
    is_null = po.startswith("nullable_") or bool(ref.nullable is True or (not po and p.optional))
    bt, raw_t, elem = (
        (cls._mp("textType"), rp, "") if kind == "text" else
        (cls._mp("rangeType").format(elem=u16), cls._mp("addrType").format(elem=u16), u16)
        if kind == "wide_text" else (cls._mp("vecType").format(elem=cls._mp("textType")), cls._mp("ptrListType"), ""))
    return BoundParam(pname, kind, cls._opt(bt, is_null), raw_t, ref.raw, ref.raw,
                      "manifest" if po else "convention", is_null, elem_type=elem, orig_idx=idx)


def add_receiver(cls, fn, sym_key: str, taken: set[str], params: list[BoundParam]) -> None:
    """Appends an ObjC/JVM/WebIDL instance receiver parameter when `fn` is non-static."""
    if not fn.owner or fn.is_static:
        return
    raw_own, role = (
        (f"{fn.owner} *", "objc_self") if fn.kind == "objc_msg"
        else ((f"L{fn.owner};" if fn.kind == "jvm_fn" else fn.owner), "handle")
        if fn.kind in ("jvm_fn", "idl_fn") else ("", ""))
    if not raw_own:
        return
    if (oh := cls._match_handle(raw_own)) is None:
        raise cls._err(f"cannot classify receiver '{fn.owner}' of '{sym_key}'")
    rh = cls._match_handle((rref := cls._resolve_alias(fn.result)).raw, rref.c_tag) if (
        role == "objc_self" and oh.retain) else None
    own = "consumed" if (rh and rh.retain == oh.retain and br.consumes_self(fn, cls.conv)) else "borrowed"
    c_abi = (cls.conv.first_token("objc_id") or oh.c_type) if role == "objc_self" else oh.raw_type
    params.append(BoundParam(br.safe_param_name("target", 0, taken), role, oh.name, oh.raw_type, c_abi, raw_own,
                             "decl", ownership=own, handle=oh.name, orig_idx=-2))
