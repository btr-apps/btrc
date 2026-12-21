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

from __future__ import annotations

import json
import marshal
import os
import time
from pathlib import Path

from . import reader, toolchain
from .build import ROOT, Inputs, Result, Step, read_record, write_default_target, write_record
from .queries import Engine, Peek
from .scheduler import STAGES, Job, Pool
from .store import Store, digest, key


class BuildError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Run:
    failures: tuple = (BuildError,)  # the errors that stop a whole build and have a code of their own
    flags: list[str] = []  # the arguments the C compiler gets
    probe = ""  # a small program in the target, which the toolchain probe compiles and links

    def __init__(self, package: str, store: str, jobs: int, inputs: Inputs, keep_seconds: float, last: dict | None):
        self.package = package
        self.output = os.path.join(package, "build")
        self.store = Store(Path(store))
        self.jobs = jobs
        self.inputs = inputs
        self.target_name = inputs.target
        self.profile = inputs.profile
        self.check_only = inputs.check_only
        self.emit_lines = False
        self.compiles = True
        self.keep_seconds = keep_seconds
        self.last = last if last is not None and last.get("store") == str(self.store.root) else None
        self.written: set[str] = set()  # outputs written or confirmed in this build
        self.roots = list(inputs.roots)
        self.reads = 0  # files read from disk
        self.loaded: dict[str, bytes] = {}
        self.generated: dict[str, str] = {}
        self.extra_inputs: set[str] = set()

    def run(self, started: float) -> Result:
        steps, in_workers, value, outputs = [], 0, None, ()
        try:
            self.identify()
            in_a_worker = self.setup()
            self.target_name = self.target.name
            self.base["target"] = self.target_name
            chosen_flags = self.target.flags_for(self.profile)
            if chosen_flags is None:
                raise BuildError("E0004", f"target '{self.target_name}' has no profile '{self.profile}'")
            self.flags = chosen_flags
            self.emit_lines = bool(self.target.line_template
                                   and ((self.profile or "default") in self.target.line_profiles
                                        or "*" in self.target.line_profiles))
            if (self.last is None or self.last.get("target") != self.target_name
                    or self.last.get("profile", "") != self.profile):
                found = read_record(self.package, self.target_name, self.profile)
                self.last = found if found is not None and found.get("store") == str(self.store.root) else None
                self.record = self.last or {"inputs": {}, "outputs": {}, "saved": 0}
            self.compiles = bool(self.probe)
            if self.compiles and not self.check_only:
                if self.inputs.cc is None:
                    raise BuildError("E0900", "there's no C compiler named cc on the PATH")
                self.stamp([self.inputs.cc])
                self.compiler = key("cc", self.digests[self.inputs.cc], self.inputs.environment)
            graph, stale = self.prepare()
            pool = Pool(self.store, self.jobs, in_a_worker)
            self.engine = Engine(self.rules(), graph, stale, pool, self.store)
            self.start()
            try:
                value = self.engine.run(("build",))
                pool.begin_stop()
                steps = [Step(*step) for step in sorted(set(self.engine.steps), key=in_order)]
                if not self.check_only:
                    self.save(value, steps)
            finally:
                pool.stop()
                in_workers = pool.in_workers
            diagnostics, executable, outputs = value["diagnostics"], value["executable"], value.get("outputs", ())
        except RuntimeError as error:
            code = error.code if isinstance(error, self.failures) else "E0900"
            diagnostics, executable = [f"error {code}: {error}"], None
        self.store.save()
        return Result(steps, diagnostics, executable, self.reads, self.store.lookups,
                      time.perf_counter() - started, in_workers, outputs)

    def setup(self) -> str:
        """Loads the language here, and returns the Python a worker runs first to load it there."""
        raise NotImplementedError

    def rules(self) -> dict:
        return {"file": self.file, "files": self.files, "compiler": self.compiler_leaf, "toolchain": self.toolchain,
                "bindings": self.bindings_rule, "table": self.table, "module": self.module, "imports": self.imports,
                "parsed ok": self.parsed_ok, "scope": self.scope, "healthy": self.healthy}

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
        self.compiler = ""
        self.base = {"language": self.inputs.language, "identity": self.identity, "raw": raw,
                     "store": str(self.store.root), "target": self.target_name}

    def stamp(self, paths: list[str], canonicalize: set[str] = frozenset()) -> None:
        """Hashes the files whose stat changed since the last build, and reuses the hashes of the rest."""
        for path in paths:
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
                with open(path, "rb") as file:
                    self.loaded[path] = file.read()
                self.reads += 1
                raw_d = digest(self.loaded[path])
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
        prev_extra = [p for p in self.record.get("extra_inputs", ()) if p not in self.digests]
        if prev_extra:
            self.stamp(prev_extra)
        self.outputs = dict(self.record["outputs"])  # path -> [size, mtime, inode, digest, the node that wrote it]
        if self.last is None or self.last.get("identity") != self.identity:
            return {}, []
        tag = ".".join(part for part in (self.target_name, self.profile) if part)
        graph_name = f"graph.{tag}" if tag else "graph"
        try:
            with open(os.path.join(self.output, graph_name), "rb") as file:
                return marshal.loads(file.read())
        except (OSError, EOFError, ValueError, TypeError):
            return {}, []

    def start(self) -> None:
        """Gives the leaves their values in this build, and reruns whatever wrote an output file that
        has since changed on disk."""
        engine = self.engine
        for root in self.roots:
            engine.change(("files", root), self.listing[root])
        for path in set(self.record["inputs"]) | set(self.digests):
            engine.change(("file", path), self.digests.get(path))
        engine.change(("compiler",), self.compiler)
        for path, entry in self.outputs.items():
            if stamp_of(path) != entry[:3]:
                engine.force(entry[4])

    def save(self, value: dict, steps: list) -> None:
        """Saves the graph and the record, and deletes the outputs of nodes that are gone or that ran
        without writing them, like the target file of a module that now has errors."""
        self.engine.prune({("build",)})
        for path, entry in list(self.outputs.items()):
            if path in self.written:
                entry[:3] = stamp_of(path)
            elif entry[4] not in self.engine.graph or entry[4] in self.engine.ran:
                del self.outputs[path]
                if os.path.exists(path):
                    os.unlink(path)
        tag = ".".join(part for part in (self.target_name, self.profile) if part)
        graph_name = f"graph.{tag}" if tag else "graph"
        graph = os.path.join(self.output, graph_name)
        os.makedirs(self.output, exist_ok=True)
        with open(graph + ".new", "wb") as file:
            marshal.dump((self.engine.graph, self.engine.stale()), file)
        os.replace(graph + ".new", graph)
        write_record(self.package, {
            "store": str(self.store.root), "identity": self.identity,
            "environment": self.inputs.environment if self.compiles else {},
            "target": self.target_name, "profile": self.profile, "compiles": self.compiles,
            "outputs_list": list(value.get("outputs", ())),
            "suffixes": list(self.inputs.suffixes), "roots": self.roots, "list": self.inputs.files(self.compiles),
            "inputs": self.stamps, "extra_inputs": sorted(self.extra_inputs),
            "outputs": self.outputs, "saved": time.time_ns(),
            "steps": [(step.stage, step.name) for step in steps], "diagnostics": value["diagnostics"],
            "executable": value["executable"]}, self.target_name, self.profile)
        if not self.inputs.target:
            write_default_target(self.package, self.target_name)
        live_key = f"{self.package}:{tag}" if tag else self.package
        self.store.save_live(live_key, graph)
        self.store.sweep(self.keep_seconds, {action for node in self.engine.graph.values() for action in node[3]})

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
        if entry is None or entry[3] != data_digest or stamp_of(path) != entry[:3]:
            self.store.write(Path(path), data, replace=True)
            if executable:
                os.chmod(path, 0o755)
        self.outputs[path] = [None, None, None, data_digest, self.engine.current]
        self.written.add(path)

    def read(self, path: str) -> str:
        if path not in self.loaded:
            with open(path, "rb") as file:
                self.loaded[path] = file.read()
            self.reads += 1
        return self.loaded[path].decode()

    # Leaves

    def bound_root(self, path: str) -> str | None:
        for root in self.roots:
            if path.startswith(os.path.join(root, "build", "bindings") + os.sep):
                return root
        return None

    def file(self, path: str):
        owner = self.bound_root(path)
        if owner is not None:
            [bound] = yield [("bindings", owner)]
            return bound["digests"].get(path)
        return self.digests.get(path)
        yield

    def bindings_rule(self, root: str):
        """Generates safe `.btrc` binding modules for a package when `btrc.toml` exists."""
        toml_path, lock_path = os.path.join(root, "btrc.toml"), os.path.join(root, "btrc.lock")
        toml_d, lock_d = yield [("file", toml_path), ("file", lock_path)]
        empty = {"modules": [], "digests": {}, "link_flags": [], "local_incs": {}, "diagnostics": []}
        if toml_d is None:
            return empty
        from . import bind_gen
        host = bind_gen.active_os(self.target_name)
        entries, locks, diags = bind_gen.parse_manifest(root, self.read(toml_path),
                                                        self.read(lock_path) if lock_d else "", host)
        if diags or not entries:
            return {**empty, "diagnostics": diags}
        modules, digests, flags, local_incs, out_diags, seen_mods = [], {}, [], {}, [], set()
        for entry in entries:
            mod_name = entry.get("module", "")
            if mod_name in seen_mods:
                out_diags.append(["btrc.toml", 0, 0, "E0144", f"duplicate binding module '{mod_name}'"])
                continue
            seen_mods.add(mod_name)
            files, extras, convs, res_diags = bind_gen.resolve_inputs(root, entry)
            if res_diags:
                out_diags.extend(res_diags)
                continue
            dep_paths = [real for _, _, real in files] + extras + convs
            self.stamp(dep_paths)
            self.extra_inputs.update(dep_paths)
            dep_digests = yield [("file", p) for p in dep_paths]
            lock_expected = locks.get(mod_name, "")
            search_dirs = [os.path.join(root, d) for d in entry.get("include-dirs", [])] + [root]
            job = {**self.base, "module": mod_name, "conventions": entry.get("conventions", ""),
                   "files": files, "conv_files": convs, "search_dirs": search_dirs,
                   "symbols": list(entry.get("symbols", ())), "overrides": dict(entry.get("overrides", {})),
                   "lock_digest": lock_expected}
            bkey = key("bind", self.identity, host, mod_name, entry.get("conventions", ""),
                       entry.get("symbols", []), entry.get("overrides", {}), dep_digests, lock_expected)
            raw_out = yield Job("bind", mod_name, bind_gen.run_bind_job, job, bkey)
            res = json.loads(raw_out)
            if res.get("diagnostics"):
                out_diags.extend(res["diagnostics"])
                continue
            btrc_path = os.path.join(root, "build", "bindings", f"{mod_name}.btrc")
            rep_path = os.path.join(root, "build", "bindings", f"{mod_name}.report.json")
            src_bytes, rep_bytes = res["source"].encode("utf-8"), res["report"].encode("utf-8")
            self.write(btrc_path, src_bytes)
            self.write(rep_path, rep_bytes)
            self.loaded[btrc_path] = src_bytes
            digests[btrc_path] = digest(src_bytes)
            modules.append([btrc_path, mod_name])
            flags.extend(res.get("link_flags", ()))
            local_digs = ([d for (_, is_sdk, _), d in zip(files, dep_digests) if not is_sdk]
                          + list(dep_digests[len(files):len(files) + len(extras)]))
            if local_digs:
                local_incs[btrc_path] = [search_dirs, local_digs]
        return {"modules": modules, "digests": digests, "link_flags": flags,
                "local_incs": local_incs, "diagnostics": out_diags}

    def files(self, root: str):
        return self.listing.get(root, [])
        yield

    def compiler_leaf(self):
        return self.compiler
        yield

    # Modules

    def table(self):
        answers = yield [*(("package", root) for root in self.roots), *(("bindings", root) for root in self.roots)]
        packages, bound = answers[:len(self.roots)], answers[len(self.roots):]
        modules, names, owner, generated, companions, link_flags = {}, {}, {}, [], {}, []
        # For each package, the packages it depends on. One that isn't the package its folder has is an error.
        uses = [[self.roots.index(root) for _, root, _ in package["uses"]] for package in packages]
        wrong = [f"{where}: the package in {self.display(root)} is '{packages[self.roots.index(root)]['name']}', "
                 f"not '{name}'" for package in packages for name, root, where in package["uses"]
                 if packages[self.roots.index(root)]["name"] not in (None, name)]
        for index, package in enumerate(packages):
            if package["name"] is None:
                continue
            for path, name in package["modules"]:
                if name in names:  # as a package `Library` with a folder Core has, beside a package `Library.Core`
                    wrong.append(f"two modules are named '{name}': {self.display(names[name])} and "
                                 f"{self.display(path)}")
                modules[path], names[name], owner[path] = name, path, index
        bind_diags, local_incs = [], {}
        for index, binfo in enumerate(bound):
            bind_diags.extend(binfo["diagnostics"])
            link_flags.extend(binfo["link_flags"])
            local_incs.update(binfo.get("local_incs", {}))
            for gpath, gname in binfo["modules"]:
                generated.append(gpath)
                if gname in names and owner[names[gname]] == index:
                    comp_name = f"{gname}.Bindings"
                    modules[gpath], names[comp_name], owner[gpath] = comp_name, gpath, index
                    companions.setdefault(names[gname], []).append(gpath)
                else:
                    modules[gpath], names[gname], owner[gpath] = gname, gpath, index
        inside: dict[str, list[str]] = {}  # for each module that has modules inside it: their names
        for name in names:
            outer, _, last = name.rpartition(".")
            if outer in names:
                inside.setdefault(names[outer], []).append(last)
        # For each package, the modules that each of its own imports unasked: those of the preludes it depends on.
        preludes = [[path for path, _ in package["modules"]] * package["prelude"] for package in packages]
        return {"modules": modules, "names": names, "owner": owner, "uses": uses, "inside": inside,
                "implicit": [[path for other in each for path in preludes[other]] for each in uses],
                "generated": generated, "companions": companions, "link_flags": link_flags, "local_incs": local_incs,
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

    def toolchain(self):
        [compiler] = yield [("compiler",)]
        job = {"cc": self.inputs.cc, "flags": self.flags, "program": self.probe}
        output = yield Job("probe", "cc", toolchain.probe, job,
                           key("toolchain", self.identity, compiler, self.flags, self.probe), process=True)
        return json.loads(output)

    def compile(self, source: tuple, directory: str):
        made, compiler = yield [source, ("compiler",)]
        if made is None or made.get("diagnostics") or not made.get("path"):
            return made if made and made.get("diagnostics") else None
        # The object doesn't depend on how the compiler is run, which the probe checked, so a
        # compile doesn't wait for the probe: until it's done, the compiler runs through `cc`.
        [table] = yield [("table",)]
        inc_dirs, inc_digs = table.get("local_incs", {}).get(source[1], ((), ())) if source[0] == "text" else ((), ())
        cflags = [*self.flags, *(f"-I{d}" for d in inc_dirs)] if inc_dirs else self.flags
        [tools] = yield Peek([("toolchain",)])
        job = {"module": made["label"], "text": self.generated.get(made["path"]), "path": made["path"],
               "cc": self.inputs.cc, "flags": cflags, "command": None if inc_dirs else (tools and tools["compile"])}
        extra_k = (inc_digs,) if inc_digs else ()
        output = yield Job("compile", made["label"], toolchain.compile_c, job,
                           key("compile", self.identity, self.target_name, compiler, self.flags, made["digest"],
                               *extra_k), process=True)
        # Objects live in the package's build directory, where no sweep of the store can reach them.
        out_tag = f"{self.target_name}-{self.profile}" if self.profile else self.target_name
        location = os.path.join(self.output, directory, out_tag, f"{made['label'].split()[0]}.o")
        self.write(location, output)
        return {"digest": digest(output), "path": location}

    def link(self, name: str, objects: list[dict], compiler: str, link_flags: tuple[str, ...] = ()):
        """Links objects into the program `build/bin/<target>/<name>`."""
        [table] = yield [("table",)]
        flags = list(link_flags) or list(table.get("link_flags", ()))
        [tools] = yield Peek([("toolchain",)])
        paths, digests = [found["path"] for found in objects], [found["digest"] for found in objects]
        export_dyn = bool(self.profile and self.profile in self.target.profile_templates)
        job = {"cc": self.inputs.cc, "objects": paths, "command": tools and tools["link"],
               "export_dynamic": export_dyn, "link_flags": flags}
        output = yield Job("link", name, toolchain.link, job,
                           key("link", self.identity, self.target_name, compiler, digests, export_dyn,
                               flags), process=True)
        out_tag = f"{self.target_name}-{self.profile}" if self.profile else self.target_name
        location = os.path.join(self.output, "bin", out_tag, name)
        self.write(location, output, executable=True)
        return location


def in_order(step: tuple) -> tuple:
    """Where a step comes in a build's list of steps: by stage, then by name."""
    return STAGES.index(step[0]), step[1]


def describe(file: str, line: int, column: int, code: str, message: str) -> str:
    where = file if not line else f"{file}:{line}:{column}"
    return f"{where}: error {code}: {message}" if where else f"error {code}: {message}"


def stamp_of(path: str) -> list | None:
    try:
        status = os.stat(path)
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns, status.st_ino]
