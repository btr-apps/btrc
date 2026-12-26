"""Binding manifest loader, cached `"bind"` job, and Salsa queries.

Parses `btrc.toml` (`[[native.bindings]]`), resolves headers/jars/idls and
recursive `#include`s, and runs readers + classifier + `bind_emit.emit_module` in parallel workers.
"""

import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

from . import (bind_cb, bind_checks, bind_emit, bind_headers, bind_load, bind_structs, bind_views, conventions, jobs,
               reader, tools)
from .bind_classify import Classifier
from .bind_com import c_name
from .bind_emit import emit_module  # noqa: F401
from .bind_shared import dedup_link_flags, finalize_flags
from .bind_resources import name_errors
from .conventions import BindingError, RawUnit
from .scheduler import Again, Job
from .store import digest, key

READERS = "declaration-readers", "binder", "tool-requests"  # the tools that a binding needs, and what they use
EXTRAS = ("resources", "errors", "error-text", "infallible", "handle-arrays", "callbacks", "delegates",
          "com-sinks", "fields", "tables", "thread")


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
    """The entry for one system. What `on.<system>` lists comes after the rest, and its texts replace the entry's. Each
    closure that says no thread gets the entry's."""
    out = {k: v for k, v in entry.items() if k != "on"}
    for k, more in entry.get("on", {}).get(system, {}).items():
        out[k] = {**out.get(k, {}), **more} if isinstance(more, dict) else [*out.get(k, ()), *more] if isinstance(
            more, list) else more
    for k in {"callbacks", "delegates", "com-sinks"} & out.keys() if "thread" in out else ():
        out[k] = [each if each.get("realtime") else {"thread": out["thread"], **each} for each in out[k]]
    return out


def _own_convention(entry: dict, system: str, surf: conventions.Surface) -> str:
    """The convention of the system's own headers, or of its Java classes."""
    own = dict(each.strip().split(":") for each in surf.part("host", "conventions").split(","))
    return own.get("java" if entry.keys() & {"jar", "sdk-jar"} else system, "")


def stated(wrong: list[str], code: str = BindingError.code) -> list[list]:
    return [["btrc.toml", 0, 0, code, why] for why in wrong]


def entries_of(data: dict, host: str, surf: conventions.Surface) -> tuple[list[dict], list[str]]:
    """The `[[native.bindings]]` of a manifest that are for one system, and what is wrong with them."""
    found = data.get("native", {}).get("bindings", ())
    wrong = [f"'{each['module']}' has '{name}' in '{key}' and again in 'on.{system}'"
             for each in found for system, more in each.get("on", {}).items() for key, part in more.items()
             if type(part) is not str for name in sorted(_names(part) & _names(each.get(key, ())))]
    return [{"conventions": _own_convention(each, host, surf), **entry_on(each, host)} for each in found
            if host in (each.get("os") or [host])], wrong


def platform_files(root: str, data: dict, host: str, files: list[str]) -> tuple[dict[str, str], dict, list[str]]:
    """The module that each platform file is if it isn't named after it, "" for a file of other systems, what an error
    says of the systems of each module or file that is for others alone, and what is wrong."""
    names, wrong, others = {}, [], {}
    for each in data.get("native", {}).get("bindings", ()):
        if host not in each.get("os", [host]):
            others.setdefault(each["module"], []).extend(each["os"])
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
                others.setdefault(each.get("module", path), []).extend(each["os"])
                continue
            names[path] = each.get("module")
            if path not in files:
                wrong.append(f"cannot locate platform module '{file}'")
    return {path: name for path, name in names.items() if name is not None}, {
        name: f"{host}: it is for {', '.join(dict.fromkeys(each))}" for name, each in others.items()}, wrong


def resolve_inputs(root: str, entry: dict, loaded, target: str = "") -> tuple[
        list[tuple[str, bool, str]], list[tuple[str, str]], list[str], list[str], str]:
    """The files that an entry names, each with whether it is the SDK's and where it is, its conventions, the places
    where one isn't, and what is wrong. The last result is the system whose SDK is there, if that isn't `target`."""
    files, absent, wrong, conv, other, sdk = [], [], [], None, target, os.environ.get("SDKROOT", "")

    def locate(name: str, why: str, folder: str = root) -> list[str]:
        if os.path.isfile(path := os.path.realpath(os.path.join(folder, name))):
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
    takes |= {"cxx": takes["c"], "winmd": takes["idl"]}
    wrong += [f"'{key}' is not valid for '{conv.reader}' conventions" for keys in takes.values() for key in keys
              if conv and entry.get(key) and key not in takes[conv.reader]]
    if not wrong and takes[conv.reader] == takes["c"]:  # the compiler finds the headers
        files += [(name, key == "sdk-header", "") for key in takes["c"] for name in entry.get(key, ())]
        files += [(name, False, path) for name in entry.get("declarations", ())
                  for path in locate(name, f"there's no {name}, and `btrc-build bind` writes it")]
        other = bind_headers.system_of_headers(conv, target, active_os(conventions.load_surface(loaded)))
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
                files += [(name, True, path) for each in conv.syntax.get("java_versions", ()) for path in locate(
                    each, f"there's no {each} beside '{name}', and it says what an older system hasn't", real.parent)]
    return files, convs, absent, [f"{entry['module']}: {why}" for why in wrong], other if other != target else ""


def not_for(run, target: str, why: str) -> str:
    """Says that this computer has no headers of the target: its compiler is for another system, and so is the SDK."""
    cc = f"{' '.join(run.inputs.cc)} makes no programs for it" if run.inputs.cc else run.no_compiler()
    return f"the headers of {target} can't be read, because {cc}: {why}"


def sdk_note(target: str, other: str) -> str:
    """Says after an error of the headers which ones were there."""
    sdk = os.environ.get("SDKROOT", "")
    return ("" if not other else f" (SDKROOT needs the SDK of {target}, and {sdk} has the headers of {other})" if sdk
            else f" (SDKROOT isn't set, and needs the SDK of {target})")


def read_c(job: dict, conv: conventions.Convention, type_ranges: dict, bool_type: str,
           seen: tuple[dict, dict], statements: dict | None) -> tuple[conventions.Convention, RawUnit]:
    """Reads the headers of a job as the C compiler for its target does. Without that one, another compiler reads the
    target's SDK. If only the SDK of another system is there, a header can have nothing from one."""
    target, other = job["target"], job["other"]
    wanted = {*job["symbols"], *(each["name"] for each in job["extras"].get("delegates", ()))}  # no C header has one
    named = set(re.findall(r"\w+", json.dumps([job["extras"], job["overrides"]])))
    own, sources = [*job["quote_dirs"], *job["search_dirs"]], []
    loaded, flags = jobs.language({**job, "target": target}), job["flags"]
    # Another compiler defines the macros of this computer, which only the table of its own target names.
    tables = loaded.targets if job["native"] else jobs.language({**job, "target": ""}).targets | loaded.targets
    compiler = conv.compiled_for(tables, target, flags, job["processor"])
    folders = [part for d in job["quote_dirs"] for part in ("-iquote", d)]
    folders += [part for d in job["search_dirs"] for part in ("-isystem", d)]
    if not job["native"]:
        flags = compiler.command[1:]
        folders += bind_headers.sdk_flags(compiler, job["cc"], not other)
    try:
        made = bind_headers.read_files(
            replace(compiler, command=(*job["cc"], *flags, *folders)), job["files"], wanted, named, sources,
            type_ranges, bool_type, statements)
        for source in sources if job.get("inside") else ():
            stays_inside(source, job["inside"])
        return made
    except BindingError as err:
        said = str(err)
        if isinstance(err, conventions.MissingHeader) and said.startswith(bind_headers.MANIFEST):
            name, is_sdk, _ = job["files"][int(said.split(":")[1]) - 1]  # it has the name of a file, and the line in it
            said = f"cannot locate {'sdk-' * is_sdk}header '{name}'"
        raise BindingError(said + sdk_note(target, other)) from None
    finally:
        for source in sources:
            note_files(source, [Path(each).resolve() for each in own], [name for name, *_ in job["files"]], seen)


def stays_inside(source: bind_headers.Source, root: str) -> None:
    """A header of a package from a repository includes the package's own, and those that the compiler finds."""
    folders = [Path(root).resolve(), *(folder.resolve() for folder, _ in source.folders)]
    for by, path in source.included:
        if (by is None or by.is_relative_to(root)) and not any(
                Path(path).resolve().is_relative_to(each) for each in folders):
            who = by.relative_to(root) if by else bind_headers.MANIFEST
            raise BindingError(f"{who} includes {path}, which is outside of its package")


def note_files(source: bind_headers.Source, own: list[Path], names: list[str], seen: tuple[dict, dict]) -> None:
    """Notes the files that were read, each with its digest, and the places where a header that one asks for isn't. In
    the binding's `own` folders that's any header, and in others the ones that `__has_include` names."""
    folders = [*((each, False) for each in own), *source.folders]
    asked = {(None, name) for name in names}
    for path in source.files:
        text = path.read_bytes()
        seen[0][path] = digest(text)
        asks = bind_headers.NAMED if any(path.is_relative_to(each) for each in own) else bind_headers.ASKED
        asked |= {(path.parent, name.decode(errors="replace")) for name in asks.findall(text)}
    for near, name in sorted(asked, key=str):  # so that a job gives the same bytes each time
        head, _, rest = name.partition("/")
        for folder, framework in [(near, False)] * (near is not None) + folders:
            place = folder / f"{head}.framework" / "Headers" / rest if framework else folder / name
            if place not in seen[1] and not place.exists():
                seen[1][place] = None


def request_of(conv: conventions.Convention, names: list[str], module="") -> dict:
    """What a tool has to know to read files that aren't C headers: the functions and constants with these names are
    wanted, and the types that they need, or the files of a package with this name."""
    return {"reader": conv.reader, "syntax": conv.syntax, "types": [*conv.type_maps], "names": names,
            "threads": conv.rules_of("thread"), "module": module}


def read_foreign(conv: conventions.Convention, names: list[str], paths: list[str]) -> RawUnit:
    """The declarations in such files. No package that a tool is built from has a binding of one."""
    wanted = json.dumps(request_of(conv, names)).encode()
    return RawUnit(*map(bind_headers.Rows, bind_headers.ask(conv, "declaration-readers", wanted, *(
        part for path in paths for part in (os.fsencode(path), Path(path).read_bytes())))))


def read_unit(job: dict, loaded, surf: conventions.Surface, seen: tuple[dict, dict] = ({}, {}),
              statements: dict | None = None) -> tuple[conventions.Convention, conventions.RawUnit]:
    """Reads the foreign declarations of a job as a build does. `seen` gets the digest of each header, and the places
    without one. `statements` gets the tokens of each name's declaration."""
    all_convs = conventions.load_conventions(loaded, [(rel, Path(real)) for rel, real in job.get("conv_files", ())])
    conv = replace(all_convs[job["conventions"]], store=job["store"])
    conv = bind_load.for_system(conv, job["target"], [*job["flags"], *(
        text for row in loaded.targets[job["target"]].target.all("predefined") for text in row.texts())])
    if conv.reader != "c":
        paths = [real for _, _, real in job["files"]]
        overrides = [f"-{owner}.{method['selector']}" for each in job.get("extras", {}).get("delegates", ())
                     for owner in (*each.get("protocols", ()), *filter(None, [each.get("super")]))
                     for method in each.get("methods", ())]
        return conv, read_foreign(conv, [*job["symbols"], *overrides], paths) if paths else RawUnit()
    conv, unit = read_c(job, conv, surf.ranges, surf.part("module", "rawBool"), seen, statements)
    unit.declared = [row for *_, real in job["files"] if real for name, row in bind_headers.rows(real).items()
                     if name not in conv.syntax["c_library"]]
    return conv, unit


def module_of(job: dict, surf: conventions.Surface, conv: conventions.Convention, unit: RawUnit) -> dict:
    """The module of a binding, from what its files declare: its text, and what the linker and other bindings need."""
    if conv.reader in ("java", "idl"):
        return bind_emit.made_by_tool(surf, conv, job, unit)
    extras, more, tables = job["extras"], [], job["extras"].get("tables", ())
    symbols = dict.fromkeys([*job["symbols"], *(name for table in tables for name in table["functions"]),
                             *extras.get("error-text", ())])
    facts = bind_structs.Facts(extras.get("fields", {}), [each["handle"] for each in extras.get(
        "handle-arrays", ())], symbols)
    while True:  # the structs of the header, once the first classifier has said which types are known without them
        extras = {**extras, "structs": more}
        aug_conv = bind_cb.prepare_convention(conv, extras, surf, unit)
        clf = Classifier(job["module"], aug_conv, surf, unit, job["overrides"], extras.get("callbacks", ()), facts,
                         extras.get("thread", ""))
        if more or conv.reader != "c":
            break
        more, symbols = bind_structs.read(clf, list(symbols))
        if not more:
            break
    structs = bind_structs.write(clf, more, bind_views.ViewWriter)
    classified = clf.classify_all(list(symbols), [(name, is_sdk) for name, is_sdk, _ in job["files"]])
    extra_blocks = bind_cb.emit_extras(surf, aug_conv, extras, classified, unit)
    name_errors(surf, classified.functions, extras.get("error-text", []))
    extra_blocks += structs
    facts.check()
    finalize_flags(classified, aug_conv)
    bind_load.arrange(classified, unit, job.get("load", ()), tables, job["symbols"])
    classes = {}
    if conv.reader == "c":  # only bindings of C headers have C types, and `resources` that name another's class
        classes = {h.name: class_facts(clf, h, extras.get("resources", {}).get(h.name, {}))
                   for h in classified.handles.values()}
        extra_blocks += bind_checks.emit_checks(surf, aug_conv, classified, unit, more)
    return {"link_flags": classified.link_flags, "classes": classes,
            "source": bind_emit.emit_module(surf, aug_conv, classified, unit, extra_blocks)}


def run_bind_job(job: dict) -> bytes:
    """Cached `"bind"` job: reads foreign declarations, classifies, emits safe `.btrc`. It also names
    the headers that it read, each with its digest, and the places where it looked for one."""
    if os.environ.get("BTRC_TOOL"):  # no tool can write what the binder itself reads and writes with
        for own in [Path(real).with_suffix(".binding") for *_, real in job["files"] if real]:
            if own.is_file():
                return json.dumps({"diagnostics": [], "link_flags": [], "classes": {}, "source": own.read_text(),
                                   "files": {}, "absent": []}).encode()
    loaded, read, absent = jobs.language(job), {}, {}
    surf = conventions.load_surface(loaded)
    try:
        made = {"diagnostics": [], **module_of(job, surf, *read_unit(job, loaded, surf, (read, absent)))}
    # An OSError isn't among them: the store would give it back after the disk is all right again.
    except (BindingError, reader.LanguageError, ValueError, IndexError, KeyError) as err:
        name = f"{job['module']}: " if isinstance(err, BindingError) else ""
        made = {"diagnostics": stated([f"{name}{err}"])}
    return json.dumps({**made, "files": {str(path): each for path, each in read.items()},
                       "absent": [str(path) for path in absent]}).encode()


def class_facts(clf: Classifier, h: conventions.HandleSpec, spec: dict) -> dict:
    """What two bindings that share a class have to agree on, and what each C type is that the class holds."""
    return {"raw type": h.raw_type, "ownership": h.ownership, "retain": h.retain, "release": h.release,
            "memory": h.memory, "closes": h.closes or bool(h.closer), "send": h.send, **{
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
    if reads := entry.get("sdk-header") or entry.get("header") or entry.get("sdk-jar"):
        yield [("sdkroot",)]
    if (entry.get("sdk-header") or entry.get("header") or "declarations" in entry) and run.inputs.cc is None:
        why = f"{run.no_compiler()}, and a binding's headers are read with the one that builds the program"
        return {"diagnostics": stated([why + f". {run.advice}" * run.foreign], "E0147")}
    yield [("compiler",)]  # another one can have other macros and other headers
    run.settle()  # the job runs it
    known = conventions.load_surface(run.language).part("host", "targets").split(",")
    target = host if host in known else run.target.name
    files, convs, absent, wrong, other = resolve_inputs(root, entry, run.language, target)
    paths = [real for _, real in convs] + ([] if wrong else [real for _, _, real in files]) + tools.tool_files(READERS)
    run.stamp(paths)
    digests = yield [("file", p) for p in paths + absent]
    if wrong:
        return {"diagnostics": stated(wrong), "deps": paths, "absent": absent}
    [compiler] = (yield [("toolchain",)]) if run.probe and run.foreign and run.inputs.cc and reads else [{}]
    if native := compiler.get("ok", not run.foreign):
        other = ""  # the compiler itself finds the target's headers
    elif other and any(is_sdk for _, is_sdk, _ in files):
        return {"diagnostics": stated([not_for(run, target, compiler.get("why") or run.advice)], "E0147"),
                "deps": paths, "absent": absent}
    job = job_of(run, root, entry, target, (files, convs, other), native)
    bkey = key("bind", run.identity, run.tools[2], native, host, run.inputs.processor, run.flags, mod_name, entry_json,
               [rel for rel, _ in convs], digests, job["search_dirs"], job["quote_dirs"],
               os.environ.get("SDKROOT", ""), other)
    found = None
    while True:  # a result names the headers that it depends on, and counts only for the files that it read
        reads = {path: run.stamps.get(path) for path in paths}
        res = json.loads((yield Job("bind", mod_name, jobs.bind, job, bkey, reads=reads)))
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
    for module, other in entry["shares"].items() if not res["diagnostics"] else ():
        [made] = yield [("bind entry", *other)]
        for name in entry["resources"].keys() & res["classes"].keys() if "classes" in made else ():
            if entry["resources"][name].get("module") == module:
                res["diagnostics"] += stated(disagreements(name, (mod_name, res["classes"][name]),
                                                           (module, made["classes"].get(name))))
    if res["diagnostics"]:
        return {"diagnostics": res["diagnostics"], "deps": paths, "absent": absent}
    btrc_path, src_bytes = str(out_dir / f"{mod_name}.{run.language.name}"), res["source"].encode("utf-8")
    run.write(btrc_path, src_bytes)
    run.loaded[btrc_path] = src_bytes
    # A library's own headers needn't be strict C11, as the system's needn't.
    inc_flags = (["-iquote", root] if job["quote_dirs"] else []) + [
        part for d in job["search_dirs"] for part in ("-isystem", d)]
    return {"digest": digest(src_bytes), "deps": paths, "absent": absent, "link_flags": res["link_flags"],
            "local_inc": [inc_flags, found, [*res["files"]]] if entry.get("sdk-header") or job["quote_dirs"] else None,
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
    """What makes each binding module of a package, and the modules that its platform files are. A module is made for
    the first one that imports it, and all of those in the package that is built."""
    surf = conventions.load_surface(run.language)
    host = active_os(surf, run.target.name)
    found, libraries, files = yield [("manifest", root), ("libraries", root), ("files", root)]
    active, wrong = entries_of(found["data"], host, surf)
    names, others, more = platform_files(root, found["data"], host, files)
    wrong += more + [f"invalid platform module name '{name}'" for name in names.values()
                     if name and run.unnamed(name.split(".")) is not None]
    entries, shares, folder = {}, {}, bind_dir(run, root)
    for entry in active if not wrong else ():
        name = entry["module"]
        if entry.get("declarations", ("",))[0].endswith("btrc.toml"):  # `btrc-build bind` makes this package
            continue
        path = os.path.join(folder, f"{name}.{run.language.name}")
        if path in entries or run.unnamed(name.split(".")) is not None:
            wrong.append(f"{'duplicate binding module' if path in entries else 'invalid binding module name'} '{name}'")
            continue
        entry["include-dirs"] = [*entry.get("include-dirs", ()), *libraries["includes"].get(name, ())]
        entry["load"] = libraries["files"].get(name, [])
        entry["shares"], more = yield from shared_classes(run, root, entries, entry)
        entries[path], shares[path] = [name, host, json.dumps(entry, sort_keys=True)], [*entry["shares"]]
        wrong += more
    return {"entries": entries, "shares": shares, "names": names, "others": others,
            "diagnostics": found["diagnostics"] + stated(wrong)}


def link_flags(run):
    """What the bindings of the built package need of the linker, and then those that the program uses of others."""
    *bound, reach = yield [*(("bindings", root) for root in run.roots), ("reachable",)]
    (*others, own), reach = zip(run.roots, bound), {*reach}
    made = yield [("bind entry", root, *each) for root, one in (own, *others)
                  for path, each in one["entries"].items() if root == run.package or path in reach]
    return dedup_link_flags(each.get("link_flags", ()) for each in made)
