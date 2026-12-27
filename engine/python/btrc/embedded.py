"""A declaration that another target compiles too, with its bytes in the program.

`{compiled.name:separator|empty}` in the template of a target's helper is the declaration that the
helper is used in, as the target `name` compiles it: a file with that declaration and what it uses,
each byte as a decimal number, with the separator between them. The code generator leaves a marker
there, and the rules here fill it in when a module's file is put together:

    embedded(path, ...)          the definitions of a module with the bytes in them
    in_use()                     what the entry points of the target use, directly or through others
    reached()                    the declarations with such a marker among those
    compiled_errors(path)        what the other target can't do in those, or in all of a file's, which the IDE asks for
    on(target, query, ...)       another query, with the templates of that target
    compiled(path, label, n)     asked through `on`: the file's bytes, and its errors

Only what the entry can reach is compiled. Elsewhere the bytes are `empty`, or one zero.
"""

import re
from collections.abc import Iterable

from . import jobs, tools
from .loader import COMPILED
from .run import BuildError
from .scheduler import Job

MARKER = re.compile(r"\x00C(\w+)\x00([^\x00]*)\x00([^\x00]*)\x00")


def files_of(job: dict) -> list[bytes] | tools.Refused:
    """What the shader writer answers. A refusal is a value, because an error in a job ends the build."""
    try:
        return tools.ask(job["store"], "shader-writer", *job["parts"])
    except tools.Refused as refused:
        return refused


def check_growth(use, parents):
    """Look along one chain of uses, never across independent calls. An argument can move through each
    parameter before it settles on a fixed type. If it keeps coming back wrapped inside a larger type
    after that, the next instance will need another one again."""
    for at, given in enumerate(use[3:], 3):
        prior, wraps = parents.get(use), 0
        while prior and len(prior) > 3 and "<" in given:
            if prior[:3] == use[:3] and re.search(f"[<,]{re.escape(prior[at])}[,>]", given):
                given, wraps = prior[at], wraps + 1
                if wraps > len(use) - 3:
                    raise BuildError("E0132", f"recursive use of '{use[1]}' keeps growing its type arguments")
            prior = parents.get(prior)


class Embedded:
    on: tuple = ()  # what comes before the name of a query that depends on the target

    def encoded(self, text: str):
        """The files of a text for this target, by what comes after the module's name. tools/shader-writer makes them if
        the target has a `@format`. It refuses with two words if an entry point does what the target can't: its name,
        and what it does."""
        if not self.target.format:
            return {"": text.encode()}
        parts = [each.encode() for each in (self.target.format, self.target.separator, text)]
        answer = yield Job("compile", f"{self.target.name} files", files_of,
                           {"store": self.store.root, "parts": parts}, process=True, cache=False)
        if isinstance(answer, tools.Refused):
            if len(answer.args) == 2:
                raise answer
            raise BuildError("E0900", f"{self.target.name} encoder failed: {answer}")
        return {name.decode(): data for name, data in zip(answer[::2], answer[1::2])}

    def unsupported(self, path: str, declarations: list, err: tools.Refused):
        """The errors at the entry point that does what its target can't."""
        [parsed], [entry, what] = (yield [("parse", path)]), err.args
        return self.format_diags(path, parsed, [
            (label, n, 0, "E0143", f"target '{self.target.name}' doesn't support {what}")
            for label, n, *_ in declarations if label == entry])

    def compiled(self, module: str, path: str, label: str, n: int):
        whole = [{**jobs.NOTHING, "uses": [[module, label, n]]}]
        text, errors, elsewhere = yield from self.bundled(module, whole, set())
        try:
            data = b"" if text is None else b"".join((yield from self.encoded(text)).values())
        except tools.Refused as err:
            data, errors = b"", (yield from self.unsupported(path, [(label, n)], err))
        return [data.decode("latin-1"), errors or elsewhere]

    def all_used(self, query: str, wanted: Iterable[Iterable], seen: set[tuple], path="", *, instances=False,
                 entries=None):
        """What the requested code uses in turn. The module at `path` collects just its generic instances. Virtual
        entries wait until the program knows which calls can reach each slot."""
        found, parents = {}, {}
        direct = {tuple(use): None for use in wanted if not instances or len(use) > 3}
        while True:
            batch = sorted(direct.keys() - seen)
            if not batch and entries:
                direct = {tuple(fn): call for calls, fn, *_ in entries for call in map(tuple, calls) if call in seen}
                batch = sorted(direct.keys() - seen)
            if not batch:
                return found
            for key in batch:
                if len(key) > 3 and direct[key]:
                    parents[key] = direct[key]
                    check_growth(key, parents)
            seen.update(batch)
            if path:
                table = yield from self.table_of(path, sorted({key[0] for key in batch}))
            else:
                [table] = yield [("table",)]
            made = yield [(*self.on, query, table["names"][name], *rest) for name, *rest in batch]
            found.update(zip(batch, made))
            direct = {tuple(use): key for key, each in zip(batch, made) if each for use in each.get("uses", ())
                      if not instances or len(use) > 3}
            if entries is not None:
                entries.extend(entry for each in made if each for entry in each.get("entries", ()))

    def check_uses(self, path: str, label: str, n: int, *types: str):
        """What a declaration uses, and whether another target compiles a part of it. An edit that changes only what
        its code does stops here, so the two rules below, which go through the whole program, don't run again."""
        [made] = yield [(*self.on, "check", path, label, n, *types)]
        return made and {"uses": made.get("uses", []), "entries": made.get("entries", []),
                         "marked": bool(MARKER.search(made.get("definition", "")))}

    def in_use(self):
        table, modules = yield [("table",), ("reachable",)]
        if self.target.entries:  # only the package's own: a library's are for the packages that use them
            modules = [path for path in modules if table["owner"][path] == self.package]
        listed = yield [("declarations", path) for path in modules]
        every = [(entry, (table["modules"][path], label, n))
                 for path, each in zip(modules, listed) for label, n, entry in each]
        seen: set[tuple] = set()  # of the entry point, or of everything in a library, which has none
        roots = {key for entry, key in every if entry} or {key for _, key in every}
        yield from self.all_used("check uses", roots, seen, entries=[])
        return [list(key) for key in sorted({key[:3] for key in seen})]  # a generic function without its types

    def reached(self):
        table, used = yield [("table",), ("in use",)]
        made = yield [("check uses", table["names"][module], *rest) for module, *rest in used]
        return [key for key, each in zip(used, made) if each and each["marked"]]

    def embedded(self, module: str, path: str, keys: list[tuple], made: list[dict]):
        spots = [(at, *spot) for at, each in enumerate(made) for spot in MARKER.findall(each["definition"])]
        if not spots:
            return made
        [reached] = yield [("reached",)]
        spots = [spot for spot in spots if [module, *keys[spot[0]]] in reached]
        answers = yield [("on", target, COMPILED, module, path, *keys[at]) for at, target, *_ in spots]
        data = {(at, target): text for (at, target, *_), (text, _) in zip(spots, answers)}

        def write(at: int, spot: re.Match) -> str:
            text = data.get((at, spot[1]))
            return spot[2].join(map(str, text.encode("latin-1"))) if text else "0" if text is None else spot[3] or "0"

        return [{**each, "definition": MARKER.sub(lambda spot, at=at: write(at, spot), each["definition"])}
                for at, each in enumerate(made)]

    def compiled_errors(self, *path: str):
        """A target whose marker has an `empty` can leave the declaration out, so its errors aren't any."""
        if not self.probe:  # a shader has none in it
            return []
        [table] = yield [("table",)]
        if path:
            module, listed = yield [("module", *path), ("declarations", *path)]
            reached = [(module, label, n) for label, n, _ in listed or ()]
        else:
            [reached] = yield [("reached",)]
        return [error for errors in (yield from self.errors_in(table, reached)) for error in errors]

    def errors_in(self, table: dict, keys: Iterable[Iterable]):
        """What another target can't do in each of some declarations."""
        keys = [(module, table["names"][module], *rest) for module, *rest in keys]
        made = yield [("check", *key[1:]) for key in keys]
        asked = [(at, target) for at, each in enumerate(made)
                 for target, _, empty in MARKER.findall((each or {}).get("definition", "")) if not empty]
        answers = yield [("on", target, COMPILED, *keys[at]) for at, target in asked]
        return [[error for (each, _), (_, errors) in zip(asked, answers) if each == at for error in errors]
                for at in range(len(keys))]
