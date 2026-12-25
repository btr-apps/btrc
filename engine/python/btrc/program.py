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

from . import effect_graph, expansion
from .build import joined
from .embedded import Embedded
from .lexer import lex, location
from .loader import COMPILED
from .queries import Start
from .run import BuildError, describe
from .stages import Stages
from .store import digest

LINE_MARKER = re.compile(r"\x00([LN])(\d+)\x00")
QUESTION = re.compile("\1([^\1]*)\1")  # Control.stays writes one


def after(keys, needs) -> list:
    """The keys, each after what `needs` gives for it, and each once. In a cycle the first one comes last."""
    seen, out = set(), []

    def visit(key) -> None:
        if key not in seen:
            seen.add(key)
            for each in needs(key):
                visit(each)
            out.append(key)

    for key in keys:
        visit(key)
    return out


def order_section(items: list) -> list[str]:
    """Deduplicates section entries and orders keyed items topologically after their dependencies."""
    needs, by_key = {}, {}
    for raw in items:
        item_key, deps, text = raw if isinstance(raw, list) else ("", (), raw)
        if text not in needs:
            needs[text] = deps
            if item_key:
                by_key.setdefault(item_key, []).append(text)
    return after(needs, lambda text: [each for dep in needs[text] for each in by_key.get(dep, ())])


class Program(Embedded, Stages):
    def rules(self) -> dict:
        return {**super().rules(), "text": self.text, "object": self.object, "used": self.used,
                "instances used": self.instances_used, "instances of": self.instances_of,
                "used instance": self.used_instance, "instances": self.instances,
                "instance objects": self.instance_objects, "reachable": self.reachable,
                "module effects": self.module_effects, "keeps": self.keeps, "kept": self.kept,
                "effect errors": self.effect_errors,
                "effect diagnostics": self.effect_diagnostics,
                "on": self.on_target, COMPILED: self.compiled, "reached": self.reached, "in use": self.in_use,
                "compiled errors": self.compiled_errors,
                "program": self.program, "build": self.build}

    def used(self, path: str):
        """The instances of generic functions and classes that a module's declarations use, and the
        instances those use in turn: each as [module, label, n, types...]. A generic function with
        an error has no instances: its check for every type reports the error, once. With them,
        the entries of the virtual tables of all of those: each as the functions whose call can
        reach the entry, and the entry's function."""
        declarations = yield from self.compiled_here(path)
        found: set[tuple] = set()
        made = yield [("check", path, label, n) for label, n, _ in declarations]
        made += yield from self.closure(made, found)
        return [sorted(found), [entry[:2] for each in made if each for entry in each.get("entries", [])]]

    def closure(self, made: list, found: set[tuple]):
        """Adds the instances that some checked declarations use to `found`, and the ones that those
        use in turn. Returns the checks of the instances it added."""
        [table], added = (yield [("table",)]), []
        while True:
            wanted = sorted({tuple(use) for each in made if each for use in each.get("uses", [])
                             if len(use) > 3} - found)
            if not wanted:
                return added
            found |= set(wanted)
            once = yield [("check", table["names"][other], label, n) for other, label, n, *_ in wanted]
            made = yield [("check", table["names"][other], *rest) for (other, *rest), all_types
                          in zip(wanted, once) if all_types and not all_types["diagnostics"]]
            added += made

    def instances_used(self):
        """Every instance the program uses, by the module that declares its generic function. A
        function that only the virtual table of a type names is one of them only if the program
        uses a function whose call can reach that entry of the table: see @synthesized(virtualTable)."""
        table, modules = yield [("table",), ("reachable",)]
        seeds = modules if self.compiles else [p for p in modules if not table["prelude"][table["owner"][p]]]
        used = yield [("used", path) for path in seeds]
        found = {tuple(use) for uses, _ in used for use in uses}
        entries, made = [entry for _, entries in used for entry in entries], [None]
        while made:  # an entry's function can use a type whose table has entries of its own
            wanted = [function for calls, function, *_ in entries if any(tuple(call) in found for call in calls)]
            made = yield from self.closure([{"uses": wanted}], found)
            entries += [entry for each in made if each for entry in each.get("entries", [])]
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
        once = yield [("check", path, label, n) for label, n, *_ in mine]
        if not mine or any(each is None or each["diagnostics"] for each in once):
            return None  # a generic function with an error has no instances
        made = yield [("check", path, *rest) for rest in mine]
        if None in made:
            return None
        target_errs = []
        for (label, n, *types), each in zip(mine, made):
            # The check for every type finds every error except target-unsupported concrete instances (E0143).
            if each["diagnostics"]:
                if all(d[1] == "E0143" for d in each["diagnostics"]):
                    target_errs += [(label, n, *d) for d in each["diagnostics"]]
                    continue
                raise BuildError("E0900", f"{module}.{label}<{', '.join(types)}> has an error that its check for "
                                          f"every type didn't find: {each['diagnostics'][0][2]}")
        if target_errs:
            [parsed] = yield [("parse", path)]
            return {"label": f"{module} instances", "path": None,
                    "diagnostics": self.format_diags(path, parsed, target_errs)}
        made = yield from self.resolve_lines(path, [(rest[0], rest[1]) for rest in mine], made)
        text = yield from self.assembled(f"{module} instances", made, [(module, *rest) for rest in mine])
        if text is None:
            return None
        return self.generate(f"{module} instances", text, "instances", module)

    def generate(self, label: str, text: str, *path: str) -> dict:
        """Writes a generated file in the target's output folder."""
        folder = joined(self.target_name, self.profile)
        made = self.encoded(text)
        files = [f"{os.path.join(self.output, folder, *path)}{name}.{self.target.extension}" for name in made]
        for file, data in zip(files, made.values()):
            self.write(file, data)
            self.generated[file] = text
        return {"label": label, "path": files[0] if files else None, "files": files,
                "digest": digest(b"".join(made.values()))}

    def resolve_lines(self, path: str, decls: list[tuple[str, int]], made: list[dict]):
        """Resolves a declaration's own markers. `\x00N<tok>\x00` is the number of the line that the token is on.
        After `\x00L<tok>\x00` each line of code gets the target's directive for that line, up to the next
        such marker, since the target's compiler counts on by itself."""
        if not any(LINE_MARKER.search(each["definition"]) for each in made):
            return made
        [parsed] = yield [("parse", path)]
        source = self.read(path)
        starts = lex(source, self.language.symbols).starts
        dmap = {(d["label"], d["n"]): (d["first"], d["tokens"]) for d in parsed["declarations"]}
        rel = self.display(path).replace(os.sep, "/").replace("\\", "\\\\").replace('"', '\\"')
        tpl = self.target.line_template.replace("{file}", rel)
        resolved = []
        for key, each in zip(decls, made):
            first, table = dmap.get(key, (0, None))

            def line(m: re.Match) -> str:
                tok = int(m[2])
                index = first + (table[tok] if table and tok < len(table) else tok)
                return str(location(source, starts[min(index, len(starts) - 1)])[0])

            lines, directive = [], ""
            for text in each["definition"].split("\n"):
                if (found := LINE_MARKER.search(text)) and found[1] == "L":
                    directive = tpl.replace("{line}", line(found))
                else:
                    lines += [directive] * bool(directive and text.strip()) + [LINE_MARKER.sub(line, text)]
            resolved.append({**each, "definition": "\n".join(lines)})
        return resolved

    def format_diags(self, path: str, parsed: dict, items: list[tuple], default: str = "") -> list[list]:
        source = self.read(path)
        starts = lex(source, self.language.symbols).starts
        dmap = {(d["label"], d["n"]): (d["first"], d["tokens"]) for d in parsed["declarations"]}
        return [[self.display(path), *location(source, starts[(p := dmap.get((lbl, n), (0, None)))[0]
                 + (p[1][tok] if p[1] else tok)]), code or default, msg]
                for lbl, n, tok, code, msg in items if code or default]

    def answered(self, text: str):
        """A file's text with the answers to its questions: effect_graph.keeps."""
        asked = sorted({*QUESTION.findall(text)})
        found = dict(zip(asked, (yield [("keeps", each) for each in asked]) if asked else ()))
        return QUESTION.sub(lambda each: str(int(found[each[1]])), text)

    def keeps(self, asked: str):
        [found] = yield [("kept",)]
        return asked in found

    def kept(self):
        """The questions of the whole program to which the answer is yes."""
        [modules] = yield [("reachable",)]
        effects = yield [("module effects", path) for path in modules]
        made = [(path, each) for path, each in zip(modules, effects) if each]
        return effect_graph.keeps([(path, each["module"], each) for path, each in made if each["module"]],
                                  {text for _, each in made for text in each.get("asks", ())})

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
        external declarations and generic instances before the module's own definitions."""
        [table] = yield [("table",)]
        extra, order, visited = {}, [], set(seen)
        wanted = {tuple(use) for each in made for use in each["uses"]} - visited
        while wanted:
            batch = sorted(wanted)
            visited |= wanted
            checks = yield [(*self.on, "check", table["names"][other], *rest) for other, *rest in batch]
            diags, deferred, had_err, nxt = [], [], False, set()
            for (other, *rest), each in zip(batch, checks):
                if each is None:
                    return None, [], []
                if each["diagnostics"]:
                    had_err, p = True, table["names"][other]
                    [parsed] = yield [("parse", p)]
                    raw_d = [(rest[0], rest[1], *d) for d in each["diagnostics"]]
                    diags += self.format_diags(p, parsed, raw_d)
                    deferred += self.format_diags(p, parsed, raw_d, "E0102")
                    continue
                extra[(other, *rest)] = each
                order.append((other, *rest))
                nxt |= {tuple(use) for use in each["uses"]} - visited
            if had_err:
                return None, diags, deferred
            wanted = nxt
        placed = after(order, lambda one: [use for each in extra[one]["uses"] if (use := tuple(each)) in extra])
        by_path: dict[str, list[tuple]] = {}
        for one in placed:
            by_path.setdefault(table["names"][one[0]], []).append(one)
        for p_path, ones in by_path.items():
            items = yield from self.resolve_lines(p_path, [one[1:3] for one in ones], [extra[one] for one in ones])
            extra.update(zip(ones, items))
        all_made = [*(extra[one] for one in placed), *made]
        text = self.render_module(module, all_made, [each["forward"] for each in all_made])
        return (yield from self.answered(text)), [], []

    def instance_objects(self, path: str):
        return (yield from self.compile(("instances", path), os.path.join("objects", "instances")))

    def assembled(self, module: str, made: list[dict], own: list[tuple]):
        """One file in the target, from the checks of the declarations in it: the headers, the
        forward declarations of the file's own declarations and of the ones they use, what the
        definitions need in the file's sections, once each, and then the definitions."""
        [table] = yield [("table",)]
        forward = list((yield [("forward", table["names"][own[0][0]], *rest) for _, *rest in own]))
        seen, absent = set(own), []
        wanted = {tuple(use) for each in made for use in each["uses"]} - seen
        entries = [entry for each in made for entry in each.get("entries", [])]
        if entries:  # a function of a virtual table that the program doesn't use has the entry's lines instead
            live = yield [("used instance", table["names"][entry[1][0]], *entry[1][1:]) for entry in entries]
            unused = [entry for entry, kept in zip(entries, live) if not kept]
            wanted |= {tuple(entry[1]) for entry, kept in zip(entries, live) if kept} - seen
            absent = [lines for _, _, lines in unused]
        while wanted:  # the forward declarations of what the file uses, and what those need in turn
            seen |= wanted
            answers = yield [("forward", table["names"][other], *rest) for other, *rest in sorted(wanted)]
            if None in answers:
                return None
            forward += answers
            wanted = {tuple(use) for each in answers for use in each["uses"]} - seen
        return (yield from self.answered(self.render_module(module, made, forward, absent)))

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
            return self.generate(module, text, module)
        except expansion.Unsupported as err:
            told = yield from self.unsupported(path, declarations, err)
            return {"label": module, "path": None, "diagnostics": told}

    def object(self, path: str):
        return (yield from self.compile(("text", path), "objects"))

    def reachable(self):
        """The modules of a build: the package's own, those that the language names, and the ones that they import in
        their turn. A module of another package that nothing imports is never read. The work on a module
        starts when it is found, so no module waits until the last one is."""
        [table] = yield [("table",)]
        root_idx = len(table["uses"]) - 1
        own = [path for path, index in table["owner"].items() if index == root_idx]
        found, wanted = [], list(dict.fromkeys([*own, *table["language"]]))
        while wanted:
            found += wanted
            if self.check_only:
                yield Start(("diagnostics", path) for path in wanted
                            if self.compiles or not table["prelude"][table["owner"][path]])
            elif self.compiles:
                yield Start(query for path in wanted for query in (("diagnostics", path), ("object", path)))
            else:
                yield Start(query for path in wanted if not table["prelude"][table["owner"][path]]
                            for query in ((("diagnostics", path), ("text", path))
                                          if table["owner"][path] == root_idx else (("diagnostics", path),)))
            scopes = yield [("scope", path) for path in wanted]
            wanted = [other for other in dict.fromkeys(other for scope in scopes for other in scope["visible"])
                      if other not in found]
        return found

    def module_effects(self, path: str):
        """Effect summary for checked declarations and concrete generic instances in one module."""
        decls = yield from self.compiled_here(path)
        module, insts = yield [("module", path), ("instances of", path)]
        if module is None or not (decls or insts):
            return {"module": module, "has_forbids": False, "items": []}
        checks = [*(("check", path, label, n) for label, n, _ in decls),
                  *(("check", path, *rest) for rest in insts)]
        made = yield checks
        items = [[label, n, [], eff] for (label, n, _), each in zip(decls, made[:len(decls)])
                 if each and not each["diagnostics"] and (eff := each.get("effects"))]
        items += [[rest[0], rest[1], list(rest[2:]), each.get("effects", {})]
                  for rest, each in zip(insts, made[len(decls):]) if each and not each["diagnostics"]]
        return {"module": module, "asks": sorted({text for each in made if each for text in each.get("asks", ())}),
                "has_forbids": any(info.get("forbids") or info.get("inner") for *_, info in items), "items": items}

    def effect_diagnostics(self):
        """Cross-module transitive effect violations (`E0136`). Zero cost when no declaration uses @forbids."""
        table, modules = yield [("table",), ("reachable",)]
        active = modules if self.compiles else [p for p in modules if not table["prelude"][table["owner"][p]]]
        parsed_all = yield [("parse", path) for path in active]
        if not any(p and p.get("has_forbids") for p in parsed_all):
            return []
        [errors] = yield [("effect errors", *active)]
        return [d for p, parsed in zip(active, parsed_all) if p in errors
                for d in self.format_diags(p, parsed, errors[p])]

    def effect_errors(self, *active: str):
        """The restrictions that the files' code breaks, by file, each with its place in the declaration.
        They are looked for again only if what a declaration does has changed, and not after every edit."""
        mods = yield [("module effects", path) for path in active]
        if not any(m and m["has_forbids"] for m in mods):
            return {}
        [table] = yield [("table",)]
        entries = [(p, m["module"], m) for p, m in zip(active, mods) if m and m["module"]]
        if not self.compiles:
            seen_m = {m for _, m, _ in entries}

            def callee_mods(info: dict) -> list[str]:
                return [c[0] for *_, d in info["items"] for calls in (
                    d.get("calls", ()), *(each.get("calls", ()) for *_, each in d.get("nodes", ())),
                    *(each[1] for each in d.get("inner", ())), *d.get("under", ())) for c in calls
                        if c[0] not in seen_m and c[0] in table["names"]]

            q_mods = [m for _, _, info in entries for m in callee_mods(info)]
            while q_mods:
                batch = sorted(set(q_mods) - seen_m)
                seen_m |= set(batch)
                extra = yield [("module effects", table["names"][m]) for m in batch]
                q_mods = []
                for m_name, m_info in zip(batch, extra):
                    if m_info and m_info["module"]:
                        entries.append((table["names"][m_name], m_info["module"], m_info))
                        q_mods += callee_mods(m_info)
        by_p: dict[str, list] = {}
        for p, *rest in effect_graph.verify(entries, self.language.error_effect, self.language.box_effects):
            by_p.setdefault(p, []).append(rest)
        return by_p

    def prelude_diags(self, pre_mods: list[str], pre_ok: list[bool], pre_sc: list[dict]):
        bad = [p for p, ok in zip(pre_mods, pre_ok) if not ok]
        out = [d for each in (yield [("diagnostics", p) for p in bad]) for d in each] if bad else []
        return out + [[self.display(p), ln, col, "E0112", f"there's no module '{nm}'"]
                      for p, ok, sc in zip(pre_mods, pre_ok, pre_sc) if ok for ln, col, nm in sc["unknown"]]

    def entry_error(self, entries: list[str]) -> list:
        return ["", 0, 0, "E0113",
                f"a program has one {self.entry}, and this one has {len(entries)}: {', '.join(entries)}"]

    def program(self):
        packages = yield [("package", root) for root in self.roots]
        table, modules = yield [("table",), ("reachable",)]
        non_pre = modules if self.compiles else [p for p in modules if not table["prelude"][table["owner"][p]]]
        pre_mods = [] if self.compiles else [p for p in modules if table["prelude"][table["owner"][p]]]
        if self.check_only:
            n, np = len(non_pre), len(pre_mods)
            answers = yield [*(("diagnostics", p) for p in non_pre), *(("declarations", p) for p in non_pre),
                             *(("parsed ok", p) for p in pre_mods), *(("scope", p) for p in pre_mods),
                             ("compiled errors",), ("effect diagnostics",)]
            listed, pre_ok = answers[n:2 * n], answers[2 * n:2 * n + np]
            pre_diags = answers[-2] + (yield from self.prelude_diags(pre_mods, pre_ok, answers[2 * n + np:-2]))
            entries = [self.display(p) for p, decls in zip(non_pre, listed) if any(e for _, _, e in decls)]
            again = [self.entry_error(entries)] if len(entries) > 1 and self.probe else []
            extra = list(answers[-1]) + pre_diags + again
            return {"executable": None, "outputs": [], "diagnostics": extra}
        if not self.compiles:
            root_mods = [p for p in modules if table["owner"][p] == len(table["uses"]) - 1]
            answers = yield [*(("diagnostics", path) for path in non_pre), *(("text", path) for path in root_mods),
                             *(("parsed ok", path) for path in pre_mods), *(("scope", path) for path in pre_mods),
                             ("effect diagnostics",)]
            n, nr, np = len(non_pre), len(root_mods), len(pre_mods)
            diagnostics, texts = answers[:n], answers[n:n + nr]
            pre_diags = yield from self.prelude_diags(pre_mods, answers[n + nr:n + nr + np], answers[n + nr + np:-1])
            extra_diags = answers[-1] + [d for e in texts if e for d in e.get("diagnostics", ())] + pre_diags
            if not any(diagnostics) and not extra_diags:
                extra_diags += [d for each in texts if each for d in each.get("deferred", ())]
            if any(diagnostics) or extra_diags or any(package["diagnostics"] for package in [table, *packages]):
                return {"executable": None, "outputs": [], "diagnostics": extra_diags}
            return {"executable": None, "outputs": [file for f in texts if f for file in f.get("files", ())],
                    "diagnostics": []}
        # Diagnostics and objects are asked for together, so a module compiles once its own checks
        # are done rather than once every module's are.
        answers = yield [*(("diagnostics", path) for path in modules), *(("object", path) for path in modules),
                         *(("instance objects", path) for path in modules),
                         *(("declarations", path) for path in modules),
                         ("compiled errors",), ("effect diagnostics",), ("compiler",)]
        diagnostics, objects = answers[:len(modules)], answers[len(modules):3 * len(modules)]
        listed, compiler = answers[3 * len(modules):-3], answers[-1]
        extra_diags = answers[-3] + answers[-2] + [d for each in objects if each for d in each.get("diagnostics", ())]
        entries = [self.display(path) for path, declarations in zip(modules, listed)
                   if any(entry for _, _, entry in declarations)]
        if len(entries) > 1:
            return {"executable": None, "outputs": [], "diagnostics": [self.entry_error(entries)]}
        cross = next((found["cross"] for found in objects if found and "cross" in found), "")
        library = self.target.flags_of("name", self.profile)
        if library and entries:
            extra_diags.append(["", 0, 0, "E0113", f"a library has no {self.entry}, and {entries[0]} has one"])
        if (not (entries or cross or library) or any(diagnostics) or extra_diags
                or any(package["diagnostics"] for package in [table, *packages])):
            return {"executable": None, "outputs": [], "diagnostics": extra_diags}
        if cross:
            return {"executable": None, "outputs": [f["path"] for f in objects if f and f.get("path")],
                    "diagnostics": [], "why": cross}
        if library:
            objects += yield [("runtime object",)]
        made, beside = yield from self.link(packages[-1]["name"], [f for f in objects if f], compiler)
        if library:
            return {"executable": None, "outputs": [made, *(yield [("header",)]), *beside], "diagnostics": []}
        return {"executable": made, "outputs": beside, "diagnostics": []}

    def build(self):
        packages = yield [("package", root) for root in self.roots]
        # The toolchain is asked for here, where nothing waits on it, so its probe starts at once.
        top = [("table",), ("reachable",), *([("toolchain",)] if self.compiles and not self.check_only else [])]
        table, modules, *_ = yield top
        active = modules if self.compiles else [p for p in modules if not table["prelude"][table["owner"][p]]]
        answers = yield [*(("diagnostics", path) for path in active), ("program",)]
        found = [diagnostic for package in packages for diagnostic in package["diagnostics"]] + table["diagnostics"]
        found += [diagnostic for each in answers[:-1] for diagnostic in each] + answers[-1]["diagnostics"]
        found = list(dict.fromkeys(tuple(d) for d in found))
        found.sort(key=lambda diagnostic: (diagnostic[0], diagnostic[1], diagnostic[2], diagnostic[3]))
        return {"diagnostics": [describe(*diagnostic) for diagnostic in found],
                "executable": answers[-1]["executable"], "outputs": answers[-1].get("outputs", []),
                "why": answers[-1].get("why", "")}
