"""The libraries that a package's manifest names. A program opens those with `load` when it runs, and is linked with the
rest. What the C compiler takes for each kind is `@flags` of the target."""

import json
import os
import re
import shlex
from pathlib import Path

from . import bind_gen, conventions, jobs, toolchain
from .build import executable_on_path, joined, stamp_of
from .manifest import MANIFEST, line_of, manifest
from .queries import as_rules
from .run import BuildError
from .scheduler import Job
from .store import digest, key

WAYS = ("load", "system", "framework", "pkg-config", "file", "sources")


def libraries(run, root: str):
    """What a manifest says for this build's system: the files that each module opens, the folders where the headers of
    each module are, and the libraries that the program is linked with if it uses one of their modules."""
    [found] = yield [("manifest", root)]
    native, system = found["data"].get("native", {}), bind_gen.active_os(conventions.load_surface(run.language),
                                                                         run.target.name)
    bound = {each.get("module"): system in each.get("os", [system]) for each in native.get("bindings", ())}
    file = os.path.join(root, "btrc.toml")
    out = {"files": {}, "includes": {}, "links": [], "diagnostics": [], "deps": [], "absent": []}
    for n, entry in enumerate(native.get("libraries", ())):
        if system not in entry.get("os", [system]):
            continue
        whole, more = bind_gen.entry_on(entry, system), entry.get("on", {}).get(system, {})
        ways = [way for way in WAYS if way in more] or [way for way in WAYS if way in entry]
        modules, way = whole.get("modules", []), ways[0] if ways else ""
        wrong = [("modules", f"no [[native.bindings]] of this package makes '{module}'"
                  if module not in bound else f"two libraries have the functions of '{module}'")
                 for module in modules if module not in bound or module in out["files"]]
        if len(ways) != 1 and (ways or not modules or any(map(bound.get, modules))):
            wrong.append((way, f"a library has one of {', '.join(WAYS)}, and this one has "
                               f"{' and '.join(ways) or 'none'} for {system}"))
        out["files"] |= dict.fromkeys(modules, whole.get("load", []) if way == "load" else [])
        if ways and way != "load" and not wrong:
            link = {"modules": modules, "flags": [], "files": [], "beside": [], "sources": []}
            for value in whole[way] if way == "sources" else [whole[way]]:
                wrong += [(way, why) for why in (yield from linked_with(run, root, way, value, whole, link, out))]
            out["links"].append(link)
            out["includes"] |= dict.fromkeys(modules, [flag[2:] for flag in link["flags"] if flag[:2] == "-I"])
        out["diagnostics"] += [[run.display(file), line_of(run.read(file), ("native", "libraries", n, part)), 1,
                                "E0144", why] for part, why in wrong]
    return out


def target(run):
    """The target that says how a library is linked: the build's own, or this computer's in a build for plain C."""
    system = bind_gen.active_os(conventions.load_surface(run.language), run.target.name)
    return run.target if run.target.extends else jobs.target_of({**run.base, "target": system}, lazy=True)


def linked_with(run, root: str, way: str, value: str, entry: dict, link: dict, out: dict):
    """Adds to `link` what the C compiler takes for one library, and returns what is wrong with it."""
    if "{processor}" in value:
        yield [("compiler",)]  # which knows for which processor it makes programs, if the build doesn't say it
        cc, names = run.inputs.cc, target(run).processors
        own = run.inputs.processor or cc and toolchain.start([*cc, "-dumpmachine"]).stdout.partition("-")[0]
        value = value.replace("{processor}", own if own in names else next(iter(names), "{processor}"))
    path = os.path.join(root, value)
    if way == "pkg-config":
        yield [("compiler",)]  # the environment, which says where pkg-config looks, is a part of it
        if not executable_on_path(way):
            return [f"'{value}' needs {way}, which isn't on the PATH"]
        flags, folder = (toolchain.start([way, *what, value])
                         for what in (("--cflags", "--libs"), ("--variable=pcfiledir",)))
        if flags.returncode:
            return [f"{way} doesn't have '{value}': {flags.stderr.strip().splitlines()[-1]}"]
        link["flags"] += shlex.split(flags.stdout)
        path = os.path.join(folder.stdout.strip(), f"{value}.pc")
    elif way in ("system", "framework"):
        link["flags"] += (flags := [flag.format(name=value) for flag in target(run).flags_of(way)])
        return [] if flags else [f"{target(run).name} has no {way}"]
    run.stamp([path])
    [there] = yield [("file", path)]
    out["deps" if there else "absent"].append(path)
    if not there:
        return [f"there's no file '{value}'"]
    if way == "file":
        data = Path(path).read_bytes()
        archive, (name, *starts) = data.startswith(b"!<arch>\n"), target(run).flags_of("library") or [""]
        if not archive and not data.startswith(tuple(map(bytes.fromhex, starts))):
            # A text can be a script for the linker, which could do anything.
            return [f"'{value}' isn't a library for {target(run).name}"]
        if not archive and f"{(name := name.format(name=os.path.basename(path)))}\0".encode() not in data:
            return [f"'{value}' doesn't have the name {name} in it, so a program wouldn't find it"]
        link["flags"] += [path] if archive else [flag.format(path=path) for flag in target(run).flags_of("beside")]
        link["files"].append(path)
        link["beside"] += [path] * (not archive)
    elif way == "sources":
        if bad := [k for k in entry.get("defines", ()) if not re.fullmatch(r"[A-Za-z_]\w*", k)]:
            return [f"invalid define name '{bad[0]}'"]
        flags = [*(f"-I{os.path.join(root, each)}" for each in entry.get("include-dirs", ())),
                 *(f"-D{name}={text}" for name, text in entry.get("defines", {}).items())]
        link["sources"].append(["c source", root, value, json.dumps(flags)])
    return []


def linked(run):
    """What the link of the program takes for the libraries whose modules it uses."""
    table, reachable, *found = yield [("table",), ("reachable",), *(("libraries", root) for root in run.roots)]
    used = [link for each in found for link in each["links"] if not link["modules"]
            or any(table["names"].get(module) in reachable for module in link["modules"])]
    objects = yield [tuple(source) for link in used for source in link["sources"]]
    beside: dict[str, str] = {}
    for path in (path for link in used for path in link["beside"]):
        if beside.setdefault(name := os.path.basename(path), path) != path:
            raise BuildError("E0144", f"{beside[name]} and {path} can't both be beside the program")
    files = [path for link in used for path in link["files"]]
    digests = yield [("file", path) for path in files]
    folder = os.path.join(run.output, "bin", joined(run.target_name, run.profile))
    for name, path in beside.items():
        run.write(os.path.join(folder, name), Path(path).read_bytes(), executable=True)
    rpath = [flag.format(name=table["packages"][run.package]) for flag in target(run).flags_of("rpath") if beside]
    [got] = yield [("brought",)]
    return {"objects": objects, "flags": [*(flag for link in used for flag in link["flags"]), *rpath],
            "files": files, "digests": digests, "beside": [os.path.join(folder, name) for name in beside],
            "brought": got["links"]}


def exact_disk_path(root: str, rel: str) -> tuple[str | None, str | None]:
    """Resolves `rel` under `root` requiring every segment to match disk case; returns `(exact, actual_rel)`."""
    cur, actual = root, []
    for part in rel.split("/"):
        if not part or part in (".", ".."):
            return None, None
        try:
            entries = os.listdir(cur)
        except OSError:
            return None, None
        if part in entries:
            actual.append(part)
            cur = os.path.join(cur, part)
        elif (match := next((each for each in entries if each.lower() == part.lower()), None)) is not None:
            actual.append(match)
            cur = os.path.join(cur, match)
        else:
            return None, None
    found = "/".join(actual)
    return (cur, found) if found == rel else (None, found)


def app_file_roots(run, said: dict) -> list[str]:
    """Packages whose `[app] files` live at the root of `Files`: the built package if it has `[app]`, else a single
    reachable dependency that has `[app] files` (so a `tests/` package finds its app's files)."""
    if "app" in said.get(run.package, {}).get("data", {}):
        return [run.package]
    apps = [root for root, each in said.items() if each["data"].get("app", {}).get("files")]
    return apps if len(apps) == 1 else []


def brought(run):
    """Validates and enumerates `[app] files` and reachable `[package] files`, returning symlink `links`, exact-case
    `available` paths, and manifest `diagnostics`."""
    table, reachable = yield [("table",), ("reachable",)]
    packages = sorted({table["owner"][path] for path in reachable} | {run.package})
    said = dict(zip(packages, (yield [("manifest", root) for root in packages])))
    entries = [(root, "package", f"{table['packages'][root]}/", n, name) for root, each in said.items()
               for n, name in enumerate(each["data"].get("package", {}).get("files", ()))]
    entries += [(root, "app", "", n, name)
                for root in app_file_roots(run, said)
                for n, name in enumerate(said[root]["data"].get("app", {}).get("files", ()))]
    links, available, diagnostics = {}, set(), []
    for root, section, prefix, n, raw in entries:
        clean = raw.rstrip("/")
        path, actual = exact_disk_path(root, clean)
        toml_path = os.path.join(root, MANIFEST)
        if path is None:
            expected = os.path.join(root, clean)
            run.watched[expected] = stamp_of(expected)
            if (parent := os.path.dirname(expected)) != root and os.path.isdir(parent):
                run.watched[parent] = stamp_of(parent)
            why = (f"`files` under [{section}] in {MANIFEST} has '{raw}', which on disk is '{actual}'"
                   if actual else f"`files` under [{section}] in {MANIFEST} has '{raw}', and there is no such file")
            diagnostics.append([run.display(toml_path), line_of(run.read(toml_path), (section, "files", n)),
                                1, "E0144", why])
            continue
        if raw.endswith("/") and not os.path.isdir(path):
            run.watched[path] = stamp_of(path)
            why = f"`files` under [{section}] in {MANIFEST} has '{raw}', which isn't a folder"
            diagnostics.append([run.display(toml_path), line_of(run.read(toml_path), (section, "files", n)),
                                1, "E0144", why])
            continue
        place = f"{prefix}{clean}"
        links[place] = path
        if os.path.isdir(path):
            for dirpath, _, filenames in os.walk(path, followlinks=False):
                run.watched[dirpath] = stamp_of(dirpath)
                for fname in filenames:
                    full = os.path.join(dirpath, fname)
                    if os.path.isfile(full):
                        sub = os.path.relpath(full, path).replace(os.sep, "/")
                        available.add(f"{place}/{sub}")
        else:
            run.watched[path] = stamp_of(path)
            available.add(place)
    return {"links": links, "available": sorted(available), "diagnostics": diagnostics}


def c_name(run, table: dict) -> str:
    """The name of the package that is built, as a part of a name in C."""
    return re.sub(r"\W", "_", table["packages"][run.package], flags=re.A)


def exports(run):
    """The functions of the package that is built that C can call: each one's line in the header and its code."""
    [table] = yield [("table",)]
    own = [path for path, package in sorted(table["owner"].items()) if package == run.package]
    parsed, taken = (yield [("parse", path) for path in own]), {f"{c_name(run, table)}_error": ()}
    for path, file in zip(own, parsed):
        for found in (each for each in (file or {}).get("declarations", ()) if "exported" in each["declares"]):
            place, name = (path, found["label"], found["n"]), found["declares"]["exported"][0]
            if taken.setdefault(name, place) != place:
                raise BuildError("E0111", f"two functions have the name '{name}' for C: " + " and ".join(
                    f"{table['modules'][each[0]]}.{each[1]}" if each else "the one that gives the text of an error"
                    for each in (taken[name], place)))
    made = yield [("forward", *place) for place in taken.values() if place]
    if not made:
        label = next(each.label for each in run.language.features if each.annotation("exported"))
        raise BuildError("E0113", f"a library has functions for C, marked with '{label}', and this one has none")
    return [each["exported"] for each in made]


def header(run):
    """Writes the C header of a package that is built as a library."""
    table, flags, more, given = yield [("table",), ("link flags",), ("linked",), ("exports",)]
    part, name = conventions.load_surface(run.language).part, table["packages"][run.package]
    made = os.path.join(run.output, "lib", f"{run.target_name}-{run.profile}", f"{name}.h")
    run.write(made, part("module", "cHeader").format(
        name=name, guard=c_name(run, table).upper() + "_H", c_name=c_name(run, table),
        functions="\n".join(each["sections"]["inlinePrototype"] for each in given),
        flags=" ".join([*more["flags"], *(each for each in run.target.flags_of("link")
                                          if each.startswith(("-l", "-Wl,-z"))), *flags])).encode())
    return made


def runtime(run):
    """The variables of the runtime, which the program's `main` has otherwise, and the functions that C calls."""
    from .code_generator import Writer, grouped
    [table, given], writer = (yield [("table",), ("exports",)]), Writer(run.target, None)
    text = conventions.load_surface(run.language).part("module", "cErrorText")
    state = [writer.helper("libraryState"), text.format(c_name=c_name(run, table))]
    made = [{"definition": "\n\n".join(state), "includes": writer.includes, "uses": [], "needs": grouped(writer.needs)},
            *({**each, "definition": each["sections"]["inlineWrapper"]} for each in given)]
    text = yield from run.assembled("runtime", made, [])
    return (yield from run.generate("runtime", text, "runtime"))


def runtime_object(run):
    return (yield from run.compile(("runtime",), "objects"))


def c_source(run, root: str, name: str, flags: str):
    """The object of a C source of a package. It can read the package's own .h files and the system's."""
    path = os.path.join(root, name)
    [files, compiler] = yield [("files", root), ("compiler",)]
    reads = [path, *(each for each in files if each.endswith(".h"))]
    digests = yield [("file", each) for each in reads]
    flags = [*run.target.flags_of("source", run.profile), *json.loads(flags), f"-ffile-prefix-map={root}=."]
    job = {"cc": run.inputs.cc, "path": path, "name": name, "flags": flags, "digests": dict(zip(reads, digests))}
    run.settle()
    named = {os.path.relpath(each, root): made for each, made in job["digests"].items()}
    output = yield Job("compile", name, compile_source, job,
                       key("c source", run.code("libraries.py", "toolchain.py"), run.target_name, compiler, name,
                           [flag.replace(root, ".") for flag in flags], named), process=True,
                       reads={each: run.stamps.get(each) for each in reads})
    made = os.path.join(run.package, run.scoped_dir("native", root), f"{name}{run.profile and '.'}{run.profile}.o")
    run.write(made, output)
    return {"path": made, "digest": digest(output)}


def compile_source(job: dict) -> bytes:
    with toolchain.scratch() as directory:
        made, rule = os.path.join(directory, "source.o"), Path(directory, "source.d")
        done = toolchain.start([*job["cc"], *job["flags"], "-MMD", "-MF", str(rule), "-c", job["path"], "-o", made])
        if rule.is_file():
            read = re.findall(r"(?:[^\s\\]|\\.)+", rule.read_text().replace("\\\n", " ").partition(": ")[2])
            for each in (os.path.realpath(re.sub(r"\\(.)", r"\1", word)) for word in read):
                # clang names the settings of Apple's SDK as well, which it reads by itself
                if not each.endswith("/SDKSettings.json") and each not in map(os.path.realpath, job["digests"]):
                    raise RuntimeError(f"it includes {each}, which isn't a .h file of its package")
        if done.returncode:
            raise RuntimeError(f"the C compiler rejected {job['name']}:\n{done.stderr}")
        return Path(made).read_bytes()


RULES = as_rules(bind_gen.bindings, bind_gen.bind_entry, bind_gen.link_flags, manifest, libraries, linked, brought,
                 c_source, exports, header, runtime, runtime_object)
