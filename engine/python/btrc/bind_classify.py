"""3-tier foreign declaration classifier: SDK declarations -> inherited convention -> package overrides.

Unclassifiable pointers, raw callbacks, variadic functions, unmatched/shared SAL counts, global
unique releasing handles, unresolved constants, and invalid enum expressions fail immediately with
`E0144` naming module, symbol, parameter, and raw type.
"""

from __future__ import annotations

import re

from .conventions import (BindingError, BoundConst, BoundFunc, BoundParam, ClassifiedModule, Convention,
                          HandleSpec, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit, Surface)

WRAPPER_LOCALS = frozenset({"raw_res", "res_out", "str_len", "str_buf", "str_out", "err_code", "raw_s", "raw_c",
                            "h_raw", "recv_obj", "cmd_sel", "e_prep"})
WORD_SPLIT = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z0-9]+")


def _pascal_handle(raw_base: str, strip: str) -> str:
    s = raw_base.strip().rstrip("*").strip()
    if s.startswith("L") and s.endswith(";"):
        s = s[1:-1].rsplit("/", 1)[-1].replace("$", "_")
    if strip and s.endswith(strip) and len(s) > len(strip):
        s = s[:-len(strip)]
    if s.endswith("_t") and len(s) > 2:
        s = s[:-2]
    if "_" in s:
        return "".join(p[:1].upper() + p[1:] for p in s.split("_") if p)
    return s[:1].upper() + s[1:] if s else "Handle"


class Classifier:
    """Classifies symbols of one `[[native.bindings]]` entry against `Convention` and overrides."""

    def __init__(self, module: str, conv: Convention, surface: Surface, unit: RawUnit,
                 reserved: frozenset[str], overrides: dict[str, dict],
                 byte_types: frozenset[str] = frozenset()):
        self.module, self.conv, self.surf, self.unit = module, conv, surface, unit
        self.reserved, self.overrides = reserved | WRAPPER_LOCALS, overrides
        self.byte_types = byte_types or frozenset({self._mp("rawByte")})
        self.handles: dict[str, HandleSpec] = {}
        self._rx_handles = [(re.compile(h["pattern"]), h) for h in conv.handles]
        self._infallible = self._rule_words("infallible", "symbols", False)
        self._out_names = self._rule_words("out_name", "names", True)
        self._len_names = self._rule_words("buffer_pair", "lenNames", True)

    def _rule_words(self, kind: str, key: str, lower: bool) -> set[str]:
        items = (s.strip() for r in self.conv.rules_of(kind) for s in r.get(key, "").split(",") if s.strip())
        return {s.lower() if lower else s for s in items}

    def _mp(self, part: str) -> str:
        return self.surf.part("module", part)

    def safe_ident(self, raw: str, fallback: str = "item") -> str:
        clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", raw)).strip("_")
        if clean and clean[0].isdigit():
            clean = f"v_{clean}"
        cand = clean if clean and clean.isidentifier() else fallback
        return f"{cand}_p" if cand in self.reserved else cand

    def safe_name(self, name: str, idx: int, used: set[str]) -> str:
        cand = self.safe_ident(name, f"arg{idx}")
        while cand in used:
            cand = f"{cand}_{idx}"
        used.add(cand)
        return cand

    def _has_handle(self, raw: str) -> bool:
        return any(rx.match(raw) for rx, _ in self._rx_handles)

    def _match_handle(self, raw: str) -> HandleSpec | None:
        for rx, spec in self._rx_handles:
            if rx.match(raw):
                hname = spec.get("name") or _pascal_handle(raw, spec.get("strip", ""))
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
            ptrs, is_c = cur.pointers + tgt.pointers, cur.is_const or tgt.is_const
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

    def _is_buf_pair(self, nxt: RawParam, ref: RawTypeRef) -> bool:
        if self._is_text(ref, "inp"):
            return False
        if nxt.name and nxt.name.lower() in self._len_names:
            return nxt.type.base in self.conv.type_maps
        return any(
            ref.raw in {x.strip() for x in r.get("ptrTypes", "").split(",")}
            and nxt.type.raw in {x.strip() for x in r.get("lenTypes", "").split(",")}
            for r in self.conv.rules_of("buffer_unnamed")
        )

    def _buf_elem(self, ref: RawTypeRef) -> str:
        mapped = self.conv.type_maps.get(ref.base, {}).get("to", "")
        return self._mp("rawByte") if not mapped or mapped == self._mp("rawVoid") else mapped

    def _status_rule(self, fn: RawFunc, ov: dict) -> dict[str, str]:
        if "status" in ov:
            st = ov["status"]
            return {} if st == "none" else {"check": st, "ok": "0", "fail": "-1", "consumes": "t", "tier": "manifest"}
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
        words = WORD_SPLIT.findall(fn.name)
        for r in self.conv.rules_of("ownership_name"):
            if r.get("target") and r["target"] != fn.kind:
                continue
            cand = {words[0]} if (r.get("match") == "prefix" and words) else set(words)
            if cand & {w for w in r.get("owned", "").split(",") if w}:
                return "retained", "convention"
            if cand & {w for w in r.get("borrowed", "").split(",") if w}:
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
            return BoundParam(pname, "out_scalar", sc, self._mp("addrType").format(elem=sc),
                              ref.raw, ref.raw, tier, elem_type=sc, orig_idx=orig_idx)
        return None

    def _add_receiver(self, fn: RawFunc, used: set[str], params: list[BoundParam]) -> None:
        if not fn.owner or fn.is_static:
            return
        if fn.kind == "objc_msg":
            if (oh := self._match_handle(f"{fn.owner} *")) is not None:
                params.append(BoundParam(self.safe_name("target", 0, used), "objc_self", oh.name, oh.raw_type,
                                         self.conv.first_token("objc_id") or oh.c_type, f"{fn.owner} *",
                                         "decl", ownership="borrowed", handle=oh.name, orig_idx=-2))
        elif fn.kind in ("jvm_fn", "idl_fn"):
            raw_own = f"L{fn.owner};" if fn.kind == "jvm_fn" else fn.owner
            if (oh := self._match_handle(raw_own)) is not None:
                params.append(BoundParam(self.safe_name("target", 0, used), "handle", oh.name, oh.raw_type,
                                         oh.raw_type, raw_own, "decl", ownership="borrowed",
                                         handle=oh.name, orig_idx=-2))

    def classify_func(self, fn: RawFunc, sym_key: str) -> BoundFunc:
        if fn.variadic:
            raise BindingError("E0144", f"{self.module}: variadic function '{sym_key}' cannot be bound directly")
        ov = self.overrides.get(sym_key) or self.overrides.get(fn.name) or {}
        p_ov, raw_params = ov.get("parameters", {}), fn.params
        used, params, skip = set(), [], set()
        self._add_receiver(fn, used, params)
        sal_pairs: dict[int, int] = {}
        used_sal_lens: set[int] = set()
        by_name = {q.name: j for j, q in enumerate(raw_params) if q.name}
        for i, p in enumerate(raw_params):
            if p.type.sal_count and p.type.sal_count in by_name:
                lidx = by_name[p.type.sal_count]
                if lidx in used_sal_lens:
                    raise BindingError("E0144", f"{self.module}: shared SAL length parameter '{p.type.sal_count}' "
                                                f"in '{sym_key}' is not safely bindable")
                used_sal_lens.add(lidx)
                sal_pairs[i] = lidx
                skip.add(lidx)
        n = len(raw_params)
        for i, p in enumerate(raw_params):
            if i in skip:
                continue
            pname, ref = self.safe_name(p.name, i, used), self._resolve_alias(p.type)
            po = p_ov.get(p.name, p_ov.get(pname, ""))
            if ref.fn_ptr is not None or (
                ref.base in self.unit.types and self.unit.types[ref.base].kind == "callable_sig"
            ):
                raise BindingError("E0144", f"{self.module}: callback parameter '{p.name or pname}' of '{sym_key}' "
                                            f"(type '{p.type.raw}') is not safely bindable without a trampoline")
            if po in ("text", "nullable_text"):
                tt = self._mp("textType")
                is_null = (po == "nullable_text") or bool(ref.nullable is True)
                bt = self._mp("optType").format(inner=tt) if is_null else tt
                params.append(BoundParam(pname, "text", bt, self._mp("rawPtr"), ref.raw, ref.raw,
                                         "manifest", is_null, orig_idx=i))
                continue
            if po == "out":
                if (bp := self._classify_out(pname, ref, "manifest", i)) is not None:
                    params.append(bp)
                    continue
            if ref.seq_elem:
                et = self.conv.type_maps.get(ref.seq_elem, {}).get("to", "")
                if not et and (sh := self._match_handle(ref.seq_elem)):
                    et = sh.name
                if et:
                    bt = self._mp("rangeType").format(elem=et)
                    if ref.nullable is True or p.optional:
                        bt = self._mp("optType").format(inner=bt)
                    params.append(BoundParam(pname, "scalar", bt, bt, ref.raw, ref.raw, "decl",
                                             bool(ref.nullable or p.optional), elem_type=et, orig_idx=i))
                    continue
            if ref.array_len and (po == "out_array" or any(
                r.get("elem") == ref.base and int(r.get("count", "0")) == ref.array_len
                for r in self.conv.rules_of("out_array")
            )):
                elem = self.conv.type_maps.get(ref.base, {}).get("to", self._mp("rawI32"))
                params.append(BoundParam(
                    pname, "out_array", elem, self._mp("addrType").format(elem=elem), f"{ref.base} *",
                    ref.raw, "manifest" if po else "convention", elem_type=elem, count=ref.array_len, orig_idx=i,
                ))
                continue
            if ref.pointers == 1 and (i in sal_pairs or (
                not ref.sal_count and i + 1 < n and (i + 1) not in skip and self._is_buf_pair(raw_params[i + 1], ref)
            )):
                elem = self._buf_elem(ref)
                if i in sal_pairs and ref.sal_bytes and elem not in self.byte_types:
                    raise BindingError("E0144", f"{self.module}: byte-counted SAL buffer '{p.name or pname}' of "
                                                f"'{sym_key}' uses multi-byte element '{elem}'")
                len_idx = sal_pairs.get(i, i + 1)
                skip.add(len_idx)
                params.append(BoundParam(
                    pname, "buffer", self._mp("rangeType").format(elem=elem),
                    self._mp("addrType").format(elem=elem), ref.raw, ref.raw,
                    "decl" if i in sal_pairs else "convention", elem_type=elem, paired_idx=len_idx, orig_idx=i,
                ))
                continue
            if ref.pointers == 0 and ref.raw in self.conv.type_maps:
                tm = self.conv.type_maps[ref.raw]
                is_null = bool(ref.nullable is True or p.optional or po == "nullable")
                if is_null and fn.kind in ("c_fn", "objc_msg"):
                    raise BindingError("E0144", f"{self.module}: scalar parameter '{p.name or pname}' of '{sym_key}' "
                                                f"cannot be nullable")
                bt = self._mp("optType").format(inner=tm["to"]) if is_null else tm["to"]
                raw_t = bt if fn.kind in ("jvm_fn", "idl_fn") else tm["to"]
                params.append(BoundParam(pname, "scalar", bt, raw_t, ref.raw, ref.raw,
                                         "manifest" if po else "convention", is_null,
                                         check=tm.get("check", ""), orig_idx=i))
                continue
            if (h := self._match_handle(ref.raw)) is not None:
                own = ("consumed" if po in ("consumed", "nullable_consumed") else "borrowed" if po == "borrowed"
                       else ("consumed" if ref.ownership_attr == "consumed" else "borrowed"))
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
            if self._is_text(ref, "inp"):
                is_null = bool(ref.nullable is True or p.optional)
                tt = self._mp("textType")
                bt = self._mp("optType").format(inner=tt) if is_null else tt
                params.append(BoundParam(pname, "text", bt, self._mp("rawPtr"), ref.raw, ref.raw,
                                         "convention", is_null, orig_idx=i))
                continue
            if (ref.pointers >= 1 and not ref.is_const and not ref.sal_count
                    and (ref.sal_dir == "out" or p.name.lower() in self._out_names)):
                tier = "decl" if ref.sal_dir == "out" else "convention"
                if (bp := self._classify_out(pname, ref, tier, i)) is not None:
                    params.append(bp)
                    continue
            raise BindingError(
                "E0144", f"{self.module}: cannot classify parameter '{p.name or pname}' of '{sym_key}' "
                         f"(type '{p.type.raw}'): add a convention rule or override in btrc.toml"
            )
        return self._finish_func(fn, sym_key, params, ov)

    def _finish_func(self, fn: RawFunc, sym_key: str, params: list[BoundParam], ov: dict) -> BoundFunc:
        rref, status = self._resolve_alias(fn.result), self._status_rule(fn, ov)
        ret_role, ret_type, raw_res = "unit", self._mp("rawVoid"), self._mp("rawVoid")
        ret_null, ret_own, ret_h, ret_tier = False, "", "", "convention"
        if rref.seq_elem:
            et = self.conv.type_maps.get(rref.seq_elem, {}).get("to", "")
            if not et and (sh := self._match_handle(rref.seq_elem)):
                et = sh.name
            if not et:
                raise BindingError("E0144", f"{self.module}: unknown sequence element '{rref.seq_elem}' in '{sym_key}'")
            raw_res = self._mp("rangeType").format(elem=et)
            ret_role, ret_null = "scalar", bool(rref.nullable is True)
            ret_type = self._mp("optType").format(inner=raw_res) if ret_null else raw_res
            if fn.kind in ("jvm_fn", "idl_fn"):
                raw_res = ret_type
        elif rref.pointers == 0 and rref.raw in self.conv.type_maps:
            raw_res = self.conv.type_maps[rref.raw]["to"]
            ret_role = "unit" if raw_res == self._mp("rawVoid") else "scalar"
            ret_null = bool(rref.nullable is True)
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
            raise BindingError(
                "E0144", f"{self.module}: cannot classify result of '{sym_key}' "
                         f"(type '{fn.result.raw}'): add a convention rule or override in btrc.toml"
            )
        clean_fn = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", fn.name)).strip("_") or "fn"
        if fn.owner:
            short = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]+", "_", fn.owner.rsplit("/", 1)[-1])).strip("_")
            sname = self.safe_ident(f"{short}_{clean_fn}")
        else:
            sname = self.safe_ident(clean_fn)
        blocking = ov.get("blocking", "io" if fn.result.is_promise else "")
        thread = ov.get("thread", "" if blocking else fn.thread)
        return BoundFunc(
            fn.name, sym_key, fn.kind, fn.owner, fn.is_static, fn.jni_sig, raw_res, fn.result.raw,
            ret_role, ret_type, ret_null, ret_own, ret_h, ret_tier, status, params,
            thread, blocking, ov.get("availability", fn.availability), fn.header, sname,
        )

    def classify_const(self, c: RawConst, sym_key: str) -> BoundConst:
        safe = self.safe_ident(c.name)
        if c.type_hint == "int_lit":
            return BoundConst(safe, c.name, "scalar", self._mp("rawI64"), value=c.value)
        if c.type_hint == "cstr":
            return BoundConst(safe, c.name, "cstr", self._mp("textType"), value=c.value)
        if any(r.get("foreign") == c.type_hint for r in self.conv.rules_of("text")):
            return BoundConst(safe, c.name, "cstr", self._mp("textType"), value=c.value)
        if (h := self._match_handle(c.type_hint)) is not None:
            if h.ownership == "unique" and h.release:
                raise BindingError("E0144", f"{self.module}: global constant '{sym_key}' cannot wrap owning handle "
                                            f"'{h.name}' with release '{h.release}'")
            return BoundConst(safe, c.name, "handle", h.name, h.name, h.nullable, value=c.value)
        if c.type_hint in self.conv.type_maps:
            return BoundConst(safe, c.name, "scalar", self.conv.type_maps[c.type_hint]["to"], value=c.value)
        raise BindingError("E0144", f"{self.module}: cannot classify constant '{sym_key}' (type '{c.type_hint}')")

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
                    raise BindingError("E0144", f"{self.module}: choice type '{sym}' has unevaluable variant expr")
                under = self.conv.type_maps.get(td.underlying, {}).get("to", self._mp("rawI32"))
                used_vs: set[str] = set()
                safe_vs = [(self.safe_name(vn, idx, used_vs), vv) for idx, (vn, vv) in enumerate(td.variants)]
                enums.append((self.safe_ident(td.name), under, safe_vs))
            else:
                raise BindingError("E0144", f"{self.module}: symbol '{sym}' not found in declared headers/sources")
        return ClassifiedModule(self.module, self.conv.name, self.conv.reader, headers,
                                self.handles, funcs, consts, enums)
