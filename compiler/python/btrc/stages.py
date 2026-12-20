"""The build's queries for the language phases, on top of the ones in run.py.

Each query is a small rule. queries.py runs the rules over the package's saved graph, so a rule
runs again only when the value of something it read changed. A file's parse is split into its
declarations, and each declaration into its interface, which others see, and its body, which only
it sees. So an edit reaches only what reads the part that changed.

    parse(path)                  a file's declarations                              job: parse
    package(root)                its name and its modules
    declarations(path)           a module's declarations, in order
    declaration(path, label, n)  one declaration's tree, without its position in the file
    signatures(path)             the functions and types a module declares, as written
    names(path, name)            the functions a name refers to in a module
    types(path)                  the types a module can name
    variables(path)              the variables of modules that a module can name
    shape(path, type)            one type's fields and member functions
    check(path, label, n)        one declaration's code in the target, or its errors  job: check
    forward(path, label, n)      its forward declarations, for the files that use it
    text(path)                   a module's file in the target
    object(path)                 its object file                                    job: compile
    diagnostics(path)            every error in one file
    program()                    the executable                                     job: link
    build()                      the root: every diagnostic, and the executable

A generic function is checked once for all types, and then once more per instance: `check` with
the instance's types generates that instance's code, and `instances(path)` is the file of a
module's instances. A generic class is the same, and each of its members is a generic function
with the class's type parameters before its own.

A declaration is identified by its label, which is its function's name, or the first keyword of
its feature if it declares no function, and by its number among the declarations with that label
in its file. A check is cached under the declaration's tree, its module, and the signatures of
the names it uses, so the cache serves it across packages, branches and clean checkouts.
"""

from __future__ import annotations

import json
import os

from . import jobs, loader, reader
from .build import ENGINE
from .lexer import NAMED, lex, location
from .loader import TYPE_NAME, split
from .queries import Start, Untracked
from .run import BuildError, Run, describe
from .scheduler import Job
from .store import key

DECLARED = "package.btrd"  # the file that names a package


def full(visible: dict, written: str, generic: dict | None = None) -> str:
    """A type as a module writes it, with every name in it qualified, and each of `generic` in its
    other spelling."""
    if generic and written in generic:
        return generic[written]
    if written in visible:
        return f"{visible[written][1]}.{written}"
    if written is None or "<" not in written:
        return written
    return TYPE_NAME.sub(lambda name: full(visible, name.group(), generic), written)


def qualified(module: str, visible: dict, signature: dict) -> dict:
    """A function's signature with every type name qualified. Its type parameters are written
    `$T`, which can't be the name of a type in a program."""
    generic = {name: f"${name}" for name, _ in signature["generics"]}
    return {**signature, "module": module,
            "parameters": [full(visible, each, generic) for each in signature["parameters"]],
            "result": full(visible, signature["result"], generic),
            "generics": {generic[name]: category for name, category in signature["generics"]}}


def usable(table: dict, path: str, other: str, declared: dict) -> bool:
    """Whether a module can use what another module declares: every package can use it, or the two
    modules are in one package."""
    return declared["access"] == "exported" or table["owner"][other] == table["owner"][path]


def named(types: list) -> set[str]:
    """Every type that some types name: each one's own name, and those of its type arguments."""
    return {name for each in types if each for name in TYPE_NAME.findall(each)}


def members(shape: dict) -> set[str]:
    """The types that a type's members name."""
    found = [field[0] for field in shape["fields"].values()]
    for overloads in shape["functions"].values():
        for each in overloads:
            found += [*each["parameters"], each["result"]]
    return named(found)


class Stages(Run):
    failures = (BuildError, reader.LanguageError)

    def setup(self) -> str:
        self.language = jobs.language(self.base)
        self.target = self.language.target
        self.flags, self.probe = self.target.flags, self.target.probe
        self.suffix = f".{self.language.name}"  # a language's source files have its name as their extension
        self.roots = self.packages(self.package, [self.package])[1:] + [self.package]
        self.inputs.find((self.suffix, os.path.splitext(DECLARED)[1]), self.roots)
        entries = [feature.label for feature in self.language.features if feature.annotation("entry") is not None]
        self.entry = " or ".join(f"`{label}`" for label in entries)
        return (f"import sys\nsys.path.insert(0, {os.path.dirname(ENGINE)!r})\n"
                f"import btrc.jobs\nbtrc.jobs.language({self.base!r})")

    def packages(self, root: str, found: list[str]) -> list[str]:
        """Adds the folders of the packages that a package depends on, and of those that they
        depend on in turn. A package file that can't be read names none: its package reports it."""
        try:
            with open(os.path.join(root, DECLARED)) as file:
                uses = loader.package(file.read(), "", self.language.meta)["uses"]
        except (OSError, reader.LanguageError):
            uses = []
        for _, path, _ in uses:
            other = os.path.realpath(os.path.join(root, path))
            if other not in found:
                found.append(other)
                self.packages(other, found)
        return found

    def rules(self) -> dict:
        return {**super().rules(), "parse": self.parse, "package": self.package_rule,
                "declarations": self.declarations, "declaration": self.declaration, "signatures": self.signatures,
                "names": self.names, "types": self.types, "variables": self.variables, "shape": self.shape,
                "check": self.check,
                "forward": self.forward, "text": self.text, "object": self.object, "used": self.used,
                "instances used": self.instances_used, "instances of": self.instances_of,
                "instances": self.instances, "instance objects": self.instance_objects,
                "diagnostics": self.diagnostics, "reachable": self.reachable, "program": self.program,
                "build": self.build}

    # Files

    def parse(self, path: str):
        [file_digest] = yield [("file", path)]
        if file_digest is None:
            return None
        [module] = yield Untracked([("module", path)])
        job = {**self.base, "source": self.read(path)}
        output = yield Job("parse", module or self.display(path), jobs.parse, job,
                           key("parse", self.identity, file_digest))
        return json.loads(output)

    def package_rule(self, root: str):
        [files] = yield [("files", root)]
        declared = os.path.join(root, DECLARED)
        result = {"name": None, "prelude": False, "native": False, "uses": [], "modules": [], "files": files,
                  "diagnostics": []}
        if declared not in files:
            result["diagnostics"].append([self.display(declared), 0, 0, "E0004", f"a package needs a {DECLARED}"])
            return result
        yield [("file", declared)]
        try:
            found = loader.package(self.read(declared), self.display(declared), self.language.meta)
        except reader.LanguageError as error:
            result["diagnostics"].append(["", 0, 0, "E0004", str(error)])
            return result
        # A folder inside the package that has a package file of its own is another package.
        inner = tuple(os.path.dirname(path) + os.sep for path in files if path.endswith(os.sep + DECLARED)
                      and path != declared)
        name, modules = found["name"], []
        wrong = self.unnamed(name.split("."))
        if wrong is not None:
            result["diagnostics"].append(["", 0, 0, "E0004", f"{found['where']}: a package is named with names of the "
                                                               f"language, and '{wrong}' isn't one"])
            return result
        for path in files:  # a module is named by its package, its folders and its file
            if path.endswith(self.suffix) and not path.startswith(inner):
                parts = os.path.splitext(os.path.relpath(path, root))[0].split(os.sep)
                wrong = self.unnamed(parts)
                if wrong is None:
                    modules.append([path, ".".join([name, *parts])])
                else:  # and a file that can't name one is no module
                    result["diagnostics"].append([self.display(path), 0, 0, "E0004", "a module is named with names "
                                                  f"of the language, and '{wrong}' isn't one"])
        uses = [[other, os.path.realpath(os.path.join(root, path)), where] for other, path, where in found["uses"]]
        result.update(name=name, prelude=found["prelude"], native=found["native"], modules=modules, uses=uses)
        return result

    def unnamed(self, parts: list[str]) -> str | None:
        """The first of these that isn't a name that a program can write and the target can use."""
        return next((part for part in parts if not NAMED.fullmatch(part) or part in self.language.keywords
                     or self.target.unwritable.search(part)), None)

    def declarations(self, path: str):
        """A module's declarations in order, each as [label, n, whether it is the entry point]."""
        [parsed] = yield [("parse", path)]
        return [[each["label"], each["n"], each["entry"]] for each in (parsed or {}).get("declarations", [])]

    def declaration(self, path: str, label: str, n: int):
        """What the check of one declaration reads from its file. Nothing here depends on where the
        declaration is in the file, so an edit above it doesn't reach its check."""
        [parsed] = yield [("parse", path)]
        for each in (parsed or {}).get("declarations", []):
            if (each["label"], each["n"]) == (label, n):
                return {"tree": each["tree"], "hash": each["hash"], "mentions": each["mentions"],
                        "interface": each["interface"], "owner": each["owner"]}
        return None

    # Names

    def signatures(self, path: str):
        """What a module declares, by name, with types as written. Its functions, where a
        constructor has its type's name. And its types, each with its fields and its member
        functions. A second declaration of a name is an error reported elsewhere, and the name
        still refers to the first."""
        [parsed] = yield [("parse", path)]
        functions, types, variables = {}, {}, {}
        for each in (parsed or {}).get("declarations", []):
            interface, owner = each["interface"], split(each["owner"] or "")[0]
            if interface["name"] is None or each["n"]:
                continue
            if interface["kind"] == "Variable":
                variables[interface["name"]] = {"access": each["access"], "type": interface["result"]}
                continue
            if interface["kind"] == "TypeName":
                types[interface["name"]] = {
                    "access": each["access"], "fields": interface["fields"], "functions": {},
                    "categories": interface["categories"], "reference_counted": interface["reference_counted"],
                    "feature": interface["feature"], "generics": interface["generics"]}
                continue
            signature = {"name": each["label"], "n": each["n"], "access": each["access"],
                         "parameters": interface["parameters"], "result": interface["result"],
                         "object": interface["object"], "generics": interface["generics"]}
            if "names" in interface:  # a function that the target supplies
                signature["names"] = interface["names"]
            if not owner or interface["constructor"]:
                if owner and each["access"] == "exported":  # a constructor is exported as far as its type is
                    signature["access"] = types.get(owner, {}).get("access", "")
                functions.setdefault(interface["name"], []).append(signature)
            elif owner in types:
                types[owner]["functions"].setdefault(interface["name"], []).append(signature)
        return {"functions": functions, "types": types, "variables": variables}

    def names(self, path: str, name: str):
        """The functions a name refers to in a module: the module's own functions of that name, or
        else the ones of the modules it imports, each with its package: the check says which of
        them the module can use. An empty answer is a value too, so declaring the name later
        reruns whatever asked for it."""
        scope, table, own = yield [("scope", path), ("table",), ("signatures", path)]
        visible = [] if name in own["functions"] else scope["visible"]
        others = yield [("signatures", other) for other in visible]
        found = [(other, each) for other, signatures in zip([path, *visible], [own, *others])
                 for each in signatures["functions"].get(name, [])]
        prelude = table["implicit"][table["owner"][path]]  # what a module imports by name comes before a prelude's
        found = [each for each in found if each[0] not in prelude] or found
        seen = yield [("types", other) for other, _ in found]
        return [{**qualified(table["modules"][other], types, each),
                 "package": table["packages"][table["owner"][other]]} for (other, each), types in zip(found, seen)]

    def types(self, path: str):
        """The types a module can name, each as [the file that declares it, its module]: its own,
        and the ones that the modules it imports export."""
        scope, table, own = yield [("scope", path), ("table",), ("signatures", path)]
        others = yield [("signatures", other) for other in scope["visible"]]
        found = {}
        for other, signatures in zip([*scope["visible"], path], [*others, own]):
            for word, type in signatures["types"].items():
                if usable(table, path, other, type):
                    found[word] = [other, table["modules"][other]]
        return found

    def variables(self, path: str):
        """The variables of modules that a module can name, each with its module and its type: its
        own, and the ones that the modules it imports export."""
        scope, table, own = yield [("scope", path), ("table",), ("signatures", path)]
        files = [*scope["visible"], path]
        answers = yield [*(("signatures", other) for other in scope["visible"]), *(("types", other) for other in files)]
        found = {}
        for other, signatures, visible in zip(files, [*answers[:len(files) - 1], own], answers[len(files) - 1:]):
            for word, variable in signatures["variables"].items():
                if usable(table, path, other, variable):
                    found[word] = {"module": table["modules"][other], "type": full(visible, variable["type"])}
        return found

    def shape(self, path: str, word: str):
        """One type's fields and member functions, with every type they name qualified. A generic
        type's type parameters are written `$T`, as a generic function's are."""
        own, visible, module, table = yield [("signatures", path), ("types", path), ("module", path), ("table",)]
        type = own["types"].get(word)
        generic = {name: f"${name}" for name, _ in type["generics"]} if type else {}
        return type and {"module": module, "package": table["packages"][table["owner"][path]], "word": word,
                         "categories": type["categories"],
                         "reference_counted": type["reference_counted"], "feature": type["feature"],
                         "generics": {generic[name]: category for name, category in type["generics"]},
                         "fields": {name: [full(visible, written, generic), access, uninitialized]
                                    for name, written, access, uninitialized in type["fields"]},
                         "functions": {name: [qualified(module, visible, each) for each in signatures]
                                       for name, signatures in type["functions"].items()}}

    # Checking and code generation

    def check(self, path: str, label: str, n: int, *types: str):
        declaration, module, healthy = yield [("declaration", path, label, n), ("module", path), ("healthy", path)]
        if declaration is None or module is None or not healthy:
            return None
        mentions, interface = declaration["mentions"], declaration["interface"]
        answers = yield [("types", path), ("table",), ("variables", path),
                         *(("names", path, mention) for mention in mentions["Function"])]
        visible, table = answers[:2]
        functions = {mention: found for mention, found in zip(mentions["Function"], answers[3:]) if found}
        variables = {word: answers[2][word] for word in mentions["TypeName"] if word in answers[2]}
        mentioned = {*mentions["TypeName"], split(declaration["owner"] or "")[0],
                     interface["name"] if interface.get("kind") == "TypeName" else None}
        type_names = {word: full(visible, word) for word in sorted(filter(None, mentioned)) if word in visible}
        # Every type the declaration can reach: the ones it names, the ones in the signatures of the
        # functions it calls, and the ones that the members of all those name in turn.
        shapes, seen = {}, set()
        wanted = named([*type_names.values(), *types, *(each for found in functions.values() for one in found
                                                        for each in [*one["parameters"], one["result"]])])
        while wanted:
            seen |= wanted
            asked = sorted(each for each in wanted if each.rpartition(".")[0] in table["names"])
            found = yield [("shape", table["names"][each.rpartition(".")[0]], each.rpartition(".")[2])
                           for each in asked]
            shapes.update((each, shape) for each, shape in zip(asked, found) if shape)
            wanted = {each for shape in found if shape for each in members(shape)} - seen
        own = {"module": module, "package": table["packages"][table["owner"][path]], "name": label, "n": n,
               "parameters": interface["parameters"],
               "result": interface.get("result"), "generics": interface["generics"], "types": list(types)}
        owner = declaration["owner"] and full(visible, declaration["owner"])
        native = table["native"][table["owner"][path]]
        job = {**self.base, "module": module, "tree": declaration["tree"], "own": own, "owner": owner,
               "functions": functions, "types": shapes, "type_names": type_names, "variables": variables,
               "native": native}
        output = yield Job("check", f"{module}.{label}" + (f"<{', '.join(types)}>" if types else ""), jobs.check, job,
                           key("check", self.identity, module, declaration["hash"], own, owner, functions, shapes,
                               type_names, variables, native))
        return json.loads(output)

    def forward(self, path: str, label: str, n: int, *types: str):
        """A declaration's forward declarations: its lines for the sections of the files that use
        it, with the headers and the other declarations that those lines need."""
        [made] = yield [("check", path, label, n, *types)]
        return made["forward"] if made and not made["diagnostics"] else None

    def used(self, path: str):
        """The instances of generic functions and classes that a module's declarations use, and the
        instances those use in turn: each as [module, label, n, types...]. A generic function with
        an error has no instances: its check for every type reports the error, once."""
        declarations, table = yield [("declarations", path), ("table",)]
        made = yield [("check", path, label, n) for label, n, _ in declarations]
        found: set[tuple] = set()
        while True:
            wanted = {tuple(use) for each in made if each for use in each.get("uses", []) if len(use) > 3} - found
            if not wanted:
                return sorted(found)
            found |= wanted
            once = yield [("check", table["names"][other], label, n) for other, label, n, *_ in sorted(wanted)]
            made = yield [("check", table["names"][other], *rest) for (other, *rest), all_types
                          in zip(sorted(wanted), once) if all_types and not all_types["diagnostics"]]

    def instances_used(self):
        """Every instance the program uses, by the module that declares its generic function."""
        [modules] = yield [("reachable",)]
        used = yield [("used", path) for path in modules]
        found: dict[str, list] = {}
        for module, *rest in sorted({tuple(use) for each in used for use in each}):
            found.setdefault(module, []).append(rest)
        return found

    def instances_of(self, path: str):
        """The instances of one module's generic functions. It is a query of its own so that a new
        instance of another module's function reruns nothing here."""
        module, used = yield [("module", path), ("instances used",)]
        return used.get(module, [])

    def instances(self, path: str):
        """The file of the instances of a module's generic functions. Each instance is generated
        once for the whole program."""
        module, mine = yield [("module", path), ("instances of", path)]
        once = yield [("check", path, label, n) for label, n, *_ in mine]
        if not mine or any(each is None or each["diagnostics"] for each in once):
            return None  # a generic function with an error has no instances
        made = yield [("check", path, *rest) for rest in mine]
        if None in made:
            return None
        for (label, _, *types), each in zip(mine, made):
            # The check for every type finds every error, so one that only an instance has is the compiler's.
            if each["diagnostics"]:
                raise BuildError("E0900", f"{module}.{label}<{', '.join(types)}> has an error that its check for "
                                          f"every type didn't find: {each['diagnostics'][0][2]}")
        text = yield from self.assembled(f"{module} instances", made, {(module, *rest) for rest in mine})
        if text is not None:
            file = os.path.join(self.output, self.target.name, "instances", f"{module}.{self.target.extension}")
            self.write(file, text.encode())
        return text and {"label": f"{module} instances", "text": text}

    def instance_objects(self, path: str):
        return (yield from self.compile(("instances", path), os.path.join("objects", "instances")))

    def assembled(self, module: str, made: list[dict], seen: set[tuple]):
        """One file in the target, from the checks of the declarations in it: the headers, the
        forward declarations of the file's own declarations and of the ones they use, what the
        definitions need in the file's sections, once each, and then the definitions."""
        [table] = yield [("table",)]
        forward = [each["forward"] for each in made]
        wanted = {tuple(use) for each in made for use in each["uses"]} - seen
        while wanted:  # the forward declarations of what the file uses, and what those need in turn
            seen |= wanted
            answers = yield [("forward", table["names"][other], *rest) for other, *rest in sorted(wanted)]
            if None in answers:
                return None
            forward += answers
            wanted = {tuple(use) for each in answers for use in each["uses"]} - seen
        both = [*made, *forward]
        sections = {name: list(dict.fromkeys([*(text for each in both for text in each["needs"].get(name, [])),
                                              *(each["sections"][name] for each in forward if name in each["sections"])
                                              ])) for name in self.target.sections}
        headers = sorted({header for each in [*made, *forward] for header in each["includes"]})
        definitions = [each["definition"] for each in made if each["definition"]]
        return self.target.module(module, headers, sections, definitions)

    def text(self, path: str):
        """One module's file in the target: its headers, the forward declarations it needs, then
        its definitions in source order. It is assembled from the checks, so it costs no checking."""
        module, declarations, errors = yield [("module", path), ("declarations", path), ("diagnostics", path)]
        if module is None or not declarations or errors:
            return None
        made = yield [("check", path, label, n) for label, n, _ in declarations]
        # An error in another module's signature has no code here, since that module reports it.
        if None in made or any(each["diagnostics"] for each in made):
            return None
        if not any(each["definition"] for each in made):  # nothing to write: imports and generic functions only
            return None
        text = yield from self.assembled(module, made, {(module, label, n) for label, n, _ in declarations})
        if text is None:
            return None
        self.write(os.path.join(self.output, self.target.name, f"{module}.{self.target.extension}"), text.encode())
        return {"label": module, "text": text}

    def object(self, path: str):
        return (yield from self.compile(("text", path), "objects"))

    # Results

    def diagnostics(self, path: str):
        parsed, module = yield [("parse", path), ("module", path)]
        if parsed is None:
            return []
        file = self.display(path)
        found = [[file, *diagnostic] for diagnostic in parsed["diagnostics"]]
        if module is None or found:
            return found
        [scope] = yield [("scope", path)]
        for line, column, name in scope["unknown"]:
            found.append([file, line, column, "E0112", f"there's no module '{name}'"])
        made = yield [("check", path, each["label"], each["n"]) for each in parsed["declarations"]]
        errors, entries = [], 0  # each error with its token, counted from the start of the file
        for declaration, each in zip(parsed["declarations"], made):
            # A type's declaration numbers its tokens without its members: `table` maps them back.
            first, table = declaration["first"], declaration["tokens"]
            for token, code, message in each["diagnostics"] if each else []:
                if code:  # an error without a code is reported by the declaration it is about
                    errors.append([first + (table[token] if table else token), code, message])
            name, again = declaration["interface"]["name"], None
            if declaration["n"] and name is not None:
                again = f"'{declaration['label']}' is already declared in {module}"
            elif not declaration["owner"] and name in scope["inside"]:
                again = f"'{name}' is already declared: {module}.{name} is a module"
            if again:
                token = declaration["interface"]["token"]
                errors.append([first + (table[token] if table else token), "E0111", again])
            entries += declaration["entry"]
            if declaration["entry"] and entries > 1:
                errors.append([first, "E0113", f"a program has one {self.entry}, and this is one more"])
        if errors:  # a token's line and column come from lexing the file again, which only an error pays for
            source = self.read(path)
            starts = lex(source, self.language.symbols).starts
            found += [[file, *location(source, starts[token]), code, message] for token, code, message in errors]
        return found

    def reachable(self):
        """The modules of a build: the package's own, and the ones that those import in their
        turn. A module of another package that nothing imports is never read. The work on a module
        starts when it is found, so no module waits until the last one is."""
        [table] = yield [("table",)]
        found, wanted = [], [path for path, index in table["owner"].items() if index == len(table["uses"]) - 1]
        while wanted:
            found += wanted
            yield Start(query for path in wanted for query in (("diagnostics", path), ("object", path)))
            scopes = yield [("scope", path) for path in wanted]
            wanted = [other for other in dict.fromkeys(other for scope in scopes for other in scope["visible"])
                      if other not in found]
        return found

    def program(self):
        packages = yield [("package", root) for root in self.roots]
        table, modules = yield [("table",), ("reachable",)]
        # Diagnostics and objects are asked for together, so a module compiles once its own checks
        # are done rather than once every module's are.
        answers = yield [*(("diagnostics", path) for path in modules), *(("object", path) for path in modules),
                         *(("instance objects", path) for path in modules),
                         *(("declarations", path) for path in modules), ("compiler",)]
        diagnostics, objects = answers[:len(modules)], answers[len(modules):3 * len(modules)]
        listed, compiler = answers[3 * len(modules):-1], answers[-1]
        entries = [self.display(path) for path, declarations in zip(modules, listed)
                   if any(entry for _, _, entry in declarations)]
        if len(entries) > 1:
            return {"executable": None, "diagnostics": [["", 0, 0, "E0113", f"a program has one {self.entry}, and "
                                                                           f"this one has {len(entries)}: "
                                                                           f"{', '.join(entries)}"]]}
        if not entries or any(diagnostics) or any(package["diagnostics"] for package in [table, *packages]):
            return {"executable": None, "diagnostics": []}
        executable = yield from self.link(packages[-1]["name"], [found for found in objects if found], compiler)
        return {"executable": executable, "diagnostics": []}

    def build(self):
        packages = yield [("package", root) for root in self.roots]
        # The toolchain is asked for here, where nothing waits on it, so its probe starts at once.
        table, modules, _ = yield [("table",), ("reachable",), ("toolchain",)]
        answers = yield [*(("diagnostics", path) for path in modules), ("program",)]
        found = [diagnostic for package in packages for diagnostic in package["diagnostics"]] + table["diagnostics"]
        found += [diagnostic for each in answers[:-1] for diagnostic in each] + answers[-1]["diagnostics"]
        found.sort(key=lambda diagnostic: (diagnostic[0], diagnostic[1], diagnostic[2], diagnostic[3]))
        return {"diagnostics": [describe(*diagnostic) for diagnostic in found], "executable": answers[-1]["executable"]}
