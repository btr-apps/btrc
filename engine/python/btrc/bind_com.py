"""`[[native.bindings.com-calls]]`, and the C functions that take a declared callback."""

from __future__ import annotations

import re
from dataclasses import replace

from . import bind_rec as brec, bind_report as brep, bind_rules as br
from .bind_c_decl import parse_variadic_types
from .bind_const import c_number
from .bind_emit import emit_extern, emit_func
from .bind_eval import parse_const_int
from .bind_memory import resolve_lengths
from .bind_report import check_bind
from .bind_valrec import type_map_for
from .conventions import (BoundFunc, BoundParam, Convention, HandleSpec, RawFunc, RawParam, RawTypeRef, RawUnit,
                          Surface)

COM_PARAM_KEYS = frozenset({"name", "role", "c-type", "type", "handle", "view", "elem", "nullable"})
COM_FORBID = frozenset({"target", "target_raw", "raw_res", "err_code", "res_out", "e_prep"})
COM_RT_FORBID = frozenset({"cstr", "wstr", "out_handle"})
CALL_KEYS = frozenset({"name", "symbol", "fn", "ctx", "fn-c-type", "values", "nullable"})


def _com_param(conv: Convention, surf: Surface, p: dict, what: str, ct: str, mat_h, valid_views: dict[str, str],
               valrec_map: dict[str, str], scalar_types: frozenset[str]) -> dict:
    """The `BoundParam` fields of a method's parameter with C type `ct`."""
    mp, c_tok, nl = lambda k: surf.part("module", k), conv.first_token("const_tok"), bool(p.get("nullable"))
    raw_ptr, raw_void, addr_t = mp("rawPtr"), mp("rawVoid"), mp("addrType")
    opt = lambda t: mp("optType").format(inner=t) if nl else t
    role, bt, vn, hn = p.get("role", "value"), p.get("type", ""), p.get("view", ""), p.get("handle", "")
    stars, bc, mc, _ = brep.c_ptr_info(ct, c_tok)
    is_valrec = lambda: conv.type_maps.get(brep.c_base_type(ct, c_tok), {}).get("to") == bt
    if role == "value" and bt in valrec_map:
        check_bind(nl or stars > 1 or (stars == 1 and not bc) or not is_valrec(),
                   f"{what} value record type '{ct}' mismatches '{valrec_map[bt]}' or is nullable")
        return {"role": "scalar", "btrc_type": bt, "raw_type": bt, "c_type": valrec_map[bt],
                "check": "const_ptr" if stars else ""}
    if role == "value":
        bt = bt or conv.type_maps.get(ct, {}).get("to", "")
        check_bind(stars > 0 or raw_void in (ct, bt) or nl or bt not in scalar_types,
                   f"{what} invalid scalar '{ct}'/'{bt}'")
        return {"role": "scalar", "btrc_type": bt, "raw_type": bt}
    if role in ("handle", "out_handle"):
        out = role == "out_handle"
        hm = mat_h(hn)
        exp_s = 0 if hm is None else (hm.c_type.count("*") or 1 - out) + out if hm.is_ptr else int(out)
        check_bind(hm is None or (stars != exp_s and (out or not hm.is_ptr or ct != hm.c_type))
                   or (out and (hm.ownership == "rec_alloc" or (mc if stars == 2 else bc and stars == 1))),
                   f"{what} invalid {role} '{hn}'/'{ct}'")
        return {"btrc_type": opt(hn), "raw_type": addr_t.format(elem=hm.raw_type) if out else hm.raw_type,
                "nullable": nl, "handle": hn, "elem_type": hm.raw_type,
                "ownership": "borrowed" if out and hm.out_retain else ""}
    if role in ("view", "out_view"):
        out = role == "out_view"
        check_bind(vn not in valid_views or stars != 1 + out or mc
                   or (bc if out else not bc) and valid_views[vn] == ("rw" if out else "ro"),
                   f"{what} {'invalid' if out else 'incompatible'} {role} '{vn}'/'{ct}'")
        return {"btrc_type": vn, "raw_type": addr_t.format(elem=raw_ptr) if out else raw_ptr, "handle": vn,
                "elem_type": raw_ptr}
    if role in ("buffer", "cstr", "wstr"):
        el = p.get("elem", mp("rawByte")) if role == "buffer" else mp("rawU16")
        check_bind(el not in scalar_types or el == raw_void or stars != 1 or (role == "cstr" and not bc),
                   f"{what} invalid {role} '{el}'/'{ct}'")
        text = role == "cstr"
        return {"role": {"buffer": "raw_buffer", "cstr": "text", "wstr": "wide_text"}[role], "nullable": nl,
                "btrc_type": opt(mp("textType") if text else mp("rangeType").format(elem=el)),
                "raw_type": raw_ptr if text else addr_t.format(elem=el), "elem_type": el}
    check_bind(role != "out_scalar", f"{what} unknown role '{role}'")
    inner = brep.strip_one_ptr(ct)
    rec = bt in valrec_map
    check_bind(rec and not is_valrec(), f"{what} out_scalar '{ct}' mismatches '{valrec_map.get(bt)}'")
    check_bind(stars != 1 or bc or not rec and (bt not in scalar_types or raw_void in (bt, inner)),
               f"{what} invalid out_scalar '{bt}'/'{ct}'")
    return {"btrc_type": bt, "raw_type": addr_t.format(elem=bt), "elem_type": bt,
            "c_type": valrec_map[bt] if rec else inner, "check": "out_valrec" if rec else ""}


def _com_func(surf: Surface, conv: Convention, spec: dict, scalar_types: frozenset[str], reserved: frozenset[str],
              handle_meta: dict[str, HandleSpec], valid_views: dict[str, str], used_views: set[str],
              signed_types: frozenset[str], int_types: frozenset[str], used_top: set[str], mat_h) -> BoundFunc:
    """The function of one `[[native.bindings.com-calls]]`, a method at `slot` of a handle."""
    mp = lambda k: surf.part("module", k)
    raw_void, raw_ptr, c_vp = mp("rawVoid"), mp("rawPtr"), surf.part("cb", "cVoidPtr")
    valrec_map = {tm["to"]: tm["foreign"] for tm in conv.type_maps.values() if tm.get("valueRecord")}
    name, handle = spec["name"], spec["handle"]
    rt, res_null = bool(spec.get("realtime", False)), bool(spec.get("nullable", False))
    check_bind(any(n in reserved or n in used_top for n in (name, f"raw_{name}")),
               f"com-call '{name}' collides with reserved or existing symbol")
    used_top.update((name, f"raw_{name}"))
    thm = mat_h(handle)
    check_bind(thm is None or not thm.is_ptr,
               f"com-call '{name}' references unknown or non-pointer handle '{handle}'")
    rh, rv, res_s = spec.get("result-handle", ""), spec.get("result-view", ""), spec.get("result", "")
    check_bind(sum(bool(x) for x in (res_s, rh, rv)) > 1, f"com-call '{name}' specifies conflicting result kinds")
    given_c, what = spec.get("c-result", ""), f"com-call '{name}' result"
    if rh:
        hm = mat_h(rh)
        check_bind(rt or hm is None or hm.ownership == "rec_alloc", f"{what} has invalid handle '{rh}'")
        c_res = brec.norm_c_abi(given_c or hm.c_type or c_vp, what)
        raw_res, ret_role, ret_type = hm.raw_type, "handle", mp("optType").format(inner=rh) if res_null else rh
    elif rv:
        check_bind(rv not in valid_views, f"{what} has unknown view '{rv}'")
        used_views.add(rv)
        c_res = brec.norm_c_abi(given_c or c_vp, what)
        stars, bc, _, _ = brep.c_ptr_info(c_res, conv.first_token("const_tok"))
        check_bind(stars != 1 or (valid_views[rv] == "rw" and bc), f"{what} view '{rv}' incompatible with '{c_res}'")
        raw_res, ret_role, ret_type = raw_ptr, "view", rv
    elif res_s in valrec_map:
        c_res = brec.norm_c_abi(given_c or valrec_map[res_s], what)
        check_bind("*" in c_res, f"{what} pointer C type '{c_res}' invalid for value record")
        raw_res, ret_role, ret_type = res_s, "scalar", res_s
    else:
        c_res, raw_res = brec.resolve_scalar_result(given_c, res_s, conv, scalar_types, raw_void, what)
        ret_role, ret_type = "unit" if raw_res == raw_void else "scalar", raw_res
    st, status = spec.get("status", ""), {}
    if st and st != "none":
        check_bind(rt or st not in set(surf.part("wrapper", "statusKinds").split(",")) or br.check_status_compat(
            st, "c_fn", ret_role, raw_res, raw_ptr, signed_types, int_types),
            f"com-call '{name}' status '{st}' incompatible")
        status = {"check": st, "ok": "0", "fail": "-1",
                  "consumes": "t" if st in ("negative", "nonZero", "winBool") else "f"}
    raw_in = spec.get("params", [])
    check_bind(not isinstance(raw_in, list), f"com-call '{name}' params must be a list of tables")
    params, taken = [BoundParam("target", "handle", handle, raw_ptr, c_vp, c_vp, "manifest", handle=handle,
                                orig_idx=0)], set(reserved) | COM_FORBID
    for idx, p in enumerate(raw_in):
        check_bind(not isinstance(p, dict) or bool(set(p) - COM_PARAM_KEYS), f"com-call '{name}' invalid param entry")
        pn, role = p.get("name", f"arg{idx}"), p.get("role", "value")
        check_bind(not brec.is_id(pn) or pn in taken or any(f"{pn}_{s}" in taken for s in br.SYNTH_SUFFIXES),
                   f"com-call '{name}' invalid or colliding param '{pn}'")
        taken.update((pn, *(f"{pn}_{s}" for s in br.SYNTH_SUFFIXES)))
        check_bind("nullable" in p and type(p["nullable"]) is not bool, f"com-call '{name}.{pn}' bad nullable")
        check_bind(rt and role in COM_RT_FORBID, f"realtime com-call '{name}' forbids role '{role}'")
        ct = brec.norm_c_abi(p.get("c-type", "") or (valrec_map.get(p.get("type", ""), "") if role == "value" else ""),
                             f"com-call '{name}.{pn}' type")
        got = _com_param(conv, surf, p, f"com-call '{name}.{pn}'", ct, mat_h, valid_views, valrec_map, scalar_types)
        if role in ("view", "out_view"):
            used_views.add(p["view"])
        params.append(BoundParam(**{"name": pn, "role": role, "c_type": ct, "raw_c": ct, "tier": "manifest",
                                    "orig_idx": idx + 1, **got}))
    outs = [p for p in params if p.role in ("out_scalar", "out_handle", "out_view")]
    check_bind(brep.has_multi_closes(ret_role, rh, status, outs, handle_meta),
               f"multi-value com-call '{name}' contains '@closes' handle")
    result = brep.compute_emitted_result(ret_role, ret_type, status, outs, surf)
    return BoundFunc(name, "", "com_fn", handle, False, str(spec["slot"]), raw_res, c_res, ret_role, ret_type,
                     res_null, "owned", rh or rv, "manifest", status, params, safe_name=name, emitted_result=result,
                     realtime=rt, length=spec.get("length", ""))


def emit_com_calls(surf: Surface, conv: Convention, specs: list[dict], scalar_types: frozenset[str],
                   reserved: frozenset[str], handle_meta: dict[str, HandleSpec], valid_views: dict[str, str],
                   used_views: set[str], signed_types: frozenset[str], int_types: frozenset[str],
                   float_types: frozenset[str], used_top: set[str], unit: RawUnit,
                   mat_h) -> tuple[list[str], list[dict]]:
    """Emits the bridge and the safe function of each `[[native.bindings.com-calls]]`."""
    fns = [_com_func(surf, conv, spec, scalar_types, reserved, handle_meta, valid_views, used_views, signed_types,
                     int_types, used_top, mat_h) for spec in specs]
    resolve_lengths(surf, conv, fns, handle_meta, int_types)
    records = frozenset(tm["to"] for tm in conv.type_maps.values() if tm.get("valueRecord"))
    return [text for fn in fns for text in (emit_extern(surf, conv, fn, unit),
                                            emit_func(surf, fn, handle_meta, float_types, {}, records))], [{
        "name": fn.name, "handle": fn.owner, "slot": fn.jni_sig, "c_result": fn.c_result, "result": fn.emitted_result,
        "status": fn.status.get("check", ""), "realtime": fn.realtime, "length": fn.length,
        "params": [{"name": p.name, "role": p.role, "c_type": p.raw_c, "type": p.btrc_type} for p in fn.params[1:]],
    } for fn in fns]


def _in_c(cls, ref: RawTypeRef) -> RawTypeRef:
    """The C type that `ref` names once all its typedefs are followed."""
    return br.resolve_alias(ref, cls.unit, replace(cls.conv, type_maps={}), lambda *_: False)


def _c_name(cls, ref: RawTypeRef) -> str:
    """The name of a C type, one name for two spellings of a type."""
    return re.sub(cls.conv.syntax["implied"][0], "", cls._c_abi(_in_c(cls, ref)))


def _fields_of(cls, record: RawTypeRef) -> dict[str, RawTypeRef]:
    """The C type of each field of a record that the headers show."""
    record = _in_c(cls, record)
    known = (cls.unit.tags if record.c_tag else cls.unit.types).get(record.base)
    return {p.name: cls._resolve_alias(p.type) for p in (known.fields if known else ())}


def method_rules(entry: dict) -> list[dict[str, str]]:
    """What `[native.bindings.resources]` says of the functions of an object, a rule for each C type."""
    return [{"kind": "methods", "of": of, **spec["methods"], "functions": spec["methods"]["functions"].replace("{type}", of)}
            for name, spec in entry.get("resources", {}).items() if "methods" in spec
            for of in (each.replace("*", " ").split()[-1] for each in spec.get("types", [name]))]


def readings(rules: list[dict[str, str]], name: str):
    """Each way to read `name` as `<type>_<method>`, with the rule for that type."""
    for at in reversed([i for i, char in enumerate(name) if char == "_"]):
        yield name[:at], name[at + 1:], next((rule for rule in rules if rule["of"] == name[:at]), None)


def find_method(cls, name: str, stated: bool = False) -> RawFunc | None:
    """The function that `<type>_<method>` names: one of those in the table that an object of the C type `type` leads to.

    The object's first field points to the table, as in COM, or the object does itself, as in Apple's plugins, or the
    manifest says how to get there. Only the last counts if `stated`, before a function of the same name in the header."""
    for of, method, rule in readings(cls.conv.rules_of("methods"), name):
        own = RawTypeRef(f"{of} *", of, 1, c_tag="" if of in cls.unit.types else cls.conv.first_token("struct_kw"))
        if rule:
            check_bind(not all(map(brec.C_FIELD_RE.match, (rule["table"], rule["first"]))),
                       f"the methods of '{of}' have an invalid 'table' or 'first'")
            table = parse_variadic_types([rule["functions"]], cls.conv)[0].type
            where = f"{rule['record']} *", f"->{rule['table']}", f"->{rule['first']}"
        elif stated:
            continue
        elif method in (fields := _fields_of(cls, own)):
            table, own = own, replace(own, raw=f"{of} **", pointers=2)
            where = cls._c_abi(own), "[0]", ""
        elif fields:
            table, where = next(iter(fields.values())), (cls._c_abi(own), f"->{next(iter(fields))}", "")
        else:
            continue
        found = _fields_of(cls, table).get(method)
        if found is not None and (fn := br.function_of(found, cls.unit)) and fn.params:
            return replace(fn, name=name, params=[replace(fn.params[0], type=own), *fn.params[1:]], method=dict(zip(
                ("object", "table", "first", "functions", "method"),
                (*where, br.format_c_abi(table.base, table.c_tag, ""), method))))
    return None


def stands_for(cls, name: str, ref: RawTypeRef) -> bool:
    """Whether an object of the C type `name` is one of the type of `ref` too: its functions begin with the other's."""
    base, own = (list(_fields_of(cls, next(iter(_fields_of(cls, each).values()), RawTypeRef("", ""))))
                 for each in (ref, RawTypeRef(f"{name} *", name, 1)))
    return ref.pointers == 1 and base != [] and own[:len(base)] == base


def type_fields(cls, records: list[dict]) -> None:
    """Gives each scalar field of a manifest's records that has no type the one that the header says."""
    for record in records:
        known, fields = None, record.get("fields")
        for field in fields if isinstance(fields, list) else ():
            if not isinstance(field, dict) or "type" in field or field.get("kind", "scalar") != "scalar":
                continue
            if known is None:
                known = _fields_of(cls, parse_variadic_types([record["c-type"]], cls.conv)[0].type)
            ref = known.get(field.get("name"))
            if ref is not None and ref.array_len is None:
                found = type_map_for(cls.conv, ref) or {}
                field["type"] = found.get("to") or br.enum_scalar(ref, cls.conv, cls.unit)


def _record_with(cls, cb: dict, call: dict, points: RawTypeRef) -> tuple[str, str]:
    """The btrc for the address of a constant C record with the callback in one field, and what the report says of it.
    The binder writes the record, so it lasts as long as the program, and no program puts another callback in it."""
    param, _, field = call["fn"].partition(".")
    ref, unit, empty = points, cls.unit, cls.surf.part("host", "leftOut")
    if "fn-c-type" in call:
        ref = cls._resolve_alias(parse_variadic_types([call["fn-c-type"]], cls.conv)[0].type)
    record, values, fields = br.format_c_abi(ref.base, ref.c_tag, ""), call.get("values", {}), _fields_of(cls, ref)
    check_bind(not fields, f"'{call['fn']}' of '{call['symbol']}' is in no record '{record}' that the headers show")
    check_bind(points.pointers != 1 or not points.is_const, f"C can write to '{param}' of '{call['symbol']}'")
    for name in (field, *values):
        check_bind(name not in fields, f"'{record}' has no field '{name}'")
    given = fields[field]
    fn, named = br.function_of(given, unit), br.function_of(RawTypeRef("", cb.get("sig-type", "")), unit)
    check_bind(fn is None or given.array_len is not None or not given.fn_ptr and given.pointers > 0,
               f"'{field}' of '{record}' is no function")
    check_bind(fn.variadic, f"'{field}' of '{record}' takes any number of arguments, which no callback does")
    own = [named.result, *(p.type for p in named.params)] if named else [p.type for p in parse_variadic_types(
        [cb.get("c-result", "") or cls._mp("rawVoid"), *(p.get("c-type", "") for p in cb.get("params", ()))], cls.conv)]
    names = [[_c_name(cls, each) for each in refs] for refs in ([fn.result, *(p.type for p in fn.params)], own)]
    (gives, *takes), (result, *params) = names
    check_bind(gives != result, f"'{field}' of '{record}' gives {gives}, not {result}")
    check_bind(takes != params, f"'{field}' of '{record}' takes ({', '.join(takes)}), not ({', '.join(params)})")
    silent = [name for name, each in fields.items() if name != field and br.function_of(each, unit)]
    unnamed = ", ".join(f'{name} = "{empty}"' for name in silent if values.get(name) != empty)
    check_bind(bool(unnamed), f"nothing sets the other functions of '{record}', which C may call: 'values' has to say "
                              f"{unnamed}")
    rest = ""
    for name, value in values.items():
        if name in silent:
            continue
        limits = cls.type_ranges.get(cls.conv.type_maps.get(fields[name].raw, {}).get("to"))
        check_bind(limits is None, f"'{name}' of '{record}' is no number")
        known = unit.consts.get(str(value))
        number = value if type(value) is int else parse_const_int(known.value if known else "")
        check_bind(number is None, f"'{value}' is no whole number that the headers define")
        check_bind(not limits[0] <= number <= limits[1], f"{value} doesn't fit in '{name}' of '{record}'")
        rest += f", .{name} = {c_number(cls.surf, number)}"
    return cls.surf.part("cb", "recordArg").format(
        c_type=record, field=field, rest=rest, name=call.get("name", call["symbol"]), callback=cb["name"],
    ), f"{record} {{ .{field}{rest}{''.join(f', .{name} = {empty}' for name in silent)} }}"


def classify_callback_fn(cls, pname: str, p: RawParam, ref: RawTypeRef, call: dict, cbn: str, sym_key: str,
                         idx: int) -> BoundParam:
    """Classifies what a C function takes the declared callback `cbn` in: a function pointer, a block or a record."""
    cb = next(c for c in cls.callbacks if c["name"] == cbn)
    c_type = " ".join((call.get("fn-c-type") or p.type.raw).split())
    raw, abi, arg = cls._mp("rawPtr"), cls.surf.part("cb", "cVoidPtr"), ""
    if "." in call["fn"]:
        abi, (arg, c_type) = cls._c_abi(ref), _record_with(cls, cb, call, ref)
    elif cb.get("mode", "c") == "c":
        check_bind(not brec.valid_fnptr(c_type), f"callback call '{sym_key}' has unsafe fn C type '{c_type}'")
        raw, abi = cls.surf.part("cb", "foreignFn"), c_type
    return BoundParam(pname, "callback_fn", cbn, raw, abi, c_type, "manifest", handle=cbn, check=arg, orig_idx=idx)


def classify_call(cls, cb: dict, call: dict) -> BoundFunc:
    """The C function of an entry in a callback's `calls`: its `fn` and `ctx` take that callback, which comes first."""
    name, fn_only = cb["name"], not brep.takes_context(cb)
    check_bind(not isinstance(call, dict) or bool(set(call) - CALL_KEYS), f"callback '{name}' call entry is invalid")
    sym, nulls, ctx = call.get("symbol", ""), call.get("nullable", ()), call.get("ctx", "")
    check_bind(not isinstance(nulls, (list, tuple)) or not all(isinstance(x, str) for x in nulls),
               f"callback '{name}' call 'nullable' must be string list")
    check_bind(fn_only and bool(ctx), f"callback '{name}' has no context, so its call cannot specify 'ctx'")
    param, _, field = str(call.get("fn", "")).partition(".")
    unfit = not param or not (ctx or fn_only and not field)
    check_bind(unfit, f"callback '{name}' call '{sym}' names no 'fn' or 'ctx'")
    check_bind(not isinstance(call.get("values", {}), dict) or not field and "values" in call,
               f"callback '{name}' call '{sym}': 'values' are for the other fields of a record that 'fn' names")
    brec.check_c_helper(sym, f"callback '{name}' call", cls.unit)
    out = call.get("name", sym)
    check_bind(not brec.is_id(out) or out in cls.reserved or out in cls.used_fns,
               f"invalid or colliding callback call name '{out}'")
    fn = cls.classify_func(cls.unit.functions[sym], sym, out, {
        **{x: "nullable" for x in nulls}, param: f"callback_fn:{name}",
        **({ctx: f"callback_ctx:{name}"} if ctx else {})}, call)
    fn.params.sort(key=lambda p: ("callback_ctx", "callback_fn", p.role).index(p.role))
    if ctx:
        fn.params[1].elem_type = fn.params[0].name
    return fn
