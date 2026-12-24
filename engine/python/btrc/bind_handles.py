"""Convention handle metadata, on-demand materialization, pattern matching, and handle-arrays."""

from __future__ import annotations

import re

from . import bind_rec as brec, bind_report as brep, bind_rules as br
from .bind_report import check_bind
from .conventions import ClassifiedModule, Convention, HandleSpec, RawUnit, Surface

BAD_TAG_KINDS = frozenset({"choice_set", "union_agg", "unbindable", "callable_sig"})


def hm_dict(name: str, own: str, raw_t: str, c_t: str, rel: str = "", closes: bool = False,
            ret: str = "", nl: bool = False, out_ret: bool = False, is_ptr: bool = True,
            abi_t: str = "", sig: tuple[str, str, str] = ("", "", "")) -> dict:
    """Compact handle metadata dict shared across records, handle-arrays, COM calls, and callbacks."""
    return {"name": name, "ownership": own, "raw_type": raw_t, "c_type": c_t, "retain": ret,
            "release": rel, "closes": closes, "nullable": nl, "out_retain": out_ret,
            "is_ptr": is_ptr, "abi_type": abi_t, "sig": sig}


def _harr_c_type(ha: dict, handles: list[dict]) -> str:
    if ha.get("c-type"):
        return brec.norm_c_abi(ha["c-type"], "handle-array c-type")
    hn = ha.get("handle", "")
    hit = next((s.get("cType", "") for s in handles if s.get("name") == hn and s.get("cType")), "")
    return brec.norm_c_abi(hit, "handle-array c-type") if hit else ""


def _harr_ptr_c(ct: str) -> str:
    return f"{ct}*" if ct.endswith("*") else f"{ct} *"


def prepare_handle_arrays(conv: Convention, entry: dict, surf: Surface, extra_handles: list[dict],
                          skip: set[str], compile_pat) -> None:
    """Registers synthetic `rec_alloc` handle rules for `[[native.bindings.handle-arrays]]`."""
    ptr_t = surf.part("module", "rawPtr")
    t_b, f_b = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")
    st_kw, un_kw, c_tok = conv.first_token("struct_kw"), conv.first_token("union_kw"), conv.first_token("const_tok")
    c_pfx = f"(?:{re.escape(c_tok)}\\s+)?" if c_tok else ""
    all_h = [*extra_handles, *conv.handles]
    for ha in entry.get("handle-arrays", ()):
        name = ha["name"]
        skip.add(name)
        ct = _harr_c_type(ha, all_h)
        check_bind(not ct and not ha.get("handle-pattern"),
                   f"handle-array '{name}' requires 'c-type' or 'handle-pattern'")
        if ct:
            stars, bc, _, tc = brep.c_ptr_info(ct, c_tok)
            check_bind((stars == 0 and bc) or tc, f"handle-array '{name}' c-type '{ct}' cannot be top-level const")
            kw = next((k for k in (st_kw, un_kw) if k and ct.startswith(k + " ")), "")
            tag_ct, rtag = (ct[len(kw) + 1:].strip(), kw) if kw else (ct, "*")
            if tag_ct.endswith("*"):
                base_ct = tag_ct[:-1].rstrip()
                c_mid = f"(?:\\s+{re.escape(c_tok)})?" if c_tok else ""
                pat = f"^{c_pfx}{re.escape(base_ct)}\\s*\\*{c_mid}\\s*\\*$"
            else:
                pat = f"^{c_pfx}{re.escape(tag_ct)}\\s*\\*$"
            extra_handles.append({
                "pattern": pat, "name": name, "ownership": "rec_alloc", "rawType": ptr_t,
                "cType": _harr_ptr_c(ct), "noAggregate": f_b, "recTag": rtag,
                "unify": t_b, "_synthetic": t_b,
            })
        if pat := ha.get("handle-pattern", ""):
            compile_pat(pat, name)
            hc = brec.norm_c_abi(ha.get("handle-c-type", _harr_ptr_c(ct) if ct else surf.part("cb", "cVoidPtr")),
                                 "handle-c-type")
            extra_handles.append({"pattern": pat, "name": name, "ownership": "rec_alloc", "rawType": ptr_t,
                                  "cType": hc, "noAggregate": f_b, "recTag": "*", "unify": t_b, "_synthetic": t_b})


def build_handle_meta(entry: dict, mod: ClassifiedModule, surf: Surface,
                      conv: Convention | None = None) -> dict[str, dict]:
    """Builds handle metadata from classified handles plus declared records, handle-arrays, and sinks."""
    raw_ptr, c_vp = surf.part("module", "rawPtr"), surf.part("cb", "cVoidPtr")
    meta = {h.name: hm_dict(h.name, h.ownership, h.raw_type, h.c_type, h.release, h.closes,
                            h.retain, h.nullable, h.out_retain, h.raw_type == raw_ptr, h.abi_type, h.sig)
            for h in mod.handles.values()}
    can_set = lambda nm: nm not in mod.handles or mod.handles[nm].is_synthetic
    for rec in entry.get("records", ()):
        if rec.get("by-value"):
            continue
        ct, rel = brec.norm_c_abi(rec["c-type"], "record type"), rec.get("release", "")
        own = "unique" if rel else ("rec_alloc" if bool(rec.get("alloc", not rel)) else "borrowed")
        if can_set(rec["name"]):
            meta[rec["name"]] = hm_dict(rec["name"], own, raw_ptr, f"{ct} *", rel, bool(rec.get("closes")),
                                        sig=("", "", rec["name"]))
        if rec.get("array") and can_set(an := f"{rec['name']}Array"):
            ahc = brec.norm_c_abi(rec.get("array-handle-c-type", f"{ct} *"), "array-handle-c-type")
            meta[an] = hm_dict(an, "rec_alloc", raw_ptr, ahc, sig=("", "", an))
    conv_h = conv.handles if conv is not None else []
    for ha in entry.get("handle-arrays", ()):
        if can_set(ha["name"]):
            ct = _harr_c_type(ha, conv_h)
            hc = brec.norm_c_abi(ha.get("handle-c-type", _harr_ptr_c(ct) if ct else c_vp), "handle-c-type")
            meta[ha["name"]] = hm_dict(ha["name"], "rec_alloc", raw_ptr, hc, sig=("", "", ha["name"]))
    for it in (x for k in ("delegates", "com-sinks") for x in entry.get(k, ())):
        if can_set(it["name"]):
            hc = brec.norm_c_abi(it.get("handle-c-type", c_vp), "handle-c-type")
            meta[it["name"]] = hm_dict(it["name"], "rec_alloc", raw_ptr, hc, closes=True, sig=("", "", it["name"]))
    return meta


def make_handle_spec(hname: str, spec: dict[str, str], c_type: str, unit: RawUnit, surf: Surface,
                     sig: tuple[str, str, str], used_views: set[str], raw: str = "") -> HandleSpec:
    raw_ptr = surf.part("module", "rawPtr")
    raw_t, mem = spec.get("rawType", raw_ptr), spec.get("memory", "")
    if mem:
        check_bind(raw_t != raw_ptr, f"handle '{hname}' memory = '{mem}' requires pointer rawType")
        used_views.add(surf.part("cb", "readViewName" if mem == "readOnly" else "writeViewName"))
    ut = unit.types.get(raw) or unit.types.get(hname)
    closes = spec.get("closes", "").startswith("t") or bool(ut and ut.closeable)
    return HandleSpec(hname, spec["ownership"], raw_t, c_type, spec.get("retain", ""), spec.get("release", ""),
                      closes, spec.get("nullable", "").startswith("t"), spec.get("outRetain", "").startswith("t"),
                      "cType" in spec, spec.get("abiType", ""), mem, sig,
                      spec.get("_synthetic", "").startswith("t"), spec.get("send", "").startswith("t"))


def _register_spec(hname: str, spec: dict[str, str], c_type: str, conv: Convention, mod: ClassifiedModule,
                   surf: Surface, handle_meta: dict[str, dict], unit: RawUnit,
                   used_top: set[str], reserved: frozenset[str], sig: tuple[str, str, str]) -> dict:
    check_bind(hname in reserved or hname in used_top, f"handle '{hname}' collides with reserved or existing symbol")
    h = make_handle_spec(hname, spec, c_type, unit, surf, sig, mod.used_views)
    if conv.reader == "c" and (unit.objc_paths or unit.c_included_paths):
        herr = br.check_helper_headers({hname: h}, conv, unit)
        check_bind(herr is not None, herr or "")
    mod.handles[hname] = h
    used_top.add(hname)
    hm = hm_dict(h.name, h.ownership, h.raw_type, h.c_type, h.release, h.closes,
                 h.retain, h.nullable, h.out_retain, h.raw_type == surf.part("module", "rawPtr"), h.abi_type, sig)
    handle_meta[hname] = hm
    return hm


def _spec_ok(spec: dict[str, str], raw: str, c_tag: str, conv: Convention, unit: RawUnit, surf: Surface) -> bool:
    raw_ptr, raw_void = surf.part("module", "rawPtr"), surf.part("module", "rawVoid")
    rtag = spec.get("recTag", "")
    if rtag:
        return c_tag != conv.first_token("enum_kw") and (rtag == "*" or c_tag == rtag)
    return not br.is_non_handle_type(raw, unit, conv, spec.get("noAggregate", "").startswith("t"), c_tag,
                                     spec.get("rawType", raw_ptr), raw_ptr, raw_void,
                                     bool(spec.get("abiType") or spec.get("_synthetic")),
                                     spec.get("noTag", "").startswith("t"))


def _sig_for(spec: dict[str, str], hname: str, raw: str, c_tag: str, c_tok: str) -> tuple[str, str, str]:
    return (("", "", hname) if spec.get("unify", "").startswith("t")
            else (br.norm_handle_key(raw, c_tok), c_tag, spec["pattern"]))


def _find_conv_handle_spec(hname: str, conv: Convention, unit: RawUnit,
                           surf: Surface) -> tuple[dict[str, str], str, tuple[str, str, str]] | None:
    if not hname or not brec.is_id(hname):
        return None
    st_kw, c_tok, c_vp = conv.first_token("struct_kw"), conv.first_token("const_tok"), surf.part("cb", "cVoidPtr")
    for spec in conv.handles:
        if spec.get("_synthetic", "").startswith("t") or spec.get("name") != hname:
            continue
        rx = re.compile(spec["pattern"])
        for tname in sorted(unit.types):
            for cand in (f"{tname} *", tname):
                if rx.match(cand) and _spec_ok(spec, cand, "", conv, unit, surf):
                    return spec, spec.get("cType", cand), _sig_for(spec, hname, cand, "", c_tok)
        for tname, td in sorted(unit.tags.items()):
            cand = f"{tname} *"
            if td.kind not in BAD_TAG_KINDS and rx.match(cand) and _spec_ok(spec, cand, st_kw, conv, unit, surf):
                return spec, spec.get("cType", br.format_c_abi(cand, st_kw, c_tok)), _sig_for(
                    spec, hname, cand, st_kw, c_tok)
        if exp_c := spec.get("cType", ""):
            if exp_c == c_vp or _spec_ok(spec, exp_c, "", conv, unit, surf):
                return spec, exp_c, _sig_for(spec, hname, exp_c, "", c_tok)
    for spec in conv.handles:
        if spec.get("_synthetic", "").startswith("t") or spec.get("name") or spec.get("catchAll", "").startswith("t"):
            continue
        if conv.reader == "c" and hname not in unit.types and hname not in unit.tags:
            continue
        c_tag = ""
        if conv.reader == "c" and hname not in unit.types:
            td = unit.tags[hname]
            if td.kind in BAD_TAG_KINDS or (td.kind == "aggregate" and spec.get("noAggregate", "").startswith("t")):
                continue
            c_tag = st_kw
        rx, strip = re.compile(spec["pattern"]), spec.get("strip", "")
        for cand in (f"{hname} *", hname):
            if rx.match(cand) and br.pascal_handle(cand, strip) == hname and _spec_ok(
                    spec, cand, c_tag, conv, unit, surf):
                ct = spec.get("cType", br.format_c_abi(cand, c_tag, c_tok))
                return spec, ct, _sig_for(spec, hname, cand, c_tag, c_tok)
    return None


def materialize_conv_handle(hname: str, conv: Convention, mod: ClassifiedModule, surf: Surface,
                            handle_meta: dict[str, dict], unit: RawUnit, used_top: set[str],
                            reserved: frozenset[str]) -> dict | None:
    """Materializes a convention-declared handle referenced by records, COM, callbacks, or handle-arrays."""
    if hname in handle_meta:
        return handle_meta[hname]
    if (hit := _find_conv_handle_spec(hname, conv, unit, surf)) is None:
        return None
    spec, ct, sig = hit
    return _register_spec(hname, spec, ct, conv, mod, surf, handle_meta, unit, used_top, reserved, sig)


def materialize_in_classifier(cls, hname: str) -> HandleSpec | None:
    """Materializes a convention-declared handle during classification (for `[nullable_]out_handle:<H>`)."""
    if hname in cls.handles:
        return cls.handles[hname]
    if hname in cls.reserved or (hit := _find_conv_handle_spec(hname, cls.conv, cls.unit, cls.surf)) is None:
        return None
    spec, ct, sig = hit
    h = make_handle_spec(hname, spec, ct, cls.unit, cls.surf, sig, cls.used_views)
    cls.handles[hname], cls._handle_raw[hname] = h, sig
    return h


def has_pattern_handle(conv: Convention, raw: str) -> bool:
    """True when `raw` matches any non-catchAll convention handle pattern."""
    return any(not spec.get("catchAll", "").startswith("t") and bool(re.match(spec["pattern"], raw))
               for spec in conv.handles)


def match_conv_handle_c(ct: str, raw: str, c_tag: str, conv: Convention, mod: ClassifiedModule, surf: Surface,
                        handle_meta: dict[str, dict], unit: RawUnit, used_top: set[str],
                        reserved: frozenset[str]) -> dict | None:
    """Matches a C parameter type directly against `conv.handles` patterns with collision checks."""
    c_tok = conv.first_token("const_tok")
    for spec in conv.handles:
        if not (re.match(spec["pattern"], raw) and _spec_ok(spec, raw, c_tag, conv, unit, surf)):
            continue
        hname = spec.get("name") or br.pascal_handle(raw, spec.get("strip", ""))
        sig = _sig_for(spec, hname, raw, c_tag, c_tok)
        if hname in handle_meta:
            ex_sig = handle_meta[hname].get("sig", ())
            check_bind(bool(ex_sig) and ex_sig != sig, f"handle '{hname}' collides for '{raw}'")
            return handle_meta[hname]
        c_type = spec.get("cType", br.format_c_abi(raw, c_tag, c_tok))
        return _register_spec(hname, spec, c_type, conv, mod, surf, handle_meta, unit, used_top, reserved, sig)
    return None


def emit_handle_array(surf: Surface, conv: Convention, ha: dict, mod: ClassifiedModule, unit: RawUnit,
                      handle_meta: dict[str, dict], used_top: set[str], reserved: frozenset[str],
                      float_types: frozenset[str]) -> tuple[list[str], dict]:
    """Emits a safe typed native handle array class (`[[native.bindings.handle-arrays]]`)."""
    cp, raw_void = lambda k: surf.part("cb", k), surf.part("module", "rawVoid")
    name, hname = ha["name"], ha["handle"]
    check_bind(name == hname or name in reserved or name in used_top,
               f"handle-array '{name}' collides with element handle, reserved, or existing symbol")
    hm = materialize_conv_handle(hname, conv, mod, surf, handle_meta, unit, used_top, reserved)
    check_bind(hm is None, f"handle-array '{name}' references unknown handle '{hname}'")
    used_top.add(name)
    ct = brec.norm_c_abi(ha.get("c-type", "") or hm["c_type"], "handle-array c-type")
    check_bind(not ct or ct == raw_void or (not hm["is_ptr"] and "*" in ct),
               f"handle-array '{name}' has incompatible c-type '{ct}' for '{hname}'")
    zero = brep.zero_literal(surf, hm["raw_type"], float_types)
    if hm["ownership"] == "borrowed" or (hm["ownership"] == "rc" and hm["retain"]):
        nc = cp("recNullPtr" if hm["is_ptr"] else "recNullScalar")
        ret = cp("recHandleRetain").format(retain_fn=brep.hlp_name(hm["retain"])) if (
            hm["ownership"] == "rc" and hm["retain"]) else ""
        at_body = cp("harrAtRaw").format(raw_type=hm["raw_type"], c_type=ct, null_cond=nc, retain=ret, handle=hname)
    else:
        at_body = cp("harrAtPin")
    cls = cp("harrClass").format(name=name, handle=hname, c_type=ct, raw_type=hm["raw_type"],
                                 zero=zero, at_body=at_body)
    return [cls], {"name": name, "handle": hname, "c_type": ct,
                   **({"handle_pattern": ha["handle-pattern"]} if ha.get("handle-pattern") else {}),
                   **({"handle_c_type": ha["handle-c-type"]} if ha.get("handle-c-type") else {})}
