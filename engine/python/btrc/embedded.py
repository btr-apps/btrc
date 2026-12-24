"""A declaration that another target compiles too, with its bytes in the program.

`{compiled.name:separator|empty}` in the template of a target's helper is the declaration that the
helper is used in, as the target `name` compiles it: a file with that declaration and what it uses,
each byte as a decimal number, with the separator between them. The code generator leaves a marker
there, and the rules here fill it in when a module's file is put together:

    embedded(path, ...)          the definitions of a module with the bytes in them, and what went wrong
    reached()                    the declarations with such a marker that the program's entry can reach
    on(target, query, ...)       another query, with the templates of that target
    compiled(path, label, n)     asked through `on`: the file's bytes, and its errors

Only what the entry can reach is compiled. Elsewhere the bytes are `empty`, or one zero.
"""

import re

from . import jobs
from .expansion import Unsupported
from .loader import COMPILED

MARKER = re.compile(r"\x00C(\w+)\x00([^\x00]*)\x00([^\x00]*)\x00")


class Embedded:
    on: tuple = ()  # what comes before the name of a query that depends on the target

    def on_target(self, target: str, query: str, *rest):
        if target not in self.others:
            other = type(self)(self.package, str(self.store.root), self.jobs, self.inputs, self.keep_seconds, None)
            other.store, other.engine, other.loaded = self.store, self.engine, self.loaded
            other.roots, other.trees, other.identity = self.roots, self.trees, self.identity
            other.on, other.base = ("on", target), {**self.base, "target": target}
            other.language, other.target = jobs.language(other.base), jobs.target_of(other.base)
            self.others[target] = other.rules()
        return (yield from self.others[target][query](*rest))

    def compiled(self, module: str, path: str, label: str, n: int):
        whole = [{**jobs.NOTHING, "uses": [[module, label, n]]}]
        text, errors, elsewhere = yield from self.bundled(module, whole, set())
        try:
            data = b"" if text is None else b"".join(self.encoded(text).values())
        except Unsupported as err:
            data, errors = b"", (yield from self.unsupported(path, [(label, n)], err))
        return [data.decode("latin-1"), errors or elsewhere]

    def reached(self):
        table, modules = yield [("table",), ("reachable",)]
        listed = yield [("declarations", path) for path in modules]
        every = [(entry, (table["modules"][path], label, n))
                 for path, each in zip(modules, listed) for label, n, entry in each]
        # The entry point, or everything in a library, which has none.
        found, seen, wanted = [], set(), {key for entry, key in every if entry} or {key for _, key in every}
        while wanted:
            seen |= wanted
            batch = sorted(wanted)
            made = [each or {} for each in (yield [("check", table["names"][name], *rest) for name, *rest in batch])]
            found += [list(key) for key, each in zip(batch, made) if MARKER.search(each.get("definition", ""))]
            wanted = {tuple(use) for each in made for use in (
                *each.get("uses", ()), *(entry[1] for entry in each.get("entries", ())))} - seen
        return found

    def embedded(self, module: str, path: str, keys: list[tuple], made: list[dict]):
        spots = [(at, *spot) for at, each in enumerate(made) for spot in MARKER.findall(each["definition"])]
        if not spots:
            return made, []
        [reached] = yield [("reached",)]
        spots = [spot for spot in spots if [module, *keys[spot[0]]] in reached]
        answers = yield [("on", target, COMPILED, module, path, *keys[at]) for at, target, *_ in spots]
        data = {(at, target): text for (at, target, *_), (text, _) in zip(spots, answers)}

        def write(at: int, spot: re.Match) -> str:
            text = data.get((at, spot[1]))
            return spot[2].join(map(str, text.encode("latin-1"))) if text else "0" if text is None else spot[3] or "0"

        return ([{**each, "definition": MARKER.sub(lambda spot, at=at: write(at, spot), each["definition"])}
                 for at, each in enumerate(made)],
                [error for (*_, empty), (_, errors) in zip(spots, answers) if not empty for error in errors])
