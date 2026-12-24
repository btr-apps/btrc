"""Binding manifest loader, lock verifier (`E0145`), cached `"bind"` job, and Salsa queries.

Parses `btrc.toml` (`[[native.bindings]]`) and `btrc.lock`, resolves headers/jars/idls and
recursive `#include`s, and runs readers + classifier + `bind_emit.emit_module` in parallel workers.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
import zipfile
from dataclasses import replace
from pathlib import Path

from . import (bind_c, bind_cb, bind_checks, bind_emit, bind_foreign, bind_pp, bind_scan, conventions, jobs, reader,
               templates)
from .bind_classify import Classifier
from .bind_com import type_fields
from .bind_emit import emit_module  # noqa: F401
from .bind_report import finalize_report, validate_override
from .conventions import ENTRY_KEYS, EXTRAS, BindingError
from .scheduler import Again, Job
from .store import digest, key

LISTS = ("native.bindings", "native.libraries", "platform.modules")  # the tables of a btrc.toml
TABLES = ("package", "dependencies")  # those that it has once
ONE_PER_ENTRY = {"module", "os", "conventions", "conventions-file", "on"}


def bind_dir(run, root: str) -> str:
    """Writable target- and package-scoped directory under the consumer's `build/bindings`."""
    return run.scoped_dir("bindings", root)


def active_os(surf: conventions.Surface, target_name: str = "") -> str:
    """Selects the active OS name declaratively from `surface host` for `os = [...]` filtering."""
    known = {s.strip() for s in surf.part("host", "targets").split(",") if s.strip()}
    if target_name in known:
        return target_name
    return surf.part("host", sys.platform) if surf.has_part("host", sys.platform) else sys.platform


def _valid_entry(entry, surf: conventions.Surface) -> str | None:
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
            if (err := validate_override(sym, ov, surf)) is not None:
                return err
    if err := bind_cb.validate_entry(entry):
        return err
    if not isinstance(on := entry.get("on", {}), dict):
        return "binding field 'on' must be a table"
    module, systems = entry.get("module", ""), entry.get("os") or surf.part("host", "targets").split(",")
    for system, more in on.items():
        if system not in systems:
            return f"'{module}' has 'on.{system}', but it isn't bound for that system"
        if (err := _valid_entry(more, surf)) is not None:
            return err
        if extra := sorted(more.keys() & ONE_PER_ENTRY):
            return f"'{module}' has '{extra[0]}' in 'on.{system}': an entry has one for all its systems"
        for k, part in more.items():
            if twice := sorted(_names(part) & _names(entry.get(k, ()))):
                return f"'{module}' has '{twice[0]}' in '{k}' and again in 'on.{system}'"
    return None


def _names(part) -> set[str]:
    return {each.get("name", "") if isinstance(each, dict) else each for each in part}


def _entry_on(entry: dict, system: str) -> dict:
    """The entry for one system. What `[native.bindings.on.<system>]` lists comes after the rest."""
    out = {k: v for k, v in entry.items() if k != "on"}
    for k, more in entry.get("on", {}).get(system, {}).items():
        out[k] = {**out.get(k, {}), **more} if isinstance(more, dict) else [*out.get(k, ()), *more]
    return out


def _own_convention(entry: dict, system: str, surf: conventions.Surface) -> str:
    """The convention of the system's own headers, or of its Java classes."""
    own = dict(each.strip().split(":") for each in surf.part("host", "conventions").split(","))
    return own.get("java" if entry.keys() & {"jar", "sdk-jar"} else system, "")


def parse_manifest(root: str, toml_text: str, lock_text: str, host_os: str, surf: conventions.Surface,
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
    tables = {".".join(filter(None, (name, part))): inner for name, value in data.items()
              if name not in TABLES or not isinstance(value, dict)
              for part, inner in (value.items() if isinstance(value, dict) else [("", value)])}
    if wrong := [name for name in sorted(tables) if name not in LISTS or not isinstance(tables[name], list)]:
        return [], {}, {}, [], [["btrc.toml", 0, 0, "E0144",
                                 f"invalid btrc.toml: '{wrong[0]}' isn't one of its tables, "
                                 + "which are " + ", ".join([f"[{name}]" for name in TABLES]
                                                            + [f"[[{name}]]" for name in LISTS])]]
    raw_bs, raw_pm = tables.get("native.bindings", []), tables.get("platform.modules", [])
    active, diags, names, own, absent_pm = [], [], {}, set(), []
    for e in raw_bs:
        if (err := _valid_entry(e, surf)) is not None:
            diags.append(["btrc.toml", 0, 0, "E0144", f"invalid btrc.toml: {err}"])
        elif not e.get("os") or host_os in e.get("os", ()):
            active.append({"conventions": _own_convention(e, host_os, surf), **_entry_on(e, host_os)})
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


def resolve_inputs(root: str, entry: dict, loaded, target: str = "") -> tuple[
        list[tuple[str, bool, str]], list[tuple[str, str]], list[str], list, str]:
    """Resolves headers/jars/idls, conventions, and absent candidate paths. The last result is the system whose SDK is
    there, if that isn't `target`."""
    root_p, files, convs, absent, diags, other = Path(root), [], [], [], [], ""
    mod = entry.get("module", "<unnamed>")
    inc_dirs = [root_p / d for d in entry.get("include-dirs", [])]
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
        allowed = (("sdk-header", "header") if conv.reader == "c"
                   else (("jar", "sdk-jar") if conv.reader == "java" else ("idl",)))
        for k in ("sdk-header", "header", "jar", "sdk-jar", "idl"):
            if entry.get(k) and k not in allowed:
                diags.append(["btrc.toml", 0, 0, "E0144", f"{mod}: '{k}' is not valid for '{conv.reader}' conventions"])
    if diags:
        return files, convs, sorted(set(absent)), diags, other
    if conv.reader == "c":  # the C compiler finds the headers
        files = [(name, is_sdk, "") for key, is_sdk in (("sdk-header", True), ("header", False))
                 for name in entry.get(key, [])]
        other = bind_scan.system_of_headers(conv, target, active_os(conventions.load_surface(loaded)))
        return files, convs, [], [], other if other != target else ""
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
    return files, convs, sorted(set(absent)), diags, other


def sdk_note(target: str, other: str) -> str:
    """Says after an error of the headers which ones were there."""
    sdk = os.environ.get("SDKROOT", "")
    return ("" if not other else f" (SDKROOT needs the SDK of {target}, and {sdk} has the headers of {other})" if sdk
            else f" (SDKROOT isn't set, and needs the SDK of {target})")


def read_c(job: dict, conv: conventions.Convention, type_ranges: dict, bool_type: str,
           seen: tuple[dict, dict], statements: dict | None) -> bind_c.CReader:
    """Reads the headers of a job as the C compiler for its target does. Without that one, another compiler reads the
    target's SDK. If only the SDK of another system is there, a header that needs one is read as that system's compiler
    does: a program can be checked with it, not built."""
    target, other = job["target"], job["other"]
    wanted = {*job["symbols"], *(each["name"] for each in job["extras"].get("delegates", ()))}  # no C header has one
    named = set(re.findall(r"\w+", json.dumps([job["extras"], job["overrides"]])))
    needs, own = any(is_sdk for _, is_sdk, _ in job["files"]), [*job["quote_dirs"], *job["search_dirs"]]
    for system in (*[target][:not (other and needs)], *filter(None, [other])):
        loaded, sources = jobs.language({**job, "target": system}), []
        flags = job["flags"] if system == target else templates.load(loaded, system).flags_for("")
        compiler = conv.compiled_for(loaded.targets, system, flags, other * (system == other))
        folders = [part for d in job["quote_dirs"] for part in ("-iquote", d)]
        folders += [part for d in job["search_dirs"] for part in ("-isystem", d)]
        if not (job["native"] if system == target else not os.environ.get("SDKROOT")):
            flags = compiler.command[1:]
            folders += bind_scan.sdk_flags(conv, job["cc"], system == (other or target))
        try:
            return bind_c.read_files(replace(compiler, command=(job["cc"], *flags, *folders)), job["files"], wanted,
                                     named, sources, type_ranges, bool_type, statements)
        except BindingError as err:
            missing = isinstance(err, conventions.MissingHeader)
            if system == other or not (other and missing):
                said = str(err)
                if missing and said.startswith(bind_pp.MANIFEST):  # it has the name of a file, and the line in it
                    name, is_sdk, _ = job["files"][int(said.split(":")[1]) - 1]
                    said = f"cannot locate {'sdk-' * is_sdk}header '{name}'"
                raise BindingError(err.code, f"{job['module']}: {said}{sdk_note(target, other)}") from None
        finally:
            for source in sources:
                note_files(source, [Path(each).resolve() for each in own], [name for name, *_ in job["files"]], seen)


def note_files(source: bind_pp.Source, own: list[Path], names: list[str], seen: tuple[dict, dict]) -> None:
    """Notes the files that were read, each with its digest, and the places where a header that one asks for isn't. In
    the binding's `own` folders that's any header, and in others the ones that `__has_include` names."""
    folders = [*((each, False) for each in own), *source.folders]
    asked = {(None, name) for name in names}
    for path in source.files:
        text = path.read_bytes()
        seen[0][path] = digest(text)
        asks = bind_pp.NAMED if any(path.is_relative_to(each) for each in own) else bind_pp.ASKED
        asked |= {(path.parent, name.decode(errors="replace")) for name in asks.findall(text)}
    for near, name in asked:
        head, _, rest = name.partition("/")
        for folder, framework in [(near, False)] * (near is not None) + folders:
            place = folder / f"{head}.framework" / "Headers" / rest if framework else folder / name
            if place not in seen[1] and not place.exists():
                seen[1][place] = None


def _int_ranges(loaded) -> dict[str, tuple[int, int]]:
    return {name: (t.lowest, t.highest) for name, t in loaded.types.items()
            if t.lowest is not None and t.highest is not None and t.mantissa is None}


def read_unit(job: dict, loaded, surf: conventions.Surface, seen: tuple[dict, dict] = ({}, {}),
              statements: dict | None = None) -> tuple[conventions.Convention, conventions.RawUnit]:
    """Reads the foreign declarations of a job as a build does. `seen` gets the digest of each header, and the places
    without one. `statements` gets the tokens of each name's declaration."""
    all_convs = conventions.load_conventions(loaded, [(rel, Path(real)) for rel, real in job.get("conv_files", ())])
    if (conv := all_convs.get(job["conventions"])) is None:
        raise BindingError("E0144", f"{job['module']}: unknown convention '{job['conventions']}'")
    if conv.reader != "c":
        reads = bind_foreign.read_java_files if conv.reader == "java" else bind_foreign.read_webidl_files
        return conv, reads(conv, [Path(real) for _, _, real in job["files"]])
    c_reader = read_c(job, conv, _int_ranges(loaded), surf.part("module", "rawBool"), seen, statements)
    return c_reader.conv, c_reader.unit


def run_bind_job(job: dict) -> bytes:
    """Cached `"bind"` job: reads foreign declarations, classifies, checks lock, emits safe `.btrc`. It also names
    the headers that it read, each with its digest, and the places where it looked for one."""
    loaded, read, absent, conv = jobs.language(job), {}, {}, None
    surf = conventions.load_surface(loaded)
    try:
        conv, unit = read_unit(job, loaded, surf, (read, absent))
        type_ranges = _int_ranges(loaded)
        int_types = frozenset(type_ranges.keys())
        signed_types = frozenset(name for name, (lo, _) in type_ranges.items() if lo < 0)
        byte_types = frozenset(name for name, (lo, hi) in type_ranges.items() if lo >= -128 and hi <= 255)
        reserved = frozenset(loaded.keywords | set(loaded.types) | set(loaded.aliases)
                             | set(loaded.prelude) | set(loaded.generic))
        float_types = frozenset(name for name, t in loaded.types.items() if t.mantissa is not None)
        extras_cfg = job.get("extras", {})
        aug_conv, _ = bind_cb.prepare_convention(conv, extras_cfg, surf, unit)
        valid_views = bind_cb.collect_views(extras_cfg, surf)
        clf = Classifier(job["module"], aug_conv, surf, unit, reserved, job.get("overrides", {}),
                         byte_types, int_types, signed_types, type_ranges, valid_views, extras_cfg.get("callbacks", ()))
        type_fields(clf, extras_cfg.get("records", ()))
        classified = clf.classify_all(job["symbols"], [(name, is_sdk) for name, is_sdk, _ in job["files"]])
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
        made = {"report": classified.report_json, "digest": classified.digest, "diagnostics": []}
        if expected and expected != classified.digest:
            msg = (f"{job['module']}: binding digest mismatch (lock has {expected[:12]}, "
                   f"generated {classified.digest[:12]}; review {job['module']}.report.json in build/bindings)")
            made["diagnostics"].append(["btrc.lock", 0, 0, "E0145", msg])
        else:
            skip_syn = frozenset(h.name for h in classified.handles.values() if h.is_synthetic)
            if conv.reader == "c":
                extra_blocks += bind_checks.emit_checks(surf, aug_conv, classified, unit, type_ranges,
                                                        extras_cfg.get("records", ()))
            made["source"] = bind_emit.emit_module(surf, aug_conv, classified, unit, float_types, type_ranges,
                                                   skip_syn, extra_blocks)
            made["link_flags"] = classified.link_flags
    except (BindingError, reader.LanguageError, OSError, ValueError, IndexError, KeyError, zipfile.BadZipFile) as err:
        code = err.code if isinstance(err, BindingError) else "E0144"
        note = sdk_note(job["target"], job["other"]) if conv and conv.foreign else ""
        made = {"diagnostics": [["btrc.toml", 0, 0, code, str(err) + note]]}
    return json.dumps({**made, "files": {str(path): each for path, each in read.items()},
                       "absent": [str(path) for path in absent]}).encode()


def bind_entry(run, root: str, host: str, entry_json: str, lock_expected: str):
    """Query generator executing one `[[native.bindings]]` entry in parallel on `Pool`."""
    entry = json.loads(entry_json)
    mod_name = entry.get("module", "")
    if not mod_name or run.unnamed(mod_name.split(".")) is not None:
        return {"diagnostics": [["btrc.toml", 0, 0, "E0144", f"invalid binding module name '{mod_name}'"]],
                "deps": [], "absent": [], "link_flags": []}
    if entry.get("sdk-header") or entry.get("header") or entry.get("sdk-jar"):
        yield [("sdkroot",)]
    if (entry.get("sdk-header") or entry.get("header")) and run.inputs.cc is None:
        why = f"{mod_name}: {run.no_compiler()}, and a binding's headers are read with the one that builds the program"
        return {"diagnostics": [["btrc.toml", 0, 0, "E0147", why]], "deps": [], "absent": [], "link_flags": []}
    run.settle()  # the job runs the compiler
    known = conventions.load_surface(run.language).part("host", "targets").split(",")
    target = host if host in known else run.target_name
    files, convs, absent, res_diags, other = resolve_inputs(root, entry, run.language, target)
    paths = [real for _, real in convs] + ([] if res_diags else [real for _, _, real in files])
    run.stamp(paths)
    digests = yield [("file", p) for p in paths + absent]
    if res_diags:
        return {"diagnostics": res_diags, "deps": paths, "absent": absent, "link_flags": []}
    [tools] = (yield [("toolchain",)]) if run.compiles and run.target.foreign else [{}]
    native = tools.get("ok", not run.target.foreign)
    custom_inc = [str(Path(root) / d) for d in entry.get("include-dirs", [])]
    quote_dirs = [root] if entry.get("header") else []
    extras_cfg = {k: v for k, v in entry.items() if k in EXTRAS}
    job = {**run.base, "target": target, "other": other, "module": mod_name,
           "conventions": entry.get("conventions", ""), "files": files, "conv_files": convs,
           "search_dirs": custom_inc, "quote_dirs": quote_dirs, "symbols": list(entry.get("symbols", ())),
           "overrides": dict(entry.get("overrides", {})), "extras": extras_cfg, "lock_digest": lock_expected,
           "flags": run.flags, "cc": run.inputs.cc, "native": native}
    bkey = key("bind", run.identity, run.compiler, native, host, run.flags, mod_name, entry_json,
               [rel for rel, _ in convs], digests, lock_expected, custom_inc, quote_dirs, os.environ.get("SDKROOT", ""),
               other)
    found = None
    while True:  # a result names the headers that it depends on, and counts only for the files that it read
        reads = {path: run.stamps.get(path) for path in paths}
        res = json.loads((yield Job("bind", mod_name, run_bind_job, job, bkey, reads=reads)))
        run.stamp([*res["files"], *res["absent"]])
        last, found = found, (yield [("file", p) for p in [*res["files"], *res["absent"]]])
        if found == [*res["files"].values(), *(None for _ in res["absent"])]:
            break
        if found == last:
            raise Again(next(path for path, each in zip([*res["files"], *res["absent"]], found)
                             if each != res["files"].get(path)))
        bkey, paths = key(bkey, found), sorted({*paths, *res["files"]})
    paths, absent = sorted({*paths, *res["files"]}), sorted({*absent, *res["absent"]})
    out_dir = Path(bind_dir(run, root))
    rep_path = str(out_dir / f"{mod_name}.report.json")
    if res.get("report"):
        run.write(rep_path, res["report"].encode("utf-8"))
    if res["diagnostics"]:
        return {"diagnostics": res["diagnostics"], "deps": paths, "absent": absent, "link_flags": []}
    btrc_path = str(out_dir / f"{mod_name}.{run.language.name}")
    src_bytes = res["source"].encode("utf-8")
    run.write(btrc_path, src_bytes)
    run.loaded[btrc_path] = src_bytes
    # A library's own headers needn't be strict C11, as the system's needn't.
    inc_flags = (["-iquote", root] if quote_dirs else []) + [part for d in custom_inc for part in ("-isystem", d)]
    return {"module": [btrc_path, mod_name], "digest": digest(src_bytes), "deps": paths, "absent": absent,
            "link_flags": res["link_flags"], "diagnostics": [],
            "local_inc": [inc_flags, found, [*res["files"]]] if entry.get("sdk-header") or quote_dirs else None}


def bindings(run, root: str, toml_path: str, lock_path: str, lock_d: str | None):
    """Query generator dispatching active `[[native.bindings]]` (eager for root, lazy for deps)."""
    empty = {"modules": [], "digests": {}, "lazy": {}, "link_flags": [], "local_incs": {}, "deps": [],
             "absent": [], "names": {}, "diagnostics": []}
    surf = conventions.load_surface(run.language)
    host = active_os(surf, run.target_name)
    toml_text = run.read(toml_path)
    pkg_files = ({str(Path(p).resolve()) for p in (yield [("files", root)])[0]} if "platform" in toml_text else None)
    entries, locks, names, absent_pm, diags = parse_manifest(
        root, toml_text, run.read(lock_path) if lock_d else "", host, surf, pkg_files)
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
