"""Safe `.btrc` binding source emitter, path-free report/digest builder, and `"bind"` job entry.

Parses `btrc.toml` (`[[native.bindings]]`), verifies `btrc.lock` digests (`E0145`), runs readers and
`bind_classify.Classifier` inside cached `Job("bind", ...)` tasks, and renders safe btrc source
exclusively from `spec/language/bindings.btrd` `@surface` templates. Contains zero btrc keywords.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

from . import bind_c, bind_foreign, bind_scan, conventions, jobs, reader
from .bind_classify import BindingError, BoundConst, BoundFunc, BoundParam, ClassifiedModule, Classifier, HandleSpec
from .conventions import Convention, RawUnit, Surface, finalize_report
from .scheduler import Job
from .store import digest, key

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


def _zero_for(surf: Surface, btrc_type: str, float_types: frozenset[str]) -> str:
    if btrc_type == surf.part("module", "rawPtr"):
        return surf.part("wrapper", "zeroPtr")
    if btrc_type == surf.part("module", "rawBool"):
        return surf.part("wrapper", "zeroBool")
    return surf.part("wrapper", "zeroFloat" if btrc_type in float_types else "zeroInt")


def _wrapper_name(fn: BoundFunc) -> str:
    clean = re.sub(r"_+", "_", fn.name.replace(":", "_")).strip("_") or "fn"
    if fn.owner:
        short = re.sub(r"_+", "_", fn.owner.rsplit("/", 1)[-1].replace("$", "_")).strip("_")
        return f"{short}_{clean}"
    return clean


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
    extra = surf.part("handle", "rawGetter").format(raw_type=h.raw_type, name=h.name)
    if h.ownership == "unique":
        cm = "consumeClosesMethod" if h.closes else "consumeMethod"
        extra += surf.part("handle", cm).format(raw_type=h.raw_type, name=h.name)
    if h.closes and h.release:
        extra += surf.part("handle", "closeMethod").format(close_body=body)
    return surf.main("handle").format(name=h.name, raw_type=h.raw_type, dtor_body=body, extra=extra)


def _abi_order(fn: BoundFunc, unit: RawUnit) -> list[tuple[int, BoundParam | str, str]]:
    """Orders ABI parameters (including paired buffer lengths) in original C parameter order."""
    orig = unit.functions.get(fn.sym_key) or unit.functions.get(fn.name)
    slots: list[tuple[int, BoundParam | str, str]] = [(p.orig_idx, p, p.c_type) for p in fn.params]
    for p in fn.params:
        if p.role == "buffer" and p.paired_idx >= 0 and orig and p.paired_idx < len(orig.params):
            slots.append((p.paired_idx, p.name, orig.params[p.paired_idx].type.raw))
    slots.sort(key=lambda item: item[0])
    return slots


def _emit_extern(surf: Surface, conv: Convention, fn: BoundFunc, unit: RawUnit) -> str:
    ap, ptr = surf.part("module", "abiParam"), surf.part("module", "rawPtr")
    raw_params = []
    if fn.kind == "objc_msg":
        id_c = conv.first_token("objc_id") or ptr
        sel_c = conv.first_token("objc_sel") or ptr
        raw_params.append(ap.format(c_type=id_c, raw_type=ptr, name="recv_obj"))
        raw_params.append(ap.format(c_type=sel_c, raw_type=ptr, name="cmd_sel"))
    ordered = (_abi_order(fn, unit) if fn.kind == "c_fn"
               else [(p.orig_idx, p, p.c_type) for p in fn.params if p.role != "objc_self"])
    for _, item, c_type in ordered:
        if isinstance(item, BoundParam):
            raw_params.append(ap.format(c_type=item.c_type, raw_type=item.raw_type, name=item.name))
        else:
            raw_params.append(ap.format(c_type=c_type, raw_type=surf.part("module", "rawI64"), name=f"{item}_len"))
    raw_name = f"raw_{_wrapper_name(fn)}"
    bridges = {"c_fn": "cBridge", "objc_msg": "objcBridge", "jvm_fn": "jniBridge", "idl_fn": "wasmBridge"}
    return surf.part("module", bridges.get(fn.kind, "wasmBridge")).format(
        owner=fn.owner, symbol=fn.name, sig=fn.jni_sig, c_result=fn.c_result,
        raw_result=fn.raw_result, raw_name=raw_name, raw_params=", ".join(raw_params),
    )


def _emit_func(surf: Surface, fn: BoundFunc, handles: dict[str, HandleSpec],
               float_types: frozenset[str]) -> str:
    wp = lambda k: surf.part("wrapper", k)
    safe_params, throw_preps, own_preps, outs, arg_by_idx = [], [], [], [], {}
    objc_recv = ""
    for p in fn.params:
        if p.role == "objc_self":
            safe_params.append(wp("param").format(type=p.btrc_type, name=p.name))
            objc_recv = wp("handleBorrowed").format(name=p.name)
            continue
        if p.role in ("out_scalar", "out_handle"):
            throw_preps.append(wp("outInit").format(raw_type=p.elem_type, name=p.name,
                                                    zero=_zero_for(surf, p.elem_type, float_types)))
            arg_by_idx[p.orig_idx] = wp("outArg").format(name=p.name)
            outs.append(p)
            continue
        if p.role == "out_array":
            throw_preps.append(wp("outArrInit").format(elem=p.elem_type, name=p.name, count=p.count))
            arg_by_idx[p.orig_idx] = wp("outArrArg").format(name=p.name)
            outs.append(p)
            continue
        is_closes_param = (p.role == "handle" and p.ownership == "consumed" and not p.nullable
                           and handles[p.handle].closes and handles[p.handle].ownership == "unique")
        safe_params.append(wp("paramCloses" if is_closes_param else "param").format(type=p.btrc_type, name=p.name))
        if p.check == "nonNegative":
            throw_preps.append(wp("nonNegCheck").format(name=p.name, op=fn.name))
        if p.role == "text":
            throw_preps.append(wp("optStrPrep" if p.nullable else "strPrep").format(name=p.name))
            arg_by_idx[p.orig_idx] = wp("optStrArg" if p.nullable else "strArg").format(name=p.name)
        elif p.role == "buffer":
            arg_by_idx[p.orig_idx] = wp("rangeArg").format(name=p.name)
            if p.paired_idx >= 0:
                arg_by_idx[p.paired_idx] = wp("rangeLen").format(name=p.name)
        elif p.role == "handle":
            h = handles[p.handle]
            z = _zero_for(surf, h.raw_type, float_types)
            if p.nullable:
                if p.ownership == "consumed":
                    tpl = "optHandleConsumedRetainPrep" if (h.ownership == "rc" and h.retain) else "optHandleTakePrep"
                else:
                    tpl = "optHandlePrep"
                own_preps.append(wp(tpl).format(name=p.name, raw_type=h.raw_type, zero=z, retain_fn=f"hlp_{h.retain}"))
                arg_by_idx[p.orig_idx] = wp("optHandleArg").format(name=p.name)
            elif p.ownership == "consumed":
                tpl = "handleConsumedRetain" if (h.ownership == "rc" and h.retain) else "handleConsumedTake"
                arg_by_idx[p.orig_idx] = wp(tpl).format(name=p.name, retain_fn=f"hlp_{h.retain}")
            else:
                arg_by_idx[p.orig_idx] = wp("handleBorrowed").format(name=p.name)
        else:
            arg_by_idx[p.orig_idx] = p.name
    args = [arg_by_idx[idx] for idx in sorted(arg_by_idx)]
    if fn.kind == "objc_msg":
        recv = objc_recv or wp("objcClassRecv").format(owner=fn.owner)
        args = [recv, wp("objcSel").format(selector=fn.name), *args]
    # Run all throwing preps (checks, string allocations) BEFORE retaining/taking handles so nothing leaks on throw.
    lines = [*throw_preps, *own_preps]
    wname = _wrapper_name(fn)
    if fn.raw_result == surf.part("module", "rawVoid"):
        lines.append(wp("callVoid").format(raw_name=f"raw_{wname}", args=", ".join(args)))
    else:
        lines.append(wp("callAssign").format(raw_result=fn.raw_result, raw_name=f"raw_{wname}", args=", ".join(args)))
    if fn.status and (tpl := STATUS_TPL.get(fn.status.get("check", ""))):
        lines.append(wp(tpl).format(fail_val=fn.status.get("fail", "-1"), ok_val=fn.status.get("ok", "0"), op=fn.name))
    ret_type, ret_lines = _emit_return(surf, fn, outs, handles)
    lines.extend(ret_lines)
    attrs = (wp("attrUi") if fn.thread == "ui" else "") + (
        wp("attrBlocking").format(kind=fn.blocking) if fn.blocking else ""
    )
    body = ("\n".join(lines) + "\n") if lines else ""
    return surf.main("wrapper").format(attrs=attrs, ret_type=ret_type, name=wname,
                                       params=", ".join(safe_params), body=body)


def _wrap_primary(surf: Surface, fn: BoundFunc, handles: dict[str, HandleSpec]) -> tuple[str, list[str], str]:
    wp = lambda k: surf.part("wrapper", k)
    if fn.ret_role == "handle":
        h = handles[fn.ret_handle]
        needs_ret = fn.ret_ownership == "borrowed" and h.ownership == "rc" and bool(h.retain)
        if fn.ret_nullable:
            tpl = "wrapOptRetainHandleStmt" if needs_ret else "wrapOptHandleStmt"
            st = wp(tpl).format(type=h.name, out="res_out", expr="raw_res", retain_fn=f"hlp_{h.retain}")
            return fn.ret_type, [st], "res_out"
        tpl = "wrapRetainHandle" if needs_ret else "wrapHandle"
        return fn.ret_type, [], wp(tpl).format(type=h.name, retain_fn=f"hlp_{h.retain}", expr="raw_res")
    if fn.ret_role == "text":
        st = wp("wrapOptText" if fn.ret_nullable else "wrapText").format(out="str_out", expr="raw_res")
        return fn.ret_type, [st], "str_out"
    return fn.ret_type, [], "raw_res"


def _emit_return(surf: Surface, fn: BoundFunc, outs: list[BoundParam],
                 handles: dict[str, HandleSpec]) -> tuple[str, list[str]]:
    wp = lambda k: surf.part("wrapper", k)
    status_consumes = bool(fn.status) and fn.status.get("check") in ("nonZero", "negative", "winBool", "errno")
    if outs:
        r_types, r_exprs, pre_lines = [], [], []
        if fn.ret_role != "unit" and not status_consumes:
            pt, pl, pe = _wrap_primary(surf, fn, handles)
            r_types.append(pt)
            pre_lines.extend(pl)
            r_exprs.append(pe)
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
            return r_types[0], [*pre_lines, wp("retStmt").format(expr=r_exprs[0])]
        pt = surf.part("module", "pairType")
        return pt.format(elems=", ".join(r_types)), [*pre_lines, wp("retStmt").format(
            expr=pt.format(elems=", ".join(r_exprs)))]
    if fn.ret_role == "unit" or (fn.status and fn.status.get("check") in ("nonZero", "negative", "winBool")):
        return surf.part("module", "rawVoid"), []
    pt, pl, pe = _wrap_primary(surf, fn, handles)
    return pt, [*pl, wp("retStmt").format(expr=pe)]


def _emit_const(surf: Surface, c: BoundConst, handles: dict[str, HandleSpec]) -> str:
    if c.kind == "cstr":
        return surf.part("value_const", "cstr").format(name=c.name, symbol=c.symbol)
    if c.kind == "handle" and c.handle in handles:
        h = handles[c.handle]
        has_ret = h.ownership == "rc" and bool(h.retain)
        is_ptr = h.raw_type == surf.part("module", "rawPtr")
        tpl = (("optHandle" if has_ret else "optHandleDirect") if (c.nullable and is_ptr)
               else ("handle" if has_ret else "handleDirect"))
        return surf.part("value_const", tpl).format(
            type=h.name, name=c.name, symbol=c.symbol, raw_type=h.raw_type, retain_fn=f"hlp_{h.retain}",
        )
    return surf.main("value_const").format(type=c.btrc_type, name=c.name, symbol=c.symbol)


def emit_module(surf: Surface, conv: Convention, mod: ClassifiedModule, unit: RawUnit,
                float_types: frozenset[str] = frozenset()) -> str:
    """Renders the complete safe `.btrc` source for `mod` using `@surface` templates."""
    hdrs = [surf.part("module", "sysHeader" if is_sdk else "localHeader").format(header=h)
            for h, is_sdk in mod.headers if mod.reader == "c" and h not in unit.objc_headers]
    blocks, emitted_hlp, emitted_raw = [], set(), set()
    raw_void = surf.part("module", "rawVoid")
    for h in sorted(mod.handles.values(), key=lambda x: x.name):
        for sym, r_ret, c_ret in ((h.retain, h.raw_type, h.c_type), (h.release, raw_void, raw_void)):
            if (ln := _emit_helper(surf, sym, unit, r_ret, c_ret, h.raw_type, h.c_type, emitted_hlp)):
                blocks.append(ln)
    for fn in mod.functions:
        wname = _wrapper_name(fn)
        if wname not in emitted_raw:
            emitted_raw.add(wname)
            blocks.append(_emit_extern(surf, conv, fn, unit))
    blocks.extend(_emit_handle(surf, h) for h in sorted(mod.handles.values(), key=lambda x: x.name))
    for ename, under, variants in mod.enums:
        vlines = ",\n".join(surf.part("choice_set", "variant").format(name=vn, value=vv) for vn, vv in variants)
        blocks.append(surf.main("choice_set").format(name=ename, underlying=under, variants=vlines))
    blocks.extend(_emit_const(surf, c, mod.handles) for c in mod.consts)
    blocks.extend(_emit_func(surf, fn, mod.handles, float_types) for fn in mod.functions)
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


def resolve_inputs(root: str, entry: dict, loaded) -> tuple[list[tuple[str, bool, str]], list[str], list[str],
                                                            bool, bool, list]:
    """Resolves headers/jars/idls, recursive `#include`s, and convention files for one entry."""
    root_p, files, convs, diags = Path(root), [], [], []
    mod = entry.get("module", "<unnamed>")
    inc_dirs = [root_p / d for d in entry.get("include-dirs", [])] + [root_p]
    has_sdk, has_local_c = False, False
    for key_name, is_sdk in (("sdk-header", True), ("header", False)):
        for h in entry.get(key_name, []):
            has_sdk = has_sdk or is_sdk
            has_local_c = has_local_c or (not is_sdk)
            if (p := bind_scan.resolve_header(h, is_sdk, inc_dirs, None if is_sdk else root_p)) is None:
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate {key_name} '{h}'"])
            else:
                files.append((h, is_sdk, str(p)))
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
    extras: list[str] = []
    if not diags and (has_sdk or has_local_c):
        try:
            all_convs = conventions.load_conventions(loaded, [Path(c) for c in convs])
            if (conv := all_convs.get(entry.get("conventions", ""))) is not None and conv.reader == "c":
                roots = [(is_sdk, Path(real)) for _, is_sdk, real in files]
                extras = [str(p) for p in bind_scan.collect_includes(roots, conv, inc_dirs)]
        except reader.LanguageError:
            pass
    return files, extras, convs, has_sdk, has_local_c, diags


def run_bind_job(job: dict) -> bytes:
    """Cached `"bind"` job: reads foreign declarations, classifies, checks lock, emits safe `.btrc`."""
    loaded = jobs.language(job)
    surf = conventions.load_surface(loaded)
    try:
        all_convs = conventions.load_conventions(loaded, [Path(p) for p in job.get("conv_files", ())])
        if (conv := all_convs.get(job["conventions"])) is None:
            raise BindingError("E0144", f"{job['module']}: unknown convention '{job['conventions']}'")
        files = [(name, is_sdk, Path(real)) for name, is_sdk, real in job["files"]]
        if conv.reader == "c":
            c_reader = bind_c.CReader(conv, [Path(d) for d in job.get("search_dirs", ())])
            for name, is_sdk, real in files:
                c_reader.read_header(name, real, 2 if is_sdk else 8, is_sdk)
            unit = c_reader.unit
        elif conv.reader == "java":
            unit = bind_foreign.read_java_files(conv, [real for _, _, real in files])
        else:
            unit = bind_foreign.read_webidl_files(conv, [real for _, _, real in files])
        reserved = frozenset(loaded.keywords | set(loaded.types) | set(loaded.aliases) | set(loaded.prelude))
        float_types = frozenset(name for name, t in loaded.types.items() if t.mantissa is not None)
        clf = Classifier(job["module"], conv, surf, unit, reserved, job.get("overrides", {}))
        classified = clf.classify_all(job["symbols"], [(name, is_sdk) for name, is_sdk, _ in files])
        finalize_report(classified, conv, job.get("overrides", {}))
        expected = job.get("lock_digest", "")
        if expected and expected != classified.digest:
            msg = (f"{job['module']}: binding digest mismatch (lock has {expected[:12]}, "
                   f"generated {classified.digest[:12]}; review build/bindings/{job['module']}.report.json)")
            return json.dumps({
                "report": classified.report_json, "digest": classified.digest,
                "diagnostics": [["btrc.lock", 0, 0, "E0145", msg]],
            }, sort_keys=True).encode()
        source = emit_module(surf, conv, classified, unit, float_types)
    except (BindingError, reader.LanguageError, OSError, ValueError) as err:
        code = err.code if isinstance(err, BindingError) else "E0144"
        return json.dumps({"diagnostics": [["btrc.toml", 0, 0, code, str(err)]]}).encode()
    return json.dumps({
        "source": source, "report": classified.report_json, "digest": classified.digest,
        "link_flags": classified.link_flags, "diagnostics": [],
    }, sort_keys=True).encode()


def bind_entry(run, root: str, host: str, entry_json: str, lock_expected: str):
    """Query generator executing one `[[native.bindings]]` entry in parallel on `Pool`."""
    entry = json.loads(entry_json)
    mod_name = entry.get("module", "")
    if not mod_name or run.unnamed(mod_name.split(".")) is not None:
        return {"diagnostics": [["btrc.toml", 0, 0, "E0144", f"invalid binding module name '{mod_name}'"]],
                "deps": [], "link_flags": []}
    if entry.get("sdk-header"):
        yield [("sdkroot",)]
    files, extras, convs, _, has_local_c, res_diags = resolve_inputs(root, entry, run.language)
    if res_diags:
        return {"diagnostics": res_diags, "deps": [], "link_flags": []}
    file_paths = [real for _, _, real in files]
    dep_paths = file_paths + extras + convs
    run.stamp(dep_paths)
    dep_digests = yield [("file", p) for p in dep_paths]
    nf, ne = len(file_paths), len(extras)
    f_digs, e_digs, c_digs = dep_digests[:nf], dep_digests[nf:nf + ne], dep_digests[nf + ne:]
    search_dirs = [str(Path(root) / d) for d in entry.get("include-dirs", [])] + [root]
    job = {**run.base, "module": mod_name, "conventions": entry.get("conventions", ""),
           "files": files, "conv_files": convs, "search_dirs": search_dirs,
           "symbols": list(entry.get("symbols", ())), "overrides": dict(entry.get("overrides", {})),
           "lock_digest": lock_expected}
    logicals = [[name, is_sdk] for name, is_sdk, _ in files]
    bkey = key("bind", run.identity, host, mod_name, entry.get("conventions", ""), logicals,
               entry.get("symbols", []), entry.get("overrides", {}), f_digs, e_digs, c_digs, lock_expected)
    res = json.loads((yield Job("bind", mod_name, run_bind_job, job, bkey)))
    rep_path = str(Path(root) / "build" / "bindings" / f"{mod_name}.report.json")
    if res.get("report"):
        run.write(rep_path, res["report"].encode("utf-8"))
    if res.get("diagnostics"):
        return {"diagnostics": res["diagnostics"], "deps": dep_paths, "link_flags": []}
    btrc_path = str(Path(root) / "build" / "bindings" / f"{mod_name}.btrc")
    src_bytes = res["source"].encode("utf-8")
    run.write(btrc_path, src_bytes)
    run.loaded[btrc_path] = src_bytes
    local_inc = ([search_dirs, [d for (_, is_sdk, _), d in zip(files, f_digs) if not is_sdk] + list(e_digs)]
                 if has_local_c else None)
    return {"module": [btrc_path, mod_name], "digest": digest(src_bytes), "deps": dep_paths,
            "link_flags": res.get("link_flags", []), "local_inc": local_inc, "diagnostics": []}


def bindings(run, root: str, toml_path: str, lock_path: str, lock_d: str | None):
    """Query generator dispatching all active `[[native.bindings]]` entries concurrently."""
    empty = {"modules": [], "digests": {}, "link_flags": [], "local_incs": {}, "deps": [], "diagnostics": []}
    host = active_os(run.target_name)
    entries, locks, diags = parse_manifest(root, run.read(toml_path), run.read(lock_path) if lock_d else "", host)
    if diags or not entries:
        return {**empty, "diagnostics": diags}
    seen_mods, unique, out_diags = set(), [], []
    for idx, entry in enumerate(entries):
        mod_name = entry.get("module", "")
        if mod_name and mod_name in seen_mods:
            out_diags.append(["btrc.toml", 0, 0, "E0144", f"duplicate binding module '{mod_name}'"])
            continue
        seen_mods.add(mod_name)
        unique.append((idx, entry, locks.get(mod_name, "")))
    results = yield [("bind entry", root, idx, host, json.dumps(e, sort_keys=True), lk) for idx, e, lk in unique]
    modules, digests, flags, local_incs, deps = [], {}, [], {}, []
    for res in results:
        out_diags.extend(res["diagnostics"])
        deps.extend(res["deps"])
        flags.extend(res["link_flags"])
        if "module" in res:
            btrc_path, mod_name = res["module"]
            modules.append([btrc_path, mod_name])
            digests[btrc_path] = res["digest"]
            if res.get("local_inc") is not None:
                local_incs[btrc_path] = res["local_inc"]
    return {"modules": modules, "digests": digests, "link_flags": flags,
            "local_incs": local_incs, "deps": sorted(set(deps)), "diagnostics": out_diags}
