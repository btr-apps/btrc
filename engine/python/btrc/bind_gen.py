"""Binding manifest loader, lock verifier (`E0145`), cached `"bind"` job, and Salsa queries.

Parses `btrc.toml` (`[[native.bindings]]`) and `btrc.lock`, resolves headers/jars/idls and
recursive `#include`s, and runs readers + classifier + `bind_emit.emit_module` in parallel workers.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
import zipfile
from pathlib import Path

from . import bind_c, bind_cb, bind_emit, bind_foreign, bind_scan, conventions, jobs, reader
from .bind_classify import Classifier
from .bind_emit import emit_module  # noqa: F401
from .bind_report import finalize_report, validate_override
from .conventions import ENTRY_KEYS, BindingError
from .scheduler import Job
from .store import digest, key

def bind_dir(run, root: str) -> str:
    """Writable target- and package-scoped directory under the consumer's `build/bindings`."""
    return run.scoped_dir("bindings", root)


def active_os(surf: conventions.Surface, target_name: str = "") -> str:
    """Selects the active OS name declaratively from `surface host` for `os = [...]` filtering."""
    known = {s.strip() for s in surf.part("host", "targets").split(",") if s.strip()}
    if target_name in known:
        return target_name
    return surf.part("host", sys.platform) if surf.has_part("host", sys.platform) else sys.platform


def _valid_entry(entry, blocking_kinds: frozenset[str]) -> str | None:
    if not isinstance(entry, dict):
        return "binding entry must be a table"
    if extra := sorted(set(entry) - ENTRY_KEYS):
        return f"unknown binding field '{extra[0]}'"
    for k in ("module", "conventions", "conventions-file"):
        if k in entry and not isinstance(entry[k], str):
            return f"binding field '{k}' must be a string"
    for k in ("os", "sdk-header", "header", "jar", "sdk-jar", "idl", "include-dirs", "symbols"):
        if k in entry and (not isinstance(entry[k], list) or not all(isinstance(x, str) for x in entry[k])):
            return f"binding field '{k}' must be a list of strings"
    if "overrides" in entry:
        if not isinstance(ovs := entry["overrides"], dict):
            return "binding field 'overrides' must be a table"
        for sym, ov in ovs.items():
            if (err := validate_override(sym, ov, blocking_kinds)) is not None:
                return err
    return bind_cb.validate_entry(entry)


def parse_manifest(root: str, toml_text: str, lock_text: str, host_os: str,
                   blocking_kinds: frozenset[str] = frozenset(),
                   pkg_files: set[str] | None = None) -> tuple[list[dict], dict[str, str], dict[str, str],
                                                               list[str], list]:
    """Parses `btrc.toml` (`[[native.bindings]]`, `[[platform.modules]]`) and optional `btrc.lock`. The third
    result has the platform files whose module isn't named after them: "" is a file for other systems."""
    try:
        data = tomllib.loads(toml_text)
    except ValueError as err:
        return [], {}, {}, [], [["btrc.toml", 0, 0, "E0144", f"invalid btrc.toml: {err}"]]
    locks: dict[str, str] = {}
    if lock_text:
        try:
            raw_locks = tomllib.loads(lock_text).get("bindings", {})
            if not isinstance(raw_locks, dict) or not all(isinstance(v, str) and bool(v.strip())
                                                          for v in raw_locks.values()):
                return [], {}, {}, [], [["btrc.lock", 0, 0, "E0145",
                                         "invalid btrc.lock: [bindings] must map to non-empty strings"]]
            locks = dict(raw_locks)
        except ValueError as err:
            return [], {}, {}, [], [["btrc.lock", 0, 0, "E0145", f"invalid btrc.lock: {err}"]]
    nat = data.get("native", {})
    if not isinstance(nat, dict) or not isinstance(raw_bs := nat.get("bindings", []), list):
        return [], {}, {}, [], [["btrc.toml", 0, 0, "E0144", "invalid btrc.toml: [[native.bindings]] must be tables"]]
    plat = data.get("platform", {})
    if not isinstance(plat, dict) or not isinstance(raw_pm := plat.get("modules", []), list):
        return [], {}, {}, [], [["btrc.toml", 0, 0, "E0144", "invalid btrc.toml: [[platform.modules]] must be tables"]]
    active, diags, names, own, absent_pm = [], [], {}, set(), []
    for e in raw_bs:
        if (err := _valid_entry(e, blocking_kinds)) is not None:
            diags.append(["btrc.toml", 0, 0, "E0144", f"invalid btrc.toml: {err}"])
        elif not e.get("os") or host_os in e.get("os", ()):
            active.append(e)
    root_res = Path(root).resolve()
    for pm in raw_pm:
        # `modules` lists files that keep their own names; `module` and `file` name the module that a file is.
        files = pm.get("modules", [pm.get("file")]) if isinstance(pm, dict) else None
        if (not files or not isinstance(files, list) or not isinstance(systems := pm.get("os"), list) or not systems
                or set(pm) not in ({"os", "modules"}, {"os", "module", "file"})
                or not all(isinstance(each, str) for each in (*files, *systems, pm.get("module", "")))):
            diags.append(["btrc.toml", 0, 0, "E0144",
                          "invalid btrc.toml: [[platform.modules]] needs 'os' and "
                          "'modules' string lists, or 'os', a 'module' name and its 'file'"])
            continue
        for rel in files:
            real = (root_res / rel).resolve()
            if not real.is_relative_to(root_res):
                diags.append(["btrc.toml", 0, 0, "E0144", f"platform module '{rel}' escapes package root"])
            elif host_os not in systems:
                names.setdefault(str(real), "")
            else:
                own.add(str(real))
                names[str(real)] = pm.get("module", "")
                if not (str(real) in pkg_files if pkg_files is not None else real.is_file()):
                    absent_pm.append(str(real))
                    diags.append(["btrc.toml", 0, 0, "E0144", f"cannot locate platform module '{rel}'"])
    names = {path: name for path, name in names.items() if name or path not in own}
    return active, locks, names, sorted(set(absent_pm)), diags


def collect_includes(roots: list[tuple[bool, Path]], conv: conventions.Convention, search_dirs: list[Path],
                     quote_dirs: list[Path] = (), local_depth: int = 8,
                     sdk_depth: int | None = None) -> tuple[list[Path], list[Path], list]:
    """Collects transitive `#include` targets, missing/shadowed local candidates, and graph edges."""
    s_inc, sd = conv.syntax_set("pp_include"), bind_scan.sdk_depth(conv) if sdk_depth is None else sdk_depth
    visited: dict[tuple[Path, bool], int] = {}
    idx_of: dict[Path, int] = {}
    for i, (_, p) in enumerate(roots):
        idx_of.setdefault(p.resolve(), i)
    extras, missing, miss_seen, edges = [], [], set(), []
    stack: list[tuple[Path, bool, int]] = [
        (p.resolve(), is_sdk, sd if is_sdk else local_depth) for is_sdk, p in reversed(roots)
    ]
    while stack:
        cur, cur_sdk, depth = stack.pop()
        if visited.get((cur, cur_sdk), -1) >= depth:
            continue
        visited[(cur, cur_sdk)] = depth
        if depth <= 0 or not cur.is_file():
            continue
        pidx = idx_of[cur]
        found: list[tuple[Path, bool, int]] = []
        for kw, rest in bind_scan._iter_c11_lines(cur.read_text(errors="replace"), conv):
            if kw not in s_inc or not (im := bind_scan.INC_ARG.match(rest)):
                continue
            angled = rest.startswith("<")
            target, missed, hit_sdk = bind_scan.resolve_header_traced(
                im.group(1), angled, search_dirs, None if angled else cur.parent, conv,
                sdk_fallback=True, quote_dirs=quote_dirs)
            new_m = [c for c in missed if c not in miss_seen]
            miss_seen.update(new_m)
            missing.extend(new_m)
            if target is not None:
                if target not in idx_of:
                    idx_of[target] = len(roots) + len(extras)
                    extras.append(target)
                child_sdk = hit_sdk or cur_sdk
                edges.append([pidx, idx_of[target], im.group(1), child_sdk])
                nxt_depth = min(depth - 1, sd - 1) if child_sdk and not cur_sdk else depth - 1
                if visited.get((target, child_sdk), -1) < nxt_depth:
                    found.append((target, child_sdk, nxt_depth))
        stack.extend(reversed(found))
    return extras, missing, edges


def resolve_inputs(root: str, entry: dict, loaded, flags: list[str]) -> tuple[list[tuple[str, bool, str]], list[str],
                                                            list[tuple[str, str]], list[str], list, bool, bool, list]:
    """Resolves headers/jars/idls, recursive `#include`s, conventions, and absent candidate paths."""
    root_p, files, convs, absent, diags = Path(root), [], [], [], []
    mod = entry.get("module", "<unnamed>")
    has_sdk, has_local_c = bool(entry.get("sdk-header")), bool(entry.get("header"))
    inc_dirs = [root_p / d for d in entry.get("include-dirs", [])]
    quote_dirs = [root_p] if has_local_c else []
    if cf := entry.get("conventions-file", ""):
        p = (root_p / cf).resolve()
        if p.is_file():
            convs.append((cf, str(p)))
        else:
            absent.append(str(p))
            diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate conventions file '{cf}'"])
    conv = None
    try:
        all_convs = conventions.load_conventions(loaded, [(rel, Path(real)) for rel, real in convs])
        if (conv := all_convs.get(name := entry.get("conventions", ""))) is None and not diags:
            diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: unknown convention '{name}'"])
    except reader.LanguageError as err:
        diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: {err}"])
    if conv is not None:
        conv = conv.compiled_with(flags)
        allowed = (("sdk-header", "header") if conv.reader == "c"
                   else (("jar", "sdk-jar") if conv.reader == "java" else ("idl",)))
        for k in ("sdk-header", "header", "jar", "sdk-jar", "idl"):
            if entry.get(k) and k not in allowed:
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: '{k}' is not valid for '{conv.reader}' conventions"])
    if diags:
        return files, [], convs, sorted(set(absent)), [[], []], has_sdk, has_local_c, diags
    for key_name, is_sdk in (("sdk-header", True), ("header", False)):
        for h in entry.get(key_name, []):
            p, missed, _ = bind_scan.resolve_header_traced(
                h, is_sdk, inc_dirs, None if is_sdk else root_p, conv, quote_dirs=quote_dirs)
            absent.extend(str(c) for c in missed)
            if p is None:
                cands = bind_scan.header_candidates(h, is_sdk, inc_dirs, None if is_sdk else root_p, conv, quote_dirs)
                absent.extend(str(c) for c in cands)
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate {key_name} '{h}'"])
            else:
                files.append((h, is_sdk, str(p)))
    for key_name in ("jar", "idl"):
        for rel in entry.get(key_name, []):
            try:
                p = (root_p / rel).resolve()
                is_f = p.is_file()
            except ValueError:
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: invalid {key_name} path"])
                continue
            if is_f:
                files.append((rel, False, str(p)))
            else:
                absent.append(str(p))
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate {key_name} file '{rel}'"])
    for rel in entry.get("sdk-jar", []):
        sdk = os.environ.get("SDKROOT", "")
        if not sdk:
            diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate sdk-jar '{rel}' (SDKROOT unset)"])
            continue
        try:
            rel_p, sdk_res = Path(rel), Path(sdk).resolve()
            raw_p = Path(os.path.normpath(str(sdk_res / rel)))
            ok_rel = not rel_p.is_absolute() and ".." not in rel_p.parts and raw_p.is_relative_to(sdk_res)
            real_p = raw_p.resolve() if ok_rel else raw_p
            ok_path = ok_rel and real_p.is_relative_to(sdk_res)
            is_f = ok_path and real_p.is_file()
        except ValueError:
            diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: invalid sdk-jar path"])
            continue
        if not ok_path:
            diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: sdk-jar '{rel}' escapes SDKROOT"])
        elif is_f:
            files.append((rel, True, str(real_p)))
        else:
            absent.append(str(raw_p))
            diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: cannot locate sdk-jar '{rel}'"])
    extras, edges = [], []
    if not diags and (has_sdk or has_local_c) and conv is not None and conv.reader == "c":
        roots = [(is_sdk, Path(real)) for _, is_sdk, real in files]
        found_ex, missing_ex, edges = collect_includes(roots, conv, inc_dirs, quote_dirs)
        extras = [str(p) for p in found_ex]
        absent.extend(str(p) for p in missing_ex)
    seen_roots: dict[str, int] = {}
    root_ids = [seen_roots.setdefault(real, len(seen_roots)) for _, _, real in files]
    return files, extras, convs, sorted(set(absent)), [root_ids, edges], has_sdk, has_local_c, diags


def run_bind_job(job: dict) -> bytes:
    """Cached `"bind"` job: reads foreign declarations, classifies, checks lock, emits safe `.btrc`."""
    loaded = jobs.language(job)
    surf = conventions.load_surface(loaded)
    try:
        c_specs = [(rel, Path(real)) for rel, real in job.get("conv_files", ())]
        all_convs = conventions.load_conventions(loaded, c_specs)
        if (conv := all_convs.get(job["conventions"])) is None:
            raise BindingError("E0144", f"{job['module']}: unknown convention '{job['conventions']}'")
        conv = conv.compiled_with(job["flags"])
        files = [(name, is_sdk, Path(real)) for name, is_sdk, real in job["files"]]
        type_ranges = {name: (t.lowest, t.highest) for name, t in loaded.types.items()
                       if t.lowest is not None and t.highest is not None and t.mantissa is None}
        int_types = frozenset(type_ranges.keys())
        signed_types = frozenset(name for name, (lo, _) in type_ranges.items() if lo < 0)
        byte_types = frozenset(name for name, (lo, hi) in type_ranges.items() if lo >= -128 and hi <= 255)
        if conv.reader == "c":
            c_reader = bind_c.CReader(conv, [Path(d) for d in job.get("search_dirs", ())], type_ranges,
                                      [Path(d) for d in job.get("quote_dirs", ())], surf.part("module", "rawBool"))
            for name, is_sdk, real in files:
                c_reader.read_header(name, real, bind_scan.sdk_depth(conv) if is_sdk else 8, is_sdk)
            unit = c_reader.unit
        elif conv.reader == "java":
            unit = bind_foreign.read_java_files(conv, [real for _, _, real in files])
        else:
            unit = bind_foreign.read_webidl_files(conv, [real for _, _, real in files])
        reserved = frozenset(loaded.keywords | set(loaded.types) | set(loaded.aliases)
                             | set(loaded.prelude) | set(loaded.generic))
        float_types = frozenset(name for name, t in loaded.types.items() if t.mantissa is not None)
        extras_cfg = job.get("extras", {})
        aug_conv, _ = bind_cb.prepare_convention(conv, extras_cfg, surf, unit)
        valid_views = bind_cb.collect_views(extras_cfg, surf)
        clf = Classifier(job["module"], aug_conv, surf, unit, reserved, job.get("overrides", {}),
                         byte_types, int_types, signed_types, type_ranges, valid_views, extras_cfg.get("callbacks", ()))
        classified = clf.classify_all(job["symbols"], [(name, is_sdk) for name, is_sdk, _ in files])
        native_floats = frozenset(name for name, t in loaded.types.items()
                                  if t.mantissa is not None and t.mantissa >= 24)
        scalar_types = int_types | native_floats | frozenset({
            surf.part("module", "rawBool"), surf.part("module", "rawVoid"),
        })
        extra_blocks, cb_rep = bind_cb.emit_extras(
            surf, aug_conv, extras_cfg, classified, unit, reserved, scalar_types, type_ranges,
            signed_types, int_types, float_types, valid_views)
        finalize_report(classified, aug_conv, job.get("overrides", {}), cb_rep)
        expected = job.get("lock_digest", "")
        if expected and expected != classified.digest:
            msg = (f"{job['module']}: binding digest mismatch (lock has {expected[:12]}, "
                   f"generated {classified.digest[:12]}; review build/bindings/{job['module']}.report.json)")
            return json.dumps({
                "report": classified.report_json, "digest": classified.digest,
                "diagnostics": [["btrc.lock", 0, 0, "E0145", msg]],
            }, sort_keys=True).encode()
        skip_syn = frozenset(h.name for h in classified.handles.values() if h.is_synthetic)
        source = bind_emit.emit_module(surf, aug_conv, classified, unit, float_types, type_ranges,
                                       skip_syn, extra_blocks)
    except (BindingError, reader.LanguageError, OSError, ValueError, IndexError, KeyError, zipfile.BadZipFile) as err:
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
                "deps": [], "absent": [], "link_flags": []}
    if entry.get("sdk-header") or entry.get("header") or entry.get("sdk-jar"):
        yield [("sdkroot",)]
    files, extras, convs, absent, edges, has_sdk, has_local_c, res_diags = resolve_inputs(
        root, entry, run.language, run.flags)
    conv_paths = [real for _, real in convs]
    if res_diags:
        if conv_paths:
            run.stamp(conv_paths)
        watch = conv_paths + absent
        if watch:
            yield [("file", p) for p in watch]
        return {"diagnostics": res_diags, "deps": conv_paths, "absent": absent, "link_flags": []}
    file_paths = [real for _, _, real in files]
    dep_paths = file_paths + extras + conv_paths
    run.stamp(dep_paths)
    dep_digests = yield [("file", p) for p in dep_paths + absent]
    nf, ne, nc = len(file_paths), len(extras), len(conv_paths)
    f_digs, e_digs, c_digs = dep_digests[:nf], dep_digests[nf:nf + ne], dep_digests[nf + ne:nf + ne + nc]
    custom_inc = [str(Path(root) / d) for d in entry.get("include-dirs", [])]
    quote_dirs = [root] if has_local_c else []
    extras_cfg = {k: entry[k] for k in ("records", "handle-arrays", "callbacks", "delegates",
                                        "com-sinks", "com-calls") if k in entry}
    job = {**run.base, "module": mod_name, "conventions": entry.get("conventions", ""),
           "files": files, "conv_files": convs, "search_dirs": custom_inc, "quote_dirs": quote_dirs,
           "symbols": list(entry.get("symbols", ())), "overrides": dict(entry.get("overrides", {})),
           "extras": extras_cfg, "lock_digest": lock_expected, "flags": run.flags}
    logicals = [[name, is_sdk] for name, is_sdk, _ in files]
    conv_labels = [rel for rel, _ in convs]
    bkey = key("bind", run.identity, host, run.flags, mod_name, entry.get("conventions", ""), logicals, conv_labels,
               entry.get("symbols", []), entry.get("overrides", {}), extras_cfg,
               f_digs, e_digs, c_digs, edges, lock_expected)
    res = json.loads((yield Job("bind", mod_name, run_bind_job, job, bkey)))
    out_dir = Path(bind_dir(run, root))
    rep_path = str(out_dir / f"{mod_name}.report.json")
    if res.get("report"):
        run.write(rep_path, res["report"].encode("utf-8"))
    if res.get("diagnostics"):
        return {"diagnostics": res["diagnostics"], "deps": dep_paths, "absent": absent, "link_flags": []}
    btrc_path = str(out_dir / f"{mod_name}.{run.language.name}")
    src_bytes = res["source"].encode("utf-8")
    run.write(btrc_path, src_bytes)
    run.loaded[btrc_path] = src_bytes
    inc_flags = (["-iquote", root] if has_local_c else []) + [f"-I{d}" for d in custom_inc]
    local_inc = [inc_flags, [list(f_digs) + list(e_digs), edges]] if (has_sdk or has_local_c) else None
    return {"module": [btrc_path, mod_name], "digest": digest(src_bytes), "deps": dep_paths, "absent": absent,
            "link_flags": res.get("link_flags", []), "local_inc": local_inc, "diagnostics": []}


def bindings(run, root: str, toml_path: str, lock_path: str, lock_d: str | None):
    """Query generator dispatching active `[[native.bindings]]` (eager for root, lazy for deps)."""
    empty = {"modules": [], "digests": {}, "lazy": {}, "link_flags": [], "local_incs": {}, "deps": [],
             "absent": [], "names": {}, "diagnostics": []}
    surf = conventions.load_surface(run.language)
    host = active_os(surf, run.target_name)
    blk = frozenset(s.strip() for s in surf.part("host", "blockingKinds").split(",") if s.strip())
    toml_text = run.read(toml_path)
    has_plat = False
    try:
        has_plat = "platform" in tomllib.loads(toml_text)
    except ValueError:
        pass
    pkg_files = {str(Path(p).resolve()) for p in (yield [("files", root)])[0]} if has_plat else None
    entries, locks, names, absent_pm, diags = parse_manifest(
        root, toml_text, run.read(lock_path) if lock_d else "", host, blk, pkg_files)
    diags += [["btrc.toml", 0, 0, "E0144", f"invalid platform module name '{name}'"]
              for name in names.values() if name and run.unnamed(name.split(".")) is not None]
    if diags or not entries:
        return {**empty, "names": names, "absent": absent_pm, "diagnostics": diags}
    seen_mods, unique, out_diags = set(), [], []
    for entry in entries:
        mod_name = entry.get("module", "")
        if not mod_name or run.unnamed(mod_name.split(".")) is not None:
            out_diags.append(["btrc.toml", 0, 0, "E0144", f"invalid binding module name '{mod_name}'"])
            continue
        if mod_name in seen_mods:
            out_diags.append(["btrc.toml", 0, 0, "E0144", f"duplicate binding module '{mod_name}'"])
            continue
        seen_mods.add(mod_name)
        unique.append((mod_name, entry, locks.get(mod_name, "")))
    if root != run.package:
        out_dir = Path(bind_dir(run, root))
        modules, lazy = [], {}
        for mk, entry, lk in unique:
            btrc_path = str(out_dir / f"{mk}.{run.language.name}")
            modules.append([btrc_path, mk])
            lazy[btrc_path] = [mk, host, json.dumps(entry, sort_keys=True), lk]
        return {**empty, "modules": modules, "lazy": lazy, "names": names,
                "absent": sorted(set(absent_pm)), "diagnostics": out_diags}
    results = yield [("bind entry", root, mk, host, json.dumps(e, sort_keys=True), lk) for mk, e, lk in unique]
    modules, digests, flags, local_incs, deps, absent = [], {}, [], {}, [], list(absent_pm)
    for res in results:
        out_diags.extend(res["diagnostics"])
        deps.extend(res["deps"])
        absent.extend(res.get("absent", ()))
        flags.extend(res["link_flags"])
        if "module" in res:
            btrc_path, mod_name = res["module"]
            modules.append([btrc_path, mod_name])
            digests[btrc_path] = res["digest"]
            if res.get("local_inc") is not None:
                local_incs[btrc_path] = res["local_inc"]
    return {"modules": modules, "digests": digests, "lazy": {}, "link_flags": flags, "local_incs": local_incs,
            "deps": sorted(set(deps)), "absent": sorted(set(absent)), "names": names, "diagnostics": out_diags}
