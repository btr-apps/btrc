"""3-tier foreign declaration classifier, path-free JSON decision report, and digest builder.

Classifies every requested symbol's parameters and result using:
  1. Foreign SDK declarations (nullability, SAL, ownership attributes, `CF_ENUM`, `@UiThread`,
     `Exposed=Window`, `AutoCloseable`).
  2. Inherited convention family (`spec/conventions/*.btrd` type maps, handle patterns, buffer/text/
     out-param/callback/ownership/status/link rules).
  3. Package overrides (`btrc.toml` `[native.bindings.overrides.<symbol>]`).
Unclassifiable pointers fail immediately with `E0144` naming module, symbol, parameter, and raw type.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit, Surface


class BindingError(RuntimeError):
    """Error raised when a binding symbol cannot be classified (`E0144`) or lock drifts (`E0145`)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class HandleSpec:
    name: str
    ownership: str
    raw_type: str
    c_type: str
    retain: str = ""
    release: str = ""
    closes: bool = False
    nullable: bool = False


@dataclass
class BoundParam:
    name: str
    role: str
    btrc_type: str
    raw_type: str
    c_type: str
    raw_c: str
    tier: str
    nullable: bool = False
    ownership: str = ""
    handle: str = ""
    elem_type: str = ""
    count: int = 0
    check: str = ""
    paired_idx: int = -1
    orig_idx: int = -1


@dataclass
class BoundFunc:
    name: str
    kind: str
    owner: str
    jni_sig: str
    raw_result: str
    c_result: str
    ret_role: str
    ret_type: str
    ret_nullable: bool
    ret_ownership: str
    ret_handle: str
    ret_tier: str
    status: dict[str, str]
    params: list[BoundParam] = field(default_factory=list)
    thread: str = ""
    blocking: str = ""
    availability: str = ""
    header: str = ""


@dataclass
class BoundConst:
    name: str
    kind: str
    btrc_type: str
    handle: str = ""
    nullable: bool = False


@dataclass
class ClassifiedModule:
    module: str
    convention: str
    reader: str
    headers: list[tuple[str, bool]] = field(default_factory=list)
    handles: dict[str, HandleSpec] = field(default_factory=dict)
    functions: list[BoundFunc] = field(default_factory=list)
    consts: list[BoundConst] = field(default_factory=list)
    enums: list[tuple[str, str, list[tuple[str, int]]]] = field(default_factory=list)
    link_flags: list[str] = field(default_factory=list)
    report: dict = field(default_factory=dict)
    report_json: str = ""
    digest: str = ""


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
                 reserved: frozenset[str], overrides: dict[str, dict]):
        self.module, self.conv, self.surf, self.unit = module, conv, surface, unit
        self.reserved, self.overrides = reserved, overrides
        self.handles: dict[str, HandleSpec] = {}
        self._rx_handles = [(re.compile(h["pattern"]), h) for h in conv.handles]
        self._infallible = self._rule_words("infallible", "symbols", False)
        self._out_names = self._rule_words("out_name", "names", True)
        self._len_names = self._rule_words("buffer_pair", "lenNames", True)
        self._ctx_names = self._rule_words("callback_pair", "ctxNames", True)

    def _rule_words(self, kind: str, key: str, lower: bool) -> set[str]:
        items = (s.strip() for r in self.conv.rules_of(kind) for s in r.get(key, "").split(",") if s.strip())
        return {s.lower() if lower else s for s in items}

    def _mp(self, part: str) -> str:
        return self.surf.part("module", part)

    def safe_name(self, name: str, idx: int, used: set[str]) -> str:
        clean = re.sub(r"_+", "_", name).strip("_")
        cand = clean if clean and clean.isidentifier() else f"arg{idx}"
        if cand in self.reserved:
            cand = f"{cand}_p"
        while cand in used:
            cand = f"{cand}_{idx}"
        used.add(cand)
        return cand

    def _match_handle(self, raw: str) -> HandleSpec | None:
        for rx, spec in self._rx_handles:
            if rx.match(raw):
                hname = spec.get("name") or _pascal_handle(raw, spec.get("strip", ""))
                h = self.handles.get(hname)
                if h is None:
                    h = HandleSpec(
                        hname, spec["ownership"], spec.get("rawType", self._mp("rawPtr")),
                        spec.get("cType", raw), spec.get("retain", ""), spec.get("release", ""),
                        spec.get("closes", "").startswith("t"), spec.get("nullable", "").startswith("t"),
                    )
                    self.handles[hname] = h
                return h
        return None

    def _has_handle(self, raw: str) -> bool:
        return any(rx.match(raw) for rx, _ in self._rx_handles)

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
            cur = RawTypeRef(raw, tgt.base, ptrs, is_c,
                             cur.nullable if cur.nullable is not None else tgt.nullable,
                             cur.array_len, cur.fn_ptr or tgt.fn_ptr, cur.sal_dir, cur.sal_count, cur.ownership_attr)
        return cur

    def _is_text(self, ref: RawTypeRef, direction: str) -> bool:
        return any(r.get("direction", direction) == direction and r.get("foreign") == ref.raw
                   for r in self.conv.rules_of("text"))

    def _is_buf_pair(self, p: RawParam, nxt: RawParam, ref: RawTypeRef) -> bool:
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
            return {} if st == "none" else {"check": st, "ok": "0", "fail": "-1", "tier": "manifest"}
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
        for r in self.conv.rules_of("ownership_name"):
            if any(w in fn.name for w in r.get("owned", "").split(",") if w):
                return "retained", "convention"
            if any(w in fn.name for w in r.get("borrowed", "").split(",") if w):
                return "borrowed", "convention"
        return "retained", "convention"

    def classify_func(self, fn: RawFunc) -> BoundFunc:
        ov, used, params, skip = self.overrides.get(fn.name, {}), set(), [], set()
        p_ov, raw_params = ov.get("parameters", {}), fn.params
        n = len(raw_params)
        for i, p in enumerate(raw_params):
            if i in skip:
                continue
            pname, ref = self.safe_name(p.name, i, used), self._resolve_alias(p.type)
            po = p_ov.get(p.name, p_ov.get(pname, ""))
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
            if ref.pointers == 1 and (ref.sal_count or (i + 1 < n and self._is_buf_pair(p, raw_params[i + 1], ref))):
                elem = self._buf_elem(ref)
                len_idx = (next((j for j, q in enumerate(raw_params) if q.name == ref.sal_count), i + 1)
                           if ref.sal_count else i + 1)
                if len_idx < n:
                    skip.add(len_idx)
                params.append(BoundParam(
                    pname, "buffer", self._mp("rangeType").format(elem=elem),
                    self._mp("addrType").format(elem=elem), ref.raw, ref.raw,
                    "decl" if ref.sal_count else "convention", elem_type=elem, paired_idx=len_idx, orig_idx=i,
                ))
                continue
            if ref.fn_ptr is not None or (
                ref.base in self.unit.types and self.unit.types[ref.base].kind == "callable_sig"
            ):
                if i + 1 < n and raw_params[i + 1].name.lower() in self._ctx_names:
                    skip.add(i + 1)
                ptr = self._mp("rawPtr")
                params.append(BoundParam(pname, "callback", ptr, ptr, ref.raw, ref.raw, "convention", orig_idx=i))
                continue
            if ref.pointers == 0 and ref.raw in self.conv.type_maps:
                tm = self.conv.type_maps[ref.raw]
                bt = self._mp("optType").format(inner=tm["to"]) if ref.nullable is True else tm["to"]
                params.append(BoundParam(pname, "scalar", bt, tm["to"], ref.raw, ref.raw, "convention",
                                         bool(ref.nullable), check=tm.get("check", ""), orig_idx=i))
                continue
            if (h := self._match_handle(ref.raw)) is not None:
                own = "consumed" if (po == "consumed" or ref.ownership_attr == "consumed") else "borrowed"
                tier = "manifest" if po else ("decl" if ref.ownership_attr else "convention")
                is_null = bool(po == "nullable" or ref.nullable is True or h.nullable)
                bt = self._mp("optType").format(inner=h.name) if is_null else h.name
                params.append(BoundParam(pname, "handle", bt, h.raw_type, ref.raw, ref.raw, tier,
                                         is_null, own, h.name, orig_idx=i))
                continue
            if self._is_text(ref, "inp") or po in ("text", "nullable_text"):
                is_null = bool(ref.nullable is True or po == "nullable_text")
                tt = self._mp("textType")
                bt = self._mp("optType").format(inner=tt) if is_null else tt
                params.append(BoundParam(pname, "text", bt, self._mp("rawPtr"), ref.raw, ref.raw,
                                         "manifest" if po else "convention", is_null, orig_idx=i))
                continue
            if ref.pointers == 1 and not ref.is_const and (
                ref.sal_dir == "out" or p.name.lower() in self._out_names or po == "out"
            ):
                tier = "manifest" if po else ("decl" if ref.sal_dir == "out" else "convention")
                if (bh := self._match_handle(ref.base)) is not None:
                    params.append(BoundParam(pname, "out_handle", bh.name,
                                             self._mp("addrType").format(elem=bh.raw_type), ref.raw, ref.raw,
                                             tier, handle=bh.name, elem_type=bh.raw_type, orig_idx=i))
                    continue
                if ref.base in self.conv.type_maps:
                    sc = self.conv.type_maps[ref.base]["to"]
                    params.append(BoundParam(pname, "out_scalar", sc, self._mp("addrType").format(elem=sc),
                                             ref.raw, ref.raw, tier, elem_type=sc, orig_idx=i))
                    continue
            raise BindingError(
                "E0144", f"{self.module}: cannot classify parameter '{p.name or pname}' of '{fn.name}' "
                         f"(type '{p.type.raw}'): add a convention rule or override in btrc.toml"
            )
        return self._finish_func(fn, params, ov)

    def _finish_func(self, fn: RawFunc, params: list[BoundParam], ov: dict) -> BoundFunc:
        rref, status = self._resolve_alias(fn.result), self._status_rule(fn, ov)
        ret_role, ret_type, raw_res = "unit", self._mp("rawVoid"), self._mp("rawVoid")
        ret_null, ret_own, ret_h, ret_tier = False, "", "", "convention"
        if rref.pointers == 0 and rref.raw in self.conv.type_maps:
            raw_res = self.conv.type_maps[rref.raw]["to"]
            ret_role = "unit" if raw_res == self._mp("rawVoid") else "scalar"
            ret_type = self._mp("optType").format(inner=raw_res) if rref.nullable is True else raw_res
        elif (h := self._match_handle(rref.raw)) is not None:
            ret_own, ret_tier = self._ret_ownership(fn, h, ov)
            ret_null = bool(rref.nullable is True or (
                h.raw_type == self._mp("rawPtr") and rref.nullable is not False and not status
            ))
            ret_role, ret_h, raw_res = "handle", h.name, h.raw_type
            ret_type = self._mp("optType").format(inner=h.name) if ret_null else h.name
        elif self._is_text(rref, "out"):
            ret_null, tt = bool(rref.nullable is not False), self._mp("textType")
            ret_role, raw_res = "text", self._mp("rawPtr")
            ret_type = self._mp("optType").format(inner=tt) if ret_null else tt
        else:
            raise BindingError(
                "E0144", f"{self.module}: cannot classify result of '{fn.name}' "
                         f"(type '{fn.result.raw}'): add a convention rule or override in btrc.toml"
            )
        return BoundFunc(
            fn.name, fn.kind, fn.owner, fn.jni_sig, raw_res, fn.result.raw, ret_role, ret_type,
            ret_null, ret_own, ret_h, ret_tier, status, params,
            ov.get("thread", fn.thread), ov.get("blocking", "io" if fn.result.is_promise else ""),
            ov.get("availability", fn.availability), fn.header,
        )

    def classify_const(self, c: RawConst) -> BoundConst:
        if c.type_hint == "int_lit":
            return BoundConst(c.name, "scalar", self._mp("rawI64"))
        if c.type_hint == "cstr":
            return BoundConst(c.name, "cstr", self._mp("textType"))
        if c.type_hint == "cfstr":
            h = self._match_handle("CFStringRef")
            return BoundConst(c.name, "handle", h.name if h else self._mp("textType"), h.name if h else "", False)
        if (h := self._match_handle(c.type_hint)) is not None:
            return BoundConst(c.name, "handle", h.name, h.name, h.nullable)
        return BoundConst(c.name, "scalar", self.conv.type_maps.get(c.type_hint, {}).get("to", self._mp("rawI64")))

    def classify_all(self, symbols: list[str], headers: list[tuple[str, bool]]) -> ClassifiedModule:
        funcs, consts, enums = [], [], []
        for sym in symbols:
            if sym in self.unit.functions:
                funcs.append(self.classify_func(self.unit.functions[sym]))
            elif sym in self.unit.consts:
                consts.append(self.classify_const(self.unit.consts[sym]))
            elif sym in self.unit.types and self.unit.types[sym].kind == "choice_set":
                td: RawType = self.unit.types[sym]
                under = self.conv.type_maps.get(td.underlying, {}).get("to", self._mp("rawI32"))
                enums.append((td.name, under, list(td.variants)))
            else:
                raise BindingError("E0144", f"{self.module}: symbol '{sym}' not found in declared headers/sources")
        mod = ClassifiedModule(self.module, self.conv.name, self.conv.reader, headers,
                               self.handles, funcs, consts, enums, collect_link_flags(self.conv, headers))
        mod.report = build_report(mod, self.overrides)
        mod.report_json = json.dumps(mod.report, sort_keys=True, indent=2) + "\n"
        mod.digest = hashlib.sha256(mod.report_json.encode("utf-8")).hexdigest()
        return mod


def collect_link_flags(conv: Convention, headers: list[tuple[str, bool]]) -> list[str]:
    """Derives deduplicated linker flags (`-framework ...`, `-l...`) from convention rules."""
    seen, flags = set(), []
    for h_name, _ in headers:
        for r in conv.rules_of("link_framework"):
            if h_name.startswith(r.get("prefix", "")):
                for fw in (x.strip() for x in r.get("framework", "").split(",") if x.strip()):
                    if ("fw", fw) not in seen:
                        seen.add(("fw", fw))
                        flags.extend(["-framework", fw])
        for r in conv.rules_of("link_lib"):
            if h_name.startswith(r.get("prefix", "")):
                for lib in (x.strip() for x in r.get("lib", "").split(",") if x.strip()):
                    if ("lib", lib) not in seen:
                        seen.add(("lib", lib))
                        flags.append(f"-l{lib}")
    return flags


def build_report(mod: ClassifiedModule, overrides: dict[str, dict]) -> dict:
    """Builds the canonical, path-free decision report JSON object."""
    return {
        "convention": mod.convention, "module": mod.module, "reader": mod.reader,
        "headers": [h for h, _ in mod.headers],
        "handles": [{"name": h.name, "ownership": h.ownership, "raw_type": h.raw_type,
                     "retain": h.retain, "release": h.release, "closes": h.closes}
                    for h in sorted(mod.handles.values(), key=lambda x: x.name)],
        "functions": [{
            "name": f.name, "kind": f.kind, "result": f.ret_type, "result_role": f.ret_role,
            "result_raw": f.c_result, "result_ownership": f.ret_ownership, "result_tier": f.ret_tier,
            "status": f.status.get("check", ""), "thread": f.thread, "blocking": f.blocking,
            "availability": f.availability,
            "params": [{"name": p.name, "role": p.role, "type": p.btrc_type, "raw": p.raw_c,
                        "nullable": p.nullable, "ownership": p.ownership, "tier": p.tier} for p in f.params],
        } for f in mod.functions],
        "constants": [{"name": c.name, "kind": c.kind, "type": c.btrc_type} for c in mod.consts],
        "enums": [{"name": n, "underlying": u, "variants": [[vn, vv] for vn, vv in vs]} for n, u, vs in mod.enums],
        "overrides": {k: overrides[k] for k in sorted(overrides)},
        "link_flags": list(mod.link_flags),
    }
