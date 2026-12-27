"""The build's queries for the program, on top of the ones in stages.py: which instances of generic
functions and classes it uses, its files in the target, its objects and its executable.

    used(path)                   the instances that a module's declarations use
    instances used()             every instance the program uses, by module
    instances of(path)           the instances of one module's generic functions, and `used instance` per entry
    instances(path)              the file of the instances of a module's generic functions
    text(path)                   a module's file in the target
    object(path)                 its object file                                    job: compile
    reachable()                  the modules of the build
    program()                    the executable                                     job: link
    build()                      the root: every diagnostic, and the executable

A generic function is checked once for all types, and then once more per instance: `check` with
the instance's types generates that instance's code. A generic class is the same, and each of its
members is a generic function with the class's type parameters before its own.
"""

import os
import re
from functools import partial

from . import jobs, parts, replaced, tools
from .build import joined
from .effect_queries import EffectQueries
from .embedded import Embedded
from .lexer import lex, location
from .loader import COMPILED
from .queries import Start, as_rules
from .run import describe
from .sections import after, order_section
from .sharing import reached, ways
from .stages import Stages
from .store import digest

LINE_MARKER = re.compile(r"\x00([LN])(\d+)\x00")


class Program(Embedded, EffectQueries, Stages):
    def rules(self) -> dict:
        return {**super().rules(), "tests": partial(parts.tests, self), "on": self.on_target,
                "emitted": partial(parts.emitted, self), COMPILED: self.compiled, **as_rules(
                    self.text, self.object, self.used, self.instances_used, self.instances_of, self.used_instance,
                    self.instances, self.instance_objects, self.forms, self.reachable, self.module_effects, self.keeps,
                    self.kept, self.effect_errors, self.effect_diagnostics, self.calls_of, self.reached, self.in_use,
                    self.check_uses, self.compiled_errors, self.program, self.build)}

    def on_target(self, target: str, query: str, *rest):
        if target not in self.others:
            self.others[target] = OnTarget(self, target).rules()
        return (yield from self.others[target][query](*rest))

    def used(self, path: str):
        """The instances of generic functions and classes that a module's declarations use, and the
        instances those use in turn: each as [module, label, n, types...]. A generic function with
        an error has no instances: its check for every type reports the error, once. With them,
        the entries of the virtual tables of all of those: each as the functions whose call can
        reach the entry, and the entry's function."""
        declarations = yield from self.compiled_here(path)
        made = yield [("check", path, label, n) for label, n, _ in declarations]
        wanted = (use for each in made if each for use in each.get("uses", ()))
        used = yield from self.all_used("check", wanted, set(), path, instances=True)
        made.extend(used.values())
        return [sorted(used), [entry[:2] for each in made if each for entry in each.get("entries", [])]]

    def instances_used(self):
        """Every instance the program uses, by the module that declares its generic function. A
        function that only the virtual table of a type names is one of them only if the program
        uses a function whose call can reach that entry of the table: see @synthesized(virtualTable)."""
        table, modules = yield [("table",), ("reachable",)]
        seeds = self.shown(table, modules)
        used = yield [("used", path) for path in seeds]
        found = {tuple(use) for uses, _ in used for use in uses}
        entries = [entry for _, each in used for entry in each]
        yield from self.all_used("check", (), found, instances=True, entries=entries)
        grouped: dict[str, list] = {}
        for module, *rest in sorted(found):
            grouped.setdefault(module, []).append(rest)
        return grouped

    def instances_of(self, path: str):
        """The instances of one module's generic functions. Modules with no generics return empty
        immediately without depending on `instances used`."""
        [has_gen] = yield [("has generics", path)]
        if not has_gen:
            return []
        module, used = yield [("module", path), ("instances used",)]
        return used.get(module, [])

    def used_instance(self, path: str, label: str, n: int, *types: str):
        """Whether one specific generic instance is live, giving per-entry early cutoff for vtables."""
        [mine] = yield [("instances of", path)]
        return [label, n, *types] in mine

    def instances(self, path: str):
        """The file of the instances of a module's generic functions. Each instance is generated
        once for the whole program."""
        module, mine = yield [("module", path), ("instances of", path)]
        made = yield [("check", path, *rest) for rest in mine]
        if not made or None in made:
            return None
        errors = [(label, n, *each) for (label, n, *_), one in zip(mine, made) for each in one["diagnostics"]]
        if any(code != "E0143" for _, _, _, code, _ in errors):  # `effect diagnostics` has what isn't about the target
            return None
        if errors:
            [parsed] = yield [("parse", path)]
            return {"label": f"{module} instances", "path": None,
                    "diagnostics": self.format_diags(path, parsed, errors)}
        made = yield from self.resolve_lines(path, [(rest[0], rest[1]) for rest in mine], made)
        text = yield from self.assembled(f"{module} instances", made, [(module, *rest) for rest in mine])
        if text is None:
            return None
        return (yield from self.generate(f"{module} instances", text, "instances", module))

    def generate(self, label: str, text: str, *path: str):
        """Writes a generated file in the target's output folder, unless this is only a check."""
        folder = joined(self.target_name, self.profile)
        made = yield from self.encoded(text)
        files = [f"{os.path.join(self.output, folder, *path)}{name}.{self.target.extension}" for name in made
                 if not self.check_only]
        for file, data in zip(files, made.values()):
            self.write(file, data)
            self.generated[file] = text
        return {"label": label, "path": files[0] if files else None, "files": files,
                "digest": digest(b"".join(made.values()))}

    def resolve_lines(self, path: str, decls: list[tuple[str, int]], made: list[dict]):
        """Resolves a declaration's own markers. `\x00N<tok>\x00` is the number of the line that the token is on.
        After `\x00L<tok>\x00` each line of code gets the target's directive for that line, up to the next
        such marker, since the target's compiler counts on by itself. What has no marker, such as a function's head
        with the target's own first steps, and what comes behind a blank line isn't the program's: it is on the first
        line of a file `runtime`. So a debugger that enters a function stops at its first statement."""
        if not any(LINE_MARKER.search(each["definition"]) for each in made):
            return made
        [parsed] = yield [("parse", path)]
        place = self.places(path, parsed)
        rel = re.sub(r"[\r\n]", "", self.display(path).replace(os.sep, "/").replace("\\", "\\\\").replace('"', '\\"'))
        tpl = self.target.line_template.replace("{file}", rel)
        runtime = self.emit_lines and self.target.line_template.replace("{file}", "runtime").replace("{line}", "1")
        resolved = []
        for key, each in zip(decls, made):
            lines, directive = [], runtime
            for text in each["definition"].split("\n"):
                if (found := LINE_MARKER.search(text)) and found[1] == "L":
                    directive = tpl.replace("{line}", str(place(*key, int(found[2]))[0]))
                else:
                    lines += [directive] * bool(directive and text.strip()) + [
                        LINE_MARKER.sub(lambda m: str(place(*key, int(m[2]))[0]), text)]
                    directive = directive if text.strip() else runtime
            resolved.append({**each, "definition": "\n".join(lines)})
        return resolved

    def starts(self, path: str) -> list[int]:
        """Where each token of a file starts."""
        return lex(self.read(path), self.language.symbols).starts

    def places(self, path: str, parsed: dict):
        """The function that gives the line and column of a declaration's token. A type's declaration numbers
        its tokens without its members, and its table maps them back."""
        source, starts = self.read(path), self.starts(path)
        found = {(each["label"], each["n"]): (each["first"], each["tokens"]) for each in parsed["declarations"]}

        def place(label: str, n: int, token: int) -> tuple[int, int]:
            first, table = found.get((label, n), (0, None))
            index = first + (table[token] if table and token < len(table) else token)
            return location(source, starts[min(index, len(starts) - 1)])
        return place

    def format_diags(self, path: str, parsed: dict, items: list[tuple], default: str = "") -> list[list]:
        place = self.places(path, parsed)
        return [[self.display(path), *place(label, n, token), code or default, message]
                for label, n, token, code, message in items if code or default]

    def render_module(self, module: str, made: list[dict], forward: list[dict], absent: list[dict] = ()) -> str:
        forward.sort(key=lambda each: each.get("inline", False))
        both = [*made, *forward]
        sections = {name: order_section([
            *(item for each in both for item in each["needs"].get(name, [])),
            *([[*each["layout"], each["sections"][name]] if each.get("layout") else each["sections"][name]
               for each in forward if name in each["sections"]]),
            *(each[name] for each in absent if name in each)])
            for name in self.target.sections}
        headers = sorted({header for each in both for header in each["includes"]})
        definitions = [each["definition"] for each in made if each["definition"]]
        return self.target.module(module, headers, sections, definitions)

    def bundled(self, module: str, made: list[dict], seen: set[tuple]):
        """Assembles a self-contained output for a non-linked target, bundling transitively used
        external declarations and generic instances before the module's own definitions. An error in another
        package is reported where this one calls what has it."""
        [table] = yield [("table",)]
        own = table["owner"][table["names"][module]]
        diags, deferred = [], []
        entries = [entry for each in made for entry in each.get("entries", ())]
        extra = yield from self.all_used("check", (use for each in made for use in each["uses"]), {*seen},
                                         entries=entries)
        callers = ways((tuple(use), key) for key, one in [*zip(map(tuple, seen), made), *extra.items()] if one
                       for use in one.get("uses", ()))
        bare = {key[:3]: None for key, one in extra.items() if one is None and len(key) > 3}  # generic, with an error
        answers = yield [(*self.on, "check", table["names"][name], *rest) for name, *rest in bare]
        extra.update((key, one) for key, one in zip(bare, answers) if one and one["diagnostics"])
        for key, each in extra.items():
            if each and each["diagnostics"]:
                path, errors = table["names"][key[0]], [(*key[1:3], *one) for one in each["diagnostics"]]
                [parsed] = yield [("parse", path)]
                user = None if table["owner"][path] == own else next((
                    (caller, called) for called in reached([key], callers) for caller in callers(called)
                    if table["owner"][table["names"][caller[0]]] == own), None)
                if user is not None:
                    errors = [(code.strip(), f"{text} ({said}:{line})") for said, line, _, code, text in
                              self.format_diags(path, parsed, errors, " ")]
                    path = table["names"][user[0][0]]
                    place = yield from self.call_in(path, *user[0][1:3], user[1])
                    [parsed], errors = (yield [("parse", path)]), [(*place, *one) for one in errors]
                diags += self.format_diags(path, parsed, errors)
                deferred += self.format_diags(path, parsed, errors, "E0102")
        if diags or deferred or None in extra.values():
            return None, diags, deferred
        placed = after([*extra], lambda one: [use for each in extra[one]["uses"] if (use := tuple(each)) in extra])
        by_path: dict[str, list[tuple]] = {}
        for one in placed:
            by_path.setdefault(table["names"][one[0]], []).append(one)
        for p_path, ones in by_path.items():
            items = yield from self.resolve_lines(p_path, [one[1:3] for one in ones], [extra[one] for one in ones])
            extra.update(zip(ones, items))
        all_made = [*(extra[one] for one in placed), *made]
        text = self.render_module(module, all_made, [each["forward"] for each in all_made])
        return (yield from replaced.answered(text)), [], []

    def instance_objects(self, path: str):
        return (yield from self.compile(("instances", path), os.path.join("objects", "instances")))

    def assembled(self, module: str, made: list[dict], own: list[tuple]):
        """One file in the target, from the checks of the declarations in it: the headers, the
        forward declarations of the file's own declarations and of the ones they use, what the
        definitions need in the file's sections, once each, and then the definitions."""
        [table] = yield [("table",)]
        forward = list((yield [("forward", table["names"][own[0][0]], *rest) for _, *rest in own]))
        entries = [entry for each in made for entry in each.get("entries", ())]
        live = (yield [("used instance", table["names"][m], *args) for _, (m, *args), _ in entries]) if entries else ()
        # A virtual table has either the function or the entry's own lines.
        wanted = [use for each in made for use in each["uses"]]
        wanted.extend(fn for (_, fn, _), kept in zip(entries, live) if kept)
        absent = [lines for (_, _, lines), kept in zip(entries, live) if not kept]
        forward += (yield from self.all_used("forward", wanted, set(own))).values()
        if None in forward:
            return None
        return (yield from replaced.answered(self.render_module(module, made, forward, absent)))

    def text(self, path: str):
        """One module's file in the target: its headers, the forward declarations it needs, then
        its definitions in source order. It is assembled from the checks, so it costs no checking."""
        declarations = yield from self.compiled_here(path)
        module, errors = yield [("module", path), ("diagnostics", path)]
        if module is None or not declarations or errors:
            return None
        made = yield [("check", path, label, n) for label, n, _ in declarations]
        # An error in another module's signature has no code here, since that module reports it.
        if None in made:
            return None
        if any(each["diagnostics"] for each in made):
            return None if self.compiles else {
                "label": module, "path": None, "diagnostics": [],
                "deferred": self.format_diags(path, (yield [("parse", path)])[0], [
                    (lbl, n, *d) for (lbl, n, _), each in zip(declarations, made) for d in each["diagnostics"]],
                    "E0102")}
        if not any(each["definition"] for each in made):  # nothing to write: imports and generic functions only
            return None
        made = yield from self.resolve_lines(path, [(lbl, n) for lbl, n, _ in declarations], made)
        own_keys = [(module, label, n) for label, n, _ in declarations]
        if not self.compiles:
            text, diags, deferred = yield from self.bundled(module, made, own_keys)
            if diags or deferred:
                return {"label": module, "path": None, "diagnostics": diags, "deferred": deferred}
        else:
            made = yield from self.embedded(module, path, [(lbl, n) for lbl, n, _ in declarations], made)
            text = yield from self.assembled(module, made, own_keys)
        if text is None:
            return None
        try:
            return (yield from self.generate(module, text, module))
        except tools.Refused as err:
            told = yield from self.unsupported(path, declarations, err)
            return {"label": module, "path": None, "diagnostics": told}

    def object(self, path: str):
        return (yield from self.compile(("text", path), "objects"))

    def shown(self, table: dict, modules: list[str]) -> list[str]:
        """The modules with errors of their own. A shader has only what it uses of another package, and an error there
        is one of the call."""
        return [path for path in modules if self.compiles or table["owner"][path] == self.package]

    def forms(self, path: str):
        """The classes that the language's forms are made of, for the forms that a module has."""
        [parsed] = yield [("parse", path)]
        return sorted({name for each in (parsed or {}).get("declarations", ())
                       for name in each["mentions"].get("Prelude", ())})

    def reachable(self):
        """The modules of a build: the package's own, and in their turn the ones that they import or that the
        language's forms in them need. Any other module of another package is never read. The work on a module starts
        when it is found, so no module waits until the last one is."""
        [table] = yield [("table",)]
        own = [path for path, root in table["owner"].items() if root == self.package]
        found, wanted = [], own
        while wanted:
            found += wanted
            if self.check_only:
                yield Start(("diagnostics", path) for path in self.shown(table, wanted))
            elif self.compiles:
                kind = "object" if self.links else "text"
                yield Start(query for path in wanted for query in (("diagnostics", path), (kind, path)))
            else:
                yield Start(query for path in self.shown(table, wanted)
                            for query in (("diagnostics", path), ("text", path)))
            answers = yield [*(("scope", path) for path in wanted), *(("forms", path) for path in wanted)]
            needed = [table["language"].get(name) for names in answers[len(wanted):] for name in names]
            wanted = [other for other in dict.fromkeys(
                [*(other for scope in answers[:len(wanted)] for other in scope["visible"]), *needed])
                if other and other not in found]
        return found

    def unread(self, paths: list[str], read: list[bool], scopes: list[dict]):
        """What keeps modules from being checked at all: an error of the parser, and an import of what isn't there."""
        bad = [path for path, ok in zip(paths, read) if not ok]
        out = [d for each in (yield [("diagnostics", path) for path in bad]) for d in each] if bad else []
        return out + [[self.display(path), line, column, "E0112", text] for path, ok, scope in zip(paths, read, scopes)
                      if ok for line, column, text in scope["unknown"]]

    def program(self):
        packages = yield [("package", root) for root in self.roots]
        table, modules = yield [("table",), ("reachable",)]
        others = {*modules} - {*(own := self.shown(table, modules))}
        others = [path for path in modules if path in others]
        writes = self.compiles and not self.check_only
        written = own if writes else [path for path in modules if table["owner"][path] == self.package]
        kinds = ("object", "instance objects") if self.links else (
            "text", "instances") if writes else () if self.compiles else ("text",)
        # Diagnostics and objects are asked for together, so a module compiles once its own checks
        # are done rather than once every module's are.
        groups = [("diagnostics", own), *((kind, written) for kind in kinds), ("declarations", own),
                  ("parsed ok", others), ("scope", others)]
        whole = [("effect diagnostics",), *([("compiled errors",)] if writes or self.check_only else [])]
        answers = iter((yield [*((kind, path) for kind, paths in groups for path in paths), *whole,
                               *([("compiler",)] if self.links else [])]))
        found = {kind: [next(answers) for _ in paths] for kind, paths in groups}
        files = [file for kind in kinds for file in found[kind] if file]
        told = [each for _ in whole for each in next(answers)]
        told += [each for file in files for each in file.get("diagnostics", ())]
        told += yield from self.unread(others, found["parsed ok"], found["scope"])
        entries = [self.display(path) for path, declarations in zip(own, found["declarations"])
                   if any(entry for _, _, entry in declarations)]
        library = self.links and self.target.flags_of("name", self.profile)
        if len(entries) > 1 and (writes or self.check_only and self.probe):
            many = f"a program has one {self.entry}, and this one has {len(entries)}: {', '.join(entries)}"
            told = (told if self.check_only else []) + [["", 0, 0, "E0113", many]]
        elif library and entries:
            told.append(["", 0, 0, "E0113", f"a library has no {self.entry}, and {entries[0]} has one"])
        wrong = any(found["diagnostics"])
        if not told and not wrong:
            told = [each for file in files for each in file.get("deferred", ())]
        result = {"executable": None, "outputs": [], "diagnostics": told}
        if told or wrong or any(package["diagnostics"] for package in [table, *packages]):
            return result
        if not self.links:
            return {**result, "outputs": [path for file in files for path in file.get("files", ())]}
        if cross := next((file["cross"] for file in files if "cross" in file), ""):
            return {**result, "outputs": [file["path"] for file in files if file.get("path")], "why": cross}
        if not entries and not library:
            name = packages[-1]["name"]
            return {**result, "why": f"{name} has no {self.entry}, so there's no program: all of its code compiles"}
        if library:
            files += yield [("runtime object",)]
        made, beside = yield from self.link(packages[-1]["name"], files, next(answers))
        if library:
            return {**result, "outputs": [made, *(yield [("header",)]), *beside]}
        return {**result, "executable": made, "outputs": beside}

    def build(self):
        packages = yield [("package", root) for root in self.roots]
        # The toolchain is asked for here, where nothing waits on it, so its probe starts at once.
        top = [("table",), ("reachable",), *([("toolchain",)] if self.links else [])]
        table, modules, *_ = yield top
        active = self.shown(table, modules)
        answers = yield [*(("diagnostics", path) for path in active), ("program",)]
        found = [diagnostic for package in packages for diagnostic in package["diagnostics"]] + table["diagnostics"]
        found += [diagnostic for each in answers[:-1] for diagnostic in each] + answers[-1]["diagnostics"]
        found = list(dict.fromkeys(tuple(d) for d in found))
        found.sort(key=lambda diagnostic: (diagnostic[0], diagnostic[1], diagnostic[2], diagnostic[3]))
        return {"diagnostics": [describe(*diagnostic) for diagnostic in found],
                "executable": answers[-1]["executable"], "outputs": answers[-1].get("outputs", []),
                "why": answers[-1].get("why", "")}


class OnTarget(Program):
    """A build as another target sees it, for the two queries that are asked through `on`: `check` and `compiled`. It
    has a language, a target and a base of its own, and shares with the build what else those two read."""

    def __init__(self, build: Program, target: str):
        self.on, self.base = ("on", target), {**build.base, "target": target}
        self.language, self.target = jobs.language(self.base), jobs.target_of(self.base)
        self.package, self.roots, self.profile, self.near = build.package, build.roots, build.profile, build.near
        self.store, self.engine, self.identity, self.trees = build.store, build.engine, build.identity, build.trees
        self.loaded, self.digests, self.outputs, self.reads = build.loaded, build.digests, build.outputs, 0

    def emits(self) -> tuple[bool, str]:
        return False, super().emits()[1]
