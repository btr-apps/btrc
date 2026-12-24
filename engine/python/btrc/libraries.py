"""The libraries that a package's manifest names. A program opens those with `load` when it runs, and is linked with the
rest. What the C compiler takes for each kind is `@flags` of the target."""

from __future__ import annotations

import json
import os
import re
import shlex
import tempfile
from pathlib import Path

from . import bind_gen, conventions, jobs, toolchain
from .build import executable_on_path
from .manifest import line_of, manifest
from .run import BuildError
from .scheduler import Job
from .store import digest, key

WAYS = ("load", "system", "framework", "pkg-config", "file", "sources")
ARCHIVE = b"!<arch>\n"
# How a shared library begins, and what comes before its name in it.
SHARED = {b"\x7fELF": "", b"\xcf\xfa\xed\xfe": "@rpath/", b"\xca\xfe\xba\xbe": "@rpath/", b"MZ": ""}


def libraries(run, root: str):
    """What a manifest says for this build's system: the files that each module opens, the folders where the headers of
    each module are, and the libraries that the program is linked with if it uses one of their modules."""
    [found] = yield [("manifest", root)]
    native, system = found["data"].get("native", {}), bind_gen.active_os(conventions.load_surface(run.language),
                                                                         run.target_name)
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
            for module in modules:
                out["includes"][module] = [flag[2:] for flag in link["flags"] if flag[:2] == "-I"]
        text = run.read(file)
        out["diagnostics"] += [[run.display(file), line_of(text, ("native", "libraries", n, part)), 1, "E0144", why]
                               for part, why in wrong]
    return out


def target(run):
    """The target that says how a library is linked: the build's own, or this computer's in a build for plain C."""
    system = bind_gen.active_os(conventions.load_surface(run.language), run.target_name)
    return run.target if run.target.extends else jobs.target_of({**run.base, "target": system}, lazy=True)


def linked_with(run, root: str, way: str, value: str, entry: dict, link: dict, out: dict):
    """Adds to `link` what the C compiler takes for one library, and returns what is wrong with it."""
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
        archive, name = data.startswith(ARCHIVE), os.path.basename(path)
        before = next((before for start, before in SHARED.items() if data.startswith(start)), None)
        if before is None and not archive:
            return [f"'{value}' isn't a library"]  # a text can be a script for the linker, which could do anything
        if not archive and f"{before}{name}\0".encode() not in data:  # a program looks for this name
            return [f"'{value}' doesn't have the name {before}{name} in it, so a program wouldn't find it"]
        link["flags"] += [path] if archive else [
            flag.format(path=path) for flag in target(run).flags_of("beside")]
        link["files"].append(path)
        link["beside"] += [path] * (not archive)
    elif way == "sources":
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
    folder = os.path.join(run.output, "bin", "-".join(filter(None, (run.target_name, run.profile))))
    for name, path in beside.items():
        run.write(os.path.join(folder, name), Path(path).read_bytes(), executable=True)
    return {"objects": objects, "flags": [flag for link in used for flag in link["flags"]],
            "files": files, "digests": digests, "beside": [os.path.join(folder, name) for name in beside]}


def header(run):
    """Writes the C header of a package that is built as a library: its public functions that can't throw and that take
    and give what C has too. It names the other public functions, each with the reason why it isn't there."""
    table, flags, more = yield [("table",), ("link flags",), ("linked",)]
    part = conventions.load_surface(run.language).part
    own = [path for path, package in sorted(table["owner"].items()) if package == len(table["uses"]) - 1]
    lines = []
    for path, each in zip(own, (yield [("signatures", path) for path in own])):
        public = [found for group in each["functions"].values() for found in group if found["access"] == "public"]
        made = yield [("forward", path, found["name"], found["n"]) for found in public if not found["generics"]]
        texts = iter(made)
        for found in public:
            name, forward = f"{table['modules'][path]}.{found['name']}", None if found["generics"] else next(texts)
            why = ("it's generic" if forward is None
                   else "C doesn't have its types" if forward["needs"] or len(forward["uses"]) > 1
                   else "" if run.language.error_effect in found.get("forbids", ()) else "it isn't @noThrow")
            lines.append(part("module", "cHeaderWithout").format(name=name, why=why) if why
                         else forward["sections"]["declarations"].partition("\n")[0])  # and not what btrc's calls need
    name = table["packages"][-1]
    made = os.path.join(run.output, "lib", f"{run.target_name}-{run.profile}", f"{name}.h")
    run.write(made, part("module", "cHeader").format(
        name=name, guard=re.sub(r"\W", "_", name).upper() + "_H", functions="\n".join(lines),
        flags=" ".join([*more["flags"], *(each for each in run.target.flags_of("link") if each[:2] == "-l"), *flags])
    ).encode())
    return [made]


def runtime(run):
    """The variables of the runtime, which the program's `main` has otherwise."""
    from .code_generator import Writer, grouped
    writer = Writer(run.target, None)
    state = {"definition": writer.helper("entryState"), "includes": writer.includes, "needs": grouped(writer.needs)}
    return run.generate("runtime", run.render_module("runtime", [state], []), "runtime")
    yield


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
    output = yield Job("compile", name, compile_source, job, key("c source", run.identity, run.target_name, compiler,
                                                                 name, [flag.replace(root, ".") for flag in flags],
                                                                 digests), process=True,
                       reads={each: run.stamps.get(each) for each in reads})
    made = os.path.join(run.scoped_dir("native", root), f"{name}{run.profile and '.'}{run.profile}.o")
    run.write(made, output)
    return {"path": made, "digest": digest(output)}


def compile_source(job: dict) -> bytes:
    with tempfile.TemporaryDirectory(prefix="btrc-") as directory:
        made, rule = Path(directory, "source.o"), Path(directory, "source.d")
        done = toolchain.start([job["cc"], *job["flags"], "-MMD", "-MF", str(rule), "-c", job["path"], "-o", str(made)])
        if done.returncode:
            raise RuntimeError(f"the C compiler rejected {job['name']}:\n{done.stderr}")
        read = re.findall(r"(?:[^\s\\]|\\.)+", rule.read_text().replace("\\\n", " ").partition(": ")[2])
        for each in (os.path.realpath(re.sub(r"\\(.)", r"\1", word)) for word in read):
            if each not in map(os.path.realpath, job["digests"]):
                raise RuntimeError(f"it includes {each}, which isn't a .h file of its package")
        return made.read_bytes()


RULES = {"manifest": manifest, "libraries": libraries, "linked": linked, "c source": c_source, "header": header,
         "runtime": runtime, "runtime object": runtime_object}
