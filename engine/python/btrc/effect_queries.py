"""The build's queries for what the declarations of the whole program do together.

    module effects(path)         what the checked declarations and instances of a module do
    effect errors(paths)         the restrictions that their code breaks
    effect diagnostics()         what is wrong only in the whole program, for each file
    calls of(path, label, n)     what each part of a declaration calls, with the tokens
    keeps(asked)                 whether some fields keep what they have while some calls run
"""

import re

from . import effect_graph
from .scheduler import Job
from .store import key


class EffectQueries:
    def keeps(self, asked: str):
        [found] = yield [("kept",)]
        return asked in found

    def kept(self):
        """The questions of the whole program to which the answer is yes."""
        [modules] = yield [("reachable",)]
        effects = yield [("module effects", path) for path in modules]
        made = [(path, each) for path, each in zip(modules, effects) if each]
        return effect_graph.keeps([(path, each["module"], each) for path, each in made if each["module"]],
                                  {text for _, each in made for text in each.get("asks", ())}, self.language)

    def module_effects(self, path: str):
        """Effect summary for checked declarations and concrete generic instances in one module."""
        decls = yield from self.compiled_here(path)
        module, insts = yield [("module", path), ("instances of", path)]
        if module is None or not (decls or insts):
            return {"module": module, "has_forbids": False, "items": []}
        checked = [*([label, n] for label, n, _ in decls), *insts]
        made = [*zip(checked, (yield [("check", path, *each) for each in checked]))]
        items = [[label, n, types, each.get("effects", {})] for (label, n, *types), each in made if each and (
            not each["diagnostics"]) and (types or each.get("effects"))]
        failed = [[*place, each["diagnostics"][0]] for place, each in made if each and len(place) > 2
                  and any(found[1] != "E0143" for found in each["diagnostics"])]
        app_files = [[label, n, each["app_files"]] for (label, n, *types), each in made
                     if each and not types and not each["diagnostics"] and each.get("app_files")]
        whole = {"forbids", "inner", "under", "kinds", "held", "needs"}  # what only the whole program can answer for
        return {"module": module, "asks": sorted({text for _, each in made if each for text in each.get("asks", ())}),
                "failed": failed, "app_files": app_files,
                "has_forbids": any(whole & {*info} for *_, info in items), "items": items}

    def effect_diagnostics(self):
        """What is wrong only in the whole program: a call that reaches what the caller forbids (`E0136`), an
        instance of a generic function that has an error for its types, and literal app-file names missing from
        btrc.toml (`E0144`)."""
        table, modules = yield [("table",), ("reachable",)]
        active = self.shown(table, modules)
        [errors, brought, *effects] = yield [("effect errors", *active), ("brought",),
                                             *(("module effects", path) for path in active)]
        made = [(path, each["module"], each) for path, each in zip(active, effects)]
        if errors and self.probe:  # what another target compiles has its errors where they are written, not here too
            [reached] = yield [("reached",)]
            keys = [key for key in reached if key[1:] in [each[:2] for each in errors.get(table["names"][key[0]], ())]]
            told = zip(keys, (yield from self.errors_in(table, keys)))
            there = {(table["names"][module], *rest) for (module, *rest), found in told if found}
            errors = {path: [each for each in found if (path, *each[:2]) not in there]
                      for path, found in errors.items()}
        failed = {(module, *place): (path, error) for path, module, each in made
                  for *place, error in each.get("failed", ())}
        users = effect_graph.users(made, failed) if failed else {}
        errors = {path: [*found] for path, found in errors.items()}
        for (module, label, n, *types), (own, (token, code, text)) in failed.items():
            path, place = own, [label, n, token]
            [parsed] = yield [("parse", own)]
            line = self.places(own, parsed)(label, n, token)[0]
            if user := users.get((module, label, n, *types)):
                (module, inside, number), wanted = user
                path, label, types = table["names"][module], wanted[1], wanted[3:]
                place = yield from self.call_in(path, inside, number, wanted)
            given = " and ".join(f"'{self.language.spell(each)}'" for each in types)
            errors.setdefault(path, []).append([
                *place, code,
                f"'{label.rstrip("#'$")}' can't be used with {given}: {text} ({self.display(own)}:{line})"])
        yield from self.check_app_files(made, brought, errors)
        parsed = yield [("parse", path) for path in errors]
        return [*brought["diagnostics"],
                *(each for path, one in zip(errors, parsed) for each in self.format_diags(path, one, errors[path]))]

    def check_app_files(self, made: list, brought: dict, errors: dict):
        """Validates literal app-file names against declared `[app]` and reachable `[package]` files (exact case)."""
        available, lower = set(brought["available"]), {name.lower(): name for name in brought["available"]}
        shown = ", ".join(brought["available"][:20]) + (
            f" and {len(available) - 20} more" if len(available) > 20 else "")
        for path, _, each in made:
            for label, n, calls in each.get("app_files", ()):
                if all(name in available for _, name in calls):
                    continue
                for fn_name, name, token in (yield from self.app_file_tokens(path, label, n)):
                    if name in available:
                        continue
                    if (matched := lower.get(name.lower())) is not None:
                        why = f"{fn_name} '{name}': letter case differs, the app brings '{matched}'"
                    elif shown:
                        why = f"{fn_name} '{name}': the app brings no such file. It has {shown}"
                    else:
                        why = (f"{fn_name} '{name}': the app brings no such file. "
                               "Declare it in `files` under [app] in btrc.toml")
                    errors.setdefault(path, []).append([label, n, token, "E0144", why])

    def app_file_tokens(self, path: str, label: str, n: int):
        """Re-checks one declaration with tokens enabled to locate a bad app-file literal."""
        rule, answer = self.check(path, label, n), None
        while True:
            try:
                asked = rule.send(answer)
            except StopIteration as done:
                return done.value.get("app_files", [])
            answer = yield Job("check", asked.label, asked.run, {**asked.input, "tokens": True},
                               key("app file tokens", asked.key)) if isinstance(asked, Job) else asked

    def call_in(self, path: str, inside: str, n: int, wanted: tuple):
        """Where a part of a declaration calls a function: with these types, or else with any."""
        label = re.split("['@$]", inside)[0]
        [calls] = yield [(*self.on, "calls of", path, label, n)]
        found = [row for part, row in calls if part == inside and (*row[:3],) == wanted[:3]]
        return [label, n, next((row[4] for row in found if effect_graph.plainly(row, 1) == wanted),
                               found[0][4] if found else 0)]

    def calls_of(self, path: str, label: str, n: int):
        """What each part of a declaration calls, with the tokens. A check leaves them out, so that what it says of
        effects stays the same when the declaration moves: this runs it again."""
        rule, answer = self.check(path, label, n), None
        while True:
            try:
                asked = rule.send(answer)
            except StopIteration as done:
                made = done.value["effects"]
                return [[part, row] for part, _, one in ((label, n, made), *made.get("nodes", ()))
                        for row in one.get("calls", ())]
            answer = yield Job("check", asked.label, asked.run, {**asked.input, "tokens": True},
                               key("calls of", asked.key)) if isinstance(asked, Job) else asked

    def effect_errors(self, *active: str):
        """The restrictions that the files' code breaks, by file, each with its place in the declaration.
        They are looked for again only if what a declaration does has changed, and not after every edit."""
        [table], made, wanted = (yield [("table",)]), {}, [*active]
        while wanted:  # a check looks at the packages that the language names only where something calls them
            made.update(zip(wanted, (yield [("module effects", path) for path in wanted])))
            if not any(each["has_forbids"] for each in made.values()):
                return {}
            names = {name for each in made.values() for name in effect_graph.called_modules(each)}
            wanted = sorted({table["names"][name] for name in names & {*table["names"]}} - {*made})
        entries = [(path, each["module"], each) for path, each in made.items() if each["module"]]
        own = {path for path in made if table["owner"][path] == self.package}
        by_p: dict[str, list] = {}
        for p, *rest in effect_graph.verify(entries, self.language, own):
            by_p.setdefault(p, []).append(rest)
        return by_p
