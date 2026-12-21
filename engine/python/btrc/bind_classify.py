"""3-tier foreign declaration classifier: SDK declarations -> inherited convention -> package overrides.

Unclassifiable pointers, raw callbacks, variadic functions, unmatched/shared SAL counts, global
releasing handles, unresolved constants, mismatched overrides, and invalid enum expressions fail
immediately with `E0144` naming module, symbol, parameter, and raw type.
"""

from __future__ import annotations

import re

from .bind_scan import safe_ident, safe_name
from .conventions import (BindingError, BoundConst, BoundFunc, BoundParam, ClassifiedModule, Convention,
                          HandleSpec, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit, Surface,
                          pascal_handle, validate_override)

WRAPPER_LOCALS = frozenset({"raw_res", "res_out", "str_len", "str_buf", "str_out", "err_code", "raw_s", "raw_c",
                            "h_raw", "recv_obj", "cmd_sel", "e_prep"})
WORD_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z0-9]+")
INT_STATUS_CHECKS = frozenset({"errno", "nonZero", "negative", "winBool"})


class Classifier:
    """Classifies symbols of one `[[native.bindings]]` entry against `Convention` and overrides."""

    def __init__(self, module: str, conv: Convention, surface: Surface, unit: RawUnit,
                 reserved: frozenset[str], overrides: dict[str, dict],
                 byte_types: frozenset[str] = frozenset(), int_types: frozenset[str] = frozenset()):
        self.module, self.conv, self.surf, self.unit = module, conv, surface, unit
        self.reserved, self.overrides = reserved | WRAPPER_LOCALS, overrides
        self.byte_types = byte_types or frozenset({self._mp("rawByte")})
        self.int_types = int_types or frozenset({self._mp("rawByte"), self._mp("rawI32"), self._mp("rawI64")})
        self.handles: dict[str, HandleSpec] = {}
        self._rx_handles = [(re.compile(h["pattern"]), h) for h in conv.handles]
        self._infallible = self._rule_words("infallible", "symbols", False)
        self._out_names = self._rule_words("out_name", "names", True)
        self._len_names = self._rule_words("buffer_pair", "lenNames", True)

    def _err(self, msg: str) -> BindingError:
        return BindingError("E0144", f"{self.module}: {msg}")

    def _rule_words(self, kind: str, key: str, lower: bool) -> set[str]:
        items = (s.strip() for r in self.conv.rules_of(kind) for s in r.get(key, "").split(",") if s.strip())
        return {s.lower() if lower else s for s in items}

    def _mp(self, part: str) -> str:
        return self.surf.part("module", part)

    def _has_handle(self, raw: str) -> bool:
        return any(rx.match(raw) for rx, _ in self._rx_handles)

    def _match_handle(self, raw: str) -> HandleSpec | None:
        for rx, spec in self._rx_handles:
            if rx.match(raw):
                hname = spec.get("name") or pascal_handle(raw, spec.get("strip", ""))
                h = self.handles.get(hname)
                if h is None:
                    ut = self.unit.types.get(raw) or self.unit.types.get(hname)
                    closes = spec.get("closes", "").startswith("t") or bool(ut and ut.closeable)
                    h = HandleSpec(
                        hname, spec["ownership"], spec.get("rawType", self._mp("rawPtr")),
                        spec.get("cType", raw), spec.get("retain", ""), spec.get("release", ""),
                        closes, spec.get("nullable", "").startswith("t"),
                    )
                    self.handles[hname] = h
                return h
        return None

    def _resolve_alias(self, ref: RawTypeRef) -> RawTypeRef:
        seen, cur = set(), ref
        while cur.base in self.unit.types and cur.base not in seen:
            if (self._has_handle(cur.raw) or self._has_handle(cur.base)
                    or cur.raw in self.conv.type_maps or cur.base in self.conv.type_maps):
                break
            td = self.unit.types[cur.base]
            if td.kind != "type_alias" or td.target is None:
                break
            seen.add(cur.base)
            tgt = td.target
            ptrs = cur.pointers + tgt.pointers
            is_c = tgt.is_const or (cur.is_const and (cur.pointers > 0 or tgt.pointers == 0))
            raw = tgt.base + (f" {'*' * ptrs}" if ptrs else "")
            if is_c and ptrs and (ct := self.conv.first_token("const_tok")):
                raw = f"{ct} {raw}"
            cur = RawTypeRef(
                raw, tgt.base, ptrs, is_c, cur.nullable if cur.nullable is not None else tgt.nullable,
                cur.array_len if cur.array_len is not None else tgt.array_len, cur.fn_ptr or tgt.fn_ptr,
                cur.sal_dir, cur.sal_count, cur.ownership_attr, cur.is_promise or tgt.is_promise,
                cur.seq_elem or tgt.seq_elem, cur.in_nonnull_region or tgt.in_nonnull_region,
                cur.sal_bytes or tgt.sal_bytes,
            )
        return cur

    def _is_text(self, ref: RawTypeRef, direction: str) -> bool:
        return any(r.get("direction", direction) == direction and r.get("foreign") == ref.raw
                   for r in self.conv.rules_of("text"))

    def _is_int_len(self, p: RawParam) -> bool:
        lref = self._resolve_alias(p.type)
        return lref.pointers == 0 and self.conv.type_maps.get(lref.raw, {}).get("to", "") in self.int_types

    def _buf_elem(self, ref: RawTypeRef) -> str | None:
        mapped = self.conv.type_maps.get(ref.base, {}).get("to", "")
        if not mapped:
            return None
        return self._mp("rawByte") if mapped == self._mp("rawVoid") else mapped

    def _is_buf_pair(self, nxt: RawParam, ref: RawTypeRef) -> bool:
        if self._is_text(ref, "inp") or self._buf_elem(ref) is None or not self._is_int_len(nxt):
            return False
        if nxt.name and nxt.name.lower() in self._len_names:
            return True
        return any(
            ref.raw in {x.strip() for x in r.get("ptrTypes", "").split(",")}
            and nxt.type.raw in {x.strip() for x in r.get("lenTypes", "").split(",")}
            for r in self.conv.rules_of("buffer_unnamed")
        )

    def _status_rule(self, fn: RawFunc, ov: dict) -> dict[str, str]:
        if "status" in ov:
            st = ov["status"]
            return ({} if st == "none" else {
                "check": st, "ok": "0", "fail": "-1", "consumes": "f" if st == "nullErrno" else "t", "tier": "manifest",
            })
        if fn.name in self._infallible:
            return {}
        for r in self.conv.rules_of("status"):
            types = {t.strip() for t in r.get("types", "").split(",") if t.strip()}
            if "*" in types or fn.result.base in types or fn.result.raw in types:
                return {**r, "tier": "convention"}
        return {}

    def _ret_ownership(self, fn: RawFunc, h: HandleSpec, ov: dict) -> tuple[str, str]:
        if ov.get("result") in ("retained", "borrowed", "owned"):
            return ("retained" if ov["result"] in ("retained", "owned") else "borrowed"), "manifest"
        if fn.result.ownership_attr in ("retained", "not_retained"):
            return ("retained" if fn.result.ownership_attr == "retained" else "borrowed"), "decl"
        if h.ownership in ("unique", "borrowed"):
            return ("retained" if h.ownership == "unique" else "borrowed"), "convention"
        words = set(WORD_SPLIT.findall(fn.name))
        for r in self.conv.rules_of("ownership_name"):
            if r.get("target") and r["target"] != fn.kind:
                continue
            owned = {w for w in r.get("owned", "").split(",") if w}
            borrowed = {w for w in r.get("borrowed", "").split(",") if w}
            if r.get("match") == "prefix":
                hit = lambda ws: any(fn.name.startswith(w) and (len(fn.name) == len(w)
                                     or fn.name[len(w)] in (":", "_") or fn.name[len(w)].isupper()) for w in ws)
                if hit(owned):
                    return "retained", "convention"
                if hit(borrowed):
                    return "borrowed", "convention"
            elif words & owned:
                return "retained", "convention"
            elif words & borrowed:
                return "borrowed", "convention"
        return "borrowed", "convention"

    def _classify_out(self, pname: str, ref: RawTypeRef, tier: str, orig_idx: int) -> BoundParam | None:
        if ref.pointers < 1 or ref.is_const:
            return None
        inner = ref.base if ref.pointers == 1 else f"{ref.base} {'*' * (ref.pointers - 1)}"
        if (bh := self._match_handle(inner)) is not None:
            is_null = bool(ref.nullable is True)
            bt = self._mp("optType").format(inner=bh.name) if is_null else bh.name
            return BoundParam(pname, "out_handle", bt, self._mp("addrType").format(elem=bh.raw_type),
                              ref.raw, ref.raw, tier, is_null, handle=bh.name, elem_type=bh.raw_type,
                              orig_idx=orig_idx)
        if ref.pointers == 1 and ref.base in self.conv.type_maps:
            sc = self.conv.type_maps[ref.base]["to"]
            if sc != self._mp("rawVoid"):
                return BoundParam(pname, "out_scalar", sc, self._mp("addrType").format(elem=sc),
                                  ref.raw, ref.raw, tier, elem_type=sc, orig_idx=orig_idx)
        return None

    def _add_receiver(self, fn: RawFunc, sym_key: str, used: set[str], params: list[BoundParam]) -> None:
        if not fn.owner or fn.is_static:
            return
        if fn.kind == "objc_msg":
            raw_own, role = f"{fn.owner} *", "objc_self"
        elif fn.kind in ("jvm_fn", "idl_fn"):
            raw_own, role = (f"L{fn.owner};" if fn.kind == "jvm_fn" else fn.owner), "handle"
        else:
            return
        if (oh := self._match_handle(raw_own)) is None:
            raise self._err(f"cannot classify receiver '{fn.owner}' of '{sym_key}'")
        c_abi = (self.conv.first_token("objc_id") or oh.c_type) if role == "objc_self" else oh.raw_type
        params.append(BoundParam(safe_name("target", 0, used, self.reserved), role, oh.name, oh.raw_type,
                                 c_abi, raw_own, "decl", ownership="borrowed", handle=oh.name, orig_idx=-2))

    def classify_func(self, fn: RawFunc, sym_key: str) -> BoundFunc:
        if fn.variadic:
            raise self._err(f"variadic function '{sym_key}' cannot be bound directly")
        ov = self.overrides.get(sym_key) or self.overrides.get(fn.name) or {}
        if ov and (oerr := validate_override(sym_key, ov)) is not None:
            raise self._err(oerr)
        p_ov, raw_params = ov.get("parameters", {}), fn.params
        used, params, skip, seen_ov = set(), [], set(), set()
        self._add_receiver(fn, sym_key, used, params)
        sal_pairs, used_sal_lens = {}, set()
        by_name = {q.name: j for j, q in enumerate(raw_params) if q.name}
        for i, p in enumerate(raw_params):
            if p.type.sal_count:
                if p.type.sal_count not in by_name:
                    continue
                lidx = by_name[p.type.sal_count]
                if (lidx == i or lidx in used_sal_lens or raw_params[lidx].type.sal_count
                        or not self._is_int_len(raw_params[lidx])):
                    raise self._err(f"invalid SAL length parameter '{p.type.sal_count}' in '{sym_key}'")
                used_sal_lens.add(lidx)
                sal_pairs[i] = lidx
                skip.add(lidx)
        n, raw_void = len(raw_params), self._mp("rawVoid")
        for i, p in enumerate(raw_params):
            if i in skip:
                continue
            pname, ref = safe_name(p.name, i, used, self.reserved), self._resolve_alias(p.type)
            po = p_ov.get(p.name, p_ov.get(pname, ""))
            if p.name in p_ov:
                seen_ov.add(p.name)
            elif pname in p_ov:
                seen_ov.add(pname)
            if ref.fn_ptr is not None or (
                ref.base in self.unit.types and self.unit.types[ref.base].kind == "callable_sig"
            ):
                raise self._err(f"callback parameter '{p.name or pname}' of '{sym_key}' (type '{p.type.raw}') "
                                f"is not safely bindable without a trampoline")
            if ref.sal_count:
                elem = self._buf_elem(ref) if (i in sal_pairs and ref.pointers == 1 and not po) else None
                if elem is None or (ref.sal_bytes and elem not in self.byte_types):
                    raise self._err(f"SAL buffer parameter '{p.name or pname}' of '{sym_key}' (type '{p.type.raw}') "
                                    f"is not safely bindable")
                params.append(BoundParam(pname, "buffer", self._mp("rangeType").format(elem=elem),
                                         self._mp("addrType").format(elem=elem), ref.raw, ref.raw, "decl",
                                         elem_type=elem, paired_idx=sal_pairs[i], orig_idx=i))
                continue
            if po in ("text", "nullable_text"):
                if ref.pointers != 1:
                    raise self._err(f"text override on non-pointer '{p.name or pname}' of '{sym_key}'")
                tt = self._mp("textType")
                is_null = (po == "nullable_text") or bool(ref.nullable is True)
                bt = self._mp("optType").format(inner=tt) if is_null else tt
                params.append(BoundParam(pname, "text", bt, self._mp("rawPtr"), ref.raw, ref.raw,
                                         "manifest", is_null, orig_idx=i))
                continue
            if po == "out":
                if (bp := self._classify_out(pname, ref, "manifest", i)) is None:
                    raise self._err(f"out override on incompatible '{p.name or pname}' of '{sym_key}'")
                params.append(bp)
                continue
            if ref.seq_elem:
                et = self.conv.type_maps.get(ref.seq_elem, {}).get("to", "")
                if not et and (sh := self._match_handle(ref.seq_elem)):
                    et = sh.name
                if et and et != raw_void:
                    bt = self._mp("rangeType").format(elem=et)
                    if ref.nullable is True or p.optional:
                        bt = self._mp("optType").format(inner=bt)
                    params.append(BoundParam(pname, "scalar", bt, bt, ref.raw, ref.raw, "decl",
                                             bool(ref.nullable or p.optional), elem_type=et, orig_idx=i))
                    continue
            if (ref.pointers == 0 and ref.array_len is not None and ref.array_len > 0 and not ref.is_const
                    and ref.base in self.conv.type_maps and self.conv.type_maps[ref.base]["to"] != raw_void and (
                        po == "out_array" or any(r.get("elem") == ref.base and int(r.get("count", "0")) == ref.array_len
                                                 for r in self.conv.rules_of("out_array")))):
                elem = self.conv.type_maps[ref.base]["to"]
                params.append(BoundParam(pname, "out_array", elem, self._mp("addrType").format(elem=elem),
                                         f"{ref.base} *", ref.raw, "manifest" if po else "convention",
                                         elem_type=elem, count=ref.array_len, orig_idx=i))
                continue
            if po == "out_array":
                raise self._err(f"out_array override on incompatible '{p.name or pname}' of '{sym_key}'")
            if (ref.pointers == 1 and not po and i + 1 < n and (i + 1) not in skip
                    and self._is_buf_pair(raw_params[i + 1], ref)):
                elem = self._buf_elem(ref)
                skip.add(i + 1)
                params.append(BoundParam(pname, "buffer", self._mp("rangeType").format(elem=elem),
                                         self._mp("addrType").format(elem=elem), ref.raw, ref.raw, "convention",
                                         elem_type=elem, paired_idx=i + 1, orig_idx=i))
                continue
            if ref.pointers == 0 and ref.raw in self.conv.type_maps:
                tm = self.conv.type_maps[ref.raw]
                if tm["to"] == raw_void or (po and po != "nullable"):
                    raise self._err(f"invalid scalar parameter '{p.name or pname}' of '{sym_key}'")
                is_null = bool(ref.nullable is True or p.optional or po == "nullable")
                if is_null and fn.kind in ("c_fn", "objc_msg"):
                    raise self._err(f"scalar parameter '{p.name or pname}' of '{sym_key}' cannot be nullable")
                bt = self._mp("optType").format(inner=tm["to"]) if is_null else tm["to"]
                raw_t = bt if fn.kind in ("jvm_fn", "idl_fn") else tm["to"]
                params.append(BoundParam(pname, "scalar", bt, raw_t, ref.raw, ref.raw,
                                         "manifest" if po else "convention", is_null,
                                         check=tm.get("check", ""), orig_idx=i))
                continue
            if (h := self._match_handle(ref.raw)) is not None:
                own = ("consumed" if po in ("consumed", "nullable_consumed") else "borrowed" if po == "borrowed"
                       else ("consumed" if ref.ownership_attr == "consumed" else "borrowed"))
                if own == "consumed" and not (h.ownership == "unique" or (h.ownership == "rc" and h.retain)):
                    raise self._err(f"parameter '{p.name or pname}' of '{sym_key}' cannot consume handle '{h.name}'")
                tier = "manifest" if po else ("decl" if ref.ownership_attr else "convention")
                if po == "nonnull":
                    is_null = False
                elif po in ("nullable", "nullable_consumed"):
                    is_null = True
                elif ref.nullable is not None:
                    is_null = ref.nullable
                else:
                    is_null = bool(p.optional or (h.nullable and not ref.in_nonnull_region))
                bt = self._mp("optType").format(inner=h.name) if is_null else h.name
                c_abi = (h.c_type if fn.kind == "objc_msg"
                         else (h.raw_type if fn.kind in ("jvm_fn", "idl_fn") else ref.raw))
                params.append(BoundParam(pname, "handle", bt, h.raw_type, c_abi, ref.raw, tier,
                                         is_null, own, h.name, orig_idx=i))
                continue
            if not po and self._is_text(ref, "inp"):
                is_null, tt = bool(ref.nullable is True or p.optional), self._mp("textType")
                bt = self._mp("optType").format(inner=tt) if is_null else tt
                params.append(BoundParam(pname, "text", bt, self._mp("rawPtr"), ref.raw, ref.raw,
                                         "convention", is_null, orig_idx=i))
                continue
            if (not po and ref.pointers >= 1 and not ref.is_const
                    and (ref.sal_dir == "out" or p.name.lower() in self._out_names)):
                tier = "decl" if ref.sal_dir == "out" else "convention"
                if (bp := self._classify_out(pname, ref, tier, i)) is not None:
                    params.append(bp)
                    continue
            raise self._err(f"cannot classify parameter '{p.name or pname}' of '{sym_key}' (type '{p.type.raw}'): "
                            f"add a convention rule or override in btrc.toml")
        if extra := sorted(set(p_ov) - seen_ov):
            raise self._err(f"override for '{sym_key}' references unknown parameter '{extra[0]}'")
        return self._finish_func(fn, sym_key, params, ov)

    def _finish_func(self, fn: RawFunc, sym_key: str, params: list[BoundParam], ov: dict) -> BoundFunc:
        rref, status, raw_void = self._resolve_alias(fn.result), self._status_rule(fn, ov), self._mp("rawVoid")
        ret_role, ret_type, raw_res = "unit", raw_void, raw_void
        ret_null, ret_own, ret_h, ret_tier = False, "", "", "convention"
        if rref.seq_elem:
            et = self.conv.type_maps.get(rref.seq_elem, {}).get("to", "")
            if not et and (sh := self._match_handle(rref.seq_elem)):
                et = sh.name
            if not et or et == raw_void:
                raise self._err(f"unknown sequence element '{rref.seq_elem}' in '{sym_key}'")
            raw_res = self._mp("rangeType").format(elem=et)
            ret_role, ret_null = "scalar", bool(rref.nullable is True)
            ret_type = self._mp("optType").format(inner=raw_res) if ret_null else raw_res
            if fn.kind in ("jvm_fn", "idl_fn"):
                raw_res = ret_type
        elif rref.pointers == 0 and rref.raw in self.conv.type_maps:
            raw_res = self.conv.type_maps[rref.raw]["to"]
            ret_role = "unit" if raw_res == raw_void else "scalar"
            ret_null = bool(rref.nullable is True)
            if ret_null and (ret_role == "unit" or fn.kind in ("c_fn", "objc_msg")):
                raise self._err(f"result of '{sym_key}' cannot be nullable")
            ret_type = self._mp("optType").format(inner=raw_res) if ret_null else raw_res
            if ret_null and fn.kind in ("jvm_fn", "idl_fn"):
                raw_res = ret_type
        elif (h := self._match_handle(rref.raw)) is not None:
            ret_own, ret_tier = self._ret_ownership(fn, h, ov)
            is_ptr = h.raw_type == self._mp("rawPtr")
            nonnull_decl = rref.nullable is False or (rref.in_nonnull_region and rref.nullable is not True)
            ret_null = bool(rref.nullable is True or (
                is_ptr and not nonnull_decl and status.get("check") != "nullErrno"
            ))
            ret_role, ret_h, raw_res = "handle", h.name, h.raw_type
            ret_type = self._mp("optType").format(inner=h.name) if ret_null else h.name
        elif self._is_text(rref, "out"):
            ret_null = bool(rref.nullable is True or (rref.nullable is not False and not rref.in_nonnull_region))
            tt = self._mp("textType")
            ret_role, raw_res = "text", self._mp("rawPtr")
            ret_type = self._mp("optType").format(inner=tt) if ret_null else tt
        else:
            raise self._err(f"cannot classify result of '{sym_key}' (type '{fn.result.raw}')")
        chk = status.get("check", "")
        if (chk == "nullErrno" and raw_res != self._mp("rawPtr")) or (
            chk in INT_STATUS_CHECKS and raw_res not in self.int_types
        ):
            raise self._err(f"status check '{chk}' is incompatible with result '{raw_res}' of '{sym_key}'")
        outs = [p for p in params if p.role in ("out_scalar", "out_handle", "out_array")]
        if outs:
            consumes = bool(status) and status.get("consumes", "").startswith("t")
            has_prim = ret_role != "unit" and not consumes
            slots = (1 if has_prim else 0) + sum(o.count if o.role == "out_array" else 1 for o in outs)
            closes_ret = ((has_prim and ret_role == "handle" and self.handles[ret_h].closes)
                          or any(o.role == "out_handle" and self.handles[o.handle].closes for o in outs))
            if slots > 1 and closes_ret:
                raise self._err(f"multi-value result of '{sym_key}' contains '@closes' handle")
        clean_fn = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", fn.name)).strip("_") or "fn"
        owner_base = fn.owner.rsplit("/", 1)[-1] if fn.owner else ""
        short = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", owner_base)).strip("_") if owner_base else ""
        sname = safe_ident(f"{short}_{clean_fn}" if short else clean_fn, self.reserved)
        blocking = ov.get("blocking", "io" if fn.result.is_promise else "")
        thread = ov.get("thread", "" if blocking else fn.thread)
        return BoundFunc(
            fn.name, sym_key, fn.kind, fn.owner, fn.is_static, fn.jni_sig, raw_res, fn.result.raw,
            ret_role, ret_type, ret_null, ret_own, ret_h, ret_tier, status, params,
            thread, blocking, ov.get("availability", fn.availability), fn.header, sname,
        )

    def classify_const(self, c: RawConst, sym_key: str) -> BoundConst:
        safe = safe_ident(c.name, self.reserved)
        if c.type_hint == "int_lit":
            return BoundConst(safe, c.name, "scalar", self._mp("rawI64"), value=c.value)
        if c.type_hint == "cstr" or any(r.get("foreign") == c.type_hint for r in self.conv.rules_of("text")):
            return BoundConst(safe, c.name, "cstr", self._mp("textType"), value=c.value)
        if (h := self._match_handle(c.type_hint)) is not None:
            if h.release and not (h.ownership == "rc" and h.retain):
                raise self._err(f"global constant '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
            return BoundConst(safe, c.name, "handle", h.name, h.name, h.nullable, value=c.value)
        if c.type_hint in self.conv.type_maps and self.conv.type_maps[c.type_hint]["to"] != self._mp("rawVoid"):
            return BoundConst(safe, c.name, "scalar", self.conv.type_maps[c.type_hint]["to"], value=c.value)
        raise self._err(f"cannot classify constant '{sym_key}' (type '{c.type_hint}')")

    def classify_all(self, symbols: list[str], headers: list[tuple[str, bool]]) -> ClassifiedModule:
        funcs, consts, enums = [], [], []
        for sym in symbols:
            if sym in self.unit.functions:
                funcs.append(self.classify_func(self.unit.functions[sym], sym))
            elif sym in self.unit.consts:
                consts.append(self.classify_const(self.unit.consts[sym], sym))
            elif sym in self.unit.types and self.unit.types[sym].kind == "choice_set":
                td: RawType = self.unit.types[sym]
                if td.eval_failed:
                    raise self._err(f"choice type '{sym}' has unevaluable variant expr")
                under = self.conv.type_maps.get(td.underlying, {}).get("to", self._mp("rawI32"))
                used_vs: set[str] = set()
                safe_vs = [(safe_name(vn, idx, used_vs, self.reserved), vv) for idx, (vn, vv) in enumerate(td.variants)]
                enums.append((safe_ident(td.name, self.reserved), under, safe_vs))
            else:
                raise self._err(f"symbol '{sym}' not found in declared headers/sources")
        return ClassifiedModule(self.module, self.conv.name, self.conv.reader, headers,
                                self.handles, funcs, consts, enums)
