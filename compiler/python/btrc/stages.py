"""The build's queries for a language read from btrd, on top of the ones in run.py.

Each query is a small rule. queries.py runs them over the package's saved graph, so a rule runs
again only when something it read changed value. A file's parse is split into its units, and each
unit into what it shows the others and what only it holds, so an edit reaches only what reads the
part that changed.

    parse(path)            a file's units                                   unit: parse
    package(root)          its name and its modules
    units(path)            the units a module holds, in order
    unit(path, label, n)   one unit's tree, without where it is in the file
    signatures(path)       the functions a module declares, as other units see them
    names(path, name)      what a function's name means in a module
    check(path, label, n)  one unit's text in the target, or its errors     unit: check
    prototype(path, label, n)
                           the line that announces a function to the modules that call it
    text(path)             a module's file in the target
    object(path)           its object file                                  unit: compile
    diagnostics(path)      everything wrong with one file
    program()              the executable                                   unit: link
    build()                the root: every diagnostic, and the executable

A unit is named by its function, or by the first word of its feature if it declares none, and by
its number among the units of that name in its file. A check is kept in the store under the unit's
tree, its module, and what the names it may call mean, so the store holds it across packages,
branches and clean checkouts.
"""

from __future__ import annotations

import json
import os

from . import jobs, loader
from .build import ENGINE
from .lexer import lex, place
from .queries import Untracked
from .run import BuildError, Run, describe
from .scheduler import Job
from .store import key

DECLARED = "package.btrd"  # the file that names a package


class Stages(Run):
    failures = (BuildError, loader.LanguageError)

    def setup(self) -> str:
        self.language = jobs.language(self.base)
        self.target = self.language.target
        self.flags = self.target.flags
        self.suffix = f".{self.language.name}"  # a language's sources end in its name
        self.inputs.find((self.suffix, os.path.splitext(DECLARED)[1]))
        entries = [feature.label for feature in self.language.features if feature.fact("entry") is not None]
        self.entry = " or ".join(f"`{label}`" for label in entries)
        return (f"import sys\nsys.path.insert(0, {os.path.dirname(ENGINE)!r})\n"
                f"import btrc.jobs\nbtrc.jobs.language({self.base!r})")

    def rules(self) -> dict:
        return {**super().rules(), "parse": self.parse, "package": self.package_rule, "units": self.units,
                "unit": self.unit, "signatures": self.signatures, "names": self.names, "check": self.check,
                "prototype": self.prototype, "text": self.text, "object": self.object,
                "diagnostics": self.diagnostics, "program": self.program, "build": self.build}

    # Files

    def parse(self, path: str):
        [file_digest] = yield [("file", path)]
        if file_digest is None:
            return None
        [module] = yield Untracked([("module", path)])
        job = {**self.base, "source": self.read(path)}
        output = yield Job("parse", module or self.shown(path), jobs.parse, job,
                           key("parse", self.identity, file_digest))
        return json.loads(output)

    def package_rule(self, root: str):
        [files] = yield [("files", root)]
        declared = os.path.join(root, DECLARED)
        result = {"name": None, "prelude": False, "modules": [], "files": files, "diagnostics": []}
        if declared not in files:
            result["diagnostics"].append([self.shown(declared), 0, 0, "E0004", f"a package needs a {DECLARED}"])
            return result
        yield [("file", declared)]
        try:
            name = loader.package(self.read(declared), self.shown(declared), self.language.meta)
        except loader.LanguageError as error:
            result["diagnostics"].append(["", 0, 0, "E0004", str(error)])
            return result
        modules = [[path, ".".join([name, *os.path.splitext(os.path.relpath(path, root))[0].split(os.sep)])]
                   for path in files if path.endswith(self.suffix)]
        result.update(name=name, modules=modules)
        return result

    def units(self, path: str):
        """A module's units in order, each as [label, n, whether a program starts there]."""
        [parsed] = yield [("parse", path)]
        return [[unit["label"], unit["n"], unit["entry"]] for unit in (parsed or {}).get("units", [])]

    def unit(self, path: str, label: str, n: int):
        """What a check of one unit reads from its file: nothing that says where the unit is, so an
        edit above it doesn't reach it."""
        [parsed] = yield [("parse", path)]
        for unit in (parsed or {}).get("units", []):
            if (unit["label"], unit["n"]) == (label, n):
                return {"tree": unit["tree"], "hash": unit["hash"], "mentions": unit["mentions"],
                        "interface": unit["interface"]}
        return None

    # Names

    def signatures(self, path: str):
        """The functions a module declares, by name: each as [n, exported, parameter types, result].
        A name's second declaration is an error of its own and not something the name means."""
        [parsed] = yield [("parse", path)]
        found = {}
        for unit in (parsed or {}).get("units", []):
            shown = unit["interface"]
            if shown["name"] is not None and not unit["n"]:
                signature = [unit["n"], unit["exported"], shown["takes"], shown["result"]]
                found.setdefault(shown["name"], []).append(signature)
        return found

    def names(self, path: str, name: str):
        """What a function's name means in a module: the module's own functions of that name, or
        else the ones that the modules it uses export. An empty answer is a value too, so declaring
        the name somewhere later reaches whatever asked for it."""
        scope, table, own = yield [("scope", path), ("table",), ("signatures", path)]
        visible = [] if name in own else scope["visible"]
        others = yield [("signatures", other) for other in visible]
        found = []
        for other, signatures in zip([path, *visible], [own, *others]):
            for n, exported, takes, result in signatures.get(name, []):
                if exported or other == path:
                    found.append({"module": table["modules"][other], "name": name, "n": n, "takes": takes,
                                  "result": result})
        return found

    # Checking and the target's text

    def check(self, path: str, label: str, n: int):
        unit, module, healthy = yield [("unit", path, label, n), ("module", path), ("healthy", path)]
        if unit is None or module is None or not healthy:
            return None
        meanings = yield [("names", path, mention) for mention in unit["mentions"]]
        functions = {mention: meaning for mention, meaning in zip(unit["mentions"], meanings) if meaning}
        shown = unit["interface"]
        own = shown["name"] and {"module": module, "name": label, "n": n, "takes": shown["takes"],
                                 "result": shown["result"]}
        job = {**self.base, "module": module, "tree": unit["tree"], "own": own, "functions": functions}
        output = yield Job("check", f"{module}.{label}", jobs.check, job,
                           key("check", self.identity, module, unit["hash"], own, functions))
        return json.loads(output)

    def prototype(self, path: str, label: str, n: int):
        [made] = yield [("check", path, label, n)]
        return made["declare"] if made and not made["diagnostics"] else None

    def text(self, path: str):
        """One module's file in the target: its headers, what it declares and what it calls from
        other modules, then its units in source order. It is put together from the checks, so it
        costs no checking."""
        module, units, wrong = yield [("module", path), ("units", path), ("diagnostics", path)]
        if module is None or not units or wrong:
            return None
        made = yield [("check", path, label, n) for label, n, _ in units]
        if None in made or not any(each["definition"] for each in made):  # a file with nothing in it isn't written
            return None
        [table] = yield [("table",)]
        own = {(module, label, n) for label, n, _ in units}
        calls = sorted({tuple(call) for each in made for call in each["calls"]} - own)
        prototypes = yield [("prototype", table["names"][other], label, n) for other, label, n in calls]
        if None in prototypes:
            return None
        text = self.target.module(module, sorted({header for each in made for header in each["includes"]}),
                                  [each["declare"] for each in made if each["declare"]] + prototypes,
                                  [each["definition"] for each in made if each["definition"]])
        self.write(os.path.join(self.output, self.target.name, f"{module}.{self.target.extension}"), text.encode())
        return {"label": module, "c": text, "shown": self.shown(path)}

    def object(self, path: str):
        return (yield from self.compile(("text", path), "objects"))

    # Results

    def diagnostics(self, path: str):
        parsed, module = yield [("parse", path), ("module", path)]
        if parsed is None:
            return []
        shown = self.shown(path)
        found = [[shown, *diagnostic] for diagnostic in parsed["diagnostics"]]
        if module is None or found:
            return found
        [scope] = yield [("scope", path)]
        for line, column, name in scope["missing"]:
            found.append([shown, line, column, "E0112", f"there's no module '{name}'"])
        made = yield [("check", path, unit["label"], unit["n"]) for unit in parsed["units"]]
        wrong, entries = [], 0  # each error with its token, counted from the start of the file
        for unit, each in zip(parsed["units"], made):
            for token, code, message in each["diagnostics"] if each else []:
                wrong.append([unit["first"] + token, code, message])
            if unit["n"] and unit["interface"]["name"] is not None:
                wrong.append([unit["first"] + unit["interface"]["token"], "E0111",
                              f"'{unit['label']}' is already declared in {module}"])
            entries += unit["entry"]
            if unit["entry"] and entries > 1:
                wrong.append([unit["first"], "E0113", f"a program has one {self.entry}, and this is one more"])
        if wrong:  # where a token is comes from reading the file again, which only an error pays for
            source = self.read(path)
            starts = lex(source, self.language.symbols).starts
            found += [[shown, *place(source, starts[token]), code, message] for token, code, message in wrong]
        return found

    def program(self):
        packages = yield [("package", root) for root in self.roots]
        [table] = yield [("table",)]
        modules = list(table["modules"])
        # Diagnostics and objects are asked for together, so a module compiles once its own checks
        # are done rather than once every module's are.
        answers = yield [*(("diagnostics", path) for path in modules), *(("object", path) for path in modules),
                         *(("units", path) for path in modules), ("compiler",)]
        diagnostics, objects = answers[:len(modules)], answers[len(modules):2 * len(modules)]
        listed, compiler = answers[2 * len(modules):-1], answers[-1]
        entries = [self.shown(path) for path, units in zip(modules, listed) if any(unit[2] for unit in units)]
        if len(entries) > 1:
            return {"executable": None, "diagnostics": [["", 0, 0, "E0113", f"a program has one {self.entry}, and "
                                                                           f"this one has {len(entries)}: "
                                                                           f"{', '.join(entries)}"]]}
        if not entries or any(diagnostics) or any(package["diagnostics"] for package in packages):
            return {"executable": None, "diagnostics": []}
        location = yield from self.link(packages[-1]["name"], [found for found in objects if found], compiler)
        return {"executable": location, "diagnostics": []}

    def build(self):
        packages = yield [("package", root) for root in self.roots]
        [table] = yield [("table",)]
        # The toolchain is asked for here, where nothing waits on it, so its probe starts at once.
        answers = yield [*(("diagnostics", path) for path in table["modules"]), ("toolchain",), ("program",)]
        found = [diagnostic for package in packages for diagnostic in package["diagnostics"]]
        found += [diagnostic for each in answers[:-2] for diagnostic in each] + answers[-1]["diagnostics"]
        found.sort(key=lambda diagnostic: (diagnostic[0], diagnostic[1], diagnostic[2], diagnostic[3]))
        return {"diagnostics": [describe(*diagnostic) for diagnostic in found], "executable": answers[-1]["executable"]}
