"""The full build, run when something changed. Every unit of work starts as soon as its inputs
are ready, and is skipped when the store holds its result under the hash of those inputs.

    parse    per file      declarations, the module's interface, and each function's tokens and mentioned names
    check    per function  types and C, keyed by the function's tokens and the declarations of every name it mentions
    compile  per module    the C compiler, keyed by the module's C
    link     once          keyed by the object files

No key includes another function's body, so editing a body reruns that function, its module's C
compile and the link. A comment, even inside a function, stops after parse.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import units
from .build import ENGINE, ROOT, Inputs, Result, Step, write_record
from . import c
from .checker import mangle
from .scheduler import Scheduler, Task
from .store import Store, digest, key


@dataclass(eq=False)
class Package:
    root: Path
    index: int
    file: Module | None = None  # package.btrd
    modules: list[Module] = field(default_factory=list)
    name: str | None = None
    prelude: bool = False


@dataclass(eq=False)
class Module:
    package: Package
    path: Path
    shown: str  # the path diagnostics show
    name: str | None = None  # known once the package file is parsed
    parsed: dict | None = None
    digest: str = ""  # of its parse result
    parse_task: Task | None = None
    compile_task: Task | None = None
    summary_key: str = ""  # names its checked C and diagnostics, from its parse result and what it can see
    summary: dict | None = None  # its checked C and diagnostics, when the store had them
    failed: bool = False  # its own checks found errors
    results: list = field(default_factory=list)  # (declaration, check result) in declaration order
    problems: list = field(default_factory=list)  # its check diagnostics: line, column, code, message
    object: bytes | None = None


class BuildError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Pipeline:
    def __init__(self, package: str, store: str, jobs: int, inputs: Inputs, keep_seconds: float):
        self.package = Path(package)
        self.output = self.package / "build"
        self.store = Store(Path(store))
        self.jobs = jobs
        self.inputs = inputs
        self.language = Path(inputs.language)
        self.keep_seconds = keep_seconds
        self.diagnostics: list[str] = []
        self.outputs: list[Path] = []
        self.executable: str | None = None
        self.table: dict[str, Module] | None = None  # modules by name, once every package file is parsed

    def run(self, started: float) -> Result:
        steps: list[Step] = []
        self.scheduler = None
        try:
            self.packages = self.discover()
            steps = self.full()
        except RuntimeError as error:
            self.diagnostics.append(f"error {getattr(error, 'code', 'E0900')}: {error}")
        diagnostics = sorted(self.diagnostics)
        self.store.save()
        files = self.inputs.files() + [str(path) for path in self.outputs]
        if steps and all(path in self.store.files for path in files):
            write_record(str(self.package), {
                "store": str(self.store.root), "environment": self.inputs.environment, "inputs": self.inputs.files(),
                "stamps": {path: tuple(self.store.files[path][:3]) for path in files}, "saved": time.time_ns(),
                "steps": [(step.stage, step.unit) for step in steps], "diagnostics": diagnostics,
                "executable": self.executable})
            self.store.save_live(str(self.package))
            self.store.sweep(self.keep_seconds)
        return Result(steps, diagnostics, self.executable, self.store.reads, self.store.lookups,
                      time.perf_counter() - started, self.scheduler.in_workers if self.scheduler else 0)

    def discover(self) -> list[Package]:
        packages = []
        for index, (root, files) in enumerate(self.inputs.packages):
            package, package_file = Package(Path(root), index), Path(root) / "package.btrd"
            if str(package_file) not in files:
                raise BuildError("E0004", f"{self.shown(package_file)}: a package needs a package.btrd")
            package.file = Module(package, package_file, self.shown(package_file))
            package.modules = [Module(package, Path(path), self.shown(Path(path))) for path in files
                               if path != str(package_file)]
            packages.append(package)
        if self.inputs.cc is None:
            raise BuildError("E0900", "there's no C compiler named cc on the PATH")
        return packages

    def shown(self, path: Path) -> str:
        return str(path.relative_to(self.package if path.is_relative_to(self.package) else ROOT))

    def full(self) -> list[Step]:
        self.cc = self.inputs.cc
        self.identity = key("engine", [[Path(path).name, self.store.file_digest(Path(path))] for path in self.inputs.engine])
        self.compiler = key("cc", self.store.file_digest(Path(self.cc)), self.inputs.environment)
        self.base = {"language": str(self.language), "identity": self.identity}
        language = units.language(self.base)
        self.target, self.builtin = language.target, set(language.types)
        setup = (f"import sys\nsys.path.insert(0, {os.path.dirname(ENGINE)!r})\n"
                 f"import btrc.units\nbtrc.units.language({self.base!r})")
        self.scheduler = Scheduler(self.store, self.jobs, setup)
        self.parsing = sum(1 + len(package.modules) for package in self.packages)
        files = [module for package in self.packages for module in [package.file, *package.modules]]
        for module in files:  # every parse task exists before any runs, so a check can wait on any of them
            module.parse_task = self.parse_task(module)
        for module in files:
            self.scheduler.add(module.parse_task)
        self.scheduler.run()
        return [Step(task.stage, task.label(), task.ran) for task in self.scheduler.steps()]

    # Parse

    def parse_task(self, module: Module) -> Task:
        def prepare() -> tuple[str, callable]:
            source_digest = self.store.file_digest(module.path)
            return key("parse", self.identity, module.path.suffix, source_digest), lambda: {
                **self.base, "source": self.store.read_text(module.path), "btrd": module.path.suffix == ".btrd"}
        return Task("parse", (module is not module.package.file, module.package.index, str(module.path)),
                    lambda: module.name or module.package.name or module.shown, prepare,
                    lambda output: self.parsed(module, output), units.parse_file)

    def parsed(self, module: Module, output: bytes) -> None:
        module.parsed, module.digest = json.loads(output), digest(output)
        self.report(module, module.parsed["diagnostics"])
        package = module.package
        if module is package.file:
            declaration = next((entry for entry in module.parsed.get("declarations", [])
                                if entry["kind"] == "package"), None)
            if declaration is None:
                self.diagnostics.append(f"{module.shown}: error E0004: a package file needs a `package` declaration")
            else:
                package.name, package.prelude = declaration["name"], "prelude" in declaration["annotations"]
                for other in package.modules:
                    other.name = ".".join([package.name, *other.path.relative_to(package.root).with_suffix("").parts])
        self.parsing -= 1
        if module is package.file and all(other.file.parsed is not None for other in self.packages):
            self.table = {other.name: other for each in self.packages if each.name for other in each.modules}
            for other in self.table.values():
                if other.parsed is not None:
                    self.plan(other)
        elif module is not package.file and self.table is not None and package.name:
            self.plan(module)
        if self.parsing == 0:
            self.add_link()

    # Check

    def plan(self, module: Module) -> None:
        """Adds the module's checks, which start once every module they can see is parsed."""
        if module.path.suffix == ".btrc":
            self.materialize(self.output / "interfaces" / f"{module.name}.btrd", interface(module).encode())
        functions = [entry for entry in module.parsed.get("declarations", []) if "text" in entry]
        if not functions:
            return
        visible = []
        for name, line, column in module.parsed.get("imports", []):
            if name not in self.table:
                self.diagnostics.append(f"{module.shown}:{line}:{column}: error E0112: there's no module '{name}'")
                return
            visible.append(self.table[name])
        visible += [other for package in self.packages if package.prelude for other in package.modules]
        visible = [other for other in dict.fromkeys(visible) if other is not module]
        module.results = [None] * len(functions)
        parses = [module.parse_task, *(other.parse_task for other in visible)]

        def prepare() -> tuple[str, None] | None:
            if any(other.parsed["diagnostics"] for other in [module, *visible]):
                return None  # a file it reads has errors, and checking against it would only add more
            module.summary_key = key("module", self.identity, module.name, module.digest,
                                     [[other.name, other.parsed["interface"]] for other in visible])
            return module.summary_key, None

        def finish(output: bytes | None) -> None:
            if output is not None:
                module.summary = json.loads(output)
                return
            checks = [self.add_check(module, index, entry, visible, parses) for index, entry in enumerate(functions)]
            self.scheduler.wait_for(module.compile_task, checks)

        # A module whose file and whose imports' declarations are as some earlier build saw them
        # takes its C from the store in one lookup, without looking up each function.
        summary = self.scheduler.add(Task("check", (module.package.index, str(module.path), -1), lambda: module.name,
                                          prepare, finish, None), parses)
        module.compile_task = self.add_compile(module, [summary])

    def add_check(self, module: Module, index: int, declaration: dict, visible: list[Module],
                  parses: list[Task]) -> Task:
        """A check is kept twice: under its tokens, the names it read; under its tokens and what those
        names mean, its result. A name the function never looked up can't change it."""
        tokens = key("check", self.identity, module.name, declaration["tokens"])
        task: Task

        def prepare() -> tuple[str, callable] | None:
            if any(other.parsed["diagnostics"] for other in [module, *visible]):
                return None
            reads = self.store.find(tokens)
            result_key = "" if reads is None else self.checked(tokens, json.loads(reads), module, visible)

            def job() -> dict:
                names = self.environment(module, visible, declaration)
                return {**self.base, "module": module.name, "text": declaration["text"], "names": names}
            return result_key, job

        def finish(output: bytes | None) -> None:
            result = json.loads(output) if output else None
            if task.ran:
                self.store.keep(tokens, units.encode(result["reads"]))
                self.store.keep(self.checked(tokens, result["reads"], module, visible), output)
            for token, code, message in result["diagnostics"] if result else []:
                line, column = units.where(self.base, declaration["text"], token)
                column = column + declaration["column"] - 1 if line == 1 else column
                module.problems.append([line + declaration["line"] - 1, column, code, message])
            module.failed |= result is None or bool(result["diagnostics"])
            module.results[index] = (declaration, result)

        task = Task("check", (module.package.index, str(module.path), index),
                    lambda: f"{module.name}.{declaration['name']}", prepare, finish, units.check_function, keeps=False)
        return self.scheduler.add(task, parses)

    def checked(self, tokens: str, reads: list[str], module: Module, visible: list[Module]) -> str:
        return key("checked", tokens, {name: self.resolve(name, module, visible) for name in reads})

    def environment(self, module: Module, visible: list[Module], declaration: dict) -> dict[str, list]:
        """Every declaration a check might read: the names its body mentions and the types in its own
        signature, then the types in the signatures of whatever those name, until nothing new turns up."""
        names, pending = {}, list(declaration["mentions"]) + signature_types(declaration["data"])
        while pending:
            name = pending.pop()
            if name in names or name in self.builtin:
                continue
            names[name] = self.resolve(name, module, visible)
            for _, data in names[name]:
                pending += signature_types(data)
        return names

    def resolve(self, name: str, module: Module, visible: list[Module]) -> list[list]:
        """What a name means in a module: its own declarations if it has any, otherwise every visible
        declaration of that name in its imports and the prelude. An empty answer is kept too, so
        declaring the name somewhere later changes the key."""
        own = [[module.name, entry["data"]] for entry in module.parsed["declarations"] if entry["name"] == name]
        if own:
            return own
        return [[other.name, entry["data"]] for other in visible for entry in other.parsed.get("declarations", [])
                if entry["name"] == name and (entry["visibility"] == "public"
                                              or (entry["visibility"] == "package" and other.package is module.package))]

    # Compile and link

    def add_compile(self, module: Module, checks: list[Task]) -> Task:
        def prepare() -> tuple[str, callable] | None:
            if module.summary is None:
                c = None if module.failed else self.module_c(module)
                if module.summary_key:
                    self.store.keep(module.summary_key, units.encode({"c": c, "diagnostics": module.problems}))
            else:
                c, module.problems = module.summary["c"], module.summary["diagnostics"]
            self.report(module, module.problems)
            if c is None:
                return None
            self.materialize(self.output / "c" / f"{module.name}.c", c.encode())
            job = {"module": module.name, "c": c, "cc": str(self.cc), "flags": self.target.flags}
            return key("compile", self.identity, self.compiler, digest(c.encode())), lambda: job

        def finish(output: bytes | None) -> None:
            module.object = output

        return self.scheduler.add(Task("compile", (module.package.index, str(module.path)), lambda: module.name,
                                       prepare, finish, units.compile_c, process=True), checks)

    def module_c(self, module: Module) -> str | None:
        """One module's C: its headers and prototypes, the other modules' functions it calls, then its
        functions in source order. It's assembled from cached pieces, so it costs no checking."""
        results = [result for _, result in module.results]
        headers = sorted({header for result in results for header in result["includes"]})
        lines = [c.text(self.target.banner, {"module": module.name})]
        lines += [c.text(self.target.include, {"header": header}) for header in headers] + [""]
        lines += [f"{result['prototype']};" for result in results]
        lines += sorted({need for result in results for need in result["needs"]})
        for result in results:
            lines += ["", result["definition"]]
        for declaration, result in module.results:
            if declaration["name"] != "main":
                continue
            template = self.target.main.get(result["result"])
            if result["parameters"] or template is None:
                module.problems.append([declaration["line"], declaration["column"], "E0113",
                                        f"`main` takes nothing and returns {' or '.join(self.target.main)}"])
                return None
            body = c.fill(template, {"call": ("call", mangle(module.name, "main"), [])})
            lines += ["", f"{self.target.entry} {c.Printer(self.target.grammar).statement(('block', body))}"]
        return "\n".join(lines) + "\n"

    def add_link(self) -> None:
        compiled = [module for package in self.packages for module in package.modules if module.compile_task]
        program = self.packages[-1]

        def prepare() -> tuple[str, callable] | None:
            mains = [module for module in compiled
                     if any(entry["name"] == "main" and "text" in entry for entry in module.parsed["declarations"])]
            if len(mains) > 1:
                self.diagnostics.append(f"error E0113: a program has one `main`, and this one has {len(mains)}: "
                                        + ", ".join(module.shown for module in mains))
            if self.diagnostics or not mains:
                return None
            objects = [module.object for module in compiled]
            job = {"cc": str(self.cc), "objects": objects}
            return key("link", self.identity, self.compiler, [digest(data) for data in objects]), lambda: job

        def finish(output: bytes | None) -> None:
            if output is not None:
                self.executable = str(self.materialize(self.output / program.name, output, executable=True))

        self.scheduler.add(Task("link", (), lambda: program.name, prepare, finish, units.link, process=True),
                           [module.compile_task for module in compiled])

    # Helpers

    def materialize(self, path: Path, data: bytes, executable: bool = False) -> Path:
        """Writes a build output unless the file already holds those bytes."""
        self.outputs.append(path)
        data_digest = digest(data)
        if path.exists() and self.store.file_digest(path) == data_digest:
            return path
        self.store.write(path, data, replace=True)
        if executable:
            os.chmod(path, 0o755)
        self.store.record(path, data_digest)
        return path

    def report(self, module: Module, diagnostics: list) -> None:
        for line, column, code, message in diagnostics:
            self.diagnostics.append(f"{module.shown}:{line}:{column}: error {code}: {message}")


def signature_types(data: list) -> list[str]:
    """The type names a declaration's signature uses, its members' included, apart from its own type
    parameters."""
    kind, _, _, _, _, type_parameters, result, parameters, members = data
    own = {name for name, _ in type_parameters}
    names = [name for name in [result, *(parameter[0] for parameter in parameters)] if name and name not in own]
    return names + [name for member in members for name in signature_types(member)]


def interface(module: Module) -> str:
    """A module's interface: what other modules may use, as btrd."""
    lines = [f"//! The interface of {module.name}. Written by btrc; don't edit.", ""]
    lines += [entry["signature"] for entry in module.parsed["declarations"] if entry["visibility"] != "private"]
    return "\n".join(lines) + "\n"
