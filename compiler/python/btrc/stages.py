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
    diagnostics(path)            every error in one file

program.py has the queries for the whole program: its files in the target, its objects and its
executable.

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
from .queries import Untracked
from .run import BuildError, Run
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
    """The types that a type's members name, and the types that it inherits from."""
    found = [shape["extends"], *shape["implements"], *(field[0] for field in shape["fields"].values()),
             *(prop["result"] for prop in shape.get("properties", {}).values())]
    for overloads in [shape["constructors"], *shape["functions"].values()]:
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
                "check": self.check, "forward": self.forward, "diagnostics": self.diagnostics}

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
                        "declares": each["declares"], "owner": each["owner"]}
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
            interface, owner = each["declares"], split(each["owner"] or "")[0]
            if interface["name"] is None:
                continue
            distinct_op = (each["n"] and owner in types and interface["name"] in self.language.operators
                           and all(len(old["parameters"]) != len(interface["parameters"])
                                   for old in types[owner]["functions"].get(interface["name"], [])))
            if each["n"] and not distinct_op:
                continue
            if interface["kind"] == "Variable":
                variables[interface["name"]] = {"access": each["access"], "type": interface["result"]}
                continue
            if interface["kind"] == "TypeName":
                props = {prop["name"]: {
                    "name": f"{interface['name']}.{prop['name']}", "decl": interface["name"], "n": 0,
                    "result": prop["type"], "access": prop["access"], "set_access": prop["set_access"],
                    "setter": prop["setter"], "storage": True, "uninitialized": prop["uninitialized"],
                    "generics": interface["generics"], "virtual": prop["virtual"] and prop["access"] != "private",
                    "set_virtual": prop["virtual"] and prop["setter"] and prop["set_access"] != "private",
                    "overrides": prop["overrides"], "abstract": False} for prop in interface["properties"]}
                types[interface["name"]] = {
                    "access": each["access"], "functions": {}, "properties": props, "extends": interface.get("extends"),
                    "implements": interface.get("implements", []), "abstract": interface.get("abstract", False),
                    **{name: interface[name] for name in ("fields", "categories", "reference_counted", "feature",
                                                          "generics")}}
                continue
            if interface["kind"] == "Property" and owner in types:
                acc, set_acc = each["access"], interface.get("set_access", each["access"])
                has_set, virt = bool(interface.get("setter")), bool(interface.get("virtual"))
                inlined = bool(interface.get("inline"))
                types[owner]["properties"][interface["name"]] = {
                    "name": each["label"], "decl": each["label"], "n": each["n"], "result": interface["result"],
                    "access": acc, "set_access": set_acc, "setter": has_set, "storage": False, "uninitialized": False,
                    "generics": interface["generics"], "virtual": virt and acc != "private" and not inlined,
                    "set_virtual": virt and has_set and set_acc != "private" and not inlined,
                    "inline": inlined, "overrides": bool(interface.get("overrides")),
                    "abstract": not interface.get("body")}
                continue
            signature = {"name": each["label"], "n": each["n"], "access": each["access"],
                         **{name: interface[name] for name in ("parameters", "result", "object", "generics")}}
            if "names" in interface:  # a function that the target supplies
                signature["names"] = interface["names"]
            if interface.get("labels"):
                signature["labels"] = interface["labels"]
            if interface.get("defaults"):
                signature["defaults"] = interface["defaults"]
            # What few functions are is left out of the others. A virtual function that only its type's
            # members can use is called as it is. Nothing runs for an abstract one: it has no code, or it is
            # the constructor of a type with no objects of its own.
            code, inlined = interface.get("body") or "names" in interface, bool(interface.get("inline"))
            flags = {"virtual": interface.get("virtual") and each["access"] != "private" and not inlined,
                     "inline": inlined, "overrides": interface.get("overrides"),
                     "abstract": types.get(owner, {}).get("abstract") if interface.get("constructor") else not code}
            signature.update({name: True for name, value in flags.items() if value})
            if not owner or interface.get("constructor"):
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
        type, package = own["types"].get(word), table["packages"][table["owner"][path]]
        generic = {name: f"${name}" for name, _ in type["generics"]} if type else {}
        return type and {"module": module, "package": package, "word": word, "access": type["access"],
                         **{name: type[name] for name in ("categories", "reference_counted", "feature", "abstract")},
                         "extends": full(visible, type["extends"], generic),
                         "implements": [full(visible, each, generic) for each in type["implements"]],
                         "constructors": [{**qualified(module, visible, each), "package": package}
                                          for each in own["functions"].get(word, [])],
                         "generics": {generic[name]: category for name, category in type["generics"]},
                         "fields": {name: [full(visible, written, generic), access, uninitialized]
                                    for name, written, access, uninitialized in type["fields"]},
                         "properties": {name: {
                             **prop, "module": module, "result": full(visible, prop["result"], generic),
                             "generics": {generic[g]: c for g, c in prop["generics"]}}
                             for name, prop in type["properties"].items()},
                         "functions": {name: [qualified(module, visible, each) for each in signatures]
                                       for name, signatures in type["functions"].items()}}

    # Checking and code generation

    def check(self, path: str, label: str, n: int, *types: str):
        declaration, module, healthy = yield [("declaration", path, label, n), ("module", path), ("healthy", path)]
        if declaration is None or module is None or not healthy:
            return None
        mentions, interface = declaration["mentions"], declaration["declares"]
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
        if "Prelude" in mentions:
            owner_index = table["owner"][path]
            allowed, own_prelude = set(table["implicit"][owner_index]), table["prelude"][owner_index]
            prelude_asked = [each for each in mentions["Prelude"] if (other := table["names"].get(
                each.rpartition(".")[0])) is not None and (other in allowed or (
                    own_prelude and table["owner"][other] == owner_index))]
            found = yield [("shape", table["names"][each.rpartition(".")[0]], each.rpartition(".")[2])
                           for each in prelude_asked]
            for each, shape in zip(prelude_asked, found):
                other = table["names"][each.rpartition(".")[0]]
                if shape and (shape["access"] == "exported" or table["owner"][other] == owner_index):
                    shapes[each], seen = shape, seen | {each}
                    wanted |= members(shape) - seen
        while wanted:
            seen |= wanted
            asked = sorted(each for each in wanted if each.rpartition(".")[0] in table["names"])
            found = yield [("shape", table["names"][each.rpartition(".")[0]], each.rpartition(".")[2])
                           for each in asked]
            shapes.update((each, shape) for each, shape in zip(asked, found) if shape)
            wanted = {each for shape in found if shape for each in members(shape)} - seen
        own = {"module": module, "package": table["packages"][table["owner"][path]], "name": label, "n": n,
               "parameters": interface["parameters"], "labels": interface.get("labels", []),
               "defaults": interface.get("defaults", []), "inline": bool(interface.get("inline")),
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
        errors, entries, seen = [], 0, set()  # each error with its token, counted from the start of the file
        for declaration, each in zip(parsed["declarations"], made):
            # A type's declaration numbers its tokens without its members: `table` maps them back.
            first, table = declaration["first"], declaration["tokens"]
            for token, code, message in each["diagnostics"] if each else []:
                if code:  # an error without a code is reported by the declaration it is about
                    errors.append([first + (table[token] if table else token), code, message])
            name, again = declaration["declares"]["name"], None
            arity = (len(declaration["declares"]["parameters"])
                     if declaration["owner"] and name in self.language.operators else None)
            slot = (declaration["label"], arity)
            if name is not None and (slot in seen or (declaration["n"] and arity is None)):
                again = f"'{declaration['label']}' is already declared in {module}"
            elif not declaration["owner"] and name in scope["inside"]:
                again = f"'{name}' is already declared: {module}.{name} is a module"
            seen.add(slot)
            if again:
                token = declaration["declares"]["token"]
                errors.append([first + (table[token] if table else token), "E0111", again])
            entries += declaration["entry"]
            if declaration["entry"] and entries > 1:
                errors.append([first, "E0113", f"a program has one {self.entry}, and this is one more"])
        if errors:  # a token's line and column come from lexing the file again, which only an error pays for
            source = self.read(path)
            starts = lex(source, self.language.symbols).starts
            found += [[file, *location(source, starts[token]), code, message] for token, code, message in errors]
        return found
