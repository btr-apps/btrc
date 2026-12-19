"""One build that has work to do: the inputs it hashes, the graph it loads and saves, the outputs
it writes, and the queries that know no language.

build.py comes here only when something changed since the package's last build. A subclass adds
the queries that parse, check and write a program: `Pipeline` for the old language half, `Stages`
for the mechanisms that replace it. Both get these:

    file(path)             a source file's SHA-256                          leaf
    files(root)            a package's source files                         leaf
    compiler()             the C compiler's identity                        leaf
    toolchain()            how to run the compiler and linker directly      unit: probe
    table()                every module, by path and by name
    module(path)           a module's name
    imports(path), parsed ok(path)
                           parts of a parse
    scope(path)            the modules a module sees
    healthy(path)          whether it and everything it sees parsed cleanly

A subclass supplies `package(root)`, `parse(path)` and the root, `build()`. In `setup` it loads the
language, sets `flags`, what the C compiler is given, and lists the packages' sources if build.py
couldn't, with `inputs.find`.
"""

from __future__ import annotations

import json
import marshal
import os
import time
from pathlib import Path

from . import toolchain
from .build import ROOT, Inputs, Result, Step, write_record
from .queries import Engine, Peek
from .scheduler import STAGES, Job, Pool
from .store import Store, digest, key


class BuildError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Run:
    failures: tuple = (BuildError,)  # the errors that stop a whole build and carry a code of their own
    flags: list[str] = []

    def __init__(self, package: str, store: str, jobs: int, inputs: Inputs, keep_seconds: float, last: dict | None):
        self.package = package
        self.output = os.path.join(package, "build")
        self.store = Store(Path(store))
        self.jobs = jobs
        self.inputs = inputs
        self.keep_seconds = keep_seconds
        self.last = last if last is not None and last.get("store") == str(self.store.root) else None
        self.written: set[str] = set()  # outputs written or confirmed in this build
        self.roots = list(inputs.roots)
        self.reads = 0  # files read from disk
        self.loaded: dict[str, bytes] = {}

    def run(self, started: float) -> Result:
        steps, in_workers, value = [], 0, None
        try:
            if self.inputs.cc is None:
                raise BuildError("E0900", "there's no C compiler named cc on the PATH")
            self.identify()
            in_a_worker = self.setup()
            graph, stale = self.prepare()
            pool = Pool(self.store, self.jobs, in_a_worker)
            self.engine = Engine(self.rules(), graph, stale, pool, self.store)
            self.start()
            try:
                value = self.engine.run(("build",))
            finally:
                pool.stop()
                in_workers = pool.in_workers
            steps = [Step(*step) for step in sorted(set(self.engine.steps), key=in_order)]
            self.save(value, steps)
            diagnostics, executable = value["diagnostics"], value["executable"]
        except RuntimeError as error:
            code = error.code if isinstance(error, self.failures) else "E0900"
            diagnostics, executable = [f"error {code}: {error}"], None
        self.store.save()
        return Result(steps, diagnostics, executable, self.reads, self.store.lookups,
                      time.perf_counter() - started, in_workers)

    def setup(self) -> str:
        """Loads the language here, and returns the Python a worker runs first to load it there."""
        raise NotImplementedError

    def rules(self) -> dict:
        return {"file": self.file, "files": self.files, "compiler": self.compiler_leaf, "toolchain": self.toolchain,
                "table": self.table, "module": self.module, "imports": self.imports, "parsed ok": self.parsed_ok,
                "scope": self.scope, "healthy": self.healthy}

    # Before and after the queries

    def identify(self) -> None:
        """Hashes the engine, the language and the C compiler, which every result depends on. It
        comes before the language loads, and that before the packages' sources are known."""
        self.record = self.last or {"inputs": {}, "outputs": {}, "saved": 0}
        self.stamps, self.digests = {}, {}
        self.stamp(self.inputs.engine + [self.inputs.cc])
        self.identity = key("engine", [[self.inputs.labels[path], self.digests[path]] for path in self.inputs.engine])
        self.compiler = key("cc", self.digests[self.inputs.cc], self.inputs.environment)
        self.base = {"language": self.inputs.language, "identity": self.identity}

    def stamp(self, paths: list[str]) -> None:
        """Hashes the files whose stat changed since the last build, and keeps the hashes of the rest."""
        for path in paths:
            try:
                status = os.stat(path)
            except OSError:
                continue
            stamp = [status.st_size, status.st_mtime_ns, status.st_ino]
            old = self.record["inputs"].get(path)
            if old is not None and old[:3] == stamp and status.st_mtime_ns < self.record["saved"]:
                self.stamps[path] = old
            else:
                with open(path, "rb") as file:
                    self.loaded[path] = file.read()
                self.reads += 1
                self.stamps[path] = stamp + [digest(self.loaded[path])]
            self.digests[path] = self.stamps[path][3]

    def prepare(self) -> tuple[dict, list]:
        """Hashes the packages' sources, and loads the last build's graph if the engine and
        language are the ones that made it."""
        self.listing = dict(self.inputs.packages)
        self.stamp([path for _, paths in self.inputs.packages for path in paths])
        self.outputs = dict(self.record["outputs"])  # path -> [size, mtime, inode, digest, the node that wrote it]
        if self.last is None or self.last.get("identity") != self.identity:
            return {}, []
        try:
            with open(os.path.join(self.output, "graph"), "rb") as file:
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
        without writing them, like the C of a module that now has errors."""
        self.engine.prune({("build",)})
        for path, entry in list(self.outputs.items()):
            if path in self.written:
                entry[:3] = stamp_of(path)
            elif entry[4] not in self.engine.graph or entry[4] in self.engine.ran:
                del self.outputs[path]
                if os.path.exists(path):
                    os.unlink(path)
        graph = os.path.join(self.output, "graph")
        os.makedirs(self.output, exist_ok=True)
        with open(graph + ".new", "wb") as file:
            marshal.dump((self.engine.graph, self.engine.stale()), file)
        os.replace(graph + ".new", graph)
        write_record(self.package, {
            "store": str(self.store.root), "identity": self.identity, "environment": self.inputs.environment,
            "suffixes": list(self.inputs.suffixes), "list": self.inputs.files(), "inputs": self.stamps,
            "outputs": self.outputs, "saved": time.time_ns(),
            "steps": [(step.stage, step.unit) for step in steps], "diagnostics": value["diagnostics"],
            "executable": value["executable"]})
        self.store.save_live(self.package, graph)
        self.store.sweep(self.keep_seconds, {action for node in self.engine.graph.values() for action in node[3]})

    # Helpers for rules

    def shown(self, path: str) -> str:
        """The path diagnostics show: relative to the package, or to btrc for the standard library."""
        base = self.package if path.startswith(self.package + os.sep) else ROOT
        return os.path.relpath(path, base)

    def find(self, action: str) -> bytes | None:
        self.engine.use(self.engine.current, action)
        return self.store.find(action)

    def keep(self, action: str, data: bytes) -> None:
        self.engine.use(self.engine.current, action)
        self.store.keep(action, data)

    def write(self, path: str, data: bytes, executable: bool = False) -> None:
        """Writes a build output unless the file already holds those bytes, and notes which node wrote it."""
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

    def file(self, path: str):
        return self.digests.get(path)
        yield

    def files(self, root: str):
        return self.listing.get(root, [])
        yield

    def compiler_leaf(self):
        return self.compiler
        yield

    # Modules

    def table(self):
        packages = yield [("package", root) for root in self.roots]
        modules, names, prelude, owner = {}, {}, [], {}
        for index, package in enumerate(packages):
            if package["name"] is None:
                continue
            for path, name in package["modules"]:
                modules[path], names[name], owner[path] = name, path, index
                if package["prelude"]:
                    prelude.append(path)
        return {"modules": modules, "names": names, "prelude": prelude, "owner": owner}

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
        imports, table = yield [("imports", path), ("table",)]
        visible, missing = [], []
        for name, line, column in imports:
            if name in table["names"]:
                visible.append(table["names"][name])
            else:
                missing.append([line, column, name])
        visible += table["prelude"]
        return {"visible": [other for other in dict.fromkeys(visible) if other != path], "missing": missing}

    def healthy(self, path: str):
        [scope] = yield [("scope", path)]
        if scope["missing"]:
            return False
        parsed = yield [("parsed ok", other) for other in [path, *scope["visible"]]]
        return all(parsed)

    # The C toolchain

    def toolchain(self):
        [compiler] = yield [("compiler",)]
        job = {"cc": self.inputs.cc, "flags": self.flags}
        output = yield Job("probe", "cc", toolchain.probe, job, key("toolchain", self.identity, compiler, self.flags),
                           process=True)
        return json.loads(output)

    def compile(self, source: tuple, directory: str):
        made, compiler = yield [source, ("compiler",)]
        if made is None:
            return None
        # The object doesn't depend on how the compiler is run, which the probe checked, so a
        # compile doesn't wait for the probe: until it's done, the compiler runs through `cc`.
        [tools] = yield Peek([("toolchain",)])
        job = {"module": made["label"], "c": made["c"], "cc": self.inputs.cc, "flags": self.flags,
               "command": tools and tools["compile"]}
        output = yield Job("compile", made["label"], toolchain.compile_c, job,
                           key("compile", self.identity, compiler, digest(made["c"].encode())), process=True)
        # Objects live in the package's build directory, where no sweep of the store can reach them.
        location = os.path.join(self.output, directory, f"{made['label'].split()[0]}.o")
        self.write(location, output)
        return {"digest": digest(output), "path": location, "shown": made["shown"]}

    def link(self, name: str, objects: list[dict], compiler: str):
        """Links objects into the program `build/bin/<name>`. It has a folder of its own, since a
        file system that ignores case would take a package named Objects for the objects folder."""
        [tools] = yield Peek([("toolchain",)])
        paths, digests = [found["path"] for found in objects], [found["digest"] for found in objects]
        job = {"cc": self.inputs.cc, "objects": paths, "command": tools and tools["link"]}
        output = yield Job("link", name, toolchain.link, job, key("link", self.identity, compiler, digests),
                           process=True)
        location = os.path.join(self.output, "bin", name)
        self.write(location, output, executable=True)
        return location


def in_order(step: tuple) -> tuple:
    """Where a step comes in a build's list of steps: by stage, then by name."""
    return STAGES.index(step[0]), step[1]


def describe(shown: str, line: int, column: int, code: str, message: str) -> str:
    where = shown if not line else f"{shown}:{line}:{column}"
    return f"{where}: error {code}: {message}" if where else f"error {code}: {message}"


def stamp_of(path: str) -> list | None:
    try:
        status = os.stat(path)
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns, status.st_ino]
