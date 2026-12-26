"""3-tier foreign declaration classifier: SDK declarations -> inherited convention -> package overrides.

Unclassifiable pointers, fixed-size arrays, raw callbacks, variadic functions, unmatched/shared SAL
counts, global releasing handles, mismatched/unused overrides, and invalid enums fail with `E0144`.
"""

import re
from dataclasses import replace

from . import (bind_com as bcom, bind_handles as bhand, bind_memory as bmem, bind_shared as bshare, bind_rules as br,
               bind_load, bind_values as bv, bind_waits)
from .bind_const import classify_const
from .bind_headers import types_of
from .bind_shared import check_bind, whole
from .bind_rules import pascal_handle
from .conventions import (NULL_CHECKS, BindingError, BoundFunc, BoundParam, ClassifiedModule, Convention,
                          HandleSpec, RawFunc, RawParam, RawTypeRef, RawUnit, Surface)

WRAPPER_LOCALS = frozenset({"raw_res", "res_out", "str_len", "str_buf", "str_out", "str_out_len", "str_out_buf",
                            "str_out_tmp", "err_code", "raw_s", "raw_c", "recv_obj", "cmd_sel", "e_prep"})


class Classifier:
    """Classifies symbols of one `[[native.bindings]]` entry against `Convention` and overrides."""

    def __init__(self, module: str, conv: Convention, surface: Surface, unit: RawUnit,
                 overrides: dict[str, dict], callbacks: list[dict] = (), facts=None, thread: str = ""):
        self.module, self.conv, self.surf, self.unit = module, conv, surface, unit
        self.reserved, self.overrides, self.handles = surface.names | WRAPPER_LOCALS, overrides, {}
        self.callbacks, self.used_views, self.facts, self.thread = callbacks, set(), facts, thread
        self._rx_handles = [(re.compile(h["pattern"]), h) for h in conv.handles]
        self._infallible = self._rule_words("infallible", "symbols", False)
        self._waits = bind_waits.waiting(conv, surface.part("host", "blockingKinds"))
        self._out_names = self._rule_words("out_name", "names", True)
        self._len_names = self._rule_words("buffer_pair", "lenNames", True)
        self._len_types = self._rule_words("buffer_unnamed", "lenTypes", False)
        self._used_ov, self.used_fns = set(), set()

    def _mp(self, part: str) -> str:
        return self.surf.part("module", part)

    def _opt(self, inner: str, is_null: bool) -> str:
        return self._mp("optType").format(inner=inner) if is_null else inner

    def _c_abi(self, ref: RawTypeRef) -> str:
        return br.format_c_abi(ref.raw, ref.c_tag, self.conv.first_token("const_tok"))

    def _has_handle(self, raw: str, inc: bool = True, c_tag: str = "") -> bool:
        return any((inc or not rule.get("catchAll", "").startswith("t")) and self._handle_hit(rx, rule, raw, c_tag)
                   for rx, rule in self._rx_handles)

    def has_handle(self, ref: RawTypeRef) -> bool:
        return self._has_handle(ref.raw, c_tag=ref.c_tag)

    def _resolve_alias(self, ref: RawTypeRef) -> RawTypeRef:
        return br.resolve_alias(ref, self.unit, self.conv, lambda r, ct="": self._has_handle(r, False, ct), self.surf)

    def _has_rule(self, kind: str, ref: RawTypeRef, direction: str) -> bool:
        return not ref.c_tag and any(
            r.get("direction", direction) == direction and r.get("foreign") == ref.raw
            for r in self.conv.rules_of(kind))

    def _by_rule(self, ref: RawTypeRef, direction: str, is_text: bool = False) -> tuple[str, str] | None:
        """The role and the btrc type of a text or an array of bytes, as the conventions or the manifest say it is."""
        if is_text or self._has_rule("text", ref, direction):
            return "text", self._mp("textType")
        bytes = self._mp("rangeRead" if direction == "inp" else "rangeType").format(elem=self._mp("rawByte"))
        return ("jni_bytes", bytes) if self._has_rule("jni_bytes", ref, direction) else None

    def _rule_words(self, kind: str, key: str, lower: bool) -> set[str]:
        return {t.lower() if lower else t for r in self.conv.rules_of(kind) for t in bshare.listed(r, key)}

    def _alloc_top_name(self, raw: str, fallback: str = "fn", reserve_raw: bool = False) -> str:
        cand, suf = (base := br.safe_ident(raw, self.reserved, fallback)), 1
        while cand in self.used_fns or (reserve_raw and f"raw_{cand}" in self.used_fns):
            cand, suf = f"{base}_{suf}", suf + 1
        self.used_fns.update((cand, f"raw_{cand}") if reserve_raw else (cand,))
        return cand

    def stands_for(self, name: str, ref: RawTypeRef) -> bool:
        return bcom.stands_for(self, name, ref)

    def _seq_elem_type(self, raw_elem: str) -> str:
        res = None if raw_elem.endswith("?") else self._resolve_alias(RawTypeRef(raw_elem, raw_elem))
        if res is None or res.seq_elem or res.is_promise or res.nullable is True or res.fn_ptr is not None:
            return ""
        return self.conv.type_maps.get(res.raw, {}).get("to", "") or (
            sh.name if (sh := self._match_handle(res.raw)) else "")

    def _range(self, elem: str, ref: RawTypeRef) -> str:
        """The range that a pointer is given as: a read-only one if C only reads there."""
        return self._mp("rangeRead" if ref.is_const else "rangeType").format(elem=elem)

    def _addr(self, elem: str) -> str:
        return self._mp("addrType").format(elem=elem)

    def _handle_param(self, pname: str, ref: RawTypeRef, h: HandleSpec, is_null: bool, own: str = "borrowed",
                      out: bool = False) -> BoundParam:
        """A handle that a function is given, or with `out` the place where it leaves one."""
        role, raw, elem = ("out_handle", self._addr(h.raw_type), h.raw_type) if out else ("handle", h.raw_type, "")
        return BoundParam(pname, role, self._opt(h.name, is_null), raw, self._c_abi(ref), is_null, own, h.name,
                          elem_type=elem)

    def _with_length(self, made: BoundParam, at: int, length: RawParam) -> BoundParam:
        """A parameter whose length C gets as another one."""
        return replace(made, paired_idx=at, len_type=self._int_len_type(length), len_c_type=self._c_abi(length.type))

    def _buf_param(self, pname: str, ref: RawTypeRef, elem: str, lidx: int, len_p: RawParam) -> BoundParam:
        return self._with_length(BoundParam(pname, "buffer", self._range(elem, ref), self._addr(elem), self._c_abi(ref),
                                            elem_type=elem, check=self._buf_elem_check(ref)), lidx, len_p)

    def _handle_hit(self, rx: re.Pattern, rule: dict[str, str], raw: str, c_tag: str) -> bool:
        return bool(rx.match(raw)) and bhand.spec_ok(rule, raw, c_tag, self.conv, self.unit, self.surf)

    def _match_handle(self, raw: str, c_tag: str = "") -> HandleSpec | None:
        for rx, spec in self._rx_handles:
            if self._handle_hit(rx, spec, raw, c_tag):
                hname = spec.get("name") or pascal_handle(raw, spec.get("strip", ""))
                check_bind(not (hname.isascii() and hname.isidentifier()) or hname in self.reserved,
                           f"handle name '{hname}' (for '{raw}') conflicts with reserved or prelude type")
                h = bhand.make_handle_spec(hname, spec, raw, c_tag, self.conv, self.unit, self.surf, self.used_views)
                known = self.handles.setdefault(hname, h)
                check_bind(known.sig != h.sig, f"handle '{hname}' collides for '{known.sig[0]}' and '{raw}'")
                if h.element:
                    self._match_handle(raw[1:])
                return replace(known, out_retain=h.out_retain)
        return None

    def _int_len_type(self, p: RawParam) -> str:
        lref = self._resolve_alias(p.type)
        bt = ("" if lref.c_tag or lref.pointers != 0 or lref.array_len is not None or lref.sal_count
              else self.conv.type_maps.get(lref.raw, {}).get("to", ""))
        return bt if bt in self.surf.ranges else ""

    def _buf_elem(self, ref: RawTypeRef) -> str | None:
        if not (mapped := "" if ref.c_tag else self.conv.element_type(ref.base)):
            es = br.enum_scalar(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag), self.conv, self.unit)
            mapped = es if es in self.surf.ranges else ""
        return None if not mapped else (self._mp("rawByte") if mapped == self._mp("rawVoid") else mapped)

    def _buf_elem_check(self, ref: RawTypeRef) -> str:
        tm = {} if ref.c_tag else self.conv.type_maps.get(ref.base, {})
        if tm and not tm.get("value") and tm.get("to"):
            return ""
        return f"choice_elem:{self._c_abi(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag))}"

    def _paired_length(self, nxt: RawParam, ref: RawTypeRef) -> bool:
        return bool(nxt.name and nxt.name.lower() in self._len_names) or any(
            ref.raw in bshare.listed(r, "ptrTypes") and nxt.type.raw in bshare.listed(r, "lenTypes")
            for r in self.conv.rules_of("buffer_unnamed"))

    def classify_func(self, fn: RawFunc, sym_key: str, name: str = "", given: dict[str, str] | None = None,
                      call: dict | None = None) -> BoundFunc:
        ov = self.overrides.get(ov_key := next((each for each in (name, sym_key, fn.name) if each in self.overrides),
                                               ""), {})
        if ov_key:
            self._used_ov.add(ov_key)
        check_bind(fn.variadic != ("variadic" in ov) or ("variadic" in ov and fn.kind != "c_fn"),
                   f"variadic function '{sym_key}' cannot be bound directly" if fn.variadic
                   else f"variadic override on incompatible function '{sym_key}'")
        if not ov.get("newer"):
            bind_load.refuse(self.conv, sym_key, fn.availability,
                             ". Is it asked for first? Then [native.bindings.overrides] of this module needs "
                             f'"{sym_key}" = {{ newer = true }}')
        p_ov = {**ov.get("parameters", {}), **(given or {})}
        if self.facts is not None:
            p_ov |= self.facts.of_params(fn, p_ov, self)
        raw_params = [*fn.params, *(RawParam(f"varg{at}", each) for at, each in enumerate(
            types_of(ov["variadic"], self.conv)))] if fn.variadic else fn.params
        taken, params, skip, seen_ov, sal_pairs = set(self.reserved), [], set(), set(), {}
        bv.add_receiver(self, fn, sym_key, taken, params)
        pnames = [br.safe_param_name(q.name, j, taken) for j, q in enumerate(raw_params)]
        by_name = {**{f"arg{j}": j for j in range(len(raw_params))},
                   **{pnames[j]: j for j in range(len(raw_params))},
                   **{q.name: j for j, q in enumerate(raw_params) if q.name}}
        left_out = {by_name.get(k) for k, v in p_ov.items() if v == self.surf.part("host", "leftOut")
                    or v.startswith("constant:")}
        for i, p in enumerate(raw_params):
            if p.type.sal_count and p.type.sal_count in by_name and i not in left_out:
                lidx = by_name[p.type.sal_count]
                check_bind(lidx == i or lidx in skip or not self._int_len_type(raw_params[lidx]),
                           f"invalid SAL length parameter '{p.type.sal_count}' in '{sym_key}'")
                skip.add(lidx)
                sal_pairs[i] = lidx
        ov_buf_pairs = bmem.prepass_buf_pairs(self, raw_params, pnames, by_name, p_ov, skip, sym_key)
        n, raw_void = len(raw_params), self._mp("rawVoid")

        def bound(i: int, p: RawParam) -> BoundParam:
            pname, ref = pnames[i], self._resolve_alias(br.argument_type(p.type, self.unit, self._has_handle))
            if okey := next((k for k in (p.name, pname, f"arg{i}") if k in p_ov), ""):
                seen_ov.add(okey)
            po = p_ov.get(okey, "")
            if i in left_out:
                return bv.classify_left_out(self, fn, p, ref, pname, sym_key, i, po.partition(":")[2])
            nxt = raw_params[i + 1] if i + 1 < n and (i + 1) not in skip else None
            if po.startswith("callback_fn:"):
                return bcom.classify_callback_fn(self, pname, p, ref, call, po[12:], sym_key)
            if ref.is_promise or br.is_callback_ref(ref, self.unit):
                k = "Promise" if ref.is_promise else "callback"
                raise BindingError(f"{k} parameter '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
            if ref.array_len is not None:
                return bv.classify_array_param(self, pname, ref, p, po, sym_key, raw_void)
            check_bind(po in ("out_array", "in_array"),
                       f"{po} override on non-array '{p.name or pname}' of '{sym_key}'")
            if (xp := bv.classify_xplat_param(self, pname, ref, p, po, sym_key, i, raw_void,
                                              ov_buf_pairs, raw_params)) is not None:
                return xp
            if ref.sal_count:
                elem = self._buf_elem(ref) if (i in sal_pairs and ref.pointers == 1 and not po) else None
                check_bind(elem is None or (ref.sal_bytes and elem not in self.surf.bytes),
                           f"SAL buffer '{p.name or pname}' of '{sym_key}' ({p.type.raw}) not bindable")
                return self._buf_param(pname, ref, elem, sal_pairs[i], raw_params[sal_pairs[i]])
            if (tp := bv.classify_text_like(self, pname, ref, p, po, sym_key)) is not None:
                return tp
            if po == "out":
                check_bind((bp := bv.classify_out(self, pname, ref, p, sym_key, nxt, po)) is None,
                           f"out override on incompatible '{p.name or pname}' of '{sym_key}'")
                return bp
            if ref.seq_elem:
                check_bind(po and po != "nullable",
                           f"incompatible override '{po}' on sequence '{p.name or pname}' of '{sym_key}'")
                if (et := self._seq_elem_type(ref.seq_elem)) and et != raw_void:
                    is_null = bool(ref.nullable is True or p.optional or po == "nullable")
                    bt = self._opt(self._mp("rangeType").format(elem=et), is_null)
                    return BoundParam(pname, "scalar", bt, bt, ref.raw, is_null, elem_type=et)
            if (nxt is not None and ref.pointers == 1 and not po and ref.sal_dir != "out"
                    and not self._has_rule("text", ref, "inp") and (elem := self._buf_elem(ref)) is not None
                    and self._int_len_type(nxt) and self._paired_length(nxt, ref)):
                skip.add(i + 1)
                return self._buf_param(pname, ref, elem, i + 1, nxt)
            if (vp := bv.classify_value_param(self, ref, pname, p, po, sym_key, fn.kind, raw_void, nxt)) is not None:
                return vp
            if not po and (known := self._by_rule(ref, "inp")):
                is_null = bool(ref.nullable is True or p.optional)
                return BoundParam(pname, known[0], self._opt(known[1], is_null), self._mp("rawPtr"), ref.raw, is_null)
            if (not po and ref.sal_dir == "out"
                    and (bp := bv.classify_out(self, pname, ref, p, sym_key, nxt))):
                return bp
            if (h := self._match_handle(ref.raw, ref.c_tag)) is not None:
                check_bind(po not in ("", "consumed", "nullable_consumed", "borrowed", "nonnull", "nullable"),
                           f"incompatible override '{po}' on handle '{p.name or pname}' of '{sym_key}'")
                own = ("consumed" if h.release == fn.name or po in ("consumed", "nullable_consumed")
                       or (ref.ownership_attr == "consumed" and po != "borrowed") else "borrowed")
                check_bind(own == "consumed" and (po == "borrowed" or not (
                           h.ownership == "unique" or (h.ownership == "rc" and h.retain))),
                           f"parameter '{p.name or pname}' of '{sym_key}' cannot "
                           f"{'borrow' if po == 'borrowed' else 'consume'} handle '{h.name}'")
                is_null = (False if po == "nonnull" else True if po in ("nullable", "nullable_consumed")
                           else (ref.nullable if ref.nullable is not None
                                 else bool(p.optional or (h.nullable and not ref.in_nonnull_region))))
                c_abi = (h.c_type if fn.kind == "objc_msg"
                         else (h.raw_type if fn.kind in ("jvm_fn", "idl_fn") else (h.abi_type or self._c_abi(ref))))
                return BoundParam(pname, "handle", self._opt(h.name, is_null), h.raw_type, c_abi, is_null, own, h.name)
            inside = None if po or ref.pointers else self._match_handle(f"{ref.raw} *", ref.c_tag)
            if inside is not None and inside.ownership == "allocated":  # the C compiler passes the structure itself
                return replace(self._handle_param(pname, ref, inside, False), check="inside")
            if (not po and not ref.sal_dir and p.name.lower() in self._out_names
                    and (bp := bv.classify_out(self, pname, ref, p, sym_key, nxt))):
                return bp
            raise BindingError(f"cannot classify parameter '{p.name or pname}' of '{sym_key}': "
                            f"its type '{p.type.raw}' is not bindable")

        params += [replace(bound(i, p), orig_idx=i) for i, p in enumerate(raw_params) if i not in skip]
        for made in params:  # C takes a transparent union as a union, unless the handle's class names another type
            own = made.handle in self.handles and self.handles[made.handle].abi_type
            c = raw_params[made.orig_idx].type if made.orig_idx >= 0 and not (made.check or own) else None
            if c and not c.pointers and br.is_ptr_union_val(c.base, c.c_tag, self.unit):
                made.c_type, made.check = self._c_abi(c), "in_union"
        if extra := sorted(set(p_ov) - seen_ov):
            raise BindingError(f"override for '{sym_key}' references unknown parameter '{extra[0]}'")
        length = ov.get("length", "")
        length = pnames[by_name[length]] if length in by_name else length
        return self._finish_func(fn, sym_key, params, ov, name, length)

    def _finish_func(self, fn: RawFunc, sym_key: str, params: list[BoundParam], ov: dict, name: str,
                     length: str) -> BoundFunc:
        rref, raw_void = self._resolve_alias(fn.result), self._mp("rawVoid")
        status = br.status_rule(fn, ov, self.conv, self._infallible)
        check_bind(br.is_callback_ref(rref, self.unit),
                   f"callback result of '{sym_key}' (type '{fn.result.raw}') is not bindable")
        ret_role, ret_type, raw_res, ret_null, ret_own, ret_h = "unit", raw_void, raw_void, False, "", ""
        no_null_chk = status.get("check") in (*NULL_CHECKS, "invalidWin", "invalidErrno")
        ov_res, named, rtm = ov.get("result", ""), False, bv.type_map_for(self.conv, rref)
        if ov_res.startswith("view:") or ov_res in ("copy", "str_array"):
            ret_role, ret_h, raw_res, ret_type = bv.classify_memory_result(self, ov_res, rref, sym_key)
            named = True
        elif rref.seq_elem:
            check_bind(not (et := self._seq_elem_type(rref.seq_elem)) or et == raw_void,
                       f"unknown sequence element '{rref.seq_elem}' in '{sym_key}'")
            raw_res, ret_role, ret_null = self._mp("rangeType").format(elem=et), "scalar", bool(rref.nullable is True)
            ret_type = self._opt(raw_res, ret_null)
            raw_res = ret_type if fn.kind in ("jvm_fn", "idl_fn") else raw_res
        elif rtm or (rref.pointers == 0 and (res_es := br.enum_scalar(rref, self.conv, self.unit))
                     and res_es in self.surf.ranges):
            raw_res = rtm["to"] if rtm else res_es
            ret_role, ret_null = ("unit" if raw_res == raw_void else "scalar"), bool(rref.nullable is True)
            check_bind(ret_null and (ret_role == "unit" or fn.kind in ("c_fn", "objc_msg")),
                       f"result of '{sym_key}' cannot be nullable")
            ret_type = self._opt(raw_res, ret_null)
            raw_res = ret_type if (ret_null and fn.kind in ("jvm_fn", "idl_fn")) else raw_res
        elif known := self._by_rule(rref, "out", ov_res == "text" and rref.pointers == 1
                                    and self._buf_elem(rref) in self.surf.bytes):
            ret_null = not no_null_chk and rref.can_be_null
            ret_role, raw_res, ret_type = known[0], self._mp("rawPtr"), self._opt(known[1], ret_null)
        elif (h := bv.named_handle(self, ov_res, rref, sym_key) or self._match_handle(rref.raw, rref.c_tag)):
            check_bind(h.ownership == "allocated" or (self.conv.reader == "c" and rref.pointers == 0
                       and br.is_ptr_union_val(rref.base, rref.c_tag, self.unit)),
                       f"structure or union result of '{sym_key}' (type '{fn.result.raw}') is not bindable")
            ret_own, named = br.ret_ownership(fn, h, ov, self.conv), ov_res not in ("", "text")
            check_bind(ret_own == "borrowed" and h.release and not (h.ownership == "rc" and h.retain or h.closer),
                       f"borrowed result '{sym_key}' cannot wrap releasing handle '{h.name}' without retain")
            ret_null = not no_null_chk and (
                rref.nullable is True or h.raw_type == self._mp("rawPtr") and rref.can_be_null)
            if "handle:" in ov_res:
                ret_null = ov_res.startswith("nullable_") and status.get("check") not in NULL_CHECKS
            ret_null = ret_null or bool(ov.get("realtime"))  # it can't throw where the system breaks its word
            ret_role, ret_h, raw_res, ret_type = "handle", h.name, h.raw_type, self._opt(h.name, ret_null)
        else:
            raise BindingError(f"cannot classify result of '{sym_key}' (type '{fn.result.raw}')")
        check_bind(ov_res and not named and {ov_res, ret_role} != {"text"},
                   f"result override '{ov_res}' is incompatible with '{sym_key}'")
        if br.check_status_compat(chk := status.get("check", ""), fn.kind, ret_role, raw_res, self.surf):
            raise BindingError(f"status check '{chk}' is incompatible with result '{raw_res}' of '{sym_key}'")
        outs = [p for p in params if p.role in br.OUT_ROLES]
        back = bshare.given_back(ret_role, ret_type, ret_h, status, outs)
        check_bind(len(back) > 1 and any(role.endswith("handle") and self.handles[h].closes for role, _, h in back),
                   f"multi-value result of '{sym_key}' contains '@closes' handle")
        fn_disp = f"{fn.owner.rsplit('/', 1)[-1]}_" * bool(fn.owner) + ("new" if fn.name == "<init>" else fn.name)
        sname = self._alloc_top_name(name or fn_disp, "fn", True)
        c_res = ((self.handles[ret_h].abi_type if ret_role == "handle" else "")
                 or (rtm["foreign"] if (rtm and rtm.get("value")) else self._c_abi(rref)))
        promised = self.surf.part("host", "defaultBlocking") if rref.is_promise else ""
        blocking = bind_waits.blocking_kind(fn, ov, self.unit, self._waits, promised)
        is_rt = bool(ov.get("realtime", False))
        if is_rt:
            bv.validate_realtime_func(self, fn, sym_key, ret_role, status, blocking, params)
        thread = ov.get("thread", "" if blocking or is_rt else self.thread or fn.thread)
        return BoundFunc(fn.name, sym_key, fn.kind, fn.owner, fn.is_static, fn.jni_sig, raw_res, c_res, ret_role,
                         ret_type, ret_null, ret_own, ret_h, status, params,
                         thread=thread, blocking=blocking, header=fn.header, safe_name=sname, realtime=is_rt,
                         emitted_result=bshare.together(self.surf, [kind for _, kind, _ in back], raw_void),
                         length=length, method=fn.method,
                         newer=bind_load.newer(self.conv, fn.availability))

    def classify_all(self, symbols: list[str], headers: list[tuple[str, bool]]) -> ClassifiedModule:
        funcs, consts, enums = [], [], []
        for sym in symbols:
            of = self.overrides.get(sym, {}).get("of", sym)
            if (fn := bcom.find_method(self, of, True) or self.unit.functions.get(of)) is not None:
                funcs.append(self.classify_func(fn, of, "" if fn.owner and of == sym else sym))
            elif (c := self.unit.consts.get(sym) or self.unit.sized.get(sym)) is not None:
                inline = self.unit.not_in_c(c.header_path) and not c.is_variable
                check_bind(inline and not (c.is_macro and whole(c.value) is not None),
                           f"C constant '{sym}' comes from non-C11 header '{c.header}'")
                bind_load.refuse(self.conv, sym, c.availability)
                consts.append(classify_const(self, c, sym, inline))
            elif (td := br.find_choice_type(sym, self.unit)) is not None:
                under, variants = br.validate_choice_set(self, td, sym)
                check_bind((ename := br.safe_ident(td.name, self.reserved)) in self.used_fns,
                           f"duplicate symbol '{sym}' ('{ename}')")
                self.used_fns.add(ename)
                enums.append((ename, under, variants))
            elif self.conv.reader == "c" and (fn := bcom.find_method(self, of)) is not None:
                funcs.append(self.classify_func(fn, of, "" if fn.owner and of == sym else sym))
            else:
                raise BindingError(f"symbol '{sym}' not found in declared headers/sources")
        bcom.classify_calls(self, funcs)
        bmem.resolve_lengths(self.surf, self.conv, funcs, self.handles)
        if collide := sorted(set(self.handles) & self.used_fns):
            raise BindingError(f"handle '{collide[0]}' collides with another symbol in module")
        br.check_helper_headers(self.handles.values(), self.conv, self.unit)
        if unused := sorted(set(self.overrides) - self._used_ov):
            raise BindingError(f"override references unknown or non-function symbol '{unused[0]}'")
        return ClassifiedModule(self.module, self.conv.name, self.conv.reader, headers,
                                self.handles, funcs, consts, enums, used_views=set(self.used_views),
                                waits=self._waits | {name: ov["blocking"] for name, ov in self.overrides.items()
                                                     if "blocking" in ov})
