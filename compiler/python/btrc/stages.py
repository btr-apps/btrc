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

from __future__ import annotations

import json
import os

from . import interface as decls, jobs, loader, ownership, reader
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
    if written is None or ("<" not in written and "!" not in written):
        return written
    return TYPE_NAME.sub(lambda name: full(visible, name.group(), generic), written)


def qualified(module: str, visible: dict, signature: dict, named: bool = False) -> dict:
    """A function's signature with every type name qualified. Its type parameters are written
    `$T`, which can't be the name of a type in a program."""
    generic = {name: f"${name}" for name, _ in signature["generics"]}
    out = {**signature, "module": module, "result": full(visible, signature["result"], generic),
           "parameters": [full(visible, each, generic) for each in signature["parameters"]],
           "generics": {generic[name]: category for name, category in signature["generics"]}}
    if "constraints" in signature:
        out["constraints"] = [[generic.get(n, f"${n}"), cat] for n, cat in signature["constraints"]]
    if not named:
        out.pop("labels", None)
    return out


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
             *shape.get("private_rc", ())]
    for overloads in [shape["constructors"], *shape["functions"].values()]:
        for each in overloads:
            found += [*each["parameters"], each["result"]]
    return named(found)


class Stages(Run):
    failures = (BuildError, reader.LanguageError)

    def setup(self) -> str:
        self.trees: dict[str, dict[tuple[str, int], str]] = {}
        self.language = jobs.language(self.base)
        self.target = jobs.target_of(self.base)
        self.flags, self.probe = self.target.flags, self.target.probe
        self.suffix = f".{self.language.name}"  # a language's source files have its name as their extension
        self.roots = self.packages(self.package, [self.package])[1:] + [self.package]
        self.inputs.find((self.suffix, os.path.splitext(DECLARED)[1]), self.roots)
        entries = [feature.label for feature in self.language.features if feature.annotation("entry") is not None]
        self.entry = " or ".join(f"`{label}`" for label in entries)
        return (f"import sys\nsys.path.insert(0, {os.path.dirname(ENGINE)!r})\n"
                f"import btrc.jobs\nbtrc.jobs.target_of({self.base!r})")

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
                "names": self.names, "types": self.types, "variables": self.variables, "const value": self.const_value,
                "shape": self.shape, "private members": self.private_members, "has private": self.has_private,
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
                return {"hash": each["hash"], "mentions": each["mentions"],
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
            arity, acc = decls.operator_arity(self.language, owner, interface), interface.get("accessor")
            existing = types[owner]["functions"].get(interface["name"], []) if owner in types else []
            distinct_op = each["n"] and arity is not None and owner in types and all(
                len(old["parameters"]) != arity for old in existing)
            distinct_acc = (each["n"] and acc and owner in types and existing
                            and all(old.get("accessor") and old.get("accessor") != acc for old in existing))
            if each["n"] and not (distinct_op or distinct_acc):
                continue
            if interface["kind"] == "Variable":
                variables[interface["name"]] = {"access": each["access"], "type": interface["result"]}
                continue
            if interface["kind"] == "TypeName":
                owner_name = interface["name"]
                var_fns = {
                    vf["name"]: [{"name": f"{owner_name}.{vf['name']}", "n": 0, "access": each["access"],
                                  "parameters": vf["parameters"], "result": owner_name, "object": False,
                                  "generics": interface["generics"], "declared_in": owner_name, "tag": vf["tag"],
                                  **{k: vf[k] for k in ("labels", "defaults") if vf.get(k)}}]
                    for vf in interface.get("variant_functions", ())}
                types[owner_name] = {
                    "access": each["access"], "functions": var_fns, "extends": interface.get("extends"),
                    "implements": interface.get("implements", []), "abstract": interface.get("abstract", False),
                    **{k: interface[k] for k in ("fields", "categories", "reference_counted", "feature", "generics")},
                    **{k: interface[k] for k in ("underlying", "variants", "spare", "traced") if k in interface}}
                continue
            signature = {"name": each["label"], "n": each["n"], "access": each["access"],
                         **{k: interface[k] for k in ("parameters", "result", "object", "generics")},
                         **{k: interface[k] for k in ("labels", "defaults", "virtual", "inline", "overrides",
                                                      "accessor", "effects", "forbids", "constructor", "closes",
                                                      "closes_params", "constraints", "param_ranges", "result_range",
                                                      "proven")
                            if interface.get(k)},
                         **({"names": interface["names"]} if "names" in interface else {}),
                         **({"abstract": True} if (types.get(owner, {}).get("abstract") if interface.get("constructor")
                                                   else not (interface.get("body") or "names" in interface)) else {})}
            if not owner or interface.get("constructor"):
                if owner and each["access"] == "exported":
                    signature["access"] = types.get(owner, {}).get("access", "")
                functions.setdefault(interface["name"], []).append(signature)
            elif owner in types:
                types[owner]["functions"].setdefault(interface["name"], []).append(signature)
        return {"functions": functions, "types": types, "variables": variables}

    def names(self, path: str, name: str, named: bool = False):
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
        return [{**qualified(table["modules"][other], types, each, named),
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

    def const_value(self, path: str, word: str, seen: tuple = ()):
        """Compile-time integer value of a module constant, queried only by declarations with @exhaustive."""
        [decl] = yield [("declaration", path, word, 0)]
        if decl is None:
            return None
        iface = decl["declares"]
        if "const_value" in iface:
            return iface["const_value"]
        if "const_alias" in iface and (path, word) not in seen:
            alias = iface["const_alias"]
            vars_map, table = yield [("variables", path), ("table",)]
            if alias in vars_map:
                other = table["names"][vars_map[alias]["module"]]
                [val] = yield [("const value", other, alias, (*seen, (path, word)))]
                return val
        return None

    def private_members(self, path: str, word: str):
        """Names of private fields and methods declared on one type, for E0115/E0127 diagnostics."""
        [own] = yield [("signatures", path)]
        type = own["types"].get(word)
        if not type:
            return []
        return sorted({n for n, _, a, *_ in type["fields"] if a == "private" and "." not in n}
                      | {n for n, fns in type["functions"].items() if any(f["access"] == "private" for f in fns)})

    def has_private(self, path: str, word: str, name: str):
        """Whether one type declares a private field or method of `name`, with O(1) early cutoff."""
        [names] = yield [("private members", path, word)]
        return name in names

    def shape(self, path: str, word: str, named: bool = False, own: bool = True):
        """One type's fields and member functions, with every type they name qualified. A generic
        type's type parameters are written `$T`, as a generic function's are. When `own` is False,
        private members are omitted so private edits don't invalidate other types or modules."""
        sig, visible, module, table = yield [("signatures", path), ("types", path), ("module", path), ("table",)]
        type, package = sig["types"].get(word), table["packages"][table["owner"][path]]
        generic = {name: f"${name}" for name, _ in type["generics"]} if type else {}
        priv_rc = (ownership.private_rc(self.language, type, lambda w: full(visible, w, generic))
                   if type and not own else [])
        return type and {"module": module, "package": package, "word": word, "access": type["access"],
                         **{name: type[name] for name in ("categories", "reference_counted", "feature", "abstract")},
                         **{name: type[name] for name in ("underlying", "variants", "spare", "traced") if name in type},
                         **({"private_rc": priv_rc} if priv_rc else {}),
                         **({"native": True} if table["native"][table["owner"][path]] else {}),
                         "extends": full(visible, type["extends"], generic),
                         "implements": [full(visible, each, generic) for each in type["implements"]],
                         "constructors": [{**qualified(module, visible, each, named), "package": package}
                                          for each in sig["functions"].get(word, [])],
                         "generics": {generic[name]: category for name, category in type["generics"]},
                         "fields": {name: [full(visible, written, generic), access, uninitialized, weak]
                                    for name, written, access, uninitialized, weak in type["fields"]
                                    if own or access != "private"},
                         "functions": {name: vis for name, signatures in type["functions"].items()
                                       if (vis := [qualified(module, visible, each, named) for each in signatures
                                                   if own or each["access"] != "private"])}}

    def mark_private(self, table: dict, shapes: dict, pairs: list[tuple[str, str]]):
        """Populates `shape["private"]` for matching `(type, name)` pairs via per-name queries."""
        hits = yield [("has private", table["names"][e.rpartition(".")[0]], e.rpartition(".")[2], n) for e, n in pairs]
        added = False
        for (each, name), hit in zip(pairs, hits):
            if hit:
                shapes[each] = {**shapes[each], "private": sorted({*shapes[each].get("private", ()), name})}
                added = True
        return added

    # Checking and code generation

    def check(self, path: str, label: str, n: int, *types: str):
        declaration, module, healthy = yield [("declaration", path, label, n), ("module", path), ("healthy", path)]
        if declaration is None or module is None or not healthy:
            return None
        mentions, interface = declaration["mentions"], declaration["declares"]
        named_arg = (True,) if mentions.get("Arguments") else ()
        answers = yield [("types", path), ("table",), ("variables", path),
                         *(("names", path, mention, *named_arg) for mention in mentions["Function"])]
        visible, table = answers[:2]
        functions = {mention: found for mention, found in zip(mentions["Function"], answers[3:]) if found}
        variables = {word: answers[2][word] for word in mentions["TypeName"] if word in answers[2]}
        if "Exhaustive" in mentions and variables:
            cvals = yield [("const value", table["names"][info["module"]], word) for word, info in variables.items()]
            variables = {word: ({**info, "const_value": val} if val is not None else info)
                         for (word, info), val in zip(variables.items(), cvals)}
        mentioned = {*mentions["TypeName"], split(declaration["owner"] or "")[0],
                     interface["name"] if interface.get("kind") == "TypeName" else None}
        type_names = {word: full(visible, word) for word in sorted(filter(None, mentioned)) if word in visible}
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
        wanted = named([*type_names.values(), *types, *(each for found in functions.values() for one in found
                                                        for each in [*one["parameters"], one["result"]])])
        if "Prelude" in mentions:
            owner_index = table["owner"][path]
            allowed, own_prelude = set(table["implicit"][owner_index]), table["prelude"][owner_index]
            prelude_asked = [each for each in mentions["Prelude"] if (other := table["names"].get(
                each.rpartition(".")[0])) is not None and (other in allowed or (
                    own_prelude and table["owner"][other] == owner_index))]
            found = yield [("shape", table["names"][each.rpartition(".")[0]], each.rpartition(".")[2],
                            bool(named_arg), each == own_type) for each in prelude_asked]
            for each, shape in zip(prelude_asked, found):
                other = table["names"][each.rpartition(".")[0]]
                if shape and (shape["access"] == "exported" or table["owner"][other] == owner_index):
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
        own = {"module": module, "package": table["packages"][table["owner"][path]], "name": label, "n": n,
               "parameters": interface["parameters"], "labels": interface.get("labels", []),
               "defaults": interface.get("defaults", []), "inline": bool(interface.get("inline")),
               "accessor": interface.get("accessor", ""), "result": interface.get("result"),
               "generics": interface["generics"], "types": list(types),
               "constructor": bool(interface.get("constructor")), "closes": bool(interface.get("closes")),
               "closes_params": interface.get("closes_params", []), "constraints": interface.get("constraints", []),
               "param_ranges": interface.get("param_ranges", []), "result_range": interface.get("result_range"),
               "proven": interface.get("proven", []),
               "effects": interface.get("effects", []), "forbids": interface.get("forbids", [])}
        owner = declaration["owner"] and full(visible, declaration["owner"])
        native = table["native"][table["owner"][path]]
        tree = self.trees.get(path, {}).get((label, n))
        if tree is None:
            [parsed] = yield Untracked([("parse", path)])
            raw = self.find(parsed["key"]) or jobs.parse({**self.base, "source": self.read(path)})
            self.trees[path] = {(e["label"], e["n"]): e["tree"] for e in json.loads(raw).get("declarations", [])}
            tree = self.trees[path][(label, n)]
        tag = f"{module}.{label}" + (f"<{', '.join(types)}>" if types else "")
        for retry in range(2):
            job = {**self.base, "module": module, "tree": tree, "own": own, "owner": owner,
                   "functions": functions, "types": shapes, "type_names": type_names, "variables": variables,
                   "native": native}
            output = yield Job("check", tag, jobs.check, job, key("check", self.identity, self.target.name, module,
                               declaration["hash"], own, owner, functions, shapes, type_names, variables, native))
            result = json.loads(output)
            rest = ([] if retry or not result["diagnostics"] or not member_names
                    else [(e, nm) for e in sorted(shapes) if e != own_type for nm in sorted(member_names)
                          if (e, nm) not in asked_priv])
            if not (rest and (yield from self.mark_private(table, shapes, rest))):
                return result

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
        errors, entries, seen = [], 0, {}  # each error with its token, counted from the start of the file
        for declaration, each in zip(parsed["declarations"], made):
            # A type's declaration numbers its tokens without its members: `table` maps them back.
            first, table = declaration["first"], declaration["tokens"]
            for token, code, message in each["diagnostics"] if each else []:
                if code:  # an error without a code is reported by the declaration it is about
                    item = [first + (table[token] if table else token), code, message]
                    if item not in errors:
                        errors.append(item)
            name, again = declaration["declares"]["name"], None
            arity = decls.operator_arity(self.language, declaration["owner"], declaration["declares"])
            acc = declaration["declares"].get("accessor", "")
            prev = seen.get(declaration["label"])
            ok_pair = (acc and prev is not None and all(p and p != acc for p in prev)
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
