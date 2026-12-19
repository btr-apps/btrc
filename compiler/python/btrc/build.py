"""Builds a package in four stages. Each stage runs on every item at once, and skips an item when
the store already holds the result for the hash of its inputs.

    parse    per file      declarations, the module's interface, and each function's text and mentioned names
    check    per function  types and C, keyed by the function's text and the declarations of every name it mentions
    compile  per module    the C compiler, keyed by the module's C
    link     once          keyed by the object files

No key includes another function's body. Editing a body reruns that function, its module's C
compile and the link, and nothing else. A comment or a reformat stops after parse, because every
key after it is unchanged.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from concurrent.futures import Executor, InterpreterPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import units
from .language import Language, LanguageError
from .store import Store, digest, key

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parents[2]
FLAGS = ["-std=c11", "-O0", "-Wall", "-Wextra", "-Werror", "-Wno-unused", "-Wno-parentheses-equality"]

# A unit of work: what the trace calls it, the hash of its inputs, and how to make its job.
Item = tuple[str, str, Callable[[], dict]]


@dataclass
class Step:
    stage: str
    unit: str
    ran: bool


@dataclass
class Result:
    steps: list[Step]
    diagnostics: list[str]
    executable: Path | None
    files_read: int
    seconds: float

    def ran(self) -> list[str]:
        return [f"{step.stage} {step.unit}" for step in self.steps if step.ran]


@dataclass
class Module:
    name: str
    package: str
    path: Path
    shown: str  # the path diagnostics show
    parsed: dict = field(default_factory=dict)


def build(package: Path, store: Path, jobs: int = 1, language: Path = ROOT / "language") -> Result:
    return Build(package.resolve(), Store(store), jobs, language.resolve()).run()


def ready(job: dict) -> Callable[[], dict]:
    return lambda: job


class Build:
    def __init__(self, package: Path, store: Store, jobs: int, language: Path):
        self.package = package
        self.store = store
        self.jobs = jobs
        self.language = language
        self.steps: list[Step] = []
        self.diagnostics: list[str] = []
        self.pools: dict[bool, Executor] = {}
        self.preludes: set[str] = set()

    def run(self) -> Result:
        started = time.perf_counter()
        executable = None
        try:
            self.identity = self.compiler_identity()
            modules = self.parse()
            if not self.diagnostics:
                functions = self.check(modules)
                if not self.diagnostics:
                    executable = self.compile_and_link(modules, functions)
        except LanguageError as error:
            self.diagnostics.append(f"error E0003: {error}")
        except RuntimeError as error:
            self.diagnostics.append(f"error E0900: {error}")
        finally:
            for pool in self.pools.values():
                pool.shutdown()
            self.store.save()
        return Result(self.steps, sorted(self.diagnostics), executable, self.store.reads,
                      time.perf_counter() - started)

    def compiler_identity(self) -> str:
        """The hash of everything that decides what the compiler does: its code, the language files
        and the runtime header. It uses file names, not paths, so another checkout shares the cache."""
        files = sorted(ENGINE.glob("*.py")) + sorted(self.language.glob("*.btrd")) + [ROOT / "runtime" / "btrc.h"]
        identity = key("compiler", [[path.name, self.store.file_digest(path)] for path in files])
        Language.load(self.language)  # a broken language file is reported once, here, not by every worker
        return identity

    # Running units

    def stage(self, name: str, items: list[Item], unit: Callable[[dict], bytes], threads: bool = False) -> list[bytes]:
        """Runs `unit` on every item whose key the store doesn't have, all at once, and returns every
        item's result in item order, so the output never depends on which worker finished first."""
        outputs = [self.store.find(item_key) for _, item_key, _ in items]
        missing = [index for index, output in enumerate(outputs) if output is None]
        for index, data in zip(missing, self.run_all(unit, [items[index][2]() for index in missing], threads)):
            outputs[index] = data
            self.store.keep(items[index][1], data)
        ran = set(missing)
        self.steps += [Step(name, label, index in ran) for index, (label, _, _) in enumerate(items)]
        return outputs

    def run_all(self, unit: Callable[[dict], bytes], jobs: list[dict], threads: bool) -> list[bytes]:
        if self.jobs <= 1 or len(jobs) <= 1:
            return [unit(job) for job in jobs]
        if threads not in self.pools:
            # Python work runs in subinterpreters, each with its own GIL. A subinterpreter starts with
            # the process's original sys.path, so each one first adds the engine's directory. The C
            # compiler is its own process, so plain threads run it in parallel.
            if threads:
                self.pools[threads] = ThreadPoolExecutor(max_workers=self.jobs)
            else:
                path = str(ENGINE.parent)
                setup = f"import sys\nif {path!r} not in sys.path: sys.path.insert(0, {path!r})"
                self.pools[threads] = InterpreterPoolExecutor(max_workers=self.jobs, initializer=exec,
                                                              initargs=(setup, {}))
        return list(self.pools[threads].map(unit, jobs))

    # Stages

    def parse(self) -> list[Module]:
        """Reads the package files, then every module's declarations."""
        roots = [(ROOT / "stdlib" / "Core", ROOT), (self.package, self.package)]
        package_files = [Module("", "", directory / "package.btrd", str((directory / "package.btrd").relative_to(base)))
                         for directory, base in roots]
        first_step = len(self.steps)
        outputs = self.stage("parse", [self.parse_item(file) for file in package_files], units.parse_file)
        modules = []
        for index, ((directory, base), file, output) in enumerate(zip(roots, package_files, outputs)):
            parsed = json.loads(output)
            self.report(file, parsed["diagnostics"])
            package = next((entry for entry in parsed.get("declarations", []) if entry["kind"] == "package"), None)
            if package is None:
                self.diagnostics.append(f"{file.shown}: error E0004: a package file needs a `package` declaration")
                continue
            self.steps[first_step + index].unit = package["name"]
            if "prelude" in package["annotations"]:
                self.preludes.add(package["name"])
            for path in sorted(directory.rglob("*.btr[cd]")):
                relative = path.relative_to(directory)
                if path.name != "package.btrd" and relative.parts[0] != "build":
                    name = ".".join([package["name"], *relative.with_suffix("").parts])
                    modules.append(Module(name, package["name"], path, str(path.relative_to(base))))
        outputs = self.stage("parse", [self.parse_item(module) for module in modules], units.parse_file)
        for module, output in zip(modules, outputs):
            module.parsed = json.loads(output)
            self.report(module, module.parsed["diagnostics"])
        return modules

    def parse_item(self, module: Module) -> Item:
        """A file's parse depends only on its bytes, so the key is their hash, and the file is read only
        if the store doesn't have the result."""
        def job() -> dict:
            return {"language": str(self.language), "identity": self.identity,
                    "source": self.store.read_text(module.path), "btrd": module.path.suffix == ".btrd"}
        return (module.name or module.shown,
                key("parse", self.identity, module.path.suffix, self.store.file_digest(module.path)), job)

    def check(self, modules: list[Module]) -> dict[str, list[tuple[dict, dict]]]:
        """Checks every function. A function's key is its text plus, for each name it mentions, the
        signatures that name resolves to, so a change elsewhere reaches it only through a name it uses."""
        table = {module.name: module for module in modules}
        preludes = [module for module in modules if module.package in self.preludes]
        items: list[Item] = []
        owners: list[tuple[Module, dict]] = []
        for module in modules:
            imports = []
            for name, line, column in module.parsed.get("imports", []):
                if name in table:
                    imports.append(table[name])
                else:
                    self.diagnostics.append(f"{module.shown}:{line}:{column}: error E0112: there's no module '{name}'")
            visible = list({other.name: other for other in imports + preludes if other is not module}.values())
            for declaration in module.parsed.get("declarations", []):
                if "text" not in declaration:
                    continue
                names = {name: self.resolve(name, module, visible) for name in declaration["mentions"]}
                job = {"language": str(self.language), "identity": self.identity, "module": module.name,
                       "text": declaration["text"], "names": names}
                items.append((f"{module.name}.{declaration['name']}",
                              key("check", self.identity, module.name, declaration["text"], names), ready(job)))
                owners.append((module, declaration))
        functions: dict[str, list[tuple[dict, dict]]] = {}
        for (module, declaration), output in zip(owners, self.stage("check", items, units.check_function)):
            result = json.loads(output)
            self.report(module, result["diagnostics"], declaration)
            functions.setdefault(module.name, []).append((declaration, result))
        return functions

    def resolve(self, name: str, module: Module, visible: list[Module]) -> list[list[str]]:
        """What a name means in a module: its own declarations if it has any, otherwise every visible
        declaration of that name in its imports and the prelude. An empty answer is kept too, so
        declaring the name somewhere later changes the key."""
        own = [[module.name, entry["signature"]] for entry in module.parsed["declarations"] if entry["name"] == name]
        if own:
            return own
        return [[other.name, entry["signature"]] for other in visible
                for entry in other.parsed.get("declarations", [])
                if entry["name"] == name and (entry["visibility"] == "public"
                                              or (entry["visibility"] == "package" and other.package == module.package))]

    def compile_and_link(self, modules: list[Module], functions: dict[str, list[tuple[dict, dict]]]) -> Path | None:
        output = self.package / "build"
        compiled = [module for module in modules if module.name in functions]
        mains = [(module, declaration, result) for module in compiled
                 for declaration, result in functions[module.name] if declaration["name"] == "main"]
        sources = {module.name: self.module_c(module, functions[module.name], mains) for module in compiled}
        if self.diagnostics:
            return None
        compiler = self.c_compiler()
        items = [(module.name, key("compile", self.identity, compiler, FLAGS, digest(sources[module.name].encode())),
                  ready({"module": module.name, "c": sources[module.name], "cc": "cc", "flags": FLAGS,
                         "runtime": str(ROOT / "runtime")}))
                 for module in compiled]
        objects = self.stage("compile", items, units.compile_c, threads=True)
        for module in modules:
            if module.path.suffix == ".btrc":
                self.materialize(output / "interfaces" / f"{module.name}.btrd", interface(module).encode())
        for module in compiled:
            self.materialize(output / "c" / f"{module.name}.c", sources[module.name].encode())
        if not mains:
            return None
        package = mains[0][0].package
        link_item = (package, key("link", self.identity, compiler, [digest(data) for data in objects]),
                     ready({"cc": "cc", "objects": objects}))
        program = self.stage("link", [link_item], units.link)[0]
        return self.materialize(output / package, program, executable=True)

    def module_c(self, module: Module, functions: list[tuple[dict, dict]], mains: list) -> str:
        """One module's C: its prototypes, the other modules' functions it calls, then its functions in
        source order. It's assembled from cached pieces, so it costs no checking."""
        lines = [f"// {module.name}. Written by btrc; don't edit.", '#include "btrc.h"', ""]
        lines += [f"{result['prototype']};" for _, result in functions]
        lines += sorted({need for _, result in functions for need in result["needs"]})
        for _, result in functions:
            lines += ["", result["definition"]]
        for main_module, declaration, result in mains:
            if main_module is not module:
                continue
            where = f"{module.shown}:{declaration['line']}:{declaration['column']}"
            if len(mains) > 1:
                self.diagnostics.append(f"{where}: error E0113: a program has one `main`, and this one has {len(mains)}")
            elif result["parameters"] or result["result"] not in ("void", "i32"):
                self.diagnostics.append(f"{where}: error E0113: `main` takes nothing and returns void or i32")
            else:
                call = f"{module.name.replace('.', '_')}_main()"
                body = f"\t{call};\n\treturn 0;" if result["result"] == "void" else f"\treturn {call};"
                lines += ["", "int main(void) {", body, "}"]
        return "\n".join(lines) + "\n"

    # Helpers

    def c_compiler(self) -> str:
        """The C compiler's version. Every compile and link key includes it."""
        process = subprocess.run(["cc", "--version"], capture_output=True, text=True, timeout=30)
        return process.stdout.splitlines()[0] if process.stdout else "unknown"

    def materialize(self, path: Path, data: bytes, executable: bool = False) -> Path:
        """Writes a build output unless the file already holds those bytes."""
        data_digest = digest(data)
        if path.exists() and self.store.file_digest(path) == data_digest:
            return path
        self.store.write(path, data, replace=True)
        if executable:
            os.chmod(path, 0o755)
        self.store.record(path, data_digest)
        return path

    def report(self, module: Module, diagnostics: list, function: dict | None = None) -> None:
        """Adds a unit's diagnostics, moving a function's positions from its own text to its file."""
        for line, column, code, message in diagnostics:
            if function is not None:
                column = column + function["column"] - 1 if line == 1 else column
                line += function["line"] - 1
            self.diagnostics.append(f"{module.shown}:{line}:{column}: error {code}: {message}")


def interface(module: Module) -> str:
    """A module's interface: what other modules may use, as btrd."""
    lines = [f"//! The interface of {module.name}. Written by btrc; don't edit.", ""]
    lines += [entry["signature"] for entry in module.parsed["declarations"] if entry["visibility"] != "private"]
    return "\n".join(lines) + "\n"
