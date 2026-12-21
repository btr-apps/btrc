"""Safe `.btrc` binding source emitter and cached `"bind"` stage orchestration.

Parses `btrc.toml` (`[[native.bindings]]`), verifies `btrc.lock` digests (`E0145`), runs readers and
`bind_classify.Classifier` inside cached `Job("bind", ...)` tasks, and renders safe btrc source
exclusively from `spec/language/bindings.btrd` `@surface` templates. Contains zero btrc keywords.
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

from . import bind_c, bind_foreign, bind_scan, conventions, jobs
from .bind_classify import BindingError, BoundConst, BoundFunc, BoundParam, ClassifiedModule, Classifier, HandleSpec
from .conventions import RawUnit, Surface

HOST_OS = {"darwin": "macos", "linux": "linux", "win32": "windows"}
STATUS_TPL = {
    "errno": "checkErrno", "nonZero": "checkNonZero", "negative": "checkNeg",
    "winBool": "checkWinBool", "nullErrno": "checkNullErr",
}


def active_os(target_name: str = "") -> str:
    """Selects the active OS name for `os = [...]` filtering in `btrc.toml`."""
    if target_name in ("macos", "linux", "windows", "ios", "ipados", "android", "web"):
        return target_name
    return HOST_OS.get(sys.platform, sys.platform)


def _zero_for(surf: Surface, btrc_type: str) -> str:
    if btrc_type == surf.part("module", "rawPtr"):
        return surf.part("wrapper", "zeroPtr")
    return surf.part("wrapper", "zeroBool" if btrc_type == surf.part("module", "rawBool") else (
        "zeroFloat" if btrc_type.startswith("f") else "zeroInt"))


def _emit_helper(surf: Surface, sym: str, unit: RawUnit, raw_ret: str, c_ret: str,
                 raw_arg: str, c_arg: str, emitted: set[str]) -> str | None:
    if not sym or sym in emitted:
        return None
    emitted.add(sym)
    fn = unit.functions.get(sym)
    actual_c_ret = fn.result.raw if fn is not None else c_ret
    actual_c_arg = fn.params[0].type.raw if fn is not None and fn.params else c_arg
    p_str = surf.part("module", "abiParam").format(c_type=actual_c_arg, raw_type=raw_arg, name="h_raw")
    return surf.part("module", "cBridge").format(
        symbol=sym, c_result=actual_c_ret, raw_result=raw_ret, raw_name=f"hlp_{sym}", raw_params=p_str,
    )


def _emit_handle(surf: Surface, h: HandleSpec) -> str:
    is_ptr = h.raw_type == surf.part("module", "rawPtr")
    body = (surf.part("handle", "rcRelease" if is_ptr else "scalarRelease").format(release_fn=f"hlp_{h.release}")
            if h.release else "")
    extra = surf.part("handle", "rawGetter").format(raw_type=h.raw_type)
    if h.ownership == "unique":
        extra += surf.part("handle", "consumeMethod").format(raw_type=h.raw_type)
    if h.closes and h.release:
        extra += surf.part("handle", "closeMethod").format(close_body=body)
    return surf.main("handle").format(name=h.name, raw_type=h.raw_type, dtor_body=body, extra=extra)


def _abi_order(fn: BoundFunc, unit: RawUnit) -> list[tuple[int, BoundParam | str, str]]:
    """Orders ABI parameters (including paired buffer lengths) in original C parameter order."""
    orig = unit.functions.get(fn.name)
    slots: list[tuple[int, BoundParam | str, str]] = [(p.orig_idx, p, p.c_type) for p in fn.params]
    for p in fn.params:
        if p.role == "buffer" and p.paired_idx >= 0 and orig and p.paired_idx < len(orig.params):
            slots.append((p.paired_idx, p.name, orig.params[p.paired_idx].type.raw))
    slots.sort(key=lambda item: item[0])
    return slots


def _emit_extern(surf: Surface, fn: BoundFunc, unit: RawUnit) -> str:
    ap = surf.part("module", "abiParam")
    raw_params = []
    ordered = _abi_order(fn, unit) if fn.kind == "c_fn" else [(p.orig_idx, p, p.c_type) for p in fn.params]
    for _, item, c_type in ordered:
        if isinstance(item, BoundParam):
            raw_params.append(ap.format(c_type=item.c_type, raw_type=item.raw_type, name=item.name))
        else:
            raw_params.append(ap.format(c_type=c_type, raw_type=surf.part("module", "rawI64"), name=f"{item}_len"))
    raw_name = f"raw_{fn.name.replace(':', '_').rstrip('_')}"
    p_csv = ", ".join(raw_params)
    bridges = {"c_fn": "cBridge", "objc_msg": "objcBridge", "jvm_fn": "jniBridge", "idl_fn": "wasmBridge"}
    return surf.part("module", bridges.get(fn.kind, "wasmBridge")).format(
        owner=fn.owner, symbol=fn.name, sig=fn.jni_sig, c_result=fn.c_result,
        raw_result=fn.raw_result, raw_name=raw_name, raw_params=p_csv,
    )


def _emit_func(surf: Surface, fn: BoundFunc, handles: dict[str, HandleSpec], unit: RawUnit) -> str:
    wp = lambda k: surf.part("wrapper", k)
    safe_params, preps, outs, arg_by_idx = [], [], [], {}
    for p in fn.params:
        if p.role in ("out_scalar", "out_handle"):
            preps.append(wp("outInit").format(raw_type=p.elem_type, name=p.name, zero=_zero_for(surf, p.elem_type)))
            arg_by_idx[p.orig_idx] = wp("outArg").format(name=p.name)
            outs.append(p)
        elif p.role == "out_array":
            preps.append(wp("outArrInit").format(elem=p.elem_type, name=p.name, count=p.count))
            arg_by_idx[p.orig_idx] = wp("outArrArg").format(name=p.name)
            outs.append(p)
        else:
            safe_params.append(wp("param").format(type=p.btrc_type, name=p.name))
            if p.check == "nonNegative":
                preps.append(wp("nonNegCheck").format(name=p.name, op=fn.name))
            if p.role == "text":
                preps.append(wp("optStrPrep" if p.nullable else "strPrep").format(name=p.name))
                arg_by_idx[p.orig_idx] = wp("optStrArg" if p.nullable else "strArg").format(name=p.name)
            elif p.role == "buffer":
                arg_by_idx[p.orig_idx] = wp("rangeArg").format(name=p.name)
                if p.paired_idx >= 0:
                    arg_by_idx[p.paired_idx] = wp("rangeLen").format(name=p.name)
            elif p.role == "handle":
                h = handles[p.handle]
                if p.nullable:
                    tpl = "optHandleConsumedRetainPrep" if (p.ownership == "consumed" and h.retain) else "optHandlePrep"
                    preps.append(wp(tpl).format(name=p.name, retain_fn=f"hlp_{h.retain}"))
                    arg_by_idx[p.orig_idx] = wp("optHandleArg").format(name=p.name)
                elif p.ownership == "consumed":
                    tpl = "handleConsumedRetain" if (h.ownership == "rc" and h.retain) else "handleConsumedTake"
                    arg_by_idx[p.orig_idx] = wp(tpl).format(name=p.name, retain_fn=f"hlp_{h.retain}")
                else:
                    arg_by_idx[p.orig_idx] = wp("handleBorrowed").format(name=p.name)
            else:
                arg_by_idx[p.orig_idx] = p.name
    args = [arg_by_idx[idx] for idx in sorted(arg_by_idx)]
    lines = list(preps)
    raw_name = f"raw_{fn.name.replace(':', '_').rstrip('_')}"
    if fn.raw_result == surf.part("module", "rawVoid"):
        lines.append(wp("callVoid").format(raw_name=raw_name, args=", ".join(args)))
    else:
        lines.append(wp("callAssign").format(raw_result=fn.raw_result, raw_name=raw_name, args=", ".join(args)))
    if fn.status and (tpl := STATUS_TPL.get(fn.status.get("check", ""))):
        lines.append(wp(tpl).format(fail_val=fn.status.get("fail", "-1"), ok_val=fn.status.get("ok", "0"), op=fn.name))
    ret_type, ret_lines = _emit_return(surf, fn, outs, handles)
    lines.extend(ret_lines)
    attrs = (wp("attrUi") if fn.thread == "ui" else "") + (
        wp("attrBlocking").format(kind=fn.blocking) if fn.blocking else ""
    )
    body = ("\n".join(lines) + "\n") if lines else ""
    return surf.main("wrapper").format(attrs=attrs, ret_type=ret_type, name=fn.name.replace(":", "_").rstrip("_"),
                                       params=", ".join(safe_params), body=body)


def _emit_return(surf: Surface, fn: BoundFunc, outs: list[BoundParam],
                 handles: dict[str, HandleSpec]) -> tuple[str, list[str]]:
    wp = lambda k: surf.part("wrapper", k)
    if outs:
        r_types, r_exprs = [], []
        for o in outs:
            if o.role == "out_array":
                r_types.extend([o.elem_type] * o.count)
                r_exprs.extend(wp("outArrElem").format(name=o.name, idx=k) for k in range(o.count))
            elif o.role == "out_handle":
                r_types.append(o.btrc_type)
                r_exprs.append(wp("wrapHandle").format(type=o.btrc_type, expr=f"{o.name}_out"))
            else:
                r_types.append(o.btrc_type)
                r_exprs.append(f"{o.name}_out")
        if len(r_types) == 1:
            return r_types[0], [wp("retStmt").format(expr=r_exprs[0])]
        pt = surf.part("module", "pairType")
        return pt.format(elems=", ".join(r_types)), [wp("retStmt").format(expr=pt.format(elems=", ".join(r_exprs)))]
    if fn.ret_role == "unit" or (fn.status and fn.status.get("check") in ("nonZero", "negative", "winBool")):
        return surf.part("module", "rawVoid"), []
    if fn.ret_role == "handle":
        h = handles[fn.ret_handle]
        needs_ret = fn.ret_ownership == "borrowed" and h.ownership == "rc" and bool(h.retain)
        if fn.ret_nullable:
            tpl = "wrapOptRetainHandleStmt" if needs_ret else "wrapOptHandleStmt"
            st = wp(tpl).format(type=h.name, out="res_out", expr="raw_res", retain_fn=f"hlp_{h.retain}")
            return fn.ret_type, [st, wp("retStmt").format(expr="res_out")]
        tpl = "wrapRetainHandle" if needs_ret else "wrapHandle"
        return fn.ret_type, [wp("retStmt").format(expr=wp(tpl).format(type=h.name, retain_fn=f"hlp_{h.retain}",
                                                                      expr="raw_res"))]
    if fn.ret_role == "text":
        st = wp("wrapOptText" if fn.ret_nullable else "wrapText").format(out="str_out", expr="raw_res")
        return fn.ret_type, [st, wp("retStmt").format(expr="str_out")]
    return fn.ret_type, [wp("retStmt").format(expr="raw_res")]


def _emit_const(surf: Surface, c: BoundConst, handles: dict[str, HandleSpec]) -> str:
    if c.kind == "cstr":
        return surf.part("value_const", "cstr").format(name=c.name, symbol=c.name)
    if c.kind == "handle" and c.handle in handles:
        h = handles[c.handle]
        tpl = "optHandle" if c.nullable else "handle"
        return surf.part("value_const", tpl).format(type=h.name, name=c.name, symbol=c.name,
                                                    retain_fn=f"hlp_{h.retain}")
    return surf.main("value_const").format(type=c.btrc_type, name=c.name, symbol=c.name)


def emit_module(surf: Surface, mod: ClassifiedModule, unit: RawUnit) -> str:
    """Renders the complete safe `.btrc` source for `mod` using `@surface` templates."""
    hdrs = [surf.part("module", "sysHeader" if is_sdk else "localHeader").format(header=h)
            for h, is_sdk in mod.headers if mod.reader == "c"]
    blocks, emitted_hlp, emitted_raw = [], set(), set()
    raw_void = surf.part("module", "rawVoid")
    for h in sorted(mod.handles.values(), key=lambda x: x.name):
        for sym, r_ret, c_ret in ((h.retain, h.raw_type, h.c_type), (h.release, raw_void, raw_void)):
            if (ln := _emit_helper(surf, sym, unit, r_ret, c_ret, h.raw_type, h.c_type, emitted_hlp)):
                blocks.append(ln)
    for fn in mod.functions:
        if fn.name not in emitted_raw:
            emitted_raw.add(fn.name)
            blocks.append(_emit_extern(surf, fn, unit))
    blocks.extend(_emit_handle(surf, h) for h in sorted(mod.handles.values(), key=lambda x: x.name))
    for ename, under, variants in mod.enums:
        vlines = ",\n".join(surf.part("choice_set", "variant").format(name=vn, value=vv) for vn, vv in variants)
        blocks.append(surf.main("choice_set").format(name=ename, underlying=under, variants=vlines))
    blocks.extend(_emit_const(surf, c, mod.handles) for c in mod.consts)
    blocks.extend(_emit_func(surf, fn, mod.handles, unit) for fn in mod.functions)
    return surf.main("module").format(module=mod.module, headers="\n".join(hdrs), body="\n\n".join(blocks))


def parse_manifest(root: str, toml_text: str, lock_text: str, host_os: str) -> tuple[list[dict], dict[str, str], list]:
    """Parses `btrc.toml` (`[[native.bindings]]`) and optional `btrc.lock`."""
    try:
        data = tomllib.loads(toml_text)
    except ValueError as err:
        return [], {}, [["btrc.toml", 0, 0, "E0144", f"invalid btrc.toml: {err}"]]
    locks: dict[str, str] = {}
    if lock_text:
        try:
            locks = dict(tomllib.loads(lock_text).get("bindings", {}))
        except ValueError as err:
            return [], {}, [["btrc.lock", 0, 0, "E0145", f"invalid btrc.lock: {err}"]]
    active = [e for e in data.get("native", {}).get("bindings", [])
              if not e.get("os") or host_os in e.get("os", ())]
    return active, locks, []


def resolve_inputs(root: str, entry: dict) -> tuple[list[tuple[str, bool, str]], list[str], list[str], list]:
    """Resolves header/jar/idl, transitive local `#include`s, and convention paths for one entry."""
    root_p, files, extras, convs, diags = Path(root), [], [], [], []
    mod = entry.get("module", "<unnamed>")
    inc_dirs = [root_p / d for d in entry.get("include-dirs", [])] + [root_p]
    for key_name, is_sdk in (("sdk-header", True), ("header", False)):
        for h in entry.get(key_name, []):
            p = bind_scan.resolve_header(h, is_sdk, inc_dirs, None if is_sdk else root_p)
            if p is None:
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate {key_name} '{h}'"])
            else:
                files.append((h, is_sdk, str(p)))
                if not is_sdk:
                    for line in bind_scan.strip_comments(p.read_text(errors="replace")).splitlines():
                        if (m := bind_scan.PP_LINE.match(line)) and (im := bind_scan.INC_ARG.match(m.group(2).strip())):
                            if not m.group(2).strip().startswith("<"):
                                sub = bind_scan.resolve_header(im.group(1), False, inc_dirs, p.parent)
                                if sub is not None and str(sub) not in extras:
                                    extras.append(str(sub))
    for key_name in ("jar", "idl"):
        for rel in entry.get(key_name, []):
            if (p := (root_p / rel).resolve()).is_file():
                files.append((rel, False, str(p)))
            else:
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate {key_name} file '{rel}'"])
    if cf := entry.get("conventions-file", ""):
        if (p := (root_p / cf).resolve()).is_file():
            convs.append(str(p))
        else:
            diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate conventions file '{cf}'"])
    return files, extras, convs, diags


def run_bind_job(job: dict) -> bytes:
    """Cached `"bind"` job: reads foreign declarations, classifies, checks lock, emits safe `.btrc`."""
    loaded = jobs.language(job)
    surf = conventions.load_surface(loaded)
    all_convs = conventions.load_conventions(loaded, [Path(p) for p in job.get("conv_files", ())])
    if (conv := all_convs.get(job["conventions"])) is None:
        return json.dumps({"diagnostics": [["btrc.toml", 0, 0, "E0144",
                                            f"{job['module']}: unknown convention '{job['conventions']}'"]]}).encode()
    files = [(name, is_sdk, Path(real)) for name, is_sdk, real in job["files"]]
    try:
        if conv.reader == "c":
            reader = bind_c.CReader(conv, [Path(d) for d in job.get("search_dirs", ())])
            for name, _, real in files:
                reader.read_header(name, real)
            unit = reader.unit
        elif conv.reader == "java":
            unit = bind_foreign.read_java_files(conv, [real for _, _, real in files])
        else:
            unit = bind_foreign.read_webidl_files(conv, [real for _, _, real in files])
        reserved = frozenset(loaded.keywords | set(loaded.types) | set(loaded.aliases) | set(loaded.prelude))
        clf = Classifier(job["module"], conv, surf, unit, reserved, job.get("overrides", {}))
        classified = clf.classify_all(job["symbols"], [(name, is_sdk) for name, is_sdk, _ in files])
        expected = job.get("lock_digest", "")
        if expected and expected != classified.digest:
            raise BindingError(
                "E0145", f"{job['module']}: binding digest mismatch (lock has {expected[:12]}, "
                         f"generated {classified.digest[:12]}; review build/bindings/{job['module']}.report.json)"
            )
        source = emit_module(surf, classified, unit)
    except (BindingError, OSError, ValueError) as err:
        code = err.code if isinstance(err, BindingError) else "E0144"
        return json.dumps({"diagnostics": [["btrc.toml", 0, 0, code, str(err)]]}).encode()
    return json.dumps({
        "source": source, "report": classified.report_json, "digest": classified.digest,
        "link_flags": classified.link_flags, "diagnostics": [],
    }, sort_keys=True).encode()
