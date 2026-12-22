"""3-tier foreign declaration classifier: SDK declarations -> inherited convention -> package overrides.

Unclassifiable pointers, fixed-size arrays, raw callbacks, variadic functions, unmatched/shared SAL
counts, global releasing handles, mismatched/unused overrides, and invalid enums fail with `E0144`.
"""

from __future__ import annotations

import re

from . import bind_rules as br
from .bind_c_decl import parse_variadic_types
from .bind_eval import parse_const_int
from .bind_rules import pascal_handle
from .conventions import (BindingError, BoundConst, BoundFunc, BoundParam, ClassifiedModule, Convention,
                          HandleSpec, RawConst, RawFunc, RawParam, RawTypeRef, RawUnit, Surface)

WRAPPER_LOCALS = frozenset({"raw_res", "res_out", "str_len", "str_buf", "str_out", "str_out_len", "str_out_buf",
                            "err_code", "raw_s", "raw_c", "recv_obj", "cmd_sel", "e_prep"})


class Classifier:
    """Classifies symbols of one `[[native.bindings]]` entry against `Convention` and overrides."""

    def __init__(self, module: str, conv: Convention, surface: Surface, unit: RawUnit,
                 reserved: frozenset[str], overrides: dict[str, dict],
                 byte_types: frozenset[str] = frozenset(), int_types: frozenset[str] = frozenset(),
                 signed_types: frozenset[str] = frozenset(),
                 type_ranges: dict[str, tuple[int, int]] | None = None):
        self.module, self.conv, self.surf, self.unit = module, conv, surface, unit
        self.reserved, self.overrides, self.type_ranges = reserved | WRAPPER_LOCALS, overrides, type_ranges or {}
        self.byte_types = byte_types or frozenset({self._mp("rawByte")})
        self.int_types = int_types or frozenset({self._mp("rawByte"), self._mp("rawI32"), self._mp("rawI64")})
        self.signed_types = signed_types or frozenset({self._mp("rawI32"), self._mp("rawI64")})
        self.handles, self._handle_raw, raw_ptr = {}, {}, self._mp("rawPtr")
        self._rx_handles = [(re.compile(h["pattern"]), h, h.get("catchAll", "").startswith("t"),
                             h.get("noAggregate", "").startswith("t"), h.get("rawType", raw_ptr),
                             bool(h.get("abiType")), h.get("noTag", "").startswith("t"),
                             h.get("isRecord", "").startswith("t")) for h in conv.handles]
        self._blocking_kinds = frozenset(s.strip() for s in surface.part("host", "blockingKinds").split(",") if s)
        self._infallible, self._out_names, self._len_names = (
            self._rule_words("infallible", "symbols", False), self._rule_words("out_name", "names", True),
            self._rule_words("buffer_pair", "lenNames", True))
        self._used_ov, self._used_fns = set(), set()

    def _err(self, msg: str) -> BindingError:
        return BindingError("E0144", f"{self.module}: {msg}")

    def _rule_words(self, kind: str, key: str, lower: bool) -> set[str]:
        return {t.lower() if lower else t for r in self.conv.rules_of(kind)
                for s in r.get(key, "").split(",") if (t := s.strip())}

    def _mp(self, part: str) -> str:
        return self.surf.part("module", part)

    def _opt(self, inner: str, is_null: bool) -> str:
        return self._mp("optType").format(inner=inner) if is_null else inner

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

    def _c_abi(self, ref: RawTypeRef) -> str:
        return br.format_c_abi(ref.raw, ref.c_tag, self.conv.first_token("const_tok"))

    def _buf_param(self, pname: str, ref: RawTypeRef, elem: str, tier: str, orig_idx: int,
                   lidx: int, len_p: RawParam) -> BoundParam:
        rt, at = self._mp("rangeType").format(elem=elem), self._mp("addrType").format(elem=elem)
        return BoundParam(pname, "buffer", rt, at, self._c_abi(ref), ref.raw, tier, elem_type=elem,
                          paired_idx=lidx, orig_idx=orig_idx, len_type=self._int_len_type(len_p))

    def _has_handle(self, raw: str, include_fallback: bool = True, c_tag: str = "") -> bool:
        rp, rv = self._mp("rawPtr"), self._mp("rawVoid")
        return any((include_fallback or not fb) and rx.match(raw) and (is_rec or not br.is_non_handle_type(
            raw, self.unit, self.conv, no_agg, c_tag, rt, rp, rv, allow_agg, no_tag))
            for rx, _, fb, no_agg, rt, allow_agg, no_tag, is_rec in self._rx_handles)

    def _match_handle(self, raw: str, c_tag: str = "") -> HandleSpec | None:
        ut, rp, rv = self.unit.types.get(raw), self._mp("rawPtr"), self._mp("rawVoid")
        for rx, spec, _, no_agg, rt, allow_agg, no_tag, is_rec in self._rx_handles:
            if rx.match(raw) and (is_rec or not br.is_non_handle_type(
                    raw, self.unit, self.conv, no_agg, c_tag, rt, rp, rv, allow_agg, no_tag)):
                hname = spec.get("name") or pascal_handle(raw, spec.get("strip", ""))
                if not (hname.isascii() and hname.isidentifier()) or hname in self.reserved:
                    raise self._err(f"handle name '{hname}' (for '{raw}') conflicts with reserved or prelude type")
                sig = (br.norm_handle_key(raw, self.conv.first_token("const_tok")), c_tag, spec["pattern"])
                if (h := self.handles.get(hname)) is not None:
                    if self._handle_raw[hname] != sig:
                        raise self._err(f"handle '{hname}' collides for '{self._handle_raw[hname][0]}' and '{raw}'")
                    return h
                ut2 = ut or self.unit.types.get(hname)
                closes = spec.get("closes", "").startswith("t") or bool(ut2 and ut2.closeable)
                h = HandleSpec(hname, spec["ownership"], spec.get("rawType", rp),
                               spec.get("cType", br.format_c_abi(raw, c_tag, self.conv.first_token("const_tok"))),
                               spec.get("retain", ""), spec.get("release", ""), closes,
                               spec.get("nullable", "").startswith("t"), spec.get("outRetain", "").startswith("t"),
                               "cType" in spec, spec.get("abiType", ""))
                self.handles[hname], self._handle_raw[hname] = h, sig
                return h
        return None

    def _resolve_alias(self, ref: RawTypeRef) -> RawTypeRef:
        return br.resolve_alias(ref, self.unit, self.conv, lambda r, ct="": self._has_handle(r, False, ct),
                                self.type_ranges, self._mp("rawBool"))

    def _has_rule(self, kind: str, ref: RawTypeRef, direction: str) -> bool:
        return not ref.c_tag and any(r.get("direction", direction) == direction and r.get("foreign") == ref.raw
                                     for r in self.conv.rules_of(kind))

    def _int_len_type(self, p: RawParam) -> str:
        lref = self._resolve_alias(p.type)
        bt = ("" if lref.c_tag or lref.pointers != 0 or lref.array_len is not None or lref.sal_count
              else self.conv.type_maps.get(lref.raw, {}).get("to", ""))
        return bt if bt in self.int_types else ""

    def _buf_elem(self, ref: RawTypeRef) -> str | None:
        mapped = "" if ref.c_tag else self.conv.type_maps.get(ref.base, {}).get("to", "")
        return None if not mapped else (self._mp("rawByte") if mapped == self._mp("rawVoid") else mapped)

    def _is_buf_pair(self, nxt: RawParam, ref: RawTypeRef) -> bool:
        if self._has_rule("text", ref, "inp") or self._buf_elem(ref) is None or not self._int_len_type(nxt):
            return False
        return bool((nxt.name and nxt.name.lower() in self._len_names) or any(
            ref.raw in {x.strip() for x in r.get("ptrTypes", "").split(",")}
            and nxt.type.raw in {x.strip() for x in r.get("lenTypes", "").split(",")}
            for r in self.conv.rules_of("buffer_unnamed")))

    def _text_like_param(self, pname: str, ref: RawTypeRef, p: RawParam, po: str, sym_key: str,
                         idx: int) -> BoundParam | None:
        kind = (po.removeprefix("nullable_") if po in ("text", "nullable_text", "wide_text", "nullable_wide_text",
                                                       "str_array", "nullable_str_array")
                else ("str_array" if not po and self._has_rule("str_array", ref, "inp") else ""))
        if not kind:
            return None
        u16 = self._mp("rawU16")
        ok = (self._has_rule(kind, ref, "inp")
              or (kind == "text" and ref.pointers == 1 and not self._has_handle(ref.raw, c_tag=ref.c_tag)
                  and self._buf_elem(ref) in self.byte_types)
              or (kind == "wide_text" and ref.pointers == 1 and self._buf_elem(ref) == u16)
              or (kind == "str_array" and ref.pointers == 2 and self._buf_elem(ref) in self.byte_types))
        if not ok:
            raise self._err(f"{kind} override on incompatible '{p.name or pname}' of '{sym_key}'")
        is_null = po.startswith("nullable_") or bool(ref.nullable is True or (not po and p.optional))
        bt, raw_t, elem = (
            (self._mp("textType"), self._mp("rawPtr"), "") if kind == "text"
            else (self._mp("rangeType").format(elem=u16), self._mp("addrType").format(elem=u16), u16)
            if kind == "wide_text"
            else (self._mp("vecType").format(elem=self._mp("textType")), self._mp("ptrListType"), "")
        )
        return BoundParam(pname, kind, self._opt(bt, is_null), raw_t, ref.raw, ref.raw,
                          "manifest" if po else "convention", is_null, elem_type=elem, orig_idx=idx)

    def _classify_out(self, pname: str, ref: RawTypeRef, tier: str, orig_idx: int) -> BoundParam | None:
        if ref.pointers < 1 or ref.is_const or ref.array_len is not None or ref.fn_ptr is not None:
            return None
        inner = ref.base if ref.pointers == 1 else f"{ref.base} {'*' * (ref.pointers - 1)}"
        if (bh := self._match_handle(inner, ref.c_tag)) is not None and not (
                self.conv.reader == "c" and ref.pointers == 1 and br.is_ptr_union_val(ref.base, ref.c_tag, self.unit)):
            nl = bool(ref.inner_null is True or (bh.raw_type == self._mp("rawPtr") and ref.inner_null is not False))
            at = self._mp("addrType").format(elem=bh.raw_type)
            return BoundParam(pname, "out_handle", self._opt(bh.name, nl), at, self._c_abi(ref), ref.raw, tier, nl,
                              handle=bh.name, elem_type=bh.raw_type, orig_idx=orig_idx)
        if ref.pointers == 1 and not ref.c_tag and ref.base in self.conv.type_maps and (
                sc := self.conv.type_maps[ref.base]["to"]) != self._mp("rawVoid"):
            return BoundParam(pname, "out_scalar", sc, self._mp("addrType").format(elem=sc),
                              self._c_abi(ref), ref.raw, tier, elem_type=sc, orig_idx=orig_idx)
        return None

    def _add_receiver(self, fn: RawFunc, sym_key: str, taken: set[str], params: list[BoundParam]) -> None:
        if not fn.owner or fn.is_static:
            return
        raw_own, role = ((f"{fn.owner} *", "objc_self") if fn.kind == "objc_msg"
                         else ((f"L{fn.owner};" if fn.kind == "jvm_fn" else fn.owner), "handle")
                         if fn.kind in ("jvm_fn", "idl_fn") else ("", ""))
        if not raw_own:
            return
        if (oh := self._match_handle(raw_own)) is None:
            raise self._err(f"cannot classify receiver '{fn.owner}' of '{sym_key}'")
        rh = self._match_handle((rref := self._resolve_alias(fn.result)).raw, rref.c_tag) if (
            role == "objc_self" and oh.retain) else None
        own = ("consumed" if rh is not None and rh.retain == oh.retain and any(
            r.get("target") == fn.kind and br.prefix_hit(fn.name, {w for w in r.get("consumesSelf", "").split(",")
                                                                   if w})
            for r in self.conv.rules_of("ownership_name")) else "borrowed")
        c_abi = (self.conv.first_token("objc_id") or oh.c_type) if role == "objc_self" else oh.raw_type
        params.append(BoundParam(br.safe_param_name("target", 0, taken), role, oh.name, oh.raw_type, c_abi, raw_own,
                                 "decl", ownership=own, handle=oh.name, orig_idx=-2))

    def classify_func(self, fn: RawFunc, sym_key: str) -> BoundFunc:
        ov = self.overrides.get(ov_key := (sym_key if sym_key in self.overrides else (
            fn.name if fn.name in self.overrides else "")), {})
        if ov_key:
            self._used_ov.add(ov_key)
            if (oerr := br.validate_override(sym_key, ov, self._blocking_kinds)) is not None:
                raise self._err(oerr)
        if fn.variadic != ("variadic" in ov):
            raise self._err(f"variadic function '{sym_key}' cannot be bound directly" if fn.variadic
                            else f"variadic override on non-variadic function '{sym_key}'")
        p_ov = ov.get("parameters", {})
        raw_params = [*fn.params, *parse_variadic_types(ov["variadic"], self.conv)] if fn.variadic else fn.params
        taken, params, skip, seen_ov, sal_pairs, used_sal = set(self.reserved), [], set(), set(), {}, set()
        self._add_receiver(fn, sym_key, taken, params)
        by_name = {q.name: j for j, q in enumerate(raw_params) if q.name}
        for i, p in enumerate(raw_params):
            if p.type.sal_count and p.type.sal_count in by_name:
                lidx = by_name[p.type.sal_count]
                if lidx == i or lidx in used_sal or not self._int_len_type(raw_params[lidx]):
                    raise self._err(f"invalid SAL length parameter '{p.type.sal_count}' in '{sym_key}'")
                used_sal.add(lidx)
                sal_pairs[i] = lidx
        skip.update(used_sal)
        n, raw_void = len(raw_params), self._mp("rawVoid")
        for i, p in enumerate(raw_params):
            if i in skip:
                continue
            pname, ref = br.safe_param_name(p.name, i, taken), self._resolve_alias(p.type)
            if okey := next((k for k in (p.name, pname, f"arg{i}") if k in p_ov), ""):
                seen_ov.add(okey)
            po = p_ov.get(okey, "")
            if ref.is_promise or br.is_callback_ref(ref, self.unit):
                k = "Promise" if ref.is_promise else "callback"
                raise self._err(f"{k} parameter '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
            if ref.array_len is not None:
                if not br.is_valid_out_array(ref, po, self.conv, raw_void):
                    raise self._err(f"fixed-size array '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
                elem = self.conv.type_maps[ref.base]["to"]
                params.append(BoundParam(pname, "out_array", elem, self._mp("addrType").format(elem=elem),
                                         f"{ref.base} *", ref.raw, "manifest" if po else "convention",
                                         elem_type=elem, count=ref.array_len, orig_idx=i))
                continue
            if po == "out_array":
                raise self._err(f"out_array override on non-array '{p.name or pname}' of '{sym_key}'")
            if ref.sal_count:
                elem = self._buf_elem(ref) if (i in sal_pairs and ref.pointers == 1 and not po) else None
                if elem is None or (ref.sal_bytes and elem not in self.byte_types):
                    raise self._err(f"SAL buffer '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
                params.append(self._buf_param(pname, ref, elem, "decl", i, sal_pairs[i], raw_params[sal_pairs[i]]))
                continue
            if (tp := self._text_like_param(pname, ref, p, po, sym_key, i)) is not None:
                params.append(tp)
                continue
            if po == "out":
                if (bp := self._classify_out(pname, ref, "manifest", i)) is None:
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
            if ref.pointers == 0 and not ref.c_tag and (
                    (tm := self.conv.type_maps.get(ref.raw)) or (es := br.enum_scalar(ref, self.conv, self.unit))):
                to_t, chk_s = (tm["to"], tm.get("check", "")) if tm else (es, "")
                is_null = bool(ref.nullable is True or p.optional or po == "nullable")
                if to_t == raw_void or (po and po != "nullable") or (is_null and fn.kind in ("c_fn", "objc_msg")):
                    raise self._err(f"invalid scalar parameter '{p.name or pname}' of '{sym_key}'")
                bt = self._opt(to_t, is_null)
                params.append(BoundParam(pname, "scalar", bt, bt if fn.kind in ("jvm_fn", "idl_fn") else to_t,
                                         self._c_abi(ref), ref.raw, "manifest" if po else "convention", is_null,
                                         check=chk_s, orig_idx=i))
                continue
            if (h := self._match_handle(ref.raw, ref.c_tag)) is not None:
                own = ("consumed" if po in ("consumed", "nullable_consumed") else "borrowed" if po == "borrowed"
                       else ("consumed" if ref.ownership_attr == "consumed" else "borrowed"))
                if own == "consumed" and not (h.ownership == "unique" or (h.ownership == "rc" and h.retain)):
                    raise self._err(f"parameter '{p.name or pname}' of '{sym_key}' cannot consume handle '{h.name}'")
                is_null = (False if po == "nonnull" else True if po in ("nullable", "nullable_consumed")
                           else (ref.nullable if ref.nullable is not None
                                 else bool(p.optional or (h.nullable and not ref.in_nonnull_region))))
                c_abi = (h.c_type if fn.kind == "objc_msg"
                         else (h.raw_type if fn.kind in ("jvm_fn", "idl_fn") else (h.abi_type or self._c_abi(ref))))
                params.append(BoundParam(pname, "handle", self._opt(h.name, is_null), h.raw_type, c_abi, ref.raw,
                                         "manifest" if po else ("decl" if ref.ownership_attr else "convention"),
                                         is_null, own, h.name, orig_idx=i))
                continue
            if not po and self._has_rule("text", ref, "inp"):
                is_null = bool(ref.nullable is True or p.optional)
                params.append(BoundParam(pname, "text", self._opt(self._mp("textType"), is_null),
                                         self._mp("rawPtr"), ref.raw, ref.raw, "convention", is_null, orig_idx=i))
                continue
            if (not po and ref.pointers >= 1 and not ref.is_const
                    and (ref.sal_dir == "out" or (not ref.sal_dir and p.name.lower() in self._out_names))):
                if (bp := self._classify_out(pname, ref, "decl" if ref.sal_dir == "out" else "convention", i)):
                    params.append(bp)
                    continue
            raise self._err(f"cannot classify parameter '{p.name or pname}' of '{sym_key}' (type '{p.type.raw}')")
        if extra := sorted(set(p_ov) - seen_ov):
            raise self._err(f"override for '{sym_key}' references unknown parameter '{extra[0]}'")
        return self._finish_func(fn, sym_key, params, ov)

    def _finish_func(self, fn: RawFunc, sym_key: str, params: list[BoundParam], ov: dict) -> BoundFunc:
        rref = self._resolve_alias(fn.result)
        status, raw_void = br.status_rule(fn, ov, self.conv, self._infallible), self._mp("rawVoid")
        if br.is_callback_ref(rref, self.unit):
            raise self._err(f"callback result of '{sym_key}' (type '{fn.result.raw}') is not bindable")
        ret_role, ret_type, raw_res = "unit", raw_void, raw_void
        ret_null, ret_own, ret_h, ret_tier = False, "", "", "convention"
        if rref.seq_elem:
            if not (et := self._seq_elem_type(rref.seq_elem)) or et == raw_void:
                raise self._err(f"unknown sequence element '{rref.seq_elem}' in '{sym_key}'")
            raw_res, ret_role, ret_null = self._mp("rangeType").format(elem=et), "scalar", bool(rref.nullable is True)
            ret_type = self._opt(raw_res, ret_null)
            raw_res = ret_type if fn.kind in ("jvm_fn", "idl_fn") else raw_res
        elif rref.pointers == 0 and not rref.c_tag and rref.raw in self.conv.type_maps:
            raw_res = self.conv.type_maps[rref.raw]["to"]
            ret_role, ret_null = ("unit" if raw_res == raw_void else "scalar"), bool(rref.nullable is True)
            if ret_null and (ret_role == "unit" or fn.kind in ("c_fn", "objc_msg")):
                raise self._err(f"result of '{sym_key}' cannot be nullable")
            ret_type = self._opt(raw_res, ret_null)
            raw_res = ret_type if (ret_null and fn.kind in ("jvm_fn", "idl_fn")) else raw_res
        elif (h := self._match_handle(rref.raw, rref.c_tag)) is not None:
            if self.conv.reader == "c" and rref.pointers == 0 and br.is_ptr_union_val(rref.base, rref.c_tag, self.unit):
                raise self._err(f"union handle result of '{sym_key}' (type '{fn.result.raw}') is not bindable")
            ret_own, ret_tier = br.ret_ownership(fn, h, ov, self.conv)
            if ret_own == "borrowed" and h.release and not (h.ownership == "rc" and h.retain):
                raise self._err(f"borrowed result '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
            nonnull_decl = rref.nullable is False or (rref.in_nonnull_region and rref.nullable is not True)
            no_null_chk = status.get("check") in ("nullErrno", "nullWin", "invalidWin")
            ret_null = bool(rref.nullable is True or (
                h.raw_type == self._mp("rawPtr") and not nonnull_decl and not no_null_chk))
            ret_role, ret_h, raw_res, ret_type = "handle", h.name, h.raw_type, self._opt(h.name, ret_null)
        elif self._has_rule("text", rref, "out") or (
                ov.get("result") == "text" and rref.pointers == 1 and self._buf_elem(rref) in self.byte_types):
            ret_null = bool(rref.nullable is True or (rref.nullable is not False and not rref.in_nonnull_region))
            ret_role, raw_res, ret_type = "text", self._mp("rawPtr"), self._opt(self._mp("textType"), ret_null)
        else:
            raise self._err(f"cannot classify result of '{sym_key}' (type '{fn.result.raw}')")
        if "result" in ov and ov["result"] != "text" and ret_role != "handle":
            raise self._err(f"result ownership override on non-handle result of '{sym_key}'")
        if br.check_status_compat(chk := status.get("check", ""), fn.kind, ret_role, raw_res, self._mp("rawPtr"),
                                  self.signed_types, self.int_types):
            raise self._err(f"status check '{chk}' is incompatible with result '{raw_res}' of '{sym_key}'")
        outs = [p for p in params if p.role in ("out_scalar", "out_handle", "out_array")]
        if outs and br.has_multi_closes(ret_role, ret_h, status, outs, self.handles):
            raise self._err(f"multi-value result of '{sym_key}' contains '@closes' handle")
        sname = self._alloc_top_name(f"{fn.owner.rsplit('/', 1)[-1]}_{fn.name}" if fn.owner else fn.name, "fn", True)
        c_res = (self.handles[ret_h].abi_type if (ret_role == "handle" and self.handles[ret_h].abi_type)
                 else self._c_abi(rref))
        blocking = ov.get("blocking", self.surf.part("host", "defaultBlocking") if rref.is_promise else "")
        return BoundFunc(fn.name, sym_key, fn.kind, fn.owner, fn.is_static, fn.jni_sig, raw_res, c_res, ret_role,
                         ret_type, ret_null, ret_own, ret_h, ret_tier, status, params,
                         ov.get("thread", "" if blocking else fn.thread), blocking,
                         ov.get("availability", fn.availability), fn.header, sname,
                         br.compute_emitted_result(ret_role, ret_type, status, outs, self.surf))

    def classify_const(self, c: RawConst, sym_key: str, inline_lit: bool = False) -> BoundConst:
        safe = self._alloc_top_name(c.name, "item")
        if c.type_hint == "<int_lit>":
            bt, cerr = br.int_lit_type(c.value, sym_key, self._mp("rawI64"), self._mp("rawU64"), self.type_ranges)
            if cerr is not None:
                raise self._err(cerr)
            return BoundConst(safe, "" if inline_lit else c.name, "scalar", bt, value=c.value)
        cref = self._resolve_alias(RawTypeRef(c.type_hint, c.type_hint, nullable=c.nullable,
                                              in_nonnull_region=c.in_nonnull,
                                              c_tag=c.c_tag if self.conv.reader == "c" else ""))
        if c.type_hint == "<cstr>" or self._has_rule("text", cref, "out") or self._has_rule("text", cref, "inp"):
            if inline_lit:
                raise self._err(f"constant '{sym_key}' from non-C11 header cannot be inlined")
            is_null = False if c.is_macro else (
                cref.nullable is True or (cref.nullable is not False and not cref.in_nonnull_region))
            return BoundConst(safe, c.name, "cstr", self._opt(self._mp("textType"), is_null),
                              nullable=is_null, value=c.value)
        if (h := self._match_handle(cref.raw, cref.c_tag)) is not None:
            if inline_lit or (self.conv.reader == "c" and cref.pointers == 0
                              and br.is_ptr_union_val(cref.base, cref.c_tag, self.unit)):
                raise self._err(f"{'' if inline_lit else 'union '}handle constant '{sym_key}' is not bindable")
            if h.release and not (h.ownership == "rc" and h.retain):
                raise self._err(f"global constant '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
            is_null = False if c.is_macro else bool(cref.nullable is True or (
                h.raw_type == self._mp("rawPtr") and cref.nullable is not False and not cref.in_nonnull_region))
            return BoundConst(safe, c.name, "handle", self._opt(h.name, is_null), h.name, is_null, value=c.value)
        if not cref.c_tag and (tm := self.conv.type_maps.get(cref.raw)) and (bt := tm["to"]) != self._mp("rawVoid"):
            if (self.conv.reader != "c" or inline_lit) and (
                    cerr := br.check_const_scalar(c, sym_key, bt, self.surf, self.type_ranges)):
                raise self._err(cerr)
            return BoundConst(safe, "" if inline_lit else c.name, "scalar", bt, value=c.value)
        raise self._err(f"cannot classify constant '{sym_key}' (type '{c.type_hint}')")

    def classify_all(self, symbols: list[str], headers: list[tuple[str, bool]]) -> ClassifiedModule:
        funcs, consts, enums, seen_enums = [], [], [], set()
        enforce_c_hdr = self.conv.reader == "c" and bool(self.unit.objc_paths or self.unit.c_included_paths)
        not_c11 = lambda hp: hp is None or hp in self.unit.objc_paths or hp not in self.unit.c_included_paths
        for sym in symbols:
            if sym in self.unit.functions:
                fn = self.unit.functions[sym]
                if enforce_c_hdr and fn.kind == "c_fn" and not_c11(fn.header_path):
                    raise self._err(f"C symbol '{sym}' comes from non-C11 header '{fn.header}'")
                funcs.append(self.classify_func(fn, sym))
            elif sym in self.unit.consts:
                c, inline = self.unit.consts[sym], enforce_c_hdr and not_c11(self.unit.consts[sym].header_path)
                if inline and not (c.is_macro and parse_const_int(c.value) is not None):
                    raise self._err(f"C constant '{sym}' comes from non-C11 header '{c.header}'")
                consts.append(self.classify_const(c, sym, inline))
            elif (td := br.find_choice_type(sym, self.unit)) is not None:
                under, safe_vs, err = br.validate_choice_set(td, sym, self.conv, self._mp("rawI32"), self.int_types,
                                                             self.type_ranges, self._resolve_alias, self.reserved)
                if err is not None:
                    raise self._err(err)
                ename = br.safe_ident(td.name, self.reserved)
                if ename in seen_enums or ename in self._used_fns:
                    raise self._err(f"duplicate symbol '{sym}' ('{ename}')")
                seen_enums.add(ename)
                self._used_fns.add(ename)
                enums.append((ename, under, safe_vs))
            else:
                raise self._err(f"symbol '{sym}' not found in declared headers/sources")
        if collide := sorted(set(self.handles) & (seen_enums | self._used_fns)):
            raise self._err(f"handle '{collide[0]}' collides with another symbol in module")
        if enforce_c_hdr and (herr := br.check_helper_headers(self.handles, self.conv, self.unit)):
            raise self._err(herr)
        if unused := sorted(set(self.overrides) - self._used_ov):
            raise self._err(f"override references unknown or non-function symbol '{unused[0]}'")
        return ClassifiedModule(self.module, self.conv.name, self.conv.reader, headers,
                                self.handles, funcs, consts, enums)
