"""One build that has work to do: the inputs it hashes, the graph it loads and saves, the outputs
it writes, and the queries that know no language.

build.py comes here only when something changed since the package's last build. `Stages`, in
stages.py, adds the queries that parse, check and generate code. These are the ones here:

    file(path)             a source file's SHA-256                          leaf
    files(root)            a package's source files                         leaf
    compiler()             the C compiler's identity                        leaf
    toolchain()            how to run the compiler and linker directly      job: probe

modules.py has those that know which modules there are. The subclass supplies the root, `build()`. In `setup` it loads
the language, sets `flags`, the arguments the C compiler gets, and lists the packages' source
files with `inputs.find` if build.py couldn't.
"""

import json
import marshal
import os
import time
from contextlib import suppress
from pathlib import Path

from . import installed, reader, scheduler, toolchain
from .build import (ENGINE, ROOT, Damaged, Inputs, Result, Step, joined, kept, packed, stamp_of, state_key, state_path,
                    stdlib_files)
from .queries import FIRST, Engine, Graph, Peek, Untracked, as_rules
from .scheduler import STAGES, Again, Job, Pool
from .store import Store, bring, digest, key, write

NATIVE = (  # in bind_gen.py and libraries.py
    "bindings", "bind entry", "link flags", "manifest", "libraries", "linked", "c source", "exports", "header",
    "runtime", "runtime object")


class BuildError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def leaf(value):
    """A query that waits for nothing."""
    return value
    yield


class Run:
    failures: tuple = (BuildError,)  # the errors that stop a whole build and have a code of their own
    flags: list[str] = []  # the arguments the C compiler gets
    links = False  # whether it compiles and links what it writes in the target: for a patch it only writes that
    probe = ""  # a small program in the target, which the toolchain probe compiles and links

    def __init__(self, package: str, store: str, jobs: int, inputs: Inputs, keep_seconds: float, last: dict | None):
        self.package, self.output = package, os.path.join(package, "build")
        self.store, self.jobs, self.inputs = Store(Path(store)), min(jobs, scheduler.MOST), inputs
        self.target_name, self.profile, self.check_only = inputs.target, inputs.profile, inputs.check_only
        self.compiles, self.keep_seconds = True, keep_seconds
        self.last, self.graph, self.tools, self.unsure = last, ([], {}), [{}, "", ""], False
        self.written, self.roots, self.watched = set(), list(inputs.roots), {p: stamp_of(p) for p in stdlib_files()}
        self.reads, self.loaded, self.generated, self.asked = 0, {}, {}, None
        self.early = self.spare = self.answering = None  # `spare` is the early compiler until a file has it
        self.others, self.outputs, self.begun = {}, {}, []  # `begun`: what it takes over that is about a whole program

    def run(self, started: float, turn: int = 0) -> Result:
        steps, in_workers, value = [], 0, {}
        try:
            if not self.check_only and self.inputs.cc and (self.last is None or self.last["compiles"]):
                with suppress(OSError):
                    self.asked = toolchain.asked(self.inputs.cc)
                    if self.last and self.last["direct"]:
                        self.early = self.spare = toolchain.Early(self.last["direct"])
            self.identify()
            in_a_worker = self.setup()
            self.target_name = joined(self.target.name, self.inputs.processor)
            choice = str(self.language.surfaces["host"].all("surface")[0].named["compilerChoice"])
            self.watched[choice] = stamp_of(choice)  # `cc` can be a program that runs what this link leads to
            # What a patch is for has read the headers already.
            self.flags = self.target.flags_for("live" if self.profile == "patch" else self.profile)
            if self.flags is None:
                raise BuildError("E0004", f"target '{self.target.name}' has no profile '{self.profile}'")
            if self.inputs.processor and self.inputs.processor not in self.target.processors:
                raise BuildError("E0004", f"target '{self.target.name}' has no processor '{self.inputs.processor}'")
            self.link_flags = self.target.flags_of("link", self.profile, self.inputs.processor)
            self.emit_lines = bool(self.target.line_template
                                   and {self.profile or "default", "*"} & self.target.line_profiles)
            saved, self.graph = self.saved_state(self.target_name, self.profile)
            self.last = saved if saved and self.is_here(saved) else None
            self.record = self.last or {"inputs": {}, "saved": 0, "outputs": {  # those it doesn't write now go
                self.package + path[len(saved["roots"][-1]):]: [*[None] * 4, ("no node",)]
                for path in saved["outputs"]} if saved else {}}
            self.compiles = bool(self.probe)
            self.links = self.compiles and not self.check_only and self.profile != "patch"
            if self.compiles and (self.inputs.cc or not self.check_only):
                if self.inputs.cc is None:
                    raise BuildError("E0900", self.no_compiler())
                same = self.last and self.last["environment"] == self.inputs.environment and not turn
                stamps = self.last["tools"][0] if same else {}
                self.unsure = self.inputs.cc[0] in stamps and all(stamp_of(path) == stamps[path] for path in stamps)
                self.tools = self.last["tools"] if self.unsure else self.last and self.answer()
            stale, graph = self.prepare(not turn)
            pool = Pool(self.store, self.jobs, in_a_worker, self.runs)
            self.engine = Engine(self.rules(), graph, stale, pool, self.store)
            self.start()
            try:
                value = self.engine.run(("build",), FIRST)
                self.settle()
                steps = [Step(*step) for step in sorted(set(self.engine.steps), key=in_order)]
                if not self.check_only:
                    self.save(value, steps)
            finally:
                pool.stop()
                in_workers = pool.in_workers
        except (Again, Damaged) as changed:
            if isinstance(changed, Damaged):
                Path(self.state).unlink(missing_ok=True)
            if turn < 4:
                return type(self)(self.package, str(self.store.root), self.jobs, self.inputs, self.keep_seconds,
                                  self.last).run(started, turn + 1)
            value = {"diagnostics": [f"error E0900: {changed} changed each time the build read it"]}
        except RuntimeError as error:
            code = error.code if isinstance(error, self.failures) else "E0900"
            value = {"diagnostics": [f"error {code}: {error}"]}
            if not self.check_only and code == "E0900":  # a compiler can be faster than the check of the whole program
                inputs = Inputs(self.package, self.inputs.language, self.target.name, self.profile, True,
                                self.inputs.processor)
                check = type(self)(self.package, str(self.store.root), self.jobs, inputs, self.keep_seconds, None)
                value["diagnostics"] = check.run(started).diagnostics or value["diagnostics"]
        finally:
            if self.early:
                self.early.end()
            if self.asked:
                self.asked.communicate()  # what stopped this build came before the question
        return Result(steps, value["diagnostics"], value.get("executable"), self.reads, self.store.lookups,
                      time.perf_counter() - started, in_workers, value.get("outputs", ()), value.get("why", ""))

    def saved_state(self, target: str, profile: str) -> tuple:
        self.state = state_path(self.package, target, profile)
        return kept(self.state, True, self.store.root)

    def is_here(self, saved: dict) -> bool:
        """Whether a record is of a build in this folder and with this store."""
        return [saved["roots"][-1], saved["store"]] == [self.package, str(self.store.root)]

    @staticmethod
    def no_compiler() -> str:
        custom = os.environ.get("BTRC_CC", "").strip()
        return (f"there's no executable C compiler '{custom}' (from BTRC_CC)" if custom
                else "there's no C compiler named cc on the PATH")

    def rules(self) -> dict:
        return {"files": lambda root: leaf(self.listing.get(root, [])),
                # With links resolved: another checkout of the compiler has the standard library somewhere else.
                "uses": lambda root: leaf(self.uses.get(root, [])), "compiler": self.compiler_leaf,
                "sdkroot": lambda: leaf(os.environ.get("SDKROOT", "")), **dict.fromkeys(NATIVE, self.native_rule),
                **as_rules(self.file, self.toolchain)}

    def emits(self) -> tuple[bool, str]:
        """What the profile changes in the C that a check writes: whether that says which line of the source it's from,
        and which templates it has instead of the usual ones."""
        target, lines = self.target, {self.profile or "default", "*"} & self.target.line_profiles
        return (bool(target.line_template and lines),
                f"profile_{self.profile}" if self.profile in target.profile_templates else "")

    # Before and after the queries

    def identify(self) -> None:
        """Hashes the engine, the language and the C compiler, which every result depends on. It
        comes before the language loads, and that before the packages' sources are known."""
        self.record = self.last or {"inputs": {}, "outputs": {}, "saved": 0}
        self.stamps, self.digests, self.canon = {}, {}, {}
        btrds = {path for path in self.inputs.engine if path.endswith(".btrd")}
        self.stamp(self.inputs.engine, btrds)
        names = self.inputs.labels()
        self.identity = key("engine", [[names[p], self.canon.get(p, self.digests[p])] for p in self.inputs.engine])
        raw = key("btrd", marshal.version, [[names[p], self.digests[p]] for p in self.inputs.engine])
        self.base = {"language": self.inputs.language, "identity": self.identity, "raw": raw,
                     "store": str(self.store.root), "target": self.target_name, "processor": self.inputs.processor}

    def stamp(self, paths: list[str], canonicalize: set[str] = frozenset()) -> None:
        """Hashes the files whose stat changed since the last build, and reuses the hashes of the rest."""
        for path in paths:
            if (path in self.digests and (path not in canonicalize or path in self.canon)
                    or (stamp := stamp_of(path)) is None):
                continue
            want_canon = path in canonicalize
            old = self.record["inputs"].get(path)
            if (old is not None and old[:3] == stamp and stamp[1] < self.record["saved"]
                    and (not want_canon or len(old) >= 5)):
                self.stamps[path] = old
            else:
                raw_d = self.load(path)
                self.stamps[path] = stamp + ([raw_d, digest(reader.canonical(self.loaded[path]))] if want_canon
                                             else [raw_d])
            self.digests[path] = self.stamps[path][3]
            if want_canon:
                self.canon[path] = self.stamps[path][4]

    def prepare(self, library: bool = True) -> tuple[list, Graph]:
        """Hashes the packages' sources, and loads the last build's graph if the engine and language are the ones that
        made it. Without one a build begins with the graph of the standard library, if there is that."""
        self.listing = dict(self.inputs.packages)
        if self.last is not None and self.last.get("identity") == self.identity:
            stale, graph = self.graph[0], Graph(self.graph[1])
        else:
            stale, graph = [], library and installed.begin(self) or Graph({})
            self.begun = [node for node in graph if not node[1:] and node != ("sdkroot",)]
        self.stamp([path for _, paths in self.inputs.packages for path in paths])
        self.stamp([*self.record.get("extra_inputs", ()), *self.record.get("absent_inputs", ())])
        self.outputs = dict(self.record["outputs"])  # path -> [size, mtime, inode, digest, the node that wrote it]
        return stale, graph

    def start(self) -> None:
        """Gives the leaves their values in this build, and reruns whatever wrote an output file that
        has since changed on disk."""
        engine = self.engine
        for root in {*self.roots, *self.record.get("roots", ())}:
            engine.change(("files", root), self.listing.get(root, []))
            engine.change(("uses", root), self.uses.get(root, []))
        for path in set(self.record["inputs"]) | set(self.record.get("absent_inputs", ())) | set(self.digests):
            engine.change(("file", path), self.digests.get(path))
        if self.tools:
            engine.change(("compiler",), self.tools[2])
        engine.forced.update(self.begun)
        engine.change(("sdkroot",), os.environ.get("SDKROOT", ""))
        if (tools := engine.graph.get(("toolchain",))) and tools[0]["said"] != self.tools[1]:
            engine.force(("toolchain",))
        for path, entry in self.outputs.items():
            if stamp_of(path) != entry[:3]:
                engine.force(entry[4])

    def save(self, value: dict, steps: list) -> None:
        """Saves the graph and the record, and deletes the outputs of nodes that are gone or that ran
        without writing them, like the target file of a module that now has errors."""
        self.engine.prune({("build",)})
        graph = self.engine.graph
        for path, entry in list(self.outputs.items()):
            if path not in self.written and (entry[4] not in self.engine.graph or entry[4] in self.engine.ran):
                del self.outputs[path]
                Path(path).unlink(missing_ok=True)
        live_extra, live_absent = (
            sorted({p for n, e in graph.items() if n[0] in ("bind entry", "libraries")
                    for p in e[0].get(field, ())}) for field in ("deps", "absent"))
        base_files = set(self.inputs.files(self.compiles)) | set(live_extra)
        live_stamps = {p: s for p, s in self.stamps.items() if p in base_files}
        env = (self.inputs.environment if self.compiles else
               {"SDKROOT": os.environ.get("SDKROOT", "")} if ("sdkroot",) in self.engine.graph else {})
        record = {
            "store": str(self.store.root), "identity": self.identity, "environment": env, "target": self.target_name,
            "profile": self.profile, "compiles": self.compiles, "outputs_list": list(value.get("outputs", ())),
            "why": value.get("why", ""), "suffixes": list(self.inputs.suffixes), "roots": self.roots,
            "list": self.inputs.files(self.compiles), "inputs": live_stamps, "tools": self.tools,
            "watched": self.watched, "folders": self.folders, "extra_inputs": live_extra, "absent_inputs": live_absent,
            "outputs": self.outputs, "saved": time.time_ns(), "steps": [(step.stage, step.name) for step in steps],
            "diagnostics": value["diagnostics"], "executable": value["executable"], "owed": value.get("owed", ()),
            "direct": (tools := graph.get(("toolchain",))) and tools[0]["compile"]}
        data = packed(record, self.engine.stale(), graph.packed())
        write(self.state, data)
        write(state_key(self.store.root, data), b"")
        if not self.inputs.target:
            write(os.path.join(self.output, "default-target"), self.target.name.encode())
        write(self.store.root / "live" / key(self.state), packed({"graph": self.state}))
        self.store.sweep(self.keep_seconds, key(self.state))

    # Helpers for rules

    def display(self, path: str) -> str:
        """The path a diagnostic shows: from the package's folder, or from this repository for its own files."""
        path = os.path.join(self.package, path)
        under = any((path + os.sep).startswith(root + os.sep) for root in self.roots)
        return os.path.relpath(path, self.package if under else ROOT)

    def find(self, action: str) -> bytes | None:
        self.engine.use(self.engine.current, action)
        return self.store.find(action)

    def write(self, path: str, data: bytes, executable: bool = False) -> None:
        """Writes a build output unless the file already has those bytes, and records which node wrote it."""
        path = os.path.join(self.package, path)
        data_digest = digest(data)
        entry = self.outputs.get(path)
        stamp = entry and entry[:3]
        if entry is None or entry[3] != data_digest or stamp_of(path) != stamp:
            stamp = write(path, data)
            if executable:
                os.chmod(path, 0o755)
        self.outputs[path] = [*stamp, data_digest, self.engine.current]
        self.written.add(path)

    def load(self, path: str) -> str:
        """Reads a file, and returns the hash of what is in it now."""
        with open(os.path.join(self.package, path), "rb") as file:
            self.loaded[path] = file.read()
        self.reads += 1
        return digest(self.loaded[path])

    def code(self, *modules: str) -> list[str]:
        """The hashes of the engine's files that run an outside program. A job's key has these in place of the whole
        engine if it has all else that the program gets, so a change elsewhere in the engine compiles no C again."""
        return [self.digests[os.path.join(ENGINE, each)] for each in modules]

    def read(self, path: str) -> str:
        """The text of a source or of a file that btrc made. It's the one that has the hash which the build uses."""
        if path not in self.loaded:
            made = self.outputs.get(os.path.join(self.package, path), [None] * 4)
            if self.digests.get(path, made[3]) not in (None, self.load(path)):
                raise Again(path)
        return self.loaded[path].decode()

    # Leaves

    def scoped_dir(self, kind: str, root: str) -> str:
        """The folder in the build folder with what is made for a package and a target, such as its `bindings`. It is
        named from the package that is built, so that a file of a library has one name whoever uses the library."""
        base = os.path.join("build", kind, self.target_name)
        return base if root == self.package else os.path.join(base, f"dep-{digest(root.encode())[:12]}")

    def fetched(self, root: str) -> bool:
        """Whether a package came from a repository."""
        return root.startswith(os.path.join(self.store.root, "packages", ""))

    def owned_root(self, path: str, kind: str) -> str | None:
        return next((root for root in self.roots if os.path.dirname(path) == self.scoped_dir(kind, root)), None)

    def file(self, path: str):
        if self.owned_root(path, "bindings") is None:
            return self.digests.get(path)
        return (yield from self.bound(path)).get("digest")

    def bound(self, path: str):
        """What was made for the module of a binding, and nothing for another file."""
        if (owner := self.owned_root(path, "bindings")) is not None:
            [bindings] = yield [("bindings", owner)]
            if path in bindings["entries"]:
                return (yield [("bind entry", owner, *bindings["entries"][path])])[0]
        return {}

    def native_rule(self, *asked):
        from . import libraries  # which loads the binder
        return (yield from libraries.RULES[self.engine.current[0]](self, *asked))

    # The C toolchain

    def answer(self) -> list:
        """Which C compiler `cc` is by what it says now: the stamps of the files and folders that are part of it, a
        key with their paths, for commands that name them, and one without, for what the commands make."""
        (process, self.asked), cc = (self.asked, None), self.inputs.cc
        names, paths = toolchain.Background(lambda: toolchain.ask(cc, self.store, process)).result() or (
            [digest(Path(cc[0]).read_bytes()), *cc[1:]], cc[:1])
        compiler = key("cc", self.inputs.environment, names)
        return [{path: stamp_of(path) for path in paths}, key("cc", paths, compiler), compiler]

    def settle(self) -> None:
        """Before a job that runs `cc` itself, and at the end: until then the compiler is the last build's, if that is
        still as it was, so nothing waits for the answer."""
        if self.unsure or self.tools is None:
            last, self.tools = self.tools, self.answering and self.answering.result() or self.answer()
            if last not in (None, self.tools):
                raise Again(self.inputs.cc[0])
        self.unsure = False

    def compiler_leaf(self):
        """A first build has no last one's compiler. It parses and checks while `cc` answers."""
        if self.tools is None:
            yield Job("probe", "", lambda _: self.settle(), {}, process=True)
        return self.tools[2]

    def toolchain(self):
        yield Untracked([("compiler",)])
        self.settle()
        said = self.tools[1]
        job = {"cc": self.inputs.cc, "flags": self.flags, "link_flags": self.link_flags,
               "program": self.probe, "ext": self.target.probe_ext}
        known = key("toolchain", self.code("toolchain.py"), said, job)
        made = json.loads((yield Job("probe", "cc", toolchain.probe, job, known, process=True)))
        return {**made, "why": made["why"] and f"{made['why']}. {self.advice}", "said": said}

    def compile(self, source: tuple, directory: str):
        made, compiler = yield [source, ("compiler",)]
        if made is None or made.get("diagnostics") or not made.get("path"):
            return made if made and made.get("diagnostics") else None
        inc_dirs, inc_digs, headers = (), (), ()
        if source[0] == "text" and (owner := self.owned_root(source[1], "bindings")) is not None:
            inc_dirs, inc_digs, headers = (yield from self.bound(source[1])).get("local_inc") or ((), (), ())
        cflags = [*self.flags, *inc_dirs, f"-ffile-prefix-map={owner}=."] if inc_dirs else self.flags
        busy = self.engine.pool.ready  # then waiting for a faster way to compile costs nothing
        [tools] = yield [("toolchain",)] if self.foreign else (Untracked if busy else Peek)([("toolchain",)])
        if self.foreign and not tools.get("ok", True):
            return {"path": made["path"], "cross": tools["why"]}
        job = {"module": made["label"], "text": self.generated.get(made["path"]), "cc": self.inputs.cc,
               "digests": {made["path"]: made["digest"]}, "flags": cflags,
               "command": None if inc_dirs else (tools and tools["compile"])}
        if job["command"] is None:
            self.settle()
        elif self.unsure and not self.answering:
            self.answering = toolchain.Background(self.answer)  # while the first files compile
        early, self.spare = self.spare if self.early and self.early.command == job["command"] else None, None
        reads = {path: self.outputs.get(path) or self.stamps.get(path) for path in (made["path"], *headers)}
        output = yield Job("compile", made["label"],
                           early.compile if early else lambda given: toolchain.compile_c([given])[0], job,
                           key("compile", self.code("toolchain.py"), self.target_name, compiler, made["digest"],
                               [each.replace(owner, ".") for each in cflags] if inc_dirs else cflags, inc_digs),
                           process=True, reads=reads,
                           several=toolchain.compile_c if job["command"] and not early else None)
        name, folder = made["label"].split()[0], joined(self.target_name, self.profile)
        out = os.path.join(self.output, directory, folder, f"{name}.o")
        self.write(out, output)
        return {"digest": digest(output), "path": out}

    def link(self, name: str, objects: list[dict], compiler: str):
        """Links `build/bin/<target>/<name>`, or a library in `build/lib`, and says which files go beside it. What is
        linked for a debugger can say where its objects are, as on macOS, so another folder's isn't the same."""
        flags, more, said = yield [("link flags",), ("linked",), ("manifest", self.roots[-1])]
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
        reads = {path: self.stamps.get(path) for path in more["files"]}
        output = yield Job("link", name, toolchain.link, job,
                           key("link", self.code("toolchain.py"), self.target_name, compiler,
                               [f["digest"] for f in objects], self.link_flags, flags, more["flags"], more["digests"],
                               archive, file, self.emit_lines and self.output), process=True, reads=reads)
        kind, folder = "lib" if library else "bin", joined(self.target_name, self.profile)
        location = os.path.join(self.output, kind, folder, file)
        self.write(location, output, executable=True)
        if not library:
            bring(said["data"].get("app", {}).get("files", ()), self.roots[-1], os.path.dirname(location))
        return location, more["beside"]


def in_order(step: tuple) -> tuple:
    """Where a step comes in a build's list of steps: by stage, then by name."""
    return STAGES.index(step[0]), step[1]


def describe(file: str, line: int, column: int, code: str, message: str) -> str:
    where = file if not line else f"{file}:{line}:{column}"
    return f"{where}: error {code}: {message}" if where else f"error {code}: {message}"
