"""The program of a package that somebody is editing: the build's queries, asked for one value after another, with the
texts of the open files in place of the files. It compiles nothing.

The open files are parsed here, so that a mistake costs no more than its line: see recovery.py. All others are parsed
as a build does it, and mostly are in the store. The graph is saved as a build's is, so the next start only looks at
what has changed since. The state's profile is `editor`, which no target has.
"""

import os
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager

from .build import Inputs, read_target, stamp_of, state_path
from .lexer import Tokens, lex
from .program import Program
from .queries import ACTIONS, DEPENDENCIES, DEPENDENTS, FIRST, VALUE, Engine
from .reading import Reading
from .scheduler import Job, Pool
from .store import key

STATE = "editor"
ASKED = "parse", "diagnostics", "compiled errors"  # the queries about a file that an editor asks itself


class Dropped(Exception):
    """The end of a question that another one doesn't wait for."""


class Turns(Engine):
    """An engine that is asked for one value after another, while the files change."""

    def __init__(self, *given, stops: Callable[[], bool]):
        super().__init__(*given)
        self.stops, self.asked = stops, False
        self.other: dict[tuple, object] | None = None  # while `run` answers for other texts: the values of queries then

    def begin(self) -> None:
        """The files can change now, if somebody has asked since the last time."""
        if self.asked:
            self.forced = self.owed()
            self.maybe, self.asked = self.forced.union(self.stale()), False
            for each in (self.done, self.ran, self.steps):
                each.clear()

    def owed(self) -> set[tuple]:
        """What read a value that has another one now, and wasn't asked for since. Its rule runs again when it is."""
        return {node for node in self.forced if node not in self.done and node in self.graph} | {
            each for node, changed in self.done.items() if changed and node in self.graph
            for each in self.graph[node][DEPENDENTS] if each not in self.done}

    def prune(self, roots: set) -> list[tuple]:
        """What is gone can be asked for again in the same turn."""
        removed = super().prune(roots)
        for node in removed:
            self.done.pop(node, None)
        self.changed = [node for node in self.changed if node in self.graph]
        return removed

    def ask(self, nodes: list) -> Generator:
        """What a build starts early, because something will need it. Here nothing may."""
        yield from ()

    def pause(self) -> None:
        """Ends what can wait if another question is there."""
        if self.stops():
            raise Dropped

    def step(self, task: Generator, sent) -> None:
        self.pause()
        super().step(task, sent)

    def run(self, root: tuple, first: tuple = FIRST):
        if self.other is not None:
            return self.tried(root)
        self.asked = True
        try:
            return super().run(root, first)
        finally:  # what is done stays, and the next question starts from there
            held, self.held = self.held, {}
            for each in (self.waits, self.ready, self.used, self.pool.ready):
                each.clear()
            self.pool.running = 0
            self.mark([each for nodes in held.values() for node in nodes for each in self.graph[node][DEPENDENTS]])

    def tried(self, node: tuple):
        """The value that a query has with those in `other`. It isn't saved, so all that somebody asks for later is as
        if nobody had tried this. Only what reads another value is worked out."""
        if node not in self.other:
            known = self.graph[node][VALUE] if node in self.graph else None
            if node not in self.graph or node in self.maybe and node not in self.done or any(
                    self.tried(each) is not self.graph[each][VALUE] for each in self.graph[node][DEPENDENCIES]):
                self.pause()
                before, self.current = self.current, node
                value = self.follow(self.rules[node[0]](*node[1:]), {}, whole=True)
                known, self.current = known if value == known else value, before
            self.other[node] = known
        return self.other[node]

    def follow(self, rule: Generator, instead: dict[tuple, object], whole: bool = False):
        """Runs a rule outside of the graph, with other values for some queries: up to its first job, which it returns,
        or to its end."""
        answer = None
        while True:
            try:
                asked = rule.send(answer)
            except StopIteration as end:
                return end.value
            if not isinstance(asked, Job):
                answer = [instead[node] if node in instead else self.run(node) for node in asked]
            elif not whole:
                return asked
            elif (answer := self.store.find(asked.key)) is None:
                answer = asked.run(asked.input)
                self.store.keep(asked.key, answer)


class OverlayProgram(Program):
    def __init__(self, package: str, store: str, inputs: Inputs, overlays: dict[str, str],
                 stops: Callable[[], bool] = lambda: False):
        super().__init__(package, store, 1, inputs, 30 * 86400, None)
        self.overlays = overlays
        self.readings: dict[str, Reading] = {}
        self.load_state(inputs.target or read_target(os.path.join(self.output, "default-target")) or "")
        self.identify()
        self.setup()
        self.target_name, self.compiles = self.target.name, False
        self.flags, self.link_flags = self.target.flags_for("") or [], self.target.flags_of("link", "")
        if self.state != state_path(self.package, self.target_name, STATE):
            self.load_state(self.target_name)
        if self.inputs.cc:
            same = self.last and self.last["environment"] == self.inputs.environment
            stamps = (self.last["tools"] or [{}])[0] if same else {}
            ok = self.inputs.cc[0] in stamps and all(stamp_of(path) == stamps[path] for path in stamps)
            self.tools = self.last["tools"] if ok else None
        stale, graph = self.prepare()
        self.pool = Pool(self.store, 1, "")
        self.engine = Turns(self.rules(), graph, stale, self.pool, self.store, stops=stops)
        self.start()
        for name, path in [node for node in self.engine.graph if node[0] == "file"]:  # `start` has loaded these
            if self.owned_root(path, "bindings") is None and path not in self.digests and not os.path.exists(path):
                self.engine.change((name, path), None)
        for node in self.record.get("owed", ()):
            self.engine.force(node)

    def load_state(self, target: str) -> None:
        self.last, self.graph = self.saved_state(target, STATE)
        self.last = self.last if self.last and self.is_here(self.last) else None
        self.record = self.last or {"inputs": {}, "outputs": {}, "saved": 0}

    def rest(self, path: str, save: bool) -> None:
        """What to do while nobody types: frees what no check has asked for lately, saves the graph, and loads what the
        checks of an open file need, so that the next letter doesn't wait for that."""
        self.engine.graph.release(self.engine.pause)
        if save:
            self.keep()
        used = self.engine.run(("parse", path)) and self.engine.run(("module", path)) is not None
        for each in self.reading(path).declarations if used else ():
            self.engine.pause()
            if each["declares"].get("body"):
                self.check_of(path, each)

    def keep(self) -> None:
        """Saves the graph. What a build wrote for the package's bindings stays, whoever needs it."""
        self.written.update(self.outputs)
        owed = [*self.engine.owed()]
        self.engine.prune({(name, path) for name in ASKED for path in self.digests} | {("effect diagnostics",)})
        self.engine.touched.clear()
        self.engine.graph.load("")  # `save` looks at some of it
        self.save({"diagnostics": [], "executable": None, "owed": owed}, [])

    # Texts

    def read(self, path: str) -> str:
        return self.overlays[path] if path in self.overlays else super().read(path)

    def reading(self, path: str) -> Reading:
        text, last = self.read(path), self.readings.get(path)
        if last is None or last.source != text:
            self.readings[path] = last = Reading(self.language, text, last)
        return last

    def tokens(self, path: str) -> Tokens:
        """The tokens that the graph's parse of a file numbers."""
        parsed = self.engine.graph[("parse", path)][VALUE]
        repaired = path in self.readings or parsed is not None and not parsed["key"]
        return self.reading(path).tokens if repaired else lex(self.read(path), self.language.symbols)

    def starts(self, path: str) -> list[int]:
        return self.tokens(path).starts

    # Rules that a build has in another way

    def parse(self, path: str):
        [file_digest] = yield [("file", path)]
        if file_digest is None:
            return None
        on_disk = self.stamps.get(path)  # none for a file that only the editor has
        as_stored = path not in self.overlays or path not in self.readings and on_disk and file_digest == on_disk[3]
        if as_stored and (parsed := (yield from super().parse(path)))["diagnostics"] == []:
            return parsed
        reading = self.reading(path)
        self.trees[path] = self.trees_of(path, "")
        return {**reading.parsed, "key": "" if reading.parsed["diagnostics"] else
                key("parse", self.identity, file_digest)}

    def trees_of(self, path: str, known: str) -> dict[tuple, str]:
        """An open text without a mistake has the key of the build's parse, which isn't in the store."""
        if known and path not in self.readings:
            return super().trees_of(path, known)
        return {(each["label"], each["n"]): each["tree"] for each in self.reading(path).declarations}

    def healthy(self, path: str):
        [scope] = yield [("scope", path)]
        return not scope["unknown"]

    # Outside the graph

    def check_of(self, path: str, each: dict) -> Job | None:
        """The check of a declaration as a text has it, which can be another one than the graph's."""
        self.engine.run(("parse", path))
        place = path, each["label"], each["n"]
        if "tree" not in each:  # as the graph has it
            return self.engine.follow(self.check(*place), {})
        declared = self.engine.follow(self.declaration(*place), {("parse", path): {"declarations": [each]}})
        trees, self.trees[path] = self.trees.get(path, {}), {place[1:]: each["tree"]}
        try:
            return self.engine.follow(self.check(*place), {("declaration", *place): declared})
        finally:
            self.trees[path] = trees  # and not those of other files, which can be new

    @contextmanager
    def instead(self, texts: dict[str, str]) -> Iterator[None]:
        """Answers what is asked for in here as if some files had other texts. All stays as it was."""
        kept = [(each, {path: each[path] for path in texts if path in each})
                for each in (self.overlays, self.readings, self.trees)]
        self.overlays.update(texts)
        self.engine.other = {("file", path): text for path, text in texts.items()}
        try:
            yield
        finally:
            self.engine.other = None
            for each, before in kept:
                for path in texts:
                    each.pop(path, None)
                each.update(before)
