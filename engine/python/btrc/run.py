"""One build that has work to do: the inputs it hashes, the graph it loads and saves, the outputs
it writes, and the queries that know no language.

build.py comes here only when something changed since the package's last build. `Stages`, in
stages.py, adds the queries that parse, check and generate code. These are the ones here:

    file(path)             a source file's SHA-256                          leaf
    files(root)            a package's source files                         leaf
    compiler()             the C compiler's identity                        leaf
    toolchain()            how to run the compiler and linker directly      job: probe
    table()                every module, by path and by name
    module(path)           a module's name
    imports(path), parsed ok(path)
                           parts of a parse
    scope(path)            the modules a module imports
    healthy(path)          whether it and every module it imports parsed without errors

The subclass supplies `package(root)`, `parse(path)` and the root, `build()`. In `setup` it loads
the language, sets `flags`, the arguments the C compiler gets, and lists the packages' source
files with `inputs.find` if build.py couldn't.
"""

import json
import marshal
import os
import time
from pathlib import Path

from . import reader, toolchain
from .build import ROOT, Inputs, Result, Step, kept, packed, stamp_of, state_path, stdlib_files, tagged
from .queries import Engine, Peek
from .scheduler import STAGES, Again, Job, Pool
from .store import Store, digest, key

LIBRARIES = ("manifest", "libraries", "linked", "c source", "header", "runtime", "runtime object")  # in libraries.py


class BuildError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Run:
    failures: tuple = (BuildError,)  # the errors that stop a whole build and have a code of their own
    flags: list[str] = []  # the arguments the C compiler gets
    probe = ""  # a small program in the target, which the toolchain probe compiles and links

    def __init__(self, package: str, store: str, jobs: int, inputs: Inputs, keep_seconds: float, last: dict | None):
        self.package, self.output = package, os.path.join(package, "build")
        self.store, self.jobs, self.inputs = Store(Path(store)), jobs, inputs
        self.target_name, self.profile, self.check_only = inputs.target, inputs.profile, inputs.check_only
        self.emit_lines, self.compiles, self.keep_seconds = False, True, keep_seconds
        self.last, self.graph, self.tools, self.unsure = last, ({}, []), [{}], False
        self.written, self.roots, self.watched = set(), list(inputs.roots), {p: stamp_of(p) for p in stdlib_files()}
        self.reads, self.loaded, self.generated, self.asked, self.compiler = 0, {}, {}, None, ""

    def run(self, started: float, turn: int = 0) -> Result:
        steps, in_workers, value = [], 0, {}
        try:
            if not self.check_only and self.inputs.cc and (self.last is None or self.last["compiles"]):
                self.asked = toolchain.Background(lambda: toolchain.ask(self.inputs.cc, self.store))
            self.identify()
            in_a_worker = self.setup()
            self.target_name = self.target.name
            choice = str(self.language.surfaces["host"].all("surface")[0].named["compilerChoice"])
            self.watched[choice] = stamp_of(choice)  # `cc` can be a program that runs what this link leads to
            chosen_flags = self.target.flags_for(self.profile)
            if chosen_flags is None:
                raise BuildError("E0004", f"target '{self.target_name}' has no profile '{self.profile}'")
            self.flags, self.link_flags = chosen_flags, self.target.flags_of("link", self.profile)
            self.emit_lines = bool(self.target.line_template
                                   and {self.profile or "default", "*"} & self.target.line_profiles)
            self.state = state_path(self.package, self.target_name, self.profile)
            saved, self.graph = kept(self.state, True)
            here = saved and [saved["roots"][-1], saved["store"]] == [self.package, str(self.store.root)]
            self.last = saved if here else None
            self.record = self.last or {"inputs": {}, "saved": 0, "outputs": {  # those it doesn't write now go
                self.package + path[len(saved["roots"][-1]):]: [None] * 5
                for path in saved["outputs"]} if saved else {}}
            self.compiles = bool(self.probe)
            if self.compiles and not self.check_only:
                if self.inputs.cc is None:
                    custom = os.environ.get("BTRC_CC", "").strip()
                    raise BuildError("E0900", f"there's no executable C compiler '{custom}' (from BTRC_CC)" if custom
                                     else "there's no C compiler named cc on the PATH")
                same = self.last and self.last["environment"] == self.inputs.environment and not turn
                stamps = self.last["tools"][0] if same else {}
                self.unsure = self.inputs.cc in stamps and all(stamp_of(path) == stamps[path] for path in stamps)
                self.tools = self.last["tools"] if self.unsure else self.answer()
                _, self.said, self.compiler = self.tools
            graph, stale = self.prepare()
            pool = Pool(self.store, self.jobs, in_a_worker)
            self.engine = Engine(self.rules(), graph, stale, pool, self.store)
            self.start()
            try:
                value = self.engine.run(("build",))
                self.settle()
                pool.begin_stop()
                steps = [Step(*step) for step in sorted(set(self.engine.steps), key=in_order)]
                if not self.check_only:
                    self.save(value, steps)
            finally:
                pool.stop()
                in_workers = pool.in_workers
            diagnostics, executable = value["diagnostics"], value["executable"]
        except Again as changed:
            self.store.save()
            if turn < 4:
                return type(self)(self.package, str(self.store.root), self.jobs, self.inputs, self.keep_seconds,
                                  self.last).run(started, turn + 1)
            diagnostics, value = [f"error E0900: {changed} changed each time the build read it"], {}
            executable = None
        except RuntimeError as error:
            code = error.code if isinstance(error, self.failures) else "E0900"
            diagnostics, executable, value = [f"error {code}: {error}"], None, {}
        self.store.save()
        return Result(steps, diagnostics, executable, self.reads, self.store.lookups,
                      time.perf_counter() - started, in_workers, value.get("outputs", ()),
                      value.get("why", ""))

    def setup(self) -> str:
        """Loads the language here, and returns the Python a worker runs first to load it there."""
        raise NotImplementedError

    def rules(self) -> dict:
        return {"file": self.file, "files": self.files, "uses": self.uses_leaf, "compiler": self.compiler_leaf,
                "sdkroot": self.sdkroot_leaf, "toolchain": self.toolchain, "bindings": self.bindings_rule,
                "bind entry": self.bind_entry_rule, "bind inc": self.bind_inc_rule,
                "generated": self.generated_rule, "gen entry": self.gen_entry_rule,
                **dict.fromkeys(LIBRARIES, self.libraries_rule),
                "link flags": self.link_flags_rule, "table": self.table, "module": self.module,
                "imports": self.imports, "parsed ok": self.parsed_ok, "scope": self.scope, "healthy": self.healthy}

    # Before and after the queries

    def identify(self) -> None:
        """Hashes the engine, the language and the C compiler, which every result depends on. It
        comes before the language loads, and that before the packages' sources are known."""
        self.record = self.last or {"inputs": {}, "outputs": {}, "saved": 0}
        self.stamps, self.digests, self.canon = {}, {}, {}
        btrds = {path for path in self.inputs.engine if path.endswith(".btrd")}
        self.stamp(self.inputs.engine, btrds)
        self.identity = key("engine", [[self.inputs.labels[p], self.canon.get(p, self.digests[p])]
                                       for p in self.inputs.engine])
        raw = key("btrd", marshal.version,
                  [[self.inputs.labels[p], self.digests[p]] for p in self.inputs.engine
                   if p in btrds or self.inputs.labels[p] in ("reader.py", "lexer.py", "meta.py")])
        self.base = {"language": self.inputs.language, "identity": self.identity, "raw": raw,
                     "store": str(self.store.root), "target": self.target_name}

    def stamp(self, paths: list[str], canonicalize: set[str] = frozenset()) -> None:
        """Hashes the files whose stat changed since the last build, and reuses the hashes of the rest."""
        for path in paths:
            if path in self.digests and (path not in canonicalize or path in self.canon):
                continue
            try:
                status = os.stat(path)
            except OSError:
                continue
            stamp, want_canon = [status.st_size, status.st_mtime_ns, status.st_ino], path in canonicalize
            old = self.record["inputs"].get(path)
            if (old is not None and old[:3] == stamp and status.st_mtime_ns < self.record["saved"]
                    and (not want_canon or len(old) >= 5)):
                self.stamps[path] = old
            else:
                raw_d = self.load(path)
                self.stamps[path] = stamp + ([raw_d, digest(reader.canonical(self.loaded[path]))] if want_canon
                                             else [raw_d])
            self.digests[path] = self.stamps[path][3]
            if want_canon:
                self.canon[path] = self.stamps[path][4]

    def prepare(self) -> tuple[dict, list]:
        """Hashes the packages' sources, and loads the last build's graph if the engine and
        language are the ones that made it."""
        self.listing = dict(self.inputs.packages)
        self.stamp([path for _, paths in self.inputs.packages for path in paths])
        self.stamp([*self.record.get("extra_inputs", ()), *self.record.get("absent_inputs", ())])
        self.outputs = dict(self.record["outputs"])  # path -> [size, mtime, inode, digest, the node that wrote it]
        return self.graph if self.last is not None and self.last.get("identity") == self.identity else ({}, [])

    def start(self) -> None:
        """Gives the leaves their values in this build, and reruns whatever wrote an output file that
        has since changed on disk."""
        engine = self.engine
        for root in {*self.roots, *self.record.get("roots", ())}:
            engine.change(("files", root), self.listing.get(root, []))
            engine.change(("uses", root), self.uses.get(root, []))
        for path in set(self.record["inputs"]) | set(self.record.get("absent_inputs", ())) | set(self.digests):
            engine.change(("file", path), self.digests.get(path))
        engine.change(("compiler",), self.compiler)
        engine.change(("sdkroot",), os.environ.get("SDKROOT", ""))
        if (tools := engine.graph.get(("toolchain",))) and tools[0]["said"] != self.said:
            engine.force(("toolchain",))
        for path, entry in self.outputs.items():
            if stamp_of(path) != entry[:3]:
                engine.force(entry[4])

    def save(self, value: dict, steps: list) -> None:
        """Saves the graph and the record, and deletes the outputs of nodes that are gone or that ran
        without writing them, like the target file of a module that now has errors."""
        self.engine.prune({("build",)})
        for path, entry in list(self.outputs.items()):
            if path not in self.written and (entry[4] not in self.engine.graph or entry[4] in self.engine.ran):
                del self.outputs[path]
                Path(path).unlink(missing_ok=True)
        live_extra, live_absent = (
            sorted({p for node, entry in self.engine.graph.items()
                    if node[0] in ("bindings", "bind entry", "generated", "gen entry", "libraries")
                    for p in entry[0].get(field, ())})
            for field in ("deps", "absent"))
        base_files = set(self.inputs.files(self.compiles)) | set(live_extra)
        live_stamps = {p: s for p, s in self.stamps.items() if p in base_files}
        env = (self.inputs.environment if self.compiles else
               {"SDKROOT": os.environ.get("SDKROOT", "")} if ("sdkroot",) in self.engine.graph else {})
        record = {
            "store": str(self.store.root), "identity": self.identity, "environment": env,
            "target": self.target_name, "profile": self.profile, "compiles": self.compiles,
            "outputs_list": list(value.get("outputs", ())), "why": value.get("why", ""),
            "suffixes": list(self.inputs.suffixes),
            "roots": self.roots, "list": self.inputs.files(self.compiles), "inputs": live_stamps,
            "tools": self.tools, "watched": self.watched, "folders": self.folders,
            "extra_inputs": live_extra, "absent_inputs": live_absent, "outputs": self.outputs,
            "saved": time.time_ns(), "steps": [(step.stage, step.name) for step in steps],
            "diagnostics": value["diagnostics"], "executable": value["executable"]}
        self.store.write(self.state, packed(record, (self.engine.graph, self.engine.stale())), replace=True)
        if not self.inputs.target:
            self.store.write(os.path.join(self.output, "default-target"), packed(self.target_name), replace=True)
        self.store.save_live(":".join(filter(None, (self.package, tagged(self.target_name, self.profile)))), self.state)
        self.store.sweep(self.keep_seconds, {action for node in self.engine.graph.values() for action in node[3]}
                         | {*self.roots})

    # Helpers for rules

    def display(self, path: str) -> str:
        """The path a diagnostic shows: from the package's folder, or from this repository for its own files."""
        under = any((path + os.sep).startswith(root + os.sep) for root in self.roots)
        return os.path.relpath(path, self.package if under else ROOT)

    def find(self, action: str) -> bytes | None:
        self.engine.use(self.engine.current, action)
        return self.store.find(action)

    def put(self, action: str, data: bytes) -> None:
        self.engine.use(self.engine.current, action)
        self.store.put(action, data)

    def write(self, path: str, data: bytes, executable: bool = False) -> None:
        """Writes a build output unless the file already has those bytes, and records which node wrote it."""
        data_digest = digest(data)
        entry = self.outputs.get(path)
        stamp = entry and entry[:3]
        if entry is None or entry[3] != data_digest or stamp_of(path) != stamp:
            stamp = self.store.write(path, data, replace=True)
            if executable:
                os.chmod(path, 0o755)
        self.outputs[path] = [*stamp, data_digest, self.engine.current]
        self.written.add(path)

    def load(self, path: str) -> str:
        """Reads a file, and returns the hash of what is in it now."""
        with open(path, "rb") as file:
            self.loaded[path] = file.read()
        self.reads += 1
        return digest(self.loaded[path])

    def read(self, path: str) -> str:
        """The text of a source or of a file that btrc made. It's the one that has the hash which the build uses."""
        if path not in self.loaded:
            if self.digests.get(path, self.outputs.get(path, [None] * 4)[3]) not in (None, self.load(path)):
                raise Again(path)
        return self.loaded[path].decode()

    # Leaves

    def scoped_dir(self, kind: str, root: str) -> str:
        """Writable target- and package-scoped build subdirectory (`bindings` or `generated`)."""
        base = Path(self.output) / kind
        if not self.target.default:
            base = base / self.target_name
        return str(base if root == self.package else (base / f"dep-{digest(root.encode())[:12]}"))

    def owned_root(self, path: str, kind: str) -> str | None:
        parent = os.path.dirname(path)
        return next((root for root in self.roots if parent == self.scoped_dir(kind, root)), None)

    def file(self, path: str):
        if (owner := self.owned_root(path, "bindings")) is not None:
            from . import bind_lazy
            return (yield from bind_lazy.bind_file(self, owner, path))
        if (owner := self.owned_root(path, "generated")) is not None:
            from . import gen_btrd
            return (yield from gen_btrd.gen_file(self, owner, path))
        return self.digests.get(path)
        yield

    def generated_rule(self, root: str):
        """Generates safe `.btrc` table modules from `[[generate]]` entries in `btrc.toml`."""
        from . import gen_btrd
        toml_path = os.path.join(root, "btrc.toml")
        if (yield [("file", toml_path)])[0] is None:
            return {"modules": [], "digests": {}, "deps": [], "absent": [], "diagnostics": []}
        return (yield from gen_btrd.generated(self, root, toml_path))

    def gen_entry_rule(self, root: str, mod_key: str, host: str, entry_json: str):
        from . import gen_btrd
        return (yield from gen_btrd.gen_entry(self, root, host, entry_json))

    def bindings_rule(self, root: str):
        """Generates safe `.btrc` binding modules for a package when `btrc.toml` exists."""
        from . import bind_gen
        lock_path = os.path.join(root, "btrc.lock")
        return (yield from bind_gen.bindings(self, root, lock_path, (yield [("file", lock_path)])[0]))

    def bind_entry_rule(self, root: str, mod_key: str, host: str, entry_json: str, lock_expected: str):
        from . import bind_gen
        return (yield from bind_gen.bind_entry(self, root, host, entry_json, lock_expected))

    def bind_inc_rule(self, owner: str, path: str):
        from . import bind_lazy
        return (yield from bind_lazy.bind_inc(self, owner, path))

    def libraries_rule(self, *asked):
        from . import libraries
        return (yield from libraries.RULES[self.engine.current[0]](self, *asked))

    def link_flags_rule(self):
        """Deduplicated linker flags across eager and reachable lazy bindings."""
        from . import bind_lazy
        return (yield from bind_lazy.link_flags(self))

    def files(self, root: str):
        return self.listing.get(root, [])
        yield

    def uses_leaf(self, root: str):
        return self.uses.get(root, [])
        yield

    def compiler_leaf(self):
        return self.compiler
        yield

    def sdkroot_leaf(self):
        return os.environ.get("SDKROOT", "")
        yield

    # Modules

    def table(self):
        n = len(self.roots)
        answers = yield [*(("package", r) for r in self.roots), *(("bindings", r) for r in self.roots),
                         *(("generated", r) for r in self.roots), *(("libraries", r) for r in self.roots)]
        packages, bound, gens, libraries = (answers[at:at + n] for at in range(0, 4 * n, n))
        modules, names, owner, generated, companions = {}, {}, {}, [], {}
        # For each package, the packages it depends on. One that isn't the package its folder has is an error.
        uses = [[self.roots.index(root) for _, root, _ in package["uses"]] for package in packages]
        wrong = [f"{where}: the package in {self.display(root)} is '{packages[self.roots.index(root)]['name']}', "
                 f"not '{name}'" for package in packages for name, root, where in package["uses"]
                 if packages[self.roots.index(root)]["name"] not in (None, name)]
        for index, package in enumerate(packages):
            if package["name"] is None:
                continue
            for path, name in (*package["modules"], *gens[index]["modules"]):
                if not (name := bound[index]["names"].get(path, name)):
                    continue  # a file for another system
                if name in names:  # as a package `Library` with a folder Core has, beside a package `Library.Core`
                    wrong.append(f"two modules are named '{name}': {self.display(names[name])} and "
                                 f"{self.display(path)}")
                modules[path], names[name], owner[path] = name, path, index
        bind_diags = [each for info in (*gens, *bound, *libraries) for each in info["diagnostics"]]
        for index, binfo in enumerate(bound):
            for gpath, gname in binfo["modules"]:
                generated.append(gpath)
                if gname in names and owner[names[gname]] == index and names[gname] not in generated:
                    comp_name = f"{gname}.Bindings"
                    if comp_name in names:
                        wrong.append(f"two modules are named '{comp_name}': {self.display(names[comp_name])} and "
                                     f"{self.display(gpath)}")
                    else:
                        modules[gpath], names[comp_name], owner[gpath] = comp_name, gpath, index
                        companions.setdefault(names[gname], []).append(gpath)
                elif gname in names:
                    wrong.append(f"two modules are named '{gname}': {self.display(names[gname])} and "
                                 f"{self.display(gpath)}")
                else:
                    modules[gpath], names[gname], owner[gpath] = gname, gpath, index
        inside: dict[str, list[str]] = {}  # for each module that has modules inside it: their names
        for name in names:
            outer, _, last = name.rpartition(".")
            if outer in names:
                inside.setdefault(names[outer], []).append(last)
        # Top-level modules of a @prelude package are imported unasked; subfolders remain opt-in.
        preludes = [[path for path, _ in package["modules"]
                     if path in modules and os.path.dirname(path) == self.roots[index]] * package["prelude"]
                    for index, package in enumerate(packages)]
        return {"modules": modules, "names": names, "owner": owner, "uses": uses, "inside": inside,
                "implicit": [[path for other in each for path in preludes[other]] for each in uses],
                "generated": generated, "companions": companions,
                "packages": [package["name"] for package in packages],
                "prelude": [package["prelude"] for package in packages],
                "native": [package["native"] for package in packages],
                "diagnostics": [["", 0, 0, "E0004", message] for message in wrong] + bind_diags}

    def module(self, path: str):
        [table] = yield [("table",)]
        return table["modules"].get(path)

    def imports(self, path: str):
        [parsed] = yield [("parse", path)]
        return parsed.get("imports", []) if parsed else []

    def parsed_ok(self, path: str):
        [parsed] = yield [("parse", path)]
        return parsed is not None and not parsed["diagnostics"]

    def scope(self, path: str):
        """The modules that a module imports. It can import those of its own package and of the
        packages that its package depends on, and has imported those of a prelude among them."""
        imports, table = yield [("imports", path), ("table",)]
        own, missing = table["owner"][path], []
        visible = [*table["implicit"][own], *table.get("companions", {}).get(path, ())]
        for name, line, column in imports:
            other = table["names"].get(name)
            if other is not None and table["owner"][other] in (own, *table["uses"][own]):
                visible.append(other)
            else:
                missing.append([line, column, name])
        return {"visible": [other for other in dict.fromkeys(visible) if other != path], "unknown": missing,
                "inside": table["inside"].get(path, [])}

    def healthy(self, path: str):
        [scope] = yield [("scope", path)]
        if scope["unknown"]:
            return False
        parsed = yield [("parsed ok", other) for other in [path, *scope["visible"]]]
        return all(parsed)

    # The C toolchain

    def answer(self) -> list:
        """Which C compiler `cc` is by what it says now: the stamps of the files and folders that are part of it, a
        key with their paths, for commands that name them, and one without, for what the commands make."""
        asked = self.asked or toolchain.Background(lambda: toolchain.ask(self.inputs.cc, self.store))
        names, paths = asked.result() or ([digest(Path(self.inputs.cc).read_bytes())], [self.inputs.cc])
        compiler = key("cc", self.inputs.environment, names)
        return [{path: stamp_of(path) for path in paths}, key("cc", paths, compiler), compiler]

    def settle(self) -> None:
        """Before a job that runs `cc` itself, and at the end: until then the compiler is the last build's, if that is
        still as it was, so nothing waits for the answer."""
        if self.unsure and self.answer() != self.tools:
            raise Again(self.inputs.cc)
        self.unsure = False

    def toolchain(self):
        self.settle()
        ext = self.target.probe_ext
        job = {"cc": self.inputs.cc, "flags": self.flags, "link_flags": self.link_flags,
               "program": self.probe, "ext": ext}
        known = key("toolchain", self.identity, self.said, self.flags, self.link_flags, self.probe, ext)
        return {**json.loads((yield Job("probe", "cc", toolchain.probe, job, known, process=True))), "said": self.said}

    def compile(self, source: tuple, directory: str):
        made, compiler = yield [source, ("compiler",)]
        if made is None or made.get("diagnostics") or not made.get("path"):
            return made if made and made.get("diagnostics") else None
        inc_dirs, inc_digs, headers = (), (), ()
        if source[0] == "text" and (owner := self.owned_root(source[1], "bindings")) is not None:
            [inc_dirs, inc_digs, headers] = (yield [("bind inc", owner, source[1])])[0]
        cflags = [*self.flags, *inc_dirs, f"-ffile-prefix-map={owner}=."] if inc_dirs else self.flags
        [tools] = yield ([("toolchain",)] if self.target.extends else Peek([("toolchain",)]))
        if self.target.extends and not tools.get("ok", True):
            return {"path": made["path"], "cross": tools["why"] or "it can't"}
        job = {"module": made["label"], "text": self.generated.get(made["path"]), "cc": self.inputs.cc,
               "digests": {made["path"]: made["digest"]}, "flags": cflags,
               "command": None if inc_dirs else (tools and tools["compile"])}
        if job["command"] is None:
            self.settle()
        reads = {path: self.outputs.get(path) or self.stamps.get(path) for path in (made["path"], *headers)}
        output = yield Job("compile", made["label"], toolchain.compile_c, job,
                           key("compile", self.identity, self.target_name, compiler, self.flags, made["digest"],
                               [each.replace(owner, ".") for each in inc_dirs], inc_digs), process=True, reads=reads)
        tag = f"{self.target_name}-{self.profile}" if self.profile else self.target_name
        out = os.path.join(self.output, directory, tag, f"{made['label'].split()[0]}.o")
        self.write(out, output)
        return {"digest": digest(output), "path": out}

    def link(self, name: str, objects: list[dict], compiler: str):
        """Links `build/bin/<target>/<name>`, or a library in `build/lib`, and says which files go beside it."""
        flags, more = yield [("link flags",), ("linked",)]
        archive = self.target.flags_of("archive", self.profile)
        objects = [*objects, *more["objects"]]
        [tools] = yield Peek([("toolchain",)])
        ext, library = self.target.probe_ext, self.target.flags_of("name", self.profile)
        file = library[0].format(name=name) if library else f"{name}.{ext}" if ext else name
        job = {"cc": self.inputs.cc, "digests": {f["path"]: f["digest"] for f in objects},
               "command": None if archive or more["flags"] or flags else tools and tools["link"], "archive": archive,
               "file": file, "flags": [*more["flags"], *self.link_flags, *flags]}
        if job["command"] is None:
            self.settle()
        output = yield Job("link", name, toolchain.link, job,
                           key("link", self.identity, self.target_name, compiler, [f["digest"] for f in objects],
                               self.link_flags, flags, more["flags"], more["digests"], archive, file), process=True,
                           reads={path: self.stamps.get(path) for path in more["files"]})
        out_tag = f"{self.target_name}-{self.profile}" if self.profile else self.target_name
        location = os.path.join(self.output, "lib" if library else "bin", out_tag, file)
        self.write(location, output, executable=True)
        return location, more["beside"]


def in_order(step: tuple) -> tuple:
    """Where a step comes in a build's list of steps: by stage, then by name."""
    return STAGES.index(step[0]), step[1]


def describe(file: str, line: int, column: int, code: str, message: str) -> str:
    where = file if not line else f"{file}:{line}:{column}"
    return f"{where}: error {code}: {message}" if where else f"error {code}: {message}"
