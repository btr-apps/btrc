"""The build's queries for the language phases, on top of the ones in run.py.

Each query is a small rule. queries.py runs the rules over the package's saved graph, so a rule
runs again only when the value of something it read changed. A file's parse is split into its
declarations, and each declaration into its interface, which others see, and its body, which only
it sees. So an edit reaches only what reads the part that changed.

    parse(path)                  a file's declarations                              job: parse
    package(root)                its name and its modules
    declarations(path)           a module's declarations, in order
    declaration(path, label, n)  one declaration's hash, interface and mentions, without its file position
    signatures(path)             the functions and types a module declares, as written
    names(path, name)            the functions a name refers to in a module
    types(path)                  the types a module can name
    variables(path)              the variables of modules that a module can name
    shape(path, type)            one type's fields and member functions
    private members(path, type)  private member names on a type, and `has private` per name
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

import json
import os

from . import captures, effect_graph, interface as decls, jobs, manifest, ownership, packages, reader, releases
from .annotations import Annotations
from .build import ENGINE
from .constant_rules import Constants
from .fields import harmless, imported, mark
from .lexer import NAMED, lex, location
from .loader import TYPE, split
from .manifest import LOCK, MANIFEST, OLD
from .queries import Untracked
from .run import BuildError, Run
from .scheduler import Job
from .store import key
from .symbol_table import full, members, named, qualified, usable


class Stages(Annotations, Constants, Run):
    failures = (BuildError, reader.LanguageError)

    def setup(self) -> str:
        self.trees, self.language, self.target = {}, jobs.language(self.base), jobs.target_of(self.base)
        self.base["target"], self.suffix, own = self.target.name, f".{self.language.name}", self.inputs.processor
        self.probe = (self.target.processor_probe.format(processor=own) if own else "") + self.target.probe
        self.foreign = self.target.foreign or own != ""  # then `cc` may not make its programs
        self.stdlib = manifest.stdlib_packages()
        self.folders = {}  # each folder of a package as another one names it -> which one that is
        self.uses = packages.Graph(self).uses  # and package -> the folders of the packages that it uses
        self.roots = [*self.uses][1:] + [self.package]
        self.inputs.find((self.suffix, ".btrd", ".h", MANIFEST, LOCK), self.roots)
        entries = [feature.label for feature in self.language.features if feature.annotation("entry") is not None]
        self.entry = " or ".join(f"`{label}`" for label in dict.fromkeys(entries))
        return (f"import sys\nsys.path.insert(0, {os.path.dirname(ENGINE)!r})\n"
                f"import btrc.jobs\nbtrc.jobs.target_of({self.base!r}, True, {sorted(self.target.identifiers)!r})")

    def rules(self) -> dict:
        return {**super().rules(), "parse": self.parse, "package": self.package_rule,
                "declarations": self.declarations, "declaration": self.declaration, "signatures": self.signatures,
                "replaces": self.replaces, "replaced": self.replaced,
                "annotations": self.annotations, "annotation": self.annotation,
                "rule names": self.rule_names,
                "exported types": self.exported_types, "module variables": self.module_variables,
                "function signature": self.function_signature, "type raw": self.type_raw,
                "has generics": self.has_generics, "names": self.names, "types": self.types,
                "variables": self.variables, "shape": self.shape, "harmless": lambda path: harmless(self, path),
                "private members": self.private_members, "has private": self.has_private,
                "check": self.check, "forward": self.forward, "diagnostics": self.diagnostics}

    # Files

    def parse(self, path: str):
        [file_digest] = yield [("file", path)]
        if file_digest is None:
            return None
        [module] = yield Untracked([("module", path)])
        parse_key = key("parse", self.identity, file_digest)
        job = {**self.base, "source": self.read(path)}
        output = yield Job("parse", module or self.display(path), jobs.parse, job, parse_key)
        parsed = json.loads(output)
        self.trees[path] = {(each["label"], each["n"]): each.pop("tree") for each in parsed.get("declarations", [])}
        parsed["key"] = parse_key
        return parsed

    def package_rule(self, root: str):
        files, folders = yield [("files", root), ("uses", root)]
        declared, old = os.path.join(root, MANIFEST), [path for path in files if path.endswith(os.sep + OLD)]
        result = {"name": None, "prelude": False, "native": False, "uses": [], "modules": [], "files": files,
                  "diagnostics": []}
        if old or declared not in files:
            why = f"delete this file: {manifest.FORM}" if old else f"a package needs a {MANIFEST}"
            result["diagnostics"].append([self.display((old or [declared])[0]), 0, 0, "E0004", why])
            return result
        yield [("file", declared)]
        try:
            found = manifest.declared(self, self.read(declared), self.display(declared))
        except reader.LanguageError as error:
            result["diagnostics"].append(["", 0, 0, "E0004", str(error)])
            return result
        if found is None:  # its rule for the manifest says why
            return result
        # A folder inside the package that has a manifest of its own is another package.
        inner = tuple(os.path.dirname(path) + os.sep for path in files if path.endswith(os.sep + MANIFEST)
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
        uses = [[other, folder, where] for (other, _, where), folder in zip(found["uses"], folders)]
        result.update(name=name, prelude=found["prelude"], native=found["native"], modules=modules, uses=uses)
        return result

    def unnamed(self, parts: list[str]) -> str | None:
        """The first of these that isn't a name that a program can write and the target can use."""
        return next((part for part in parts if not NAMED.fullmatch(part) or part in self.language.keywords
                     or self.target.unwritable.search(part)), None)

    def declarations(self, path: str):
        """A module's declarations in order, each as [label, n, whether it is an entry point for this target]."""
        [parsed] = yield [("parse", path)]
        effect = self.target.entries
        return [[each["label"], each["n"], effect in each["declares"].get("effects", ()) if effect else each["entry"]]
                for each in (parsed or {}).get("declarations", [])]

    def compiled_here(self, path: str, of: str = "emitted"):
        """The same, without what this target doesn't compile: see @entries. Tests that nothing lists are only among the
        `declarations`, which get checked."""
        declarations, module = yield [(of, path), ("module", path)]
        if not self.target.entries:
            return declarations
        [used] = yield [("in use",)]
        return [each for each in declarations if [module, *each[:2]] in used]

    def declaration(self, path: str, label: str, n: int):
        """What the check of one declaration reads from its file. Nothing here depends on where the
        declaration is in the file, so an edit above it doesn't reach its check."""
        [parsed] = yield [("parse", path)]
        for each in (parsed or {}).get("declarations", []):
            if (each["label"], each["n"]) == (label, n):
                known, [declares] = yield from self.interfaces(path, [each])
                return {"hash": each["hash"], "mentions": each["mentions"], **({"annotations": known} if known else {}),
                        "declares": declares, "owner": each["owner"],
                        **({"contracts": each["contracts"]} if "contracts" in each else {})}
        return None

    # Names

    def signatures(self, path: str):
        """What a module declares, by name, with types as written. Its functions, where a
        constructor has its type's name. And its types, each with its fields and its member
        functions. A second declaration of a name is an error reported elsewhere, and the name
        still refers to the first."""
        [parsed] = yield [("parse", path)]
        functions, types, variables, aliases = {}, {}, {}, {}
        declared = (parsed or {}).get("declarations", [])
        _, interfaces = yield from self.interfaces(path, declared)
        for each, interface in zip(declared, interfaces):
            owner = split(each["owner"] or "")[0]
            if (name := interface["name"]) is None or interface["kind"] == "Annotation":
                continue
            arity, acc = decls.operator_arity(self.language, owner, interface), interface.get("accessor")
            existing = types[owner]["functions"].get(name, []) if owner in types else []
            distinct_op = each["n"] and arity is not None and owner in types and all(
                len(old["parameters"]) != arity for old in existing)
            distinct_acc = (each["n"] and acc and owner in types and (existing or interface.get("derived"))
                            and all(old.get("accessor") and old.get("accessor") != acc for old in existing))
            if each["n"] and not (distinct_op or distinct_acc):
                continue
            if interface["kind"] == TYPE:
                aliases[name] = {"access": each["access"], "alias": interface["result"]}
                continue
            if interface["kind"] == "Variable":
                variables[name] = {"access": each["access"], "type": interface["result"], "whole": interface["whole"]}
                continue
            for field, (type, access, whole) in interface.get("wholes", {}).items():  # `Filter.TAPS`
                variables[f"{name}.{field}"] = {
                    "access": access if access == each["access"] else "", "type": type, "whole": whole}
            if interface["kind"] == "TypeName":
                var_fns = {
                    vf["name"]: [{"name": f"{name}.{vf['name']}", "n": 0, "access": each["access"],
                                  "parameters": vf["parameters"], "result": name, "object": False,
                                  "generics": interface["generics"], "declared_in": name, "tag": vf["tag"],
                                  **{k: vf[k] for k in ("labels", "defaults") if vf.get(k)}}]
                    for vf in interface.get("variant_functions", ())}
                types[name] = {
                    "access": each["access"], "functions": var_fns, "extends": interface.get("extends"),
                    "implements": interface.get("implements", []), "abstract": interface.get("abstract", False),
                    **{k: interface[k] for k in ("fields", "categories", "reference_counted", "feature", "generics")},
                    **{k: interface[k] for k in ("underlying", "variants", "spare", "traced", "align", "layout",
                                                 "static_fields", "consts") if k in interface}}
                continue
            signature = {"name": each["label"], "n": each["n"], "access": each["access"],
                         **{k: interface[k] for k in ("parameters", "result", "object", "generics")},
                         **{k: interface[k] for k in ("labels", "defaults", "virtual", "inline", "overrides",
                                                      "accessor", "effects", "forbids", "promises", "constructor",
                                                      "closes", "closes_params", "exclusive", "exclusive_params", "lazy",
                                                      "placed", "constraints", "param_ranges",
                                                      "result_range", "proven", "mutating", "memberwise", "derived",
                                                      "stored", "test")
                            if interface.get(k)},
                         **({"names": interface["names"]} if "names" in interface else {}),
                         **({"abstract": True} if (types.get(owner, {}).get("abstract") if interface.get("constructor")
                                                   else not (interface.get("body") or "names" in interface)) else {})}
            if not owner or interface.get("constructor"):
                if owner and each["access"] == "public":
                    signature["access"] = types.get(owner, {}).get("access", "")
                functions.setdefault(name, []).append(signature)
            elif owner in types:
                types[owner]["functions"].setdefault(name, []).append(signature)
        mark(self.language, (parsed or {}).get("declarations", []), types, functions, *(yield from imported(path)))
        return {"functions": functions, "types": types, "variables": variables, "aliases": aliases}

    def exported_types(self, path: str):
        """What a module declares that a type can name: its types, its other names for types, and its constants
        that are a whole number, which can be the length of one."""
        [sig] = yield [("signatures", path)]
        words = [word for word, each in sig["variables"].items() if each["whole"]]
        values = yield [("const value", path, word) for word in words]
        lengths = {word: {"access": sig["variables"][word]["access"], "length": value}
                   for word, value in zip(words, values) if value is not None}
        return {**lengths, **sig["aliases"], **{word: {"access": t["access"]} for word, t in sig["types"].items()}}

    def module_variables(self, path: str):
        [sig] = yield [("signatures", path)]
        return sig["variables"]

    def function_signature(self, path: str, name: str):
        [sig] = yield [("signatures", path)]
        return sig["functions"].get(name, [])

    def type_raw(self, path: str, word: str):
        [sig] = yield [("signatures", path)]
        return [sig["types"].get(word), sig["functions"].get(word, [])]

    def has_generics(self, path: str):
        [sig] = yield [("signatures", path)]
        return (any(f["generics"] for fns in sig["functions"].values() for f in fns)
                or any(t["generics"] or any(f["generics"] for fns in t["functions"].values() for f in fns)
                       for t in sig["types"].values()))

    def names(self, path: str, name: str, named: bool = False):
        """The functions a name refers to in a module: the module's own functions of that name, or
        else the ones of the modules it imports, each with its package: the check says which of
        them the module can use. An empty answer is a value too, so declaring the name later
        reruns whatever asked for it."""
        scope, table, own = yield [("scope", path), ("table",), ("function signature", path, name)]
        visible = [] if own else scope["visible"]
        others = yield [("function signature", other, name) for other in visible]
        found = [(other, each) for other, fns in zip([path, *visible], [own, *others]) for each in fns]
        prelude = table["implicit"][table["owner"][path]]  # what a module imports by name comes before a prelude's
        found = [each for each in found if each[0] not in prelude] or found
        seen = yield [("types", other) for other, _ in found]
        return [{**qualified(table["modules"][other], types, each, named),
                 "package": table["packages"][table["owner"][other]]} for (other, each), types in zip(found, seen)]

    def types(self, path: str):
        """The types a module can name, each as [the file that declares it, its module, None], and with its number
        or its type last, the lengths and the aliases: its own, and those that the modules it imports export."""
        return (yield from self.aliased((yield from self.nameable(path))))

    def variables(self, path: str):
        """The variables of modules that a module can name, each with its module and its type: its
        own, and the ones that the modules it imports export."""
        scope, table, own = yield [("scope", path), ("table",), ("module variables", path)]
        files = [*scope["visible"], path]
        answers = yield [*(("module variables", other) for other in scope["visible"]),
                         *(("types", other) for other in files)]
        found = {}
        for other, mod_vars, visible in zip(files, [*answers[:len(files) - 1], own], answers[len(files) - 1:]):
            for word, variable in mod_vars.items():
                if usable(table, path, other, variable):
                    found[word] = {"module": table["modules"][other], "type": full(visible, variable["type"])}
        return found

    def private_members(self, path: str, word: str):
        """Names of private fields and methods declared on one type, for E0115/E0127 diagnostics."""
        [[type, _]] = yield [("type raw", path, word)]
        if not type:
            return []
        return sorted({n for n, _, a, *_ in type["fields"] if a == "private" and "." not in n}
                      | {n for n, _, a, *_ in type.get("static_fields", ()) if a == "private"}
                      | {n for n, fns in type["functions"].items() if any(f["access"] == "private" for f in fns)})

    def has_private(self, path: str, word: str, name: str):
        """Whether one type declares a private field or method of `name`, with O(1) early cutoff."""
        [names] = yield [("private members", path, word)]
        return name in names

    def shape(self, path: str, word: str, named: bool = False, own: bool = True):
        """One type's fields and member functions, with every type they name qualified. A generic
        type's type parameters are written `$T`, as a generic function's are. When `own` is False,
        private members are omitted so private edits don't invalidate other types or modules."""
        (type, ctors), visible, module, table = yield [("type raw", path, word), ("types", path),
                                                       ("module", path), ("table",)]
        if not type:
            return None
        package = table["packages"][table["owner"][path]]
        generic = {name: f"${name}" for name, _ in type["generics"]}
        priv_rc = releases.private_rc(self.language, type, lambda w: full(visible, w, generic)) if not own else []
        made = ownership.build_shape(type, ctors, module, package, word, visible, named, own,
                                     table["native"][table["owner"][path]], priv_rc, full, qualified)
        made["_d"] = key("shape", made)
        return made

    def mark_private(self, table: dict, shapes: dict, pairs: list[tuple[str, str]]):
        """Populates `shape["private"]` for matching `(type, name)` pairs via per-name queries."""
        hits = yield [("has private", table["names"][e.rpartition(".")[0]], e.rpartition(".")[2], n) for e, n in pairs]
        for (each, name), hit in zip(pairs, hits):
            if hit:
                shapes[each] = {**shapes[each], "private": sorted({*shapes[each].get("private", ()), name})}
        return any(hits)

    # Checking and code generation

    def check(self, path: str, label: str, n: int, *types: str):
        declaration, module, healthy = yield [("declaration", path, label, n), ("module", path), ("healthy", path)]
        if declaration is None or module is None or not healthy:
            return None
        mentions, interface = declaration["mentions"], declaration["declares"]
        named_arg = (True,) if mentions.get("Arguments") else ()
        asked = mentions["Function"] + [label] * (interface.get("kind") == "Function" and not declaration["owner"])
        answers = yield [("types", path), ("table",), ("variables", path),
                         *(("names", path, name, *named_arg) for name in asked)]
        visible, table = answers[:2]
        functions = {name: found for name, found in zip(asked, answers[3:]) if found}
        variables = {word: answers[2][word] for word in mentions["TypeName"] if word in answers[2]}
        constants = {word: ("const value", table["names"][info["module"]], word) for word, info in variables.items()}
        values = dict(zip(constants, (yield Untracked(constants.values()))))  # what a proof reads is recorded below
        # What is stored in the program before it runs: static fields, and a constant array, or every constant of a
        # target that defines them as data. Another constant array that it reads is stored too, so only the others are
        # asked about.
        stored = interface.get("kind") == "Variable" and (self.stored(interface["result"]) or any(
            each.template.slots for each in self.target.emits.get(interface["feature"], ())))
        asked = [(*self.on, "const init", table["names"][info["module"]], word) for word, info in variables.items()
                 if interface.get("static_fields") or (stored and not self.stored(info["type"]))]
        found = yield asked
        variables |= {word: {**variables[word], "static_ok": False} for (*_, word), ok in zip(asked, found) if not ok}
        mentioned = {*mentions["TypeName"], split(declaration["owner"] or "")[0],
                     interface["name"] if interface.get("kind") == "TypeName" else None}
        type_names = {word: full(visible, word) for word in sorted(filter(None, mentioned)) if word in visible
                      and (not isinstance(visible[word][2], int) or word in mentions.get(TYPE, ()))}
        # Every type the declaration can reach: the ones it names, the ones in the signatures of the
        # functions it calls, and the ones that the members of all those name in turn.
        own_word = split(declaration["owner"] or "")[0] or (
            interface["name"] if interface.get("kind") == "TypeName" else "")
        own_type = f"{module}.{own_word}" if own_word else ""
        member_names = set(mentions.get("Member", ()))
        own_members = ({interface["name"]} if declaration["owner"] and interface["name"]
                       and not interface.get("constructor") else {f[0] for f in interface["fields"] if "." not in f[0]}
                       if interface.get("kind") == "TypeName" else set())
        shapes, seen = {}, set()
        used = [*type_names.values(), *types, *(each["type"] for each in variables.values())]
        [tests] = (yield [("tests", table["owner"][path])]) if "Tests" in mentions else [[]]
        for other, name in dict.fromkeys((other, type or name) for other, type, name, *_ in tests):  # needs no import
            [functions[f"{other}.{name}"]] = yield [("names", table["names"][other], name, *named_arg)]
        wanted = named([*used, *(each for found in functions.values() for one in found
                                 for each in [*one["parameters"], one["result"]])])
        if "Prelude" in mentions:
            owner_index = table["owner"][path]
            preludes = {other for other in (owner_index, *table["uses"][owner_index]) if table["prelude"][other]}
            prelude_asked = [each for each in mentions["Prelude"] if (other := table["names"].get(
                each.rpartition(".")[0])) is not None and table["owner"][other] in preludes]
            found = yield [("shape", table["names"][each.rpartition(".")[0]], each.rpartition(".")[2],
                            bool(named_arg), each == own_type) for each in prelude_asked]
            for each, shape in zip(prelude_asked, found):
                other = table["names"][each.rpartition(".")[0]]
                if shape and (shape["access"] == "public" or table["owner"][other] == owner_index):
                    shapes[each], seen = shape, seen | {each}
                    wanted |= members(shape) - seen
        while wanted:
            seen |= wanted
            asked = sorted(each for each in wanted if each.rpartition(".")[0] in table["names"])
            found = yield [("shape", table["names"][each.rpartition(".")[0]], each.rpartition(".")[2],
                            bool(named_arg), each == own_type) for each in asked]
            shapes.update((each, shape) for each, shape in zip(asked, found) if shape)
            wanted = {each for shape in found if shape for each in members(shape)} - seen
        ancestors, cur = [own_type], shapes.get(own_type)
        while cur and (ext := cur.get("extends")) and (parent := split(ext)[0]) in shapes and parent not in ancestors:
            ancestors.append(parent)
            cur = shapes[parent]
        asked_priv = [(each, name) for each in ancestors[1:] for name in sorted(own_members)]
        if asked_priv:
            yield from self.mark_private(table, shapes, asked_priv)
        own = ownership.build_own(module, table["packages"][table["owner"][path]], label, n, types, declaration)
        owner = declaration["owner"] and full(visible, declaration["owner"])
        native, gen = table["native"][table["owner"][path]], path in table.get("generated", ())
        tree = self.trees.get(path, {}).get((label, n))
        if tree is None:
            [parsed] = yield Untracked([("parse", path)])
            raw = self.find(parsed["key"]) or jobs.parse({**self.base, "source": self.read(path)})
            self.trees[path] = {(e["label"], e["n"]): e["tree"] for e in json.loads(raw).get("declarations", [])}
            tree = self.trees[path][(label, n)]
        tag = f"{module}.{label}" + (f"<{', '.join(types)}>" if types else "")
        read, retry, rules = {}, False, []
        while True:
            prof_tpl = f"profile_{self.profile}" if self.profile in self.target.profile_templates else ""
            job = {**self.base, "module": module, "tree": tree, "own": own, "owner": owner,
                   "functions": functions, "types": shapes, "type_names": type_names,
                   "variables": {word: {**info, "const_value": values[word]} for word, info in variables.items()},
                   "native": native, "rules": rules, **({"generated": True} if gen else {}),
                   **({"annotations": declaration["annotations"]} if "annotations" in declaration else {}),
                   **({"tests": tests} if tests else {}),
                   **({"lines": True} if self.emit_lines else {}), **({"profile_tpl": prof_tpl} if prof_tpl else {})}
            shape_keys = {k: (s["_d"], s.get("private")) for k, s in shapes.items()}
            extra_key = ("profile_opts", self.emit_lines, prof_tpl, gen) if (self.emit_lines or prof_tpl or gen) else ()
            output = yield Job("check", tag, jobs.check, job, key("check", self.identity, self.target.name, module,
                               declaration["hash"], own, owner, functions, shape_keys, type_names, variables, native,
                               *([read] if read else ()), *extra_key,
                               *filter(None, [job.get("annotations"), rules, tests])))
            result = json.loads(output)
            used = result.pop("values", {})
            if any(values[word] != value for word, value in used.items()):  # it was saved for other values
                read |= {word: values[word] for word in used}
                continue
            if not rules and any("@" in message for *_, message in result["diagnostics"]):  # it can be about a rule
                [rules] = yield [("rule names",)]
                if rules:
                    continue
            rest = ([] if retry or not result["diagnostics"] or not member_names
                    else [(e, nm) for e in sorted(shapes) if e != own_type for nm in sorted(member_names)
                          if (e, nm) not in asked_priv])
            if not (rest and (yield from self.mark_private(table, shapes, rest))):
                yield [constants[word] for word in used]
                return result
            retry = True

    def forward(self, path: str, label: str, n: int, *types: str):
        """A declaration's forward declarations: its lines for the sections of the files that use
        it, with the headers and the other declarations that those lines need."""
        [made] = yield [("check", path, label, n, *types)]
        if not made or made["diagnostics"]:
            return None
        names, texts = [*made["forward"]["sections"]], [{"definition": t} for t in made["forward"]["sections"].values()]
        texts = yield from self.resolve_lines(path, [(label, n)] * len(texts), texts)
        sections = {name: each["definition"] for name, each in zip(names, texts)}
        return (yield from effect_graph.forward(path, {**made, "forward": {**made["forward"], "sections": sections}}))

    # Results

    def diagnostics(self, path: str):
        parsed, module = yield [("parse", path), ("module", path)]
        if parsed is None:
            return (yield from self.bound(path)).get("diagnostics", [])
        file = self.display(path)
        found = [[file, *diagnostic] for diagnostic in parsed["diagnostics"]]
        if module is None or found:
            return found
        [scope] = yield [("scope", path)]
        for line, column, name in scope["unknown"]:
            found.append([file, line, column, "E0112", f"there's no module '{name}'"])
        here = [each[:2] for each in (yield from self.compiled_here(path, "declarations"))]
        checks = dict(zip(map(tuple, here), (yield [("check", path, *each) for each in here])))
        made = [checks.get((each["label"], each["n"])) for each in parsed["declarations"]]
        errors, entries, seen = [], 0, {}  # each error with its token, counted from the start of the file
        for declaration, each in zip(parsed["declarations"], made):
            # A type's declaration numbers its tokens without its members: `table` maps them back.
            first, table = declaration["first"], declaration["tokens"]
            for token, code, message in each["diagnostics"] + (
                    yield from captures.report(self, path, declaration, each)) if each else []:
                if code:  # an error without a code is reported by the declaration it is about
                    item = [first + (table[token] if table else token), code, message]
                    if item not in errors:
                        errors.append(item)
            name, again = declaration["declares"]["name"], None
            arity = decls.operator_arity(self.language, declaration["owner"], declaration["declares"])
            acc = declaration["declares"].get("accessor", "")
            prev = seen.get(declaration["label"])
            ok_pair = (acc and (prev or declaration["declares"].get("derived"))
                       and all(p and p != acc for p in prev or ())
                       ) or (arity is not None and prev is not None and arity not in prev)
            if name is not None and (prev is not None or declaration["n"]) and not ok_pair:
                again = f"'{declaration['label']}' is already declared in {module}"
            elif not declaration["owner"] and name in scope["inside"]:
                again = f"'{name}' is already declared: {module}.{name} is a module"
            if not again:
                seen.setdefault(declaration["label"], []).append(arity if arity is not None else acc)
            if again:
                token = declaration["declares"]["token"]
                item = [first + (table[token] if table else token), "E0111", again]
                if item not in errors:
                    errors.append(item)
            entries += declaration["entry"]
            if declaration["entry"] and entries > 1:
                errors.append([first, "E0113", f"a program has one {self.entry}, and this is one more"])
        if errors:  # a token's line and column come from lexing the file again, which only an error pays for
            source = self.read(path)
            starts = lex(source, self.language.symbols).starts
            found += [[file, *location(source, starts[token]), code, message] for token, code, message in errors]
        return found
