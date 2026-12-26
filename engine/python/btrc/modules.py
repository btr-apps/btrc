"""The build's queries for the modules of its packages, on top of the ones in run.py.

    table()                every module of the build, by path and by name
    table(root, ...)       those that the files of some packages can name
    home(path)             the package that a module is in, by its path or its name
    module(path)           a module's name
    imports(path), parsed ok(path)
                           parts of a parse
    scope(path)            the modules a module imports
    healthy(path)          whether it and every module it imports parsed without errors

stages.py supplies `package(root)` and `parse(path)`.
"""

import os
from collections.abc import Iterable

from .queries import as_rules


class Modules:
    def rules(self) -> dict:
        return {**super().rules(), **as_rules(self.table, self.home, self.module, self.imports, self.parsed_ok,
                                              self.scope, self.healthy)}

    def table(self, *of: str):
        """The modules of the build. Or those of some packages and of the packages that these use, directly or through
        others: their files can name no others, so nothing changes for a library when another package uses it."""
        reached, wanted = set(), {*of} or {self.package}
        while wanted:
            reached |= wanted
            wanted = {other for root in wanted for other in self.uses.get(root, ())} - reached
        roots = [root for root in self.roots if root in reached]
        answers = yield [(kind, root) for kind in ("package", "bindings", "libraries") for root in roots]
        packages, bound, libraries = (dict(zip(roots, answers[at:])) for at in range(0, len(answers), len(roots)))
        modules, names, owner, generated, companions, others = {}, {}, {}, {}, {}, {}
        # For each package, the packages it depends on. One that isn't the package its folder has is an error.
        uses = {root: [other for _, other, _ in package["uses"]] for root, package in packages.items()}
        wrong = [f"{where}: the package in {self.display(root)} is '{packages[root]['name']}', "
                 f"not '{name}'" for package in packages.values() for name, root, where in package["uses"]
                 if packages[root]["name"] not in (None, name)]

        def add(path: str, name: str, root: str) -> None:
            if name in names:  # as a package `Library` with a folder Core has, beside a package `Library.Core`
                wrong.append(f"two modules are named '{name}': {self.display(names[name])} and {self.display(path)}")
            modules[path], names[name], owner[path] = name, path, root

        for root, package in packages.items():
            for path, name in package["modules"] if package["name"] is not None else ():
                if name := bound[root]["names"].get(path, name):  # a file for another system has none
                    add(path, name, root)
            by_path = dict(package["modules"])
            others |= {by_path.get(each, each): [root, why] for each, why in bound[root]["others"].items()}
        bind_diags = [each for info in (*bound.values(), *libraries.values()) for each in info["diagnostics"]]
        for root, binfo in bound.items():
            for gpath, (gname, *_) in binfo["entries"].items():
                generated[gpath] = [gname, *binfo["shares"].get(gpath, ())]
                if gname in names and owner[names[gname]] == root and names[gname] not in generated:
                    companions.setdefault(names[gname], []).append(gpath)
                    gname += ".Bindings"
                add(gpath, gname, root)
        inside: dict[str, list[str]] = {}  # for each module that has modules inside it: their names
        for name in names:
            outer, _, last = name.rpartition(".")
            if outer in names:
                inside.setdefault(names[outer], []).append(last)
        # Top-level modules of a @prelude package are imported unasked; subfolders remain opt-in.
        preludes = {root: [path for path, _ in package["modules"]
                           if path in modules and os.path.dirname(path) == root] * package["prelude"]
                    for root, package in packages.items()}
        named = {name.rpartition(".")[0] for name in self.language.prelude.values()}  # what the language's forms use
        return {"modules": modules, "names": names, "others": others, "owner": owner, "uses": uses, "inside": inside,
                "language": [names[name] for name in sorted(named) if name in names],
                "implicit": {root: [path for other in each for path in preludes[other]] for root, each in uses.items()},
                "generated": generated, "companions": companions,
                **{kind: {root: package[each] for root, package in packages.items()}
                   for kind, each in (("packages", "name"), ("prelude", "prelude"), ("native", "native"))},
                "diagnostics": [["", 0, 0, "E0004", message] for message in wrong] + bind_diags}

    def home(self, path: str):
        """The folder of the package that a module is in, by its path or its name."""
        [table] = yield [("table",)]
        return table["owner"].get(table["names"].get(path, path))

    def near(self, path: str, others: Iterable[str] = ()):
        """The table of the package that a module is in, with those of some other modules by name."""
        homes = {*(yield [("home", each) for each in (path, *others)])}
        return (yield [("table", *(() if homes & {None, self.package} else sorted(homes)))])[0]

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
        """The modules that a module imports. It can import those of its own package and of the
        packages that its package depends on, and has imported those of a prelude among them. `unknown` says what is
        wrong with an import of any other."""
        table = yield from self.near(path)
        [imports] = yield [("imports", path)]
        own, missing = table["owner"][path], []
        visible = [*table["implicit"][own], *table.get("companions", {}).get(path, ())]
        for name, line, column in imports:
            other, (home, why) = table["names"].get(name), table["others"].get(name, (None, ""))
            if other is not None and table["owner"][other] in (own, *table["uses"][own]):
                visible.append(other)
            else:
                missing.append([line, column, f"'{name}' isn't available for {why}" if home in (
                    own, *table["uses"][own]) else f"there's no module '{name}'"])
        return {"visible": [other for other in dict.fromkeys(visible) if other != path], "unknown": missing,
                "inside": table["inside"].get(path, [])}

    def healthy(self, path: str):
        [scope] = yield [("scope", path)]
        if scope["unknown"]:
            return False
        return all((yield [("parsed ok", other) for other in [path, *scope["visible"]]]))
