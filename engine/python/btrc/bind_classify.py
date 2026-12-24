"""3-tier foreign declaration classifier: SDK declarations -> inherited convention -> package overrides.

Unclassifiable pointers, fixed-size arrays, raw callbacks, variadic functions, unmatched/shared SAL
counts, global releasing handles, mismatched/unused overrides, and invalid enums fail with `E0144`.
"""

from __future__ import annotations

import re

from . import bind_rules as br, bind_valrec as bv
from .bind_c_decl import parse_variadic_types
from .bind_eval import parse_const_int
from .bind_rules import pascal_handle
from .conventions import (BindingError, BoundConst, BoundFunc, BoundParam, ClassifiedModule, Convention,
                          HandleSpec, RawConst, RawFunc, RawParam, RawTypeRef, RawUnit, Surface)

WRAPPER_LOCALS = frozenset({"raw_res", "res_out", "str_len", "str_buf", "str_out", "str_out_len", "str_out_buf",
                            "str_out_tmp", "err_code", "raw_s", "raw_c", "recv_obj", "cmd_sel", "e_prep"})


class Classifier:
    """Classifies symbols of one `[[native.bindings]]` entry against `Convention` and overrides."""

    def __init__(self, module: str, conv: Convention, surface: Surface, unit: RawUnit,
                 reserved: frozenset[str], overrides: dict[str, dict],
                 byte_types: frozenset[str] = frozenset(), int_types: frozenset[str] = frozenset(),
                 signed_types: frozenset[str] = frozenset(),
                 type_ranges: dict[str, tuple[int, int]] | None = None,
                 valid_views: dict[str, str] | None = None,
                 cb_names: frozenset[str] = frozenset()):
        self.module, self.conv, self.surf, self.unit = module, conv, surface, unit
        self.reserved, self.overrides, self.type_ranges = reserved | WRAPPER_LOCALS, overrides, type_ranges or {}
        self.byte_types = byte_types or frozenset({self._mp("rawByte")})
        self.signed_types = signed_types or frozenset({self._mp("rawI32"), self._mp("rawI64")})
        self.int_types = int_types or (self.byte_types | self.signed_types)
        self.handles, self._handle_raw, raw_ptr = {}, {}, self._mp("rawPtr")
        self.valid_views = (dict(valid_views) if valid_views is not None
                            else {surface.part("cb", "readViewName"): "ro", surface.part("cb", "writeViewName"): "rw"})
        self.cb_names, self.used_views = cb_names, set()
        self._rx_handles = [(re.compile(h["pattern"]), h, h.get("catchAll", "").startswith("t"),
                             h.get("noAggregate", "").startswith("t"), h.get("rawType", raw_ptr),
                             bool(h.get("abiType") or h.get("_synthetic")), h.get("noTag", "").startswith("t"),
                             h.get("recTag", "")) for h in conv.handles]
        self._blocking_kinds = frozenset(s.strip() for s in surface.part("host", "blockingKinds").split(",") if s)
        self._infallible = self._rule_words("infallible", "symbols", False)
        self._out_names = self._rule_words("out_name", "names", True)
        self._len_names = self._rule_words("buffer_pair", "lenNames", True)
        self._used_ov, self._used_fns = set(), set()

    def _err(self, msg: str) -> BindingError:
        return BindingError("E0144", f"{self.module}: {msg}")

    def _mp(self, part: str) -> str:
        return self.surf.part("module", part)

    def _opt(self, inner: str, is_null: bool) -> str:
        return self._mp("optType").format(inner=inner) if is_null else inner

    def _c_abi(self, ref: RawTypeRef) -> str:
        return br.format_c_abi(ref.raw, ref.c_tag, self.conv.first_token("const_tok"))

    def _has_handle(self, raw: str, inc: bool = True, c_tag: str = "") -> bool:
        return any((inc or not e[2]) and self._handle_hit(e, raw, c_tag) for e in self._rx_handles)

    def _resolve_alias(self, ref: RawTypeRef) -> RawTypeRef:
        return br.resolve_alias(ref, self.unit, self.conv, lambda r, ct="": self._has_handle(r, False, ct),
                                self.type_ranges, self._mp("rawBool"))

    def _has_rule(self, kind: str, ref: RawTypeRef, direction: str) -> bool:
        return not ref.c_tag and any(
            r.get("direction", direction) == direction and r.get("foreign") == ref.raw
            for r in self.conv.rules_of(kind))

    def _rule_words(self, kind: str, key: str, lower: bool) -> set[str]:
        return {t.lower() if lower else t for r in self.conv.rules_of(kind)
                for s in r.get(key, "").split(",") if (t := s.strip())}

    def _alloc_top_name(self, raw: str, fallback: str = "fn", reserve_raw: bool = False) -> str:
        cand, suf = (base := br.safe_ident(raw, self.reserved, fallback)), 1
        while cand in self._used_fns or (reserve_raw and f"raw_{cand}" in self._used_fns):
            cand, suf = f"{base}_{suf}", suf + 1
        self._used_fns.update((cand, f"raw_{cand}") if reserve_raw else (cand,))
        return cand

    def _seq_elem_type(self, raw_elem: str) -> str:
        res = None if raw_elem.endswith("?") else self._resolve_alias(RawTypeRef(raw_elem, raw_elem))
        if res is None or res.seq_elem or res.is_promise or res.nullable is True or res.fn_ptr is not None:
            return ""
        return self.conv.type_maps.get(res.raw, {}).get("to", "") or (
            sh.name if (sh := self._match_handle(res.raw)) else "")

    def _buf_param(self, pname: str, ref: RawTypeRef, elem: str, tier: str, orig_idx: int,
                   lidx: int, len_p: RawParam) -> BoundParam:
        rt, at = self._mp("rangeType").format(elem=elem), self._mp("addrType").format(elem=elem)
        return BoundParam(pname, "buffer", rt, at, self._c_abi(ref), ref.raw, tier, elem_type=elem,
                          check=self._buf_elem_check(ref), paired_idx=lidx, orig_idx=orig_idx,
                          len_type=self._int_len_type(len_p), len_c_type=self._c_abi(len_p.type))

    def _handle_hit(self, entry: tuple, raw: str, c_tag: str) -> bool:
        rx, _, _, no_agg, rt, allow_agg, no_tag, rtag = entry
        return bool(rx.match(raw) and (
            (c_tag != self.conv.first_token("enum_kw") and (rtag == "*" or c_tag == rtag)) if rtag
            else not br.is_non_handle_type(raw, self.unit, self.conv, no_agg, c_tag, rt,
                                           self._mp("rawPtr"), self._mp("rawVoid"), allow_agg, no_tag)))

    def _match_handle(self, raw: str, c_tag: str = "") -> HandleSpec | None:
        ct = self.conv.first_token("const_tok")
        for entry in self._rx_handles:
            if self._handle_hit(entry, raw, c_tag):
                spec = entry[1]
                hname = spec.get("name") or pascal_handle(raw, spec.get("strip", ""))
                if not (hname.isascii() and hname.isidentifier()) or hname in self.reserved:
                    raise self._err(f"handle name '{hname}' (for '{raw}') conflicts with reserved or prelude type")
                sig = (("", "", hname) if spec.get("unify", "").startswith("t")
                       else (br.norm_handle_key(raw, ct), c_tag, spec["pattern"]))
                if (h := self.handles.get(hname)) is not None:
                    if self._handle_raw[hname] != sig:
                        raise self._err(f"handle '{hname}' collides for '{self._handle_raw[hname][0]}' and '{raw}'")
                    return h
                ut = self.unit.types.get(raw) or self.unit.types.get(hname)
                raw_t, mem = spec.get("rawType", self._mp("rawPtr")), spec.get("memory", "")
                if mem:
                    if raw_t != self._mp("rawPtr"):
                        raise self._err(f"handle '{hname}' memory = '{mem}' requires pointer rawType")
                    self.used_views.add(self.surf.part("cb", "readViewName" if mem == "readOnly" else "writeViewName"))
                closes = spec.get("closes", "").startswith("t") or bool(ut and ut.closeable)
                h = HandleSpec(hname, spec["ownership"], raw_t,
                               spec.get("cType", br.format_c_abi(raw, c_tag, ct)), spec.get("retain", ""),
                               spec.get("release", ""), closes, spec.get("nullable", "").startswith("t"),
                               spec.get("outRetain", "").startswith("t"), "cType" in spec, spec.get("abiType", ""),
                               mem, sig, *(spec.get(k, "").startswith("t") for k in ("_synthetic", "send")))
                self.handles[hname], self._handle_raw[hname] = h, sig
                return h
        return None

    def _int_len_type(self, p: RawParam) -> str:
        lref = self._resolve_alias(p.type)
        bt = ("" if lref.c_tag or lref.pointers != 0 or lref.array_len is not None or lref.sal_count
              else self.conv.type_maps.get(lref.raw, {}).get("to", ""))
        return bt if bt in self.int_types else ""

    def _buf_elem(self, ref: RawTypeRef) -> str | None:
        tm = {} if ref.c_tag else self.conv.type_maps.get(ref.base, {})
        mapped = "" if tm.get("valueRecord") else tm.get("to", "")
        if not mapped:
            es = br.enum_scalar(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag), self.conv, self.unit)
            mapped = es if es in self.int_types else ""
        return None if not mapped else (self._mp("rawByte") if mapped == self._mp("rawVoid") else mapped)

    def _buf_elem_check(self, ref: RawTypeRef) -> str:
        tm = {} if ref.c_tag else self.conv.type_maps.get(ref.base, {})
        if tm and not tm.get("valueRecord") and tm.get("to"):
            return ""
        return f"choice_elem:{self._c_abi(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag))}"

    def _is_buf_pair(self, nxt: RawParam, ref: RawTypeRef) -> bool:
        if self._has_rule("text", ref, "inp") or self._buf_elem(ref) is None or not self._int_len_type(nxt):
            return False
        return bool((nxt.name and nxt.name.lower() in self._len_names) or any(
            ref.raw in {x.strip() for x in r.get("ptrTypes", "").split(",")}
            and nxt.type.raw in {x.strip() for x in r.get("lenTypes", "").split(",")}
            for r in self.conv.rules_of("buffer_unnamed")))

    def _classify_out(self, pname: str, ref: RawTypeRef, tier: str, orig_idx: int,
                      p: RawParam, sym_key: str, nxt: RawParam | None) -> BoundParam | None:
        if ref.pointers < 1 or ref.is_const or ref.array_len is not None or ref.fn_ptr is not None:
            return None
        inner = ref.base if ref.pointers == 1 else f"{ref.base} {'*' * (ref.pointers - 1)}"
        if (bh := self._match_handle(inner, ref.c_tag)) is not None and bh.ownership != "rec_alloc" and not (
                self.conv.reader == "c" and ref.pointers == 1 and br.is_ptr_union_val(ref.base, ref.c_tag, self.unit)):
            nl = bool(ref.inner_null is True or (bh.raw_type == self._mp("rawPtr") and ref.inner_null is not False))
            at = self._mp("addrType").format(elem=bh.raw_type)
            return BoundParam(pname, "out_handle", self._opt(bh.name, nl), at, self._c_abi(ref), ref.raw, tier, nl,
                              handle=bh.name, elem_type=bh.raw_type, orig_idx=orig_idx)
        return bv.classify_out_value(self, ref, p, pname, tier, sym_key, orig_idx, nxt)

    def classify_func(self, fn: RawFunc, sym_key: str) -> BoundFunc:
        ov = self.overrides.get(ov_key := (sym_key if sym_key in self.overrides else (
            fn.name if fn.name in self.overrides else "")), {})
        if ov_key:
            self._used_ov.add(ov_key)
            if (oerr := br.validate_override(sym_key, ov, self._blocking_kinds)) is not None:
                raise self._err(oerr)
        if fn.variadic != ("variadic" in ov) or ("variadic" in ov and fn.kind != "c_fn"):
            raise self._err(f"variadic function '{sym_key}' cannot be bound directly" if fn.variadic
                            else f"variadic override on incompatible function '{sym_key}'")
        p_ov = ov.get("parameters", {})
        raw_params = [*fn.params, *parse_variadic_types(ov["variadic"], self.conv)] if fn.variadic else fn.params
        taken, params, skip, seen_ov, sal_pairs = set(self.reserved), [], set(), set(), {}
        bv.add_receiver(self, fn, sym_key, taken, params)
        pnames = [br.safe_param_name(q.name, j, taken) for j, q in enumerate(raw_params)]
        by_name = {**{f"arg{j}": j for j in range(len(raw_params))},
                   **{pnames[j]: j for j in range(len(raw_params))},
                   **{q.name: j for j, q in enumerate(raw_params) if q.name}}
        for i, p in enumerate(raw_params):
            if p.type.sal_count and p.type.sal_count in by_name:
                lidx = by_name[p.type.sal_count]
                if lidx == i or lidx in skip or not self._int_len_type(raw_params[lidx]):
                    raise self._err(f"invalid SAL length parameter '{p.type.sal_count}' in '{sym_key}'")
                skip.add(lidx)
                sal_pairs[i] = lidx
        ov_buf_pairs = bv.prepass_buf_pairs(self, raw_params, pnames, by_name, p_ov, skip, sym_key)
        n, raw_void = len(raw_params), self._mp("rawVoid")
        for i, p in enumerate(raw_params):
            if i in skip:
                continue
            pname, ref = pnames[i], self._resolve_alias(p.type)
            if okey := next((k for k in (p.name, pname, f"arg{i}") if k in p_ov), ""):
                seen_ov.add(okey)
            po = p_ov.get(okey, "")
            nxt = raw_params[i + 1] if i + 1 < n and (i + 1) not in skip else None
            if ref.is_promise or br.is_callback_ref(ref, self.unit):
                k = "Promise" if ref.is_promise else "callback"
                raise self._err(f"{k} parameter '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
            if ref.array_len is not None:
                params.append(bv.classify_array_param(self, pname, ref, p, po, sym_key, i, raw_void))
                continue
            if po in ("out_array", "in_array"):
                raise self._err(f"{po} override on non-array '{p.name or pname}' of '{sym_key}'")
            if (xp := bv.classify_xplat_param(self, pname, ref, p, po, sym_key, i, raw_void,
                                              ov_buf_pairs, raw_params)) is not None:
                params.append(xp)
                continue
            if ref.sal_count:
                elem = self._buf_elem(ref) if (i in sal_pairs and ref.pointers == 1 and not po) else None
                if elem is None or (ref.sal_bytes and elem not in self.byte_types):
                    raise self._err(f"SAL buffer '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
                params.append(self._buf_param(pname, ref, elem, "decl", i, sal_pairs[i], raw_params[sal_pairs[i]]))
                continue
            if (tp := bv.classify_text_like(self, pname, ref, p, po, sym_key, i)) is not None:
                params.append(tp)
                continue
            if po == "out":
                if (bp := self._classify_out(pname, ref, "manifest", i, p, sym_key, nxt)) is None:
                    raise self._err(f"out override on incompatible '{p.name or pname}' of '{sym_key}'")
                params.append(bp)
                continue
            if ref.seq_elem:
                if po and po != "nullable":
                    raise self._err(f"incompatible override '{po}' on sequence '{p.name or pname}' of '{sym_key}'")
                if (et := self._seq_elem_type(ref.seq_elem)) and et != raw_void:
                    is_null = bool(ref.nullable is True or p.optional or po == "nullable")
                    bt = self._opt(self._mp("rangeType").format(elem=et), is_null)
                    params.append(BoundParam(pname, "scalar", bt, bt, ref.raw, ref.raw,
                                             "manifest" if po else "decl", is_null, elem_type=et, orig_idx=i))
                    continue
            if (ref.pointers == 1 and not po and ref.sal_dir != "out" and i + 1 < n and (i + 1) not in skip
                    and self._is_buf_pair(raw_params[i + 1], ref)):
                skip.add(i + 1)
                params.append(self._buf_param(pname, ref, self._buf_elem(ref), "convention", i, i + 1,
                                              raw_params[i + 1]))
                continue
            if (vp := bv.classify_value_param(self, ref, pname, p, po, sym_key, i, fn.kind, raw_void, nxt)) is not None:
                params.append(vp)
                continue
            if not po and self._has_rule("text", ref, "inp"):
                is_null = bool(ref.nullable is True or p.optional)
                params.append(BoundParam(pname, "text", self._opt(self._mp("textType"), is_null),
                                         self._mp("rawPtr"), ref.raw, ref.raw, "convention", is_null, orig_idx=i))
                continue
            if not po and self._has_rule("jni_bytes", ref, "inp"):
                is_null = bool(ref.nullable is True or p.optional)
                bt = self._opt(self._mp("rangeType").format(elem=self._mp("rawByte")), is_null)
                params.append(BoundParam(pname, "jni_bytes", bt, self._mp("rawPtr"), ref.raw, ref.raw,
                                         "convention", is_null, orig_idx=i))
                continue
            if not po and ref.sal_dir == "out" and (bp := self._classify_out(pname, ref, "decl", i, p, sym_key, nxt)):
                params.append(bp)
                continue
            if (h := self._match_handle(ref.raw, ref.c_tag)) is not None:
                own = ("consumed" if h.release == fn.name or po in ("consumed", "nullable_consumed")
                       or (ref.ownership_attr == "consumed" and po != "borrowed") else "borrowed")
                if own == "consumed" and (po == "borrowed" or not (
                        h.ownership == "unique" or (h.ownership == "rc" and h.retain))):
                    raise self._err(f"parameter '{p.name or pname}' of '{sym_key}' cannot "
                                    f"{'borrow' if po == 'borrowed' else 'consume'} handle '{h.name}'")
                is_null = (False if po == "nonnull" else True if po in ("nullable", "nullable_consumed")
                           else (ref.nullable if ref.nullable is not None
                                 else bool(p.optional or (h.nullable and not ref.in_nonnull_region))))
                c_abi = (h.c_type if fn.kind == "objc_msg"
                         else (h.raw_type if fn.kind in ("jvm_fn", "idl_fn") else (h.abi_type or self._c_abi(ref))))
                in_union = (fn.kind == "c_fn" and not h.abi_type and ref.pointers == 0
                            and br.is_ptr_union_val(ref.base, ref.c_tag, self.unit))
                params.append(BoundParam(pname, "handle", self._opt(h.name, is_null), h.raw_type, c_abi, ref.raw,
                                         "manifest" if po else ("decl" if ref.ownership_attr else "convention"),
                                         is_null, own, h.name, check="in_union" if in_union else "", orig_idx=i))
                continue
            if (not po and not ref.sal_dir and p.name.lower() in self._out_names
                    and (bp := self._classify_out(pname, ref, "convention", i, p, sym_key, nxt))):
                params.append(bp)
                continue
            raise self._err(f"cannot classify parameter '{p.name or pname}' of '{sym_key}' (type '{p.type.raw}')")
        if extra := sorted(set(p_ov) - seen_ov):
            raise self._err(f"override for '{sym_key}' references unknown parameter '{extra[0]}'")
        return self._finish_func(fn, sym_key, params, ov)

    def _finish_func(self, fn: RawFunc, sym_key: str, params: list[BoundParam], ov: dict) -> BoundFunc:
        rref, raw_void = self._resolve_alias(fn.result), self._mp("rawVoid")
        status = br.status_rule(fn, ov, self.conv, self._infallible)
        if br.is_callback_ref(rref, self.unit):
            raise self._err(f"callback result of '{sym_key}' (type '{fn.result.raw}') is not bindable")
        ret_role, ret_type, raw_res, ret_null = "unit", raw_void, raw_void, False
        ret_own, ret_h, ret_tier, rtm = "", "", "convention", bv.type_map_for(self.conv, rref)
        no_null_chk = status.get("check") in ("nullErrno", "nullWin", "invalidWin")
        ov_res = ov.get("result", "")
        if ov_res.startswith("view:"):
            ret_role, ret_h, raw_res, ret_type, ret_tier = bv.classify_view_result(self, ov_res, rref, sym_key)
        elif rref.seq_elem:
            if not (et := self._seq_elem_type(rref.seq_elem)) or et == raw_void:
                raise self._err(f"unknown sequence element '{rref.seq_elem}' in '{sym_key}'")
            raw_res, ret_role, ret_null = self._mp("rangeType").format(elem=et), "scalar", bool(rref.nullable is True)
            ret_type = self._opt(raw_res, ret_null)
            raw_res = ret_type if fn.kind in ("jvm_fn", "idl_fn") else raw_res
        elif rtm or (rref.pointers == 0 and (res_es := br.enum_scalar(rref, self.conv, self.unit))
                     and res_es in self.int_types):
            raw_res = rtm["to"] if rtm else res_es
            ret_role, ret_null = ("unit" if raw_res == raw_void else "scalar"), bool(rref.nullable is True)
            if ret_null and (ret_role == "unit" or fn.kind in ("c_fn", "objc_msg")):
                raise self._err(f"result of '{sym_key}' cannot be nullable")
            ret_type = self._opt(raw_res, ret_null)
            raw_res = ret_type if (ret_null and fn.kind in ("jvm_fn", "idl_fn")) else raw_res
        elif self._has_rule("text", rref, "out") or (
                ov_res == "text" and rref.pointers == 1 and self._buf_elem(rref) in self.byte_types):
            ret_null = (not no_null_chk) and bool(rref.nullable is True or (
                rref.nullable is not False and not rref.in_nonnull_region))
            ret_role, raw_res, ret_type = "text", self._mp("rawPtr"), self._opt(self._mp("textType"), ret_null)
        elif self._has_rule("jni_bytes", rref, "out"):
            ret_null = bool(rref.nullable is True or (rref.nullable is not False and not rref.in_nonnull_region))
            bt = self._opt(self._mp("rangeType").format(elem=self._mp("rawByte")), ret_null)
            ret_role, raw_res, ret_type = "jni_bytes", self._mp("rawPtr"), bt
        elif (h := self._match_handle(rref.raw, rref.c_tag)) is not None:
            if h.ownership == "rec_alloc" or (self.conv.reader == "c" and rref.pointers == 0
                                              and br.is_ptr_union_val(rref.base, rref.c_tag, self.unit)):
                raise self._err(f"record/union handle result of '{sym_key}' (type '{fn.result.raw}') is not bindable")
            ret_own, ret_tier = br.ret_ownership(fn, h, ov, self.conv)
            if ret_own == "borrowed" and h.release and not (h.ownership == "rc" and h.retain):
                raise self._err(f"borrowed result '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
            nonnull_decl = rref.nullable is False or (rref.in_nonnull_region and rref.nullable is not True)
            ret_null = not no_null_chk and bool(
                rref.nullable is True or (h.raw_type == self._mp("rawPtr") and not nonnull_decl))
            ret_role, ret_h, raw_res, ret_type = "handle", h.name, h.raw_type, self._opt(h.name, ret_null)
        else:
            raise self._err(f"cannot classify result of '{sym_key}' (type '{fn.result.raw}')")
        if ov_res and not ov_res.startswith("view:") and ((ov_res == "text") != (ret_role == "text")
                                                          or (ov_res != "text" and ret_role != "handle")):
            raise self._err(f"result override '{ov_res}' is incompatible with '{sym_key}'")
        if br.check_status_compat(chk := status.get("check", ""), fn.kind, ret_role, raw_res, self._mp("rawPtr"),
                                  self.signed_types, self.int_types):
            raise self._err(f"status check '{chk}' is incompatible with result '{raw_res}' of '{sym_key}'")
        outs = [p for p in params if p.role in ("out_scalar", "inout_scalar", "out_handle", "out_view",
                                                "out_array", "inout_buffer")]
        if outs and br.has_multi_closes(ret_role, ret_h, status, outs, self.handles):
            raise self._err(f"multi-value result of '{sym_key}' contains '@closes' handle")
        fn_disp = "new" if fn.name == "<init>" else fn.name
        sname = self._alloc_top_name(f"{fn.owner.rsplit('/', 1)[-1]}_{fn_disp}" if fn.owner else fn_disp, "fn", True)
        c_res = ((self.handles[ret_h].abi_type if ret_role == "handle" else "")
                 or (rtm["foreign"] if (rtm and rtm.get("valueRecord")) else self._c_abi(rref)))
        blocking = ov.get("blocking", self.surf.part("host", "defaultBlocking") if rref.is_promise else "")
        is_rt = bool(ov.get("realtime", False))
        if is_rt:
            bv.validate_realtime_func(self, fn, sym_key, ret_role, status, blocking, params)
        return BoundFunc(fn.name, sym_key, fn.kind, fn.owner, fn.is_static, fn.jni_sig, raw_res, c_res, ret_role,
                         ret_type, ret_null, ret_own, ret_h, ret_tier, status, params,
                         ov.get("thread", "" if blocking else fn.thread), blocking,
                         ov.get("availability", fn.availability), fn.header, sname,
                         br.compute_emitted_result(ret_role, ret_type, status, outs, self.surf), is_rt)

    def classify_const(self, c: RawConst, sym_key: str, inline_lit: bool = False) -> BoundConst:
        safe = self._alloc_top_name(c.name, "item")
        if c.type_hint == "<int_lit>":
            bt, cerr = br.int_lit_type(c.value, sym_key, self._mp("rawI64"), self._mp("rawU64"), self.type_ranges)
            if cerr is not None:
                raise self._err(cerr)
            return BoundConst(safe, "" if inline_lit else c.name, "scalar", bt, value=c.value)
        cref = self._resolve_alias(RawTypeRef(
            c.type_hint, c.type_hint, nullable=c.nullable, in_nonnull_region=c.in_nonnull,
            c_tag=c.c_tag if self.conv.reader == "c" else ""))
        if c.type_hint == "<cstr>" or self._has_rule("text", cref, "out") or self._has_rule("text", cref, "inp"):
            if inline_lit:
                raise self._err(f"constant '{sym_key}' from non-C11 header cannot be inlined")
            is_null = not c.is_macro and (cref.nullable is True
                                          or (cref.nullable is not False and not cref.in_nonnull_region))
            return BoundConst(safe, c.name, "cstr", self._opt(self._mp("textType"), is_null),
                              nullable=is_null, value=c.value)
        if (h := self._match_handle(cref.raw, cref.c_tag)) is not None:
            if inline_lit or h.ownership == "rec_alloc" or (self.conv.reader == "c" and cref.pointers == 0
                                                            and br.is_ptr_union_val(cref.base, cref.c_tag, self.unit)):
                raise self._err(f"{'' if inline_lit else 'union '}handle constant '{sym_key}' is not bindable")
            if h.release and not (h.ownership == "rc" and h.retain):
                raise self._err(f"global constant '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
            is_null = not c.is_macro and bool(cref.nullable is True or (
                h.raw_type == self._mp("rawPtr") and cref.nullable is not False and not cref.in_nonnull_region))
            return BoundConst(safe, c.name, "handle", self._opt(h.name, is_null), h.name, is_null, value=c.value)
        if (not cref.c_tag and (tm := self.conv.type_maps.get(cref.raw)) and not tm.get("valueRecord")
                and (bt := tm["to"]) != self._mp("rawVoid")):
            if (self.conv.reader != "c" or inline_lit) and (
                    cerr := br.check_const_scalar(c, sym_key, bt, self.surf, self.type_ranges)):
                raise self._err(cerr)
            return BoundConst(safe, "" if inline_lit else c.name, "scalar", bt, value=c.value)
        raise self._err(f"cannot classify constant '{sym_key}' (type '{c.type_hint}')")

    def _not_c11(self, hp: str | None) -> bool:
        return hp is None or hp in self.unit.objc_paths or hp not in self.unit.c_included_paths

    def classify_all(self, symbols: list[str], headers: list[tuple[str, bool]]) -> ClassifiedModule:
        funcs, consts, enums = [], [], []
        enforce_c_hdr = self.conv.reader == "c" and bool(self.unit.objc_paths or self.unit.c_included_paths)
        for sym in symbols:
            if (fn := self.unit.functions.get(sym)) is not None:
                if enforce_c_hdr and fn.kind == "c_fn" and self._not_c11(fn.header_path):
                    raise self._err(f"C symbol '{sym}' comes from non-C11 header '{fn.header}'")
                funcs.append(self.classify_func(fn, sym))
            elif (c := self.unit.consts.get(sym)) is not None:
                inline = enforce_c_hdr and self._not_c11(c.header_path)
                if inline and not (c.is_macro and parse_const_int(c.value) is not None):
                    raise self._err(f"C constant '{sym}' comes from non-C11 header '{c.header}'")
                consts.append(self.classify_const(c, sym, inline))
            elif (td := br.find_choice_type(sym, self.unit)) is not None:
                under, safe_vs, err = br.validate_choice_set(
                    td, sym, self.conv, self._mp("rawI32"), self.int_types, self.type_ranges, self._resolve_alias,
                    self.reserved)
                if err is not None:
                    raise self._err(err)
                if (ename := br.safe_ident(td.name, self.reserved)) in self._used_fns:
                    raise self._err(f"duplicate symbol '{sym}' ('{ename}')")
                self._used_fns.add(ename)
                enums.append((ename, under, safe_vs))
            else:
                raise self._err(f"symbol '{sym}' not found in declared headers/sources")
        if collide := sorted(set(self.handles) & self._used_fns):
            raise self._err(f"handle '{collide[0]}' collides with another symbol in module")
        if enforce_c_hdr and (herr := br.check_helper_headers(self.handles, self.conv, self.unit)):
            raise self._err(herr)
        if unused := sorted(set(self.overrides) - self._used_ov):
            raise self._err(f"override references unknown or non-function symbol '{unused[0]}'")
        return ClassifiedModule(self.module, self.conv.name, self.conv.reader, headers,
                                self.handles, funcs, consts, enums, used_views=set(self.used_views))
