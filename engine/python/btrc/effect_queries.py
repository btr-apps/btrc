"""The build's queries for what the declarations of the whole program do together.

    module effects(path)         what the checked declarations and instances of a module do
    effect errors(paths)         the restrictions that their code breaks
    effect diagnostics()         what is wrong only in the whole program, for each file
    calls of(path, label, n)     what each part of a declaration calls, with the tokens
    keeps(asked)                 whether some fields keep what they have while some calls run
"""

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
        checks = [*(("check", path, label, n) for label, n, _ in decls),
                  *(("check", path, *rest) for rest in insts)]
        made = yield checks
        items = [[label, n, [], eff] for (label, n, _), each in zip(decls, made[:len(decls)])
                 if each and not each["diagnostics"] and (eff := each.get("effects"))]
        items += [[rest[0], rest[1], list(rest[2:]), each.get("effects", {})]
                  for rest, each in zip(insts, made[len(decls):]) if each and not each["diagnostics"]]
        return {"module": module, "asks": sorted({text for each in made if each for text in each.get("asks", ())}),
                "failed": [[*rest, each["diagnostics"][0]] for rest, each in zip(insts, made[len(decls):])
                           if each and any(found[1] != "E0143" for found in each["diagnostics"])],
                "has_forbids": any({"forbids", "inner", "under"} & {*info} for *_, info in items), "items": items}

    def effect_diagnostics(self):
        """What is wrong only in the whole program: a call that reaches what the caller forbids (`E0136`), and an
        instance of a generic function that has an error for its types, which the check for every type can't find."""
        table, modules = yield [("table",), ("reachable",)]
        active = modules if self.compiles else [p for p in modules if not table["prelude"][table["owner"][p]]]
        [errors, *effects] = yield [("effect errors", *active), *(("module effects", path) for path in active)]
        made = [(path, each["module"], each) for path, each in zip(active, effects)]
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
                path, name, label, types = table["names"][module], inside.partition("'")[0], wanted[1], wanted[3:]
                [calls] = yield [("calls of", path, name, number)]
                place = [name, number, next((row[4] for part, row in calls if part == inside and (
                    effect_graph.plainly(row, 1) == wanted)), 0)]
            given = " and ".join(f"'{self.language.spell(each)}'" for each in types)
            errors.setdefault(path, []).append([
                *place, code,
                f"'{label.rstrip("#'$")}' can't be used with {given}: {text} ({self.display(own)}:{line})"])
        parsed = yield [("parse", path) for path in errors]
        return [each for path, one in zip(errors, parsed) for each in self.format_diags(path, one, errors[path])]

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
        for p, *rest in effect_graph.verify(entries, self.language):
            by_p.setdefault(p, []).append(rest)
        return by_p
