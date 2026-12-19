"""The build when something changed: its queries, and the leaves they start from.

Each query is a small rule. queries.py runs them over the package's saved graph, so a rule runs
again only when something it read changed value. A parse result is split into parts (imports,
declarations, each function), so a body edit reaches only what reads that function.

    file(path)             a source file's SHA-256                          leaf
    files(root)            a package's source files                         leaf
    compiler()             the C compiler's identity                        leaf
    toolchain()            how to run the compiler and linker directly      unit: probe
    parse(path)            declarations, and each function's tokens         unit: parse
    package(root)          its name, whether it's the prelude, its modules
    table()                every module, by path and by name
    module(path)           a module's name
    imports(path), declarations(path), functions(path), function(path, name, n), parsed ok(path)
                           parts of a parse; a class's methods are functions named `Class.name`
    scope(path)            the modules a module sees
    healthy(path)          whether it and everything it sees parsed cleanly
    declared(path, name)   the declarations a name means in a module, as written
    qualified(path)        a module's declarations, with each class a signature names spelled with its
                           module, so another module reads them the same way
    resolve(path, name)    what a name means in a module, qualified
    class(name)            a class by its qualified name
    classes(path)          the classes a module declares
    class check(path, name)  a class's own C (see objects.py) and the errors in its declaration
    classes ok(path)       whether every class a module declares is free of errors, which the C of
                           every module that sees it needs
    check(path, name, n)   a function's C; a generic one's errors           unit: check
    module checks(path)    every check in a module, found whole in the store when the module and
                           what it sees are as some earlier build saw them
    generics(path)         a module's generic functions
    requests(path)         the instances of generic functions its checks call
    instances()            every instance the program needs: the requests, and theirs in turn
    instance(path, name, n, types)
                           one instance's C                                 unit: check
    module c(path), instance c(path)
                           a module's C file, and its instances' C file
    object(path), instance object(path)
                           their object files                               unit: compile
    interface(path)        its interface file
    diagnostics(path)      everything wrong with one file
    program()              the executable                                   unit: link
    build()                the root: every diagnostic, and the executable

A check is kept in the store twice: under its tokens, the names it looked up; under its tokens and
what those names mean, its result. The store holds results across packages, branches and clean
checkouts; the graph decides what to look up at all.
"""

from __future__ import annotations

import json
import marshal
import os
import time
from pathlib import Path

from . import toolchain, units
from .build import ENGINE, ROOT, Inputs, Result, Step, write_record
from .old import c, checker
from .queries import Engine, Peek, Untracked
from .scheduler import STAGES, Job, Pool
from .store import Store, digest, key


class BuildError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Pipeline:
    def __init__(self, package: str, store: str, jobs: int, inputs: Inputs, keep_seconds: float, last: dict | None):
        self.package = package
        self.output = os.path.join(package, "build")
        self.store = Store(Path(store))
        self.jobs = jobs
        self.inputs = inputs
        self.keep_seconds = keep_seconds
        self.last = last if last is not None and last.get("store") == str(self.store.root) else None
        self.written: set[str] = set()  # outputs written or confirmed in this build
        self.roots = [root for root, _ in inputs.packages]
        self.listing = dict(inputs.packages)
        self.reads = 0  # files read from disk
        self.loaded: dict[str, bytes] = {}

    def run(self, started: float) -> Result:
        steps, in_workers, value = [], 0, None
        try:
            if self.inputs.cc is None:
                raise BuildError("E0900", "there's no C compiler named cc on the PATH")
            graph, stale = self.prepare()
            language = units.language(self.base)
            self.target, self.builtin = language.target, set(language.types)
            setup = (f"import sys\nsys.path.insert(0, {os.path.dirname(ENGINE)!r})\n"
                     f"import btrc.units\nbtrc.units.language({self.base!r})")
            pool = Pool(self.store, self.jobs, setup)
            self.engine = Engine(self.rules(), graph, stale, pool, self.store)
            self.start()
            try:
                value = self.engine.run(("build",))
            finally:
                pool.stop()
                in_workers = pool.in_workers
            steps = [Step(*step) for step in sorted(set(self.engine.steps),
                                                    key=lambda step: (STAGES.index(step[0]), step[1]))]
            self.save(value, steps)
            diagnostics, executable = value["diagnostics"], value["executable"]
        except RuntimeError as error:
            diagnostics, executable = [f"error {getattr(error, 'code', 'E0900')}: {error}"], None
        self.store.save()
        return Result(steps, diagnostics, executable, self.reads, self.store.lookups,
                      time.perf_counter() - started, in_workers)

    # Leaves

    def prepare(self) -> tuple[dict, list]:
        """Hashes the inputs whose stat changed since the last build, and loads its graph if the
        engine and language are the ones that made it."""
        record = self.last
        self.record = record or {"inputs": {}, "outputs": {}, "saved": 0}
        self.stamps = {}
        for path in self.inputs.files():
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
        self.digests = {path: stamp[3] for path, stamp in self.stamps.items()}
        self.identity = key("engine", [[self.inputs.labels[path], self.digests[path]] for path in self.inputs.engine])
        self.compiler = key("cc", self.digests[self.inputs.cc], self.inputs.environment)
        self.base = {"language": self.inputs.language, "identity": self.identity}
        self.outputs = dict(self.record["outputs"])  # path -> [size, mtime, inode, digest, the node that wrote it]
        if record is None or record.get("identity") != self.identity:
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
            "list": self.inputs.files(), "inputs": self.stamps, "outputs": self.outputs, "saved": time.time_ns(),
            "steps": [(step.stage, step.unit) for step in steps], "diagnostics": value["diagnostics"],
            "executable": value["executable"]})
        self.store.save_live(self.package, graph)
        self.store.sweep(self.keep_seconds, {action for node in self.engine.graph.values() for action in node[3]})

    # Helpers for rules

    def rules(self) -> dict:
        return {"file": self.file, "files": self.files, "compiler": self.compiler_leaf, "toolchain": self.toolchain, "parse": self.parse,
                "package": self.package_rule, "table": self.table, "module": self.module, "imports": self.imports,
                "declarations": self.declarations, "functions": self.functions, "function": self.function,
                "parsed ok": self.parsed_ok, "scope": self.scope, "healthy": self.healthy, "declared": self.declared,
                "qualified": self.qualified, "resolve": self.resolve, "class": self.class_rule,
                "classes": self.classes, "class check": self.class_check, "classes ok": self.classes_ok,
                "check": self.check, "module checks": self.module_checks, "interface of": self.interface_of,
                "generics": self.generics, "requests": self.requests,
                "instances": self.instances, "instances in": self.instances_in, "instance": self.instance,
                "module c": self.module_c, "instance c": self.instance_c, "object": self.object,
                "instance object": self.instance_object, "interface": self.interface,
                "diagnostics": self.diagnostics, "program": self.program, "build": self.build}

    def package_of(self, path: str, module: str) -> str:
        """A module's package: its name without the path of its file in the package, the way
        package_rule names modules, so knowing it costs no lookup."""
        root = next(root for root in self.roots if path.startswith(root + os.sep))
        within = os.path.splitext(os.path.relpath(path, root))[0].split(os.sep)
        return ".".join(module.split(".")[:-len(within)])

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

    # Parsing

    def parse(self, path: str):
        [file_digest] = yield [("file", path)]
        if file_digest is None:
            return None
        if os.path.basename(path) == "package.btrd":
            label = self.shown(path)
        else:
            [module] = yield Untracked([("module", path)])
            label = module or self.shown(path)
        suffix = os.path.splitext(path)[1]
        job = {**self.base, "source": self.read(path), "btrd": suffix == ".btrd"}
        output = yield Job("parse", label, units.parse_file, job, key("parse", self.identity, suffix, file_digest))
        return json.loads(output)

    def package_rule(self, root: str):
        [files] = yield [("files", root)]
        package_file = os.path.join(root, "package.btrd")
        result = {"name": None, "prelude": False, "modules": [], "files": files, "diagnostics": []}
        if package_file not in files:
            result["diagnostics"].append([self.shown(package_file), 0, 0, "E0004", "a package needs a package.btrd"])
            return result
        [parsed] = yield [("parse", package_file)]
        if parsed is None or parsed["diagnostics"]:
            return result
        declaration = next((entry for entry in parsed["declarations"] if entry["kind"] == "package"), None)
        if declaration is None:
            result["diagnostics"].append([self.shown(package_file), 0, 0, "E0004",
                                          "a package file needs a `package` declaration"])
            return result
        name = declaration["name"]
        modules = [[path, ".".join([name, *os.path.splitext(os.path.relpath(path, root))[0].split(os.sep)])]
                   for path in files if path != package_file]
        result.update(name=name, prelude="prelude" in declaration["annotations"], modules=modules)
        return result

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

    def declarations(self, path: str):
        [parsed] = yield [("parse", path)]
        if parsed is None:
            return None
        names, entries = {}, [entry for entry in parsed.get("declarations", []) if "owner" not in entry]
        for entry in entries:
            names.setdefault(entry["name"], []).append([entry["visibility"], entry["data"]])
        signatures = [entry["signature"] for entry in entries if entry["visibility"] != "private"]
        return {"names": names, "signatures": signatures}

    def functions(self, path: str):
        [parsed] = yield [("parse", path)]
        found, counts = [], {}
        for entry in parsed.get("declarations", []) if parsed else []:
            if "text" in entry:
                found.append([entry["name"], counts.get(entry["name"], 0)])
                counts[entry["name"]] = counts.get(entry["name"], 0) + 1
        return found

    def function(self, path: str, name: str, n: int):
        """What a check of one function reads from its file: no line numbers, so an edit above it
        doesn't reach it."""
        [parsed] = yield [("parse", path)]
        entries = [entry for entry in parsed.get("declarations", []) if entry.get("text") and entry["name"] == name] \
            if parsed else []
        if n >= len(entries):
            return None
        entry = entries[n]
        return {"tokens": entry["tokens"], "text": entry["text"], "mentions": entry["mentions"], "data": entry["data"],
                "owner": entry.get("owner")}

    def classes(self, path: str):
        [parsed] = yield [("parse", path)]
        if parsed is None or path.endswith(".btrd"):
            return []
        return sorted({entry["name"] for entry in parsed.get("declarations", []) if entry["kind"] == "class"})

    def class_check(self, path: str, name: str):
        """A class's own C and the errors in its declaration. It reads only the declaration, with
        the classes it names spelled with their modules, so it holds wherever the class moves."""
        module, qualified, healthy = yield [("module", path), ("qualified", path), ("healthy", path)]
        found = [data for _, data in (qualified or {"names": {}})["names"].get(name, []) if data[0] == "class"]
        if module is None or not found or not healthy:
            return None
        job = {**self.base, "module": module, "data": found[0]}
        output = yield Job("check", f"{module}.{name}", units.check_class, job,
                           key("class", self.identity, module, found[0]))
        return json.loads(output)

    def classes_ok(self, path: str):
        [classes] = yield [("classes", path)]
        made = yield [("class check", path, name) for name in classes]
        return all(result is not None and not result["diagnostics"] for result in made)

    def parsed_ok(self, path: str):
        [parsed] = yield [("parse", path)]
        return parsed is not None and not parsed["diagnostics"]

    # Names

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

    def declared(self, path: str, name: str):
        """What a name means in a module: its own declarations if it has any, otherwise every visible
        declaration of that name in its imports and the prelude. An empty answer is a value too, so
        declaring the name somewhere later reaches whatever looked it up."""
        return (yield from self.lookup(path, name, "declarations"))

    def qualified(self, path: str):
        """A module's declarations with each type its signatures name that means one class spelled
        `Module.Class`. A signature is read in other modules, where the same name may mean something
        else or nothing."""
        [own] = yield [("declarations", path)]
        if own is None:
            return None
        types = sorted({type for entries in own["names"].values() for _, data in entries
                        for type in signature_types(data)} - self.builtin)
        answers = yield [("declared", path, type) for type in types]
        meaning = {type: f"{answer[0][0]}.{type}" for type, answer in zip(types, answers)
                   if len(answer) == 1 and answer[0][1][0] == "class"}
        if not meaning:
            return own  # the same object, which the saved graph then holds once
        return {"names": {name: [[visibility, qualify(data, meaning)] for visibility, data in entries]
                          for name, entries in own["names"].items()}}

    def resolve(self, path: str, name: str):
        """What a name means in a module, with the classes its signatures name qualified."""
        return (yield from self.lookup(path, name, "qualified"))

    def class_rule(self, name: str):
        """A class by its qualified name, as another declaration's signature spells it."""
        module, _, short = name.rpartition(".")
        [table] = yield [("table",)]
        path = table["names"].get(module)
        if path is None:
            return None
        [declarations] = yield [("qualified", path)]
        found = [data for _, data in (declarations or {"names": {}})["names"].get(short, []) if data[0] == "class"]
        return [module, found[0]] if len(found) == 1 else None

    def lookup(self, path: str, name: str, source: str):
        scope, table, own = yield [("scope", path), ("table",), (source, path)]
        if own and name in own["names"]:
            return [[table["modules"].get(path), data] for _, data in own["names"][name]]
        others = yield [(source, other) for other in scope["visible"]]
        found = []
        for other, declared in zip(scope["visible"], others):
            for visibility, data in (declared or {"names": {}})["names"].get(name, []):
                if visibility == "public" or (visibility == "package" and table["owner"][other] == table["owner"].get(path)):
                    found.append([table["modules"][other], data])
        return found

    def environment(self, path: str, function: dict):
        """Every declaration a check might read: the names its body mentions and the types in its own
        signature, then the types in the signatures of whatever those name, until nothing new turns up.
        A qualified name is a class another declaration's signature names."""
        names, classes, pending = {}, {}, list(function["mentions"]) + signature_types(function["data"])
        while pending:
            batch = [name for name in dict.fromkeys(pending)
                     if name not in names and name not in classes and name not in self.builtin]
            if not batch:
                break
            answers = yield Untracked([self.meaning(path, name) for name in batch])
            pending = []
            for name, answer in zip(batch, answers):
                if "." in name:
                    classes[name] = answer
                    answer = [answer] if answer else []
                else:
                    names[name] = answer
                pending += [type for _, data in answer for type in signature_types(data)]
        return names, classes

    @staticmethod
    def meaning(path: str, name: str) -> tuple:
        """The query that says what a name a check looked up means: a qualified class, or a name in
        the module."""
        return ("class", name) if "." in name else ("resolve", path, name)

    # Checking and C

    def check(self, path: str, name: str, n: int):
        function, module, healthy = yield [("function", path, name, n), ("module", path), ("healthy", path)]
        if function is None or module is None or not healthy:
            return None
        return (yield from self.checked(path, module, function, f"{module}.{name}", None))

    def instance(self, path: str, name: str, n: int, types: tuple):
        """A generic function checked for one set of types, once its own check found no errors."""
        function, module, functions, checks = yield [("function", path, name, n), ("module", path),
                                                     ("functions", path), ("module checks", path)]
        own = checks[functions.index([name, n])] if checks and [name, n] in functions else None
        if function is None or own is None or own["diagnostics"]:
            return None
        parameters = [parameter for parameter, _ in function["data"][5]]
        label = f"{module}.{name}<{', '.join(types)}>"
        return (yield from self.checked(path, module, function, label, dict(zip(parameters, types))))

    def checked(self, path: str, module: str, function: dict, label: str, bindings: dict | None):
        package = self.package_of(path, module)
        tokens = key("check", self.identity, module, package, function["owner"], function["tokens"], bindings)
        found = self.find(tokens)
        if found is not None:
            reads = json.loads(found)
            answers = yield [self.meaning(path, read) for read in reads]
            output = self.find(key("checked", tokens, dict(zip(reads, answers))))
            if output is not None:
                self.engine.steps.append(("check", label, False))
                return json.loads(output)
        names, classes = yield from self.environment(path, function)
        job = {**self.base, "module": module, "text": function["text"], "names": names, "classes": classes,
               "bindings": bindings, "owner": function["owner"], "package": package}
        output = yield Job("check", label, units.check_function, job, keep=False)
        result = json.loads(output)
        answers = yield [self.meaning(path, read) for read in result["reads"]]
        self.keep(tokens, units.encode(result["reads"]))
        self.keep(key("checked", tokens, dict(zip(result["reads"], answers))), output)
        return result

    def generics(self, path: str):
        """A module's generic functions, as [name, n, the hash of the declaration a call names]. A
        call names the declaration as it reads it, qualified."""
        parsed, qualified = yield [("parse", path), ("qualified", path)]
        found, counts, positions = [], {}, {}
        for entry in parsed.get("declarations", []) if parsed else []:
            if "owner" in entry:  # a method, which can't be generic
                continue
            position = positions[entry["name"]] = positions.get(entry["name"], -1) + 1
            if "text" in entry:
                n = counts[entry["name"]] = counts.get(entry["name"], -1) + 1
                if entry["data"][5]:
                    data = qualified["names"][entry["name"]][position][1]
                    found.append([entry["name"], n, key("declaration", data)])
        return found

    def module_checks(self, path: str):
        """A module's checks, in source order. The store keeps them together under the module's
        declarations, each function's tokens and what the module sees, so a checkout no build has
        seen finds each unchanged module in one lookup rather than two per function."""
        module, functions, healthy, scope, parsed = yield [("module", path), ("functions", path), ("healthy", path),
                                                           ("scope", path), ("parse", path)]
        if module is None or not functions or not healthy:
            return None
        answers = yield [*(("interface of", other) for other in scope["visible"]),
                         *(("module", other) for other in scope["visible"])]
        visible = sorted(zip(answers[len(scope["visible"]):], answers[:len(scope["visible"])]))
        tokens = [entry["tokens"] for entry in parsed["declarations"] if "text" in entry]
        summary = key("module", self.identity, module, parsed["interface"], tokens, visible)
        found = self.find(summary)
        if found is not None:
            return json.loads(found)
        results = yield [("check", path, name, n) for name, n in functions]
        self.keep(summary, units.encode(results))
        return results

    def interface_of(self, path: str):
        [parsed] = yield [("parse", path)]
        return parsed and parsed.get("interface")

    def requests(self, path: str):
        [results] = yield [("module checks", path)]
        if results is None:
            return []
        return sorted({json.dumps(request) for result in results if result for request in result.get("requests", [])})

    def instances(self):
        """Every instance the program needs, by the path of the module that defines it: what the
        checks ask for, then what those instances ask for, until nothing new turns up."""
        [table] = yield [("table",)]
        modules = list(table["modules"])
        asked = yield [("requests", path) for path in modules]
        pending, seen, generics, found = {request for each in asked for request in each}, set(), {}, {}
        while pending - seen:
            batch = sorted(pending - seen)
            seen.update(batch)
            requests = [json.loads(request) for request in batch]
            paths = sorted({table["names"][module] for module, *_ in requests if module in table["names"]} - set(generics))
            generics.update(zip(paths, (yield [("generics", path) for path in paths])))
            targets = []
            for module, name, declaration, types in requests:
                path = table["names"].get(module)
                n = next((n for other, n, digest in generics.get(path, []) if (other, digest) == (name, declaration)), None)
                if n is not None:
                    targets.append((path, name, n, tuple(types)))
            results = yield [("instance", *target) for target in targets]
            pending = set()
            for (path, name, n, types), result in zip(targets, results):
                found.setdefault(path, []).append([name, n, list(types)])
                pending.update(json.dumps(request) for request in (result or {}).get("requests", []))
        return {path: sorted(entries) for path, entries in found.items()}

    def instances_in(self, path: str):
        [instances] = yield [("instances",)]
        return instances.get(path, [])

    def module_c(self, path: str):
        """One module's C: its headers and prototypes, the functions it calls from other C files,
        then its functions in source order. It's assembled from the checks, so it costs no checking.
        Generic functions have no C here: their instances have a C file of their own."""
        module, functions, results, classes, parsed, healthy = yield [
            ("module", path), ("functions", path), ("module checks", path), ("classes", path), ("parse", path),
            ("healthy", path)]
        if module is None or not healthy or not (functions or classes) or (functions and results is None) \
                or any(result is None or result["diagnostics"] for result in results or []):
            return None
        [scope] = yield [("scope", path)]
        made = yield [("class check", path, name) for name in classes]
        sound = yield [("classes ok", other) for other in scope["visible"]]
        if any(result is None or result["diagnostics"] for result in made) or not all(sound):
            return None
        [generics] = yield [("generics", path)]
        generic = {(name, n) for name, n, _ in generics}
        # In source order, each class's own functions where the class is declared.
        own, checks, pairs = dict(zip(classes, made)), iter(zip(functions, results or [])), []
        for entry in parsed.get("declarations", []):
            if entry["kind"] == "class" and entry["name"] in own:
                pairs += [("", result) for result in own.pop(entry["name"])["functions"]]
            if "text" in entry:
                (name, n), result = next(checks)
                if (name, n) not in generic:
                    pairs.append((name, result))
        results = [result for _, result in pairs]
        mains = [result for name, result in pairs if name == "main"]
        if mains and (mains[0]["parameters"] or mains[0]["result"] not in self.target.main):
            return None
        lines = self.c_file(module, results)
        if mains:
            body = c.fill(self.target.main[mains[0]["result"]], {"call": ("call", checker.mangle(module, "main"), [])})
            lines += ["", f"{self.target.entry} {c.Printer(self.target.grammar).statement(('block', body))}"]
        text = "\n".join(lines) + "\n"
        self.write(os.path.join(self.output, "c", f"{module}.c"), text.encode())
        return {"label": module, "c": text, "main": bool(mains), "shown": self.shown(path)}

    def instance_c(self, path: str):
        module, entries = yield [("module", path), ("instances in", path)]
        if module is None or not entries:
            return None
        results = yield [("instance", path, name, n, tuple(types)) for name, n, types in entries]
        if any(result is None or result["diagnostics"] for result in results):
            return None
        text = "\n".join(self.c_file(module, results)) + "\n"
        self.write(os.path.join(self.output, "c", "instances", f"{module}.c"), text.encode())
        return {"label": f"{module} instances", "c": text, "main": False, "shown": self.shown(path)}

    def c_file(self, module: str, results: list[dict]) -> list[str]:
        headers = sorted({header for result in results for header in result["includes"]})
        lines = [c.text(self.target.banner, {"module": module})]
        lines += [c.text(self.target.include, {"header": header}) for header in headers] + [""]
        # The classes it names, then the structs of those whose fields it reads, which need only
        # the typedefs, since a field holds a pointer to an object.
        typedefs = sorted({typedef for result in results for typedef in result.get("typedefs", [])})
        lines += [*typedefs, ""] if typedefs else []
        for structure in sorted({structure for result in results for structure in result.get("structures", [])}):
            lines += [structure, ""]
        lines += [f"{result['prototype']};" for result in results]
        lines += sorted({need for result in results for need in result["needs"]} - {f"{r['prototype']};" for r in results})
        for result in results:
            lines += ["", result["definition"]]
        return lines

    def object(self, path: str):
        return (yield from self.compile(("module c", path), "objects"))

    def instance_object(self, path: str):
        return (yield from self.compile(("instance c", path), os.path.join("objects", "instances")))

    def toolchain(self):
        [compiler] = yield [("compiler",)]
        job = {"cc": self.inputs.cc, "flags": self.target.flags}
        output = yield Job("probe", "cc", toolchain.probe, job, key("toolchain", self.identity, compiler, self.target.flags),
                           process=True)
        return json.loads(output)

    def compile(self, source: tuple, directory: str):
        made, compiler = yield [source, ("compiler",)]
        if made is None:
            return None
        # The object doesn't depend on how the compiler is run, which the probe checked, so a
        # compile doesn't wait for the probe: until it's done, the compiler runs through `cc`.
        [tools] = yield Peek([("toolchain",)])
        job = {"module": made["label"], "c": made["c"], "cc": self.inputs.cc, "flags": self.target.flags,
               "command": tools and tools["compile"]}
        output = yield Job("compile", made["label"], toolchain.compile_c, job,
                           key("compile", self.identity, compiler, digest(made["c"].encode())), process=True)
        # Objects live in the package's build directory, where no sweep of the store can reach them.
        location = os.path.join(self.output, directory, f"{made['label'].split()[0]}.o")
        self.write(location, output)
        return {"digest": digest(output), "path": location, "main": made["main"], "shown": made["shown"]}

    def interface(self, path: str):
        module, declarations = yield [("module", path), ("declarations", path)]
        if module is None or declarations is None or not path.endswith(".btrc"):
            return None
        lines = [f"//! The interface of {module}. Written by btrc; don't edit.", "", *declarations["signatures"]]
        data = ("\n".join(lines) + "\n").encode()
        self.write(os.path.join(self.output, "interfaces", f"{module}.btrd"), data)
        return digest(data)

    # Results

    def diagnostics(self, path: str):
        parsed, module = yield [("parse", path), ("module", path)]
        if parsed is None:
            return []
        shown = self.shown(path)
        found = [[shown, *diagnostic] for diagnostic in parsed["diagnostics"]]
        if module is None:
            return found
        [scope] = yield [("scope", path)]
        found += [[shown, line, column, "E0112", f"there's no module '{name}'"] for line, column, name in scope["missing"]]
        # A class whose declaration has errors reports only those: its methods' errors would follow
        # from them.
        [classes] = yield [("classes", path)]
        made = yield [("class check", path, name) for name in classes]
        declared = {entry["name"]: entry for entry in parsed.get("declarations", []) if entry["kind"] == "class"}
        broken = set()
        for name, result in zip(classes, made):
            for index, code, message in result["diagnostics"] if result else []:
                entry = declared[name]
                line, column = (entry["line"], entry["column"]) if index < 0 else entry["places"][index]
                found.append([shown, line, column, code, message])
                broken.add(name)
        functions, results, instances = yield [("functions", path), ("module checks", path), ("instances in", path)]
        if results is None:
            return found
        entries = [entry for entry in parsed["declarations"] if "text" in entry]
        for entry, result in zip(entries, results):
            if entry.get("owner") in broken:
                continue
            found += self.located(shown, entry, result["diagnostics"] if result else [], "")
            if entry["name"] == "main" and result and not result["diagnostics"] \
                    and (result["parameters"] or entry["data"][5] or result["result"] not in self.target.main):
                found.append([shown, entry["line"], entry["column"], "E0113",
                              f"`main` takes nothing and returns {' or '.join(self.target.main)}"])
        # An instance has errors only where its generic function's own check missed one.
        if instances:
            results = yield [("instance", path, name, n, tuple(types)) for name, n, types in instances]
            by_function = {tuple(function): entry for function, entry in zip(functions, entries)}
            for (name, n, types), result in zip(instances, results):
                found += self.located(shown, by_function[(name, n)], result["diagnostics"] if result else [],
                                      f" (in its instance for {', '.join(types)})")
        return found

    def located(self, shown: str, entry: dict, diagnostics: list, suffix: str) -> list:
        """A check's diagnostics, which point at tokens, as places in the file."""
        found = []
        for token, code, message in diagnostics:
            line, column = units.where(self.base, entry["text"], token)
            column = column + entry["column"] - 1 if line == 1 else column
            found.append([shown, line + entry["line"] - 1, column, code, message + suffix])
        return found

    def program(self):
        packages = yield [("package", root) for root in self.roots]
        [table] = yield [("table",)]
        files = [path for package in packages for path in package["files"]]
        modules = list(table["modules"])
        # Diagnostics and objects are asked for together, so a module compiles once its own checks
        # are done rather than once every module's are.
        answers = yield [*(("diagnostics", path) for path in files), *(("object", path) for path in modules),
                         *(("instance object", path) for path in modules), *(("functions", path) for path in modules),
                         ("compiler",)]
        diagnostics, answers = answers[:len(files)], answers[len(files):]
        objects, functions, compiler = answers[:2 * len(modules)], answers[2 * len(modules):-1], answers[-1]
        mains = [self.shown(path) for path, found in zip(modules, functions) if any(name == "main" for name, _ in found)]
        if len(mains) > 1:
            return {"executable": None, "diagnostics": [["", 0, 0, "E0113", f"a program has one `main`, and this "
                                                                            f"one has {len(mains)}: {', '.join(mains)}"]]}
        if not mains or any(diagnostics) or any(package["diagnostics"] for package in packages):
            return {"executable": None, "diagnostics": []}
        objects = [found for found in objects if found]
        name = packages[-1]["name"]
        [tools] = yield Peek([("toolchain",)])
        job = {"cc": self.inputs.cc, "objects": [found["path"] for found in objects], "command": tools and tools["link"]}
        output = yield Job("link", name, toolchain.link, job,
                           key("link", self.identity, compiler, [found["digest"] for found in objects]), process=True)
        # In a folder of its own, since a file system that ignores case would take a package
        # named Objects for the objects folder.
        location = os.path.join(self.output, "bin", name)
        self.write(location, output, executable=True)
        return {"executable": location, "diagnostics": []}

    def build(self):
        packages = yield [("package", root) for root in self.roots]
        [table] = yield [("table",)]
        files = [path for package in packages for path in package["files"]]
        # The toolchain is asked for here, where nothing waits on it, so its probe starts at once.
        answers = yield [*(("diagnostics", path) for path in files), *(("interface", path) for path in table["modules"]),
                         ("toolchain",), ("program",)]
        diagnostics, program = answers[:len(files)], answers[-1]
        found = [diagnostic for package in packages for diagnostic in package["diagnostics"]]
        found += [diagnostic for each in diagnostics for diagnostic in each] + program["diagnostics"]
        found.sort(key=lambda diagnostic: (diagnostic[0], diagnostic[1], diagnostic[2], diagnostic[3]))
        return {"diagnostics": [describe(*diagnostic) for diagnostic in found], "executable": program["executable"]}


def describe(shown: str, line: int, column: int, code: str, message: str) -> str:
    where = shown if not line else f"{shown}:{line}:{column}"
    return f"{where}: error {code}: {message}" if where else f"error {code}: {message}"


def stamp_of(path: str) -> list | None:
    try:
        status = os.stat(path)
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns, status.st_ino]


def signature_types(data: list) -> list[str]:
    """The type names a declaration's signature uses, its members' included, apart from its own type
    parameters."""
    kind, _, _, _, _, type_parameters, result, parameters, members, _ = data
    own = {name for name, _ in type_parameters}
    names = [name for name in [result, *(parameter[0] for parameter in parameters)] if name and name not in own]
    return names + [name for member in members for name in signature_types(member)]


def qualify(data: list, meaning: dict[str, str]) -> list:
    """A declaration's data with each type that means a class spelled with its module."""
    kind, name, visibility, static, annotations, type_parameters, result, parameters, members, value = data
    own = {parameter for parameter, _ in type_parameters}

    def spelled(type: str | None) -> str | None:
        return type if type is None or type in own else meaning.get(type, type)

    return [kind, name, visibility, static, annotations, type_parameters, spelled(result),
            [[spelled(type), parameter, annotations] for type, parameter, annotations in parameters],
            [qualify(member, meaning) for member in members], value]
