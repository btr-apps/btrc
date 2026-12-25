"""Binding manifest loader, cached `"bind"` job, and Salsa queries.

Parses `btrc.toml` (`[[native.bindings]]`), resolves headers/jars/idls and
recursive `#include`s, and runs readers + classifier + `bind_emit.emit_module` in parallel workers.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

from . import (bind_c, bind_cb, bind_checks, bind_emit, bind_load, bind_pp, bind_scan, bind_structs, bind_views,
               conventions, jobs, reader, templates, tools)
from .bind_classify import Classifier
from .bind_com import c_name, type_fields
from .bind_emit import emit_module  # noqa: F401
from .bind_report import dedup_link_flags, finalize_report
from .bind_resources import name_errors
from .conventions import BindingError, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit
from .scheduler import Again, Job
from .store import digest, key

EXTRAS = ("resources", "errors", "error-text", "infallible", "records", "handle-arrays", "callbacks", "delegates",
          "com-sinks", "fields", "tables")
FOUND = {"RawConst": RawConst, "RawFunc": RawFunc, "RawParam": RawParam, "RawType": RawType, "RawTypeRef": RawTypeRef}


def bind_dir(run, root: str) -> str:
    """Writable target- and package-scoped directory under the consumer's `build/bindings`."""
    return run.scoped_dir("bindings", root)


def active_os(surf: conventions.Surface, target_name: str = "") -> str:
    """Selects the active OS name declaratively from `surface host` for `os = [...]` filtering."""
    known = {s.strip() for s in surf.part("host", "targets").split(",") if s.strip()}
    if target_name in known:
        return target_name
    return surf.part("host", sys.platform) if surf.has_part("host", sys.platform) else sys.platform


def _names(part) -> set[str]:
    return {each.get("name", "") if isinstance(each, dict) else each for each in part}


def entry_on(entry: dict, system: str) -> dict:
    """The entry for one system. What `on.<system>` lists comes after the rest, and its texts replace the entry's."""
    out = {k: v for k, v in entry.items() if k != "on"}
    for k, more in entry.get("on", {}).get(system, {}).items():
        out[k] = {**out.get(k, {}), **more} if isinstance(more, dict) else [*out.get(k, ()), *more] if isinstance(
            more, list) else more
    return out


def _own_convention(entry: dict, system: str, surf: conventions.Surface) -> str:
    """The convention of the system's own headers, or of its Java classes."""
    own = dict(each.strip().split(":") for each in surf.part("host", "conventions").split(","))
    return own.get("java" if entry.keys() & {"jar", "sdk-jar"} else system, "")


def stated(wrong: list[str], code: str = "E0144") -> list[list]:
    return [["btrc.toml", 0, 0, code, why] for why in wrong]


def entries_of(data: dict, host: str, surf: conventions.Surface) -> tuple[list[dict], list[str]]:
    """The `[[native.bindings]]` of a manifest that are for one system, and what is wrong with them."""
    found = data.get("native", {}).get("bindings", ())
    wrong = [f"'{each['module']}' has '{name}' in '{key}' and again in 'on.{system}'"
             for each in found for system, more in each.get("on", {}).items() for key, part in more.items()
             if type(part) is not str for name in sorted(_names(part) & _names(each.get(key, ())))]
    return [{"conventions": _own_convention(each, host, surf), **entry_on(each, host)} for each in found
            if host in (each.get("os") or [host])], wrong


def platform_files(root: str, data: dict, host: str, files: list[str]) -> tuple[dict[str, str], list[str]]:
    """The module that each platform file is if it isn't named after it, "" for a file of other systems, and what is
    wrong."""
    names, wrong = {}, []
    for each in data.get("platform", {}).get("modules", ()):
        # `modules` lists files that keep their own names; `module` and `file` name the module that a file is.
        if each.keys() not in ({"os", "modules"}, {"os", "module", "file"}) or not all(each.values()):
            wrong.append("invalid btrc.toml: [[platform.modules]] needs 'os' and 'modules' string lists, or 'os', a "
                         "'module' name and its 'file'")
            continue
        for file in each.get("modules", [each.get("file")]):
            path = str(Path(root, file))
            if host not in each["os"]:
                names.setdefault(path, "")
                continue
            names[path] = each.get("module")
            if path not in files:
                wrong.append(f"cannot locate platform module '{file}'")
    return {path: name for path, name in names.items() if name is not None}, wrong


def resolve_inputs(root: str, entry: dict, loaded, target: str = "") -> tuple[
        list[tuple[str, bool, str]], list[tuple[str, str]], list[str], list[str], str]:
    """The files that an entry names, each with whether it is the SDK's and where it is, its conventions, the places
    where one isn't, and what is wrong. The last result is the system whose SDK is there, if that isn't `target`."""
    files, absent, wrong, conv, other, sdk = [], [], [], None, target, os.environ.get("SDKROOT", "")

    def locate(name: str, why: str, folder: str = root) -> list[str]:
        path = os.path.realpath(os.path.join(folder, name))
        if os.path.isfile(path):
            return [path]
        absent.append(path)
        wrong.append(why)
        return []

    convs = [(name, path) for name in filter(None, [entry.get("conventions-file")])
             for path in locate(name, f"cannot locate conventions file '{name}'")]
    try:
        conv = conventions.load_conventions(loaded, [(name, Path(real)) for name, real in convs]).get(
            entry["conventions"])
        if conv is None and not wrong:
            wrong.append(f"unknown convention '{entry['conventions']}'")
    except reader.LanguageError as err:
        wrong.append(str(err))
    takes = {"c": ("sdk-header", "header"), "java": ("jar", "sdk-jar"), "idl": ("idl",)}
    wrong += [f"'{key}' is not valid for '{conv.reader}' conventions" for keys in takes.values() for key in keys
              if conv and entry.get(key) and key not in takes[conv.reader]]
    if not wrong and conv.reader == "c":  # the C compiler finds the headers
        files += [(name, key == "sdk-header", "") for key in takes["c"] for name in entry.get(key, ())]
        files += [(name, False, path) for name in entry.get("declarations", ())
                  for path in locate(name, f"there's no {name}, and `btrc-build bind` writes it")]
        other = bind_scan.system_of_headers(conv, target, active_os(conventions.load_surface(loaded)))
    elif not wrong:
        files = [(name, False, path) for key in ("jar", "idl") for name in entry.get(key, ())
                 for path in locate(name, f"cannot locate {key} file '{name}'")]
        for name in entry.get("sdk-jar", ()):
            real = Path(os.path.realpath(os.path.join(sdk, name)))
            if not sdk:
                wrong.append(f"cannot locate sdk-jar '{name}' (SDKROOT unset)")
            elif os.path.isabs(name) or not real.is_relative_to(os.path.realpath(sdk)):
                wrong.append(f"sdk-jar '{name}' escapes SDKROOT")
            else:
                files += [(name, True, path) for path in locate(name, f"cannot locate sdk-jar '{name}'", sdk)]
    return files, convs, absent, [f"{entry['module']}: {why}" for why in wrong], other if other != target else ""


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
        compiler = conv.compiled_for(loaded.targets, system, flags, other * (system == other),
                                     job["processor"] * (system == target))
        folders = [part for d in job["quote_dirs"] for part in ("-iquote", d)]
        folders += [part for d in job["search_dirs"] for part in ("-isystem", d)]
        if not (job["native"] if system == target else not os.environ.get("SDKROOT")):
            flags = compiler.command[1:]
            folders += bind_scan.sdk_flags(compiler, job["cc"], system == (other or target))
        try:
            made = bind_c.read_files(replace(compiler, command=(job["cc"], *flags, *folders)), job["files"], wanted,
                                     named, sources, type_ranges, bool_type, statements)
            for source in sources if job.get("inside") else ():
                stays_inside(source, job["inside"])
            return made
        except BindingError as err:
            missing = isinstance(err, conventions.MissingHeader)
            if system == other or not (other and missing):
                said = str(err)
                if missing and said.startswith(bind_pp.MANIFEST):  # it has the name of a file, and the line in it
                    name, is_sdk, _ = job["files"][int(said.split(":")[1]) - 1]
                    said = f"cannot locate {'sdk-' * is_sdk}header '{name}'"
                raise BindingError(err.code, said + sdk_note(target, other)) from None
        finally:
            for source in sources:
                note_files(source, [Path(each).resolve() for each in own], [name for name, *_ in job["files"]], seen)


def stays_inside(source: bind_pp.Source, root: str) -> None:
    """A header of a package from a repository includes the package's own, and those that the compiler finds."""
    folders = [root, *(folder for folder, _ in source.folders)]
    for by, path in source.included:
        if by and by.is_relative_to(root) and not any(Path(path).is_relative_to(each) for each in folders):
            raise BindingError("E0144", f"{by.relative_to(root)} includes {path}, which is outside of its package")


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


def declared(each: dict):
    """One object of a tool's answer, which says of which kind it is."""
    kind = FOUND.get(each.pop("is", ""), dict)
    if kind is RawType and "variants" in each:
        each["variants"] = [(name, value) for value, name in enumerate(each["variants"])]
    return kind(**each)


def read_foreign(conv: conventions.Convention, store: str, names: list[str], paths: list[str]) -> RawUnit:
    """What tools/declaration-readers finds in files that aren't C headers: the functions and constants with these
    names, and the types that they need. No package that a tool is built from has a binding of such a file."""
    wanted = {"reader": conv.reader, "syntax": conv.syntax, "types": [*conv.type_maps], "names": names,
              "threads": conv.rules_of("thread")}
    try:
        [said] = tools.ask(store, "declaration-readers", json.dumps(wanted).encode(), *(
            part for path in paths for part in (os.fsencode(path), Path(path).read_bytes())))
    except tools.Refused as error:
        raise BindingError("E0144", ": ".join(error.args)) from None
    found = json.loads(said, object_hook=declared)
    return RawUnit(**{kind: dict(rows) for kind, rows in found.items()})


def read_unit(job: dict, loaded, surf: conventions.Surface, seen: tuple[dict, dict] = ({}, {}),
              statements: dict | None = None) -> tuple[conventions.Convention, conventions.RawUnit]:
    """Reads the foreign declarations of a job as a build does. `seen` gets the digest of each header, and the places
    without one. `statements` gets the tokens of each name's declaration."""
    all_convs = conventions.load_conventions(loaded, [(rel, Path(real)) for rel, real in job.get("conv_files", ())])
    if (conv := all_convs.get(job["conventions"])) is None:
        raise BindingError("E0144", f"unknown convention '{job['conventions']}'")
    if conv.reader != "c":
        paths = [real for _, _, real in job["files"]]
        return conv, read_foreign(conv, job["store"], job["symbols"], paths) if paths else RawUnit()
    c_reader = read_c(job, conv, _int_ranges(loaded), surf.part("module", "rawBool"), seen, statements)
    c_reader.unit.declared = [row for name, _, real in job["files"] if real for row in bind_pp.rows(real)]
    return c_reader.conv, c_reader.unit


def run_bind_job(job: dict) -> bytes:
    """Cached `"bind"` job: reads foreign declarations, classifies, emits safe `.btrc`. It also names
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
        extras_cfg, more = job.get("extras", {}), []
        tables = extras_cfg.get("tables", ())
        symbols = dict.fromkeys([*job["symbols"], *(name for table in tables for name in table["functions"]),
                                 *extras_cfg.get("error-text", ())])
        facts = bind_structs.Facts(extras_cfg.get("fields", {}), [each["handle"] for each in extras_cfg.get(
            "handle-arrays", ())], symbols)
        while True:  # the structs of the header, once the first classifier has said which types are known without them
            extras_cfg = {**extras_cfg, "records": [*more, *extras_cfg.get("records", ())]}
            aug_conv, _ = bind_cb.prepare_convention(conv, extras_cfg, surf, unit)
            valid_views = bind_cb.collect_views(extras_cfg, surf)
            clf = Classifier(job["module"], aug_conv, surf, unit, reserved, job.get("overrides", {}), byte_types,
                             int_types, signed_types, type_ranges, valid_views, extras_cfg.get("callbacks", ()), facts,
                             {name: t.layout[:2] for name, t in loaded.types.items() if t.layout is not None})
            if more or conv.reader != "c":
                break
            more, symbols = bind_structs.read(clf, list(symbols))
            if not more:
                break
        type_fields(clf, extras_cfg["records"])
        structs = [*bind_structs.write(clf, facts, extras_cfg["records"], float_types),
                   *bind_views.write(clf, facts, extras_cfg["records"])]
        classified = clf.classify_all(list(symbols), [(name, is_sdk) for name, is_sdk, _ in job["files"]])
        native_floats = frozenset(name for name, t in loaded.types.items()
                                  if t.mantissa is not None and t.mantissa >= 24)
        scalar_types = int_types | native_floats | frozenset({
            surf.part("module", "rawBool"), surf.part("module", "rawVoid"),
        })
        extra_blocks, cb_rep = bind_cb.emit_extras(
            surf, aug_conv, extras_cfg, classified, unit, reserved, scalar_types, type_ranges,
            signed_types, int_types, float_types, valid_views)
        name_errors(surf, classified.functions, extras_cfg.get("error-text", []))
        extra_blocks += structs
        facts.check()
        finalize_report(classified, aug_conv, job.get("overrides", {}), cb_rep)
        bind_load.arrange(classified, job.get("load", ()), tables, job["symbols"])
        skip_syn = frozenset(h.name for h in classified.handles.values() if h.is_synthetic)
        classes = {}
        if conv.reader == "c":  # only bindings of C headers have C types, and `resources` that name another's class
            classes = {h.name: class_facts(clf, h, extras_cfg.get("resources", {}).get(h.name, {}))
                       for h in classified.handles.values()}
            extra_blocks += bind_checks.emit_checks(surf, aug_conv, classified, unit, type_ranges,
                                                    extras_cfg.get("records", ()))
        made = {"report": classified.report_json, "diagnostics": [], "link_flags": classified.link_flags,
                "classes": classes,
                "source": bind_emit.emit_module(surf, aug_conv, classified, unit, float_types, type_ranges, skip_syn,
                                                extra_blocks)}
    except (BindingError, reader.LanguageError, OSError, ValueError, IndexError, KeyError) as err:
        code, name = (err.code, f"{job['module']}: ") if isinstance(err, BindingError) else ("E0144", "")
        note = sdk_note(job["target"], job["other"]) if conv and conv.foreign else ""
        made = {"diagnostics": stated([f"{name}{err}{note}"], code)}
    return json.dumps({**made, "files": {str(path): each for path, each in read.items()},
                       "absent": [str(path) for path in absent]}).encode()


def class_facts(clf: Classifier, h: conventions.HandleSpec, spec: dict) -> dict:
    """What two bindings that share a class have to agree on, and what each C type is that the class holds."""
    return {"raw type": h.raw_type, "ownership": h.ownership, "retain": h.retain, "release": h.release,
            "memory": h.memory, "closes": h.closes, "send": h.send, **{
                f"C type {each}": c_name(clf, conventions.RawTypeRef(each, each))
                for each in spec.get("types", [h.name]) if each in clf.unit.types}}


def disagreements(name: str, own: tuple[str, dict], other: tuple[str, dict | None]) -> list[str]:
    """What is wrong with a class that a binding takes from another one, each with its module and what it says."""
    if other[1] is None:
        return [f"{other[0]} has no resource '{name}', which {own[0]} takes from it"]
    return [f"'{name}' has the {fact} '{said}' in {own[0]}, and '{other[1][fact]}' in {other[0]}"
            for fact, said in own[1].items() if other[1].get(fact, said) != said]


def job_of(run, root: str, entry: dict, target: str, inputs: tuple[list, list, str], native: bool) -> dict:
    """What a worker needs to read the headers of an entry, and to write its module."""
    files, convs, other = inputs
    return {**run.base, "target": target, "other": other, "module": entry["module"],
            "conventions": entry.get("conventions", ""), "files": files, "conv_files": convs,
            "search_dirs": [str(Path(root) / d) for d in entry.get("include-dirs", [])],
            "quote_dirs": [root] if entry.get("header") else [], "symbols": list(entry.get("symbols", ())),
            "overrides": dict(entry.get("overrides", {})), "extras": {k: entry[k] for k in EXTRAS if k in entry},
            "flags": run.flags, "cc": run.inputs.cc, "native": native, "load": entry.get("load", []),
            "inside": root if run.fetched(root) else ""}


def bind_entry(run, root: str, _, host: str, entry_json: str):
    """Query generator executing one `[[native.bindings]]` entry in parallel on `Pool`."""
    entry = json.loads(entry_json)
    mod_name = entry["module"]
    if "declarations" in entry:  # what `btrc-build bind` wrote from the headers, which can be on another computer
        entry |= {"header": [], "sdk-header": []}
    if entry.get("sdk-header") or entry.get("header") or entry.get("sdk-jar"):
        yield [("sdkroot",)]
    if (entry.get("sdk-header") or entry.get("header") or "declarations" in entry) and run.inputs.cc is None:
        why = f"{mod_name}: {run.no_compiler()}, and a binding's headers are read with the one that builds the program"
        return {"diagnostics": stated([why], "E0147")}
    run.settle()  # the job runs the compiler
    known = conventions.load_surface(run.language).part("host", "targets").split(",")
    target = host if host in known else run.target.name
    files, convs, absent, wrong, other = resolve_inputs(root, entry, run.language, target)
    asks = any(entry.get(each) for each in ("idl", "jar", "sdk-jar"))  # a tool, which is one of the inputs then
    paths = [real for _, real in convs] + ([] if wrong else [real for _, _, real in files]) + asks * tools.tool_files()
    run.stamp(paths)
    digests = yield [("file", p) for p in paths + absent]
    if wrong:
        return {"diagnostics": stated(wrong), "deps": paths, "absent": absent}
    [compiler] = (yield [("toolchain",)]) if run.compiles and run.foreign else [{}]
    native = compiler.get("ok", not run.foreign)
    job = job_of(run, root, entry, target, (files, convs, other), native)
    custom_inc, quote_dirs = job["search_dirs"], job["quote_dirs"]
    bkey = key("bind", run.identity, run.compiler, native, host, run.inputs.processor, run.flags, mod_name, entry_json,
               [rel for rel, _ in convs], digests, custom_inc, quote_dirs, os.environ.get("SDKROOT", ""), other)
    found = None
    while True:  # a result names the headers that it depends on, and counts only for the files that it read
        reads = {path: run.stamps.get(path) for path in paths}
        res = json.loads((yield Job("bind", mod_name, run_bind_job, job, bkey, process=asks, reads=reads)))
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
    for module, other in entry["shares"].items() if not res["diagnostics"] else ():
        [made] = yield [("bind entry", *other)]
        for name in entry["resources"].keys() & res["classes"].keys() if "classes" in made else ():
            if entry["resources"][name].get("module") == module:
                res["diagnostics"] += stated(disagreements(name, (mod_name, res["classes"][name]),
                                                           (module, made["classes"].get(name))))
    if res["diagnostics"]:
        return {"diagnostics": res["diagnostics"], "deps": paths, "absent": absent}
    btrc_path = str(out_dir / f"{mod_name}.{run.language.name}")
    src_bytes = res["source"].encode("utf-8")
    run.write(btrc_path, src_bytes)
    run.loaded[btrc_path] = src_bytes
    # A library's own headers needn't be strict C11, as the system's needn't.
    inc_flags = (["-iquote", root] if quote_dirs else []) + [part for d in custom_inc for part in ("-isystem", d)]
    return {"digest": digest(src_bytes), "deps": paths, "absent": absent, "link_flags": res["link_flags"],
            "local_inc": [inc_flags, found, [*res["files"]]] if entry.get("sdk-header") or quote_dirs else None,
            "classes": res["classes"], "diagnostics": []}


def shared_classes(run, root: str, entries: dict, entry: dict):
    """Gives each class that an entry takes from another binding what that one says of it. The results are the entries
    of these bindings by the names of their modules, and what is wrong."""
    [package] = yield [("package", root)]
    found, wrong, resources = {}, [], entry.get("resources", {})
    for name, spec in resources.items():
        if not (module := spec.get("module")):
            continue
        at = max(((used, folder) for used, folder, _ in package["uses"] if f"{module}.".startswith(f"{used}.")),
                 default=("", root))[1]
        others = entries if at == root else (yield [("bindings", at)])[0]["entries"]
        other = next((each for each in others.values() if each[0] == module), None)
        said = json.loads(other[2]).get("resources", {}).get(name, {}) if other else {}
        if other is None or len(spec) > 1 or "module" in said:
            wrong.append(f"'{name}' of '{entry['module']}': " + (
                f"no binding above and no package in 'uses' has the module '{module}'" if other is None else
                f"it is a resource of '{said['module']}', not of '{module}'" if "module" in said else
                f"what holds for the resource stands with '{module}', and here only 'module'"))
            continue
        found[module] = [at, *other]
        entry["resources"] = {**entry["resources"], name: {**said, "module": module}}
    return found, wrong


def bindings(run, root: str):
    """What makes each binding module of a package, and the modules that its platform files are. The package that is
    built has all of its bindings made. One of another package is made for the first module that imports it."""
    surf = conventions.load_surface(run.language)
    host = active_os(surf, run.target.name)
    found, libraries, files = yield [("manifest", root), ("libraries", root), ("files", root)]
    active, wrong = entries_of(found["data"], host, surf)
    names, more = platform_files(root, found["data"], host, files)
    wrong += more + [f"invalid platform module name '{name}'" for name in names.values()
                     if name and run.unnamed(name.split(".")) is not None]
    entries, shares, folder = {}, {}, bind_dir(run, root)
    for entry in active if not wrong else ():
        name = entry["module"]
        path = os.path.join(folder, f"{name}.{run.language.name}")
        if path in entries or run.unnamed(name.split(".")) is not None:
            wrong.append(f"{'duplicate binding module' if path in entries else 'invalid binding module name'} '{name}'")
            continue
        entry["include-dirs"] = [*entry.get("include-dirs", ()), *libraries["includes"].get(name, ())]
        entry["load"] = libraries["files"].get(name, [])
        entry["shares"], more = yield from shared_classes(run, root, entries, entry)
        entries[path], shares[path] = [name, host, json.dumps(entry, sort_keys=True)], [*entry["shares"]]
        wrong += more
    diagnostics = found["diagnostics"] + stated(wrong)
    if root == run.package:
        made = yield [("bind entry", root, *each) for each in entries.values()]
        diagnostics += [each for one in made for each in one["diagnostics"]]
        entries = {path: entries[path] for path, one in zip(entries, made) if "digest" in one}
    return {"entries": entries, "shares": shares, "names": names, "diagnostics": diagnostics}


def link_flags(run):
    """What the bindings of the built package need of the linker, and then those that the program uses of others."""
    *bound, reach = yield [*(("bindings", root) for root in run.roots), ("reachable",)]
    (*others, own), reach = zip(run.roots, bound), {*reach}
    made = yield [("bind entry", root, *each) for root, one in (own, *others)
                  for path, each in one["entries"].items() if root == run.package or path in reach]
    return dedup_link_flags(each.get("link_flags", ()) for each in made)


RULES = {"bindings": bindings, "bind entry": bind_entry, "link flags": link_flags}
