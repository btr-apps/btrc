"""The build as queries over a saved graph.

A query is a name and its arguments, like ("parse", path). Its rule is a generator: it yields a
list of queries and gets their values back, or yields a Job and gets its output back, and finally
returns the query's value. The engine records which queries each rule read and saves the graph:
for every node, its value, the queries it read, the queries that read it, and the cache entries it
used.

A build starts from the leaves that changed, such as a file whose contents changed, and marks
everything that read them, directly or through others, as maybe stale. Nothing else is visited.
Then the root is asked for its value. A node that isn't marked answers at once with its saved
value. A marked node first asks the queries it read last time; if none of them changed value, it
keeps its own, and only otherwise does its rule run again. It asks them in the order its rule read
them and stops at the first change, because what the rule read after that it read on the strength
of what came before: a query for a module that the changed package no longer has must not run. A
rule that returns the value it had before stops the change there. This is the red-green algorithm
of Salsa and rustc, with Adapton's dirty marking in front, so a build costs what changed rather
than what exists.

Rules run on the main thread, one step at a time, so many can wait on jobs at once: the jobs
themselves run in the pool.
"""

import marshal
from collections import deque
from collections.abc import Callable, Generator
from hashlib import sha256

from .build import opened
from .scheduler import Job, Pool
from .store import Store, lent, placed

# A node in the saved graph: [value, the nodes it read, the nodes that read it, the cache entries it used,
# how many nodes it read at each step of its rule]. The nodes that read it are the keys of a dict, which marshal saves
# as they are, while it sorts a set by what each thing in it is saved as.
VALUE, DEPENDENCIES, DEPENDENTS, ACTIONS, STEPS = range(5)


# What an edit of a file, or a new one, usually leaves as it was, and most of a program reads. A build settles the first
# group of these, then the next, and marks what reads one of them only if it has changed. No query of a group reads one
# of its own or a later group, not even through others: if a new one does, `Engine.mark` ends the build that would be
# wrong, and tests/test_edits.py fails. This is for changes that begin with one of the queries in BEGIN.
BEGIN = {"parse", "package", "table", "compiler", "replaced", "is replaced", "instances used"}
SIGNATURES = (("package", "compiler"), ("bind entry",), ("table",), ("home", "module"),
              ("declarations", "imports", "parsed ok", "replaces"), ("replaced",), ("is replaced",),
              ("declaration", "signatures"))
FIRST = (*SIGNATURES, ("used",), ("instances used",))

# The queries about a file or a package that a build asks for many of them, whatever the edit, and those that mostly the
# file's own queries read. The others say what the file is for the rest of the program.
EACH = {"file", "home", "module", "declarations", "diagnostics", "text", "object", "instances", "instance objects",
        "harmless", "keeps", "libraries", "bind entry", "is replaced"}
OWN = {"parse", "declaration", "check", "forward", "used instance"}
WHOLE = {"check uses", "module effects"}  # what the whole program is asked about, which is little beside the checks
BRIEF = {"scope", "replaces", "used", "instances of", "has generics", "parsed ok"}  # and what each program asks of all


class Graph(dict):
    """The nodes of a graph. A saved one has them in parts: what is about one file is in four parts for it, and the
    rest in one, which each build reads. A part stays as it was saved until something asks for a node in it, so an edit
    unpacks the parts that it reaches, packs those in which a node changes, and copies the others. One that began as the
    graph of the standard library also names nodes that it doesn't have, of packages that this program doesn't use."""

    def __init__(self, saved: dict[str, tuple], nodes: dict[tuple, list] | None = None):
        super().__init__(nodes or {})  # those that it begins with
        self.saved = saved
        self.same: dict[str, tuple] = {}  # parts that are unpacked, as they were saved: none of their nodes has changed

    @staticmethod
    def part(node: tuple) -> str:
        if node[0] in EACH or not node[1:]:
            return ""
        return next((f"{kind} {node[1]}" for kind, names in (
            ("own", OWN), ("whole", WHOLE), ("brief", BRIEF)) if node[0] in names), node[1])

    def load(self, part: str) -> None:
        if part in self.saved:
            self.update(opened(piece := self.saved.pop(part)))
            self.same[part] = piece

    def lent(self, node: tuple) -> bool:
        """Whether a node is in a part that is still the library's. Nothing deletes what is in it, so it can name a
        reader that is gone."""
        return self.part(node) in self.saved and lent(self.saved[self.part(node)])

    def __missing__(self, node: tuple) -> list:
        if (entry := self.get(node)) is None:
            raise KeyError(node)
        return entry

    def to_change(self, node: tuple) -> list | None:
        """A node of which the caller changes something, or which it adds or deletes."""
        entry = self.get(node)
        self.same.pop(self.part(node), None)
        return entry

    def __contains__(self, node: tuple) -> bool:
        return self.get(node) is not None

    def get(self, node: tuple) -> list | None:
        if not super().__contains__(node):
            self.load(self.part(node))
        return super().get(node)

    def nodes(self, *names: str) -> list[tuple]:
        """All nodes of the queries with these names."""
        for part in [*self.saved]:
            self.load(part)
        return [node for node in self if node[0] in names]

    def loaded(self) -> dict[str, dict]:
        parts = {}
        for node, entry in self.items():
            parts.setdefault(self.part(node), {})[node] = entry
        return parts

    def packed(self) -> dict[str, tuple]:
        return self.saved | {part: self.same.get(part) or sealed(nodes) for part, nodes in self.loaded().items()}

    def keep(self, state: str) -> dict[str, tuple]:
        """Writes the parts that have changed since the last time, and returns the places of all."""
        for part, piece in (pieces := placed(state, self.packed())).items():
            (self.saved if part in self.saved else self.same)[part] = piece
        return pieces

    def release(self, each: Callable[[], None]) -> None:
        """Puts the parts back as they are saved, which frees their nodes until something asks for one. The more of them
        there are, the slower Python's collector is. `each` is called before every part, and can end this."""
        for part, nodes in self.loaded().items():
            each()
            self.saved[part] = self.same.pop(part, None) or sealed(nodes)
            for node in nodes:
                del self[node]


def sealed(nodes: dict) -> tuple[bytes, bytes]:
    return (data := marshal.dumps(nodes)), sha256(data).digest()


class Untracked(list):
    """Queries a rule reads without its value depending on theirs, like everything a check might
    read, when what it did read is recorded afterwards."""


class Peek(list):
    """Queries whose values a rule uses if they're known already, and otherwise does without,
    without waiting: each answer is the value, or None. The rule's value must not depend on them."""


class Start(list):
    """Queries a rule starts and doesn't wait for, because whatever reads the rule's value asks for
    them next: they get a head start. The rule's value must not depend on them."""


def as_rules(*functions: Callable) -> dict[str, Callable]:
    """Functions as rules: a query has the name of its rule's function, with spaces."""
    return {each.__name__.replace("_", " "): each for each in functions}


class Wait:
    """A rule that waits for the values of nodes, or a node that waits to hear whether those that it read last time,
    which are all in the graph, have others now."""
    __slots__ = ("task", "nodes", "changes", "remaining")

    def __init__(self, task: Generator, nodes: list, changes: bool):
        self.task, self.nodes, self.changes, self.remaining = task, nodes, changes, 0


class Engine:
    def __init__(self, rules: dict[str, Callable], graph: Graph, stale: list, pool: Pool, store: Store):
        self.rules = rules
        self.graph = graph
        self.pool = pool
        self.store = store
        self.maybe: set = set(stale)  # nodes a change may reach, the last build's unchecked ones included
        self.forced: set = set()  # nodes whose rule runs again whatever their inputs say
        self.changed: list = []  # leaves with another value, since the last run
        self.held: dict = {}  # the nodes at which marking has stopped, by their query's name
        self.done: dict = {}  # nodes finished in this build, and whether their value changed
        self.waits: dict = {}  # node being evaluated -> the waits for it
        self.ready: deque = deque()  # (task, what to send it)
        self.current = None  # the node whose rule is running
        self.used: dict = {}  # node -> the cache entries its rule used in this build
        self.ran: set = set()  # nodes whose rule ran in this build
        self.touched: list = []  # nodes whose rule ran or that lost a reader: where pruning starts
        self.steps: list[tuple[str, str, bool]] = []  # (stage, label, ran) for every job this build asked for

    # Before the build

    def change(self, node: tuple, value) -> None:
        """Gives a leaf its value in this build. If it differs, everything that read it may be stale."""
        entry = self.graph.get(node)
        if entry is None or entry[VALUE] == value:
            return
        self.graph.to_change(node)[VALUE] = value
        self.done[node] = True
        self.changed.append(node)

    def force(self, node: tuple) -> None:
        """Runs a node's rule again even if its inputs didn't change, as when its output file is gone."""
        if node in self.graph and node not in self.done:
            self.forced.add(node)
            self.mark([node])

    def mark(self, nodes) -> None:
        pending = list(nodes)
        while pending:
            node = pending.pop()
            if node not in self.maybe:
                if node in self.done:
                    raise RuntimeError(f"`{node[0]}` had its value before what it reads was settled: see FIRST")
                if (entry := self.graph.get(node)) is None:
                    continue
                self.maybe.add(node)
                held = self.held.get(node[0])
                pending.extend(entry[DEPENDENTS]) if held is None else held.append(node)

    # The build

    def settled(self, root: tuple, first: tuple) -> Generator:
        """Asks for each group of `first`, and for the root after them."""
        for names in first:
            nodes = [node for name in names for node in self.held[name]]
            answers = yield ("changes", nodes)
            for name in names:
                del self.held[name]
            for node, changed in zip(nodes, answers):
                self.mark(self.graph[node][DEPENDENTS] if changed else ())
        yield ("values", [root])

    def run(self, root: tuple, first: tuple = ()):
        readers = [each for node in self.changed for each in self.graph[node][DEPENDENTS]]
        readers += [node for node in self.forced if node not in self.maybe]
        first = first if all(each[0] in BEGIN for each in readers) else ()
        self.changed, self.held = [], {name: [] for names in first for name in names}
        self.mark(readers)
        self.ready.append((self.settled(root, first), None))
        while self.held or root not in self.done:
            finished = self.pool.next(wait=not self.ready)  # comes first, because more can start then
            if finished is None:
                if not self.ready:
                    raise RuntimeError("the build is waiting on itself: some query needs its own value")
                self.step(*self.ready.popleft())
                continue
            job, output = finished
            if job.cache and job.key:
                self.store.keep(job.key, output)
            if job.label:
                self.steps.append((job.stage, job.label, True))
            self.ready.appendleft((job.token, output))
        return self.graph[root][VALUE]

    def ask(self, nodes: list) -> Generator:
        return (yield ("values", nodes))

    def step(self, task: Generator, sent) -> None:
        try:
            request = task.send(sent)
        except StopIteration:
            return
        if request[0] == "job":
            job = request[1]
            output = self.store.find(job.key) if job.key else None
            if output is not None:
                self.steps.append((job.stage, job.label, False))
                self.ready.append((task, output))
            else:
                job.token = task
                self.pool.submit(job)
            return
        wait = Wait(task, request[1], request[0] == "changes")
        for node in wait.nodes:
            self.demand(node, wait)
        if wait.remaining == 0:
            self.ready.append((task, self.answer(wait)))

    def demand(self, node: tuple, wait: Wait) -> None:
        if node in self.done:
            return
        if node in self.waits:
            self.waits[node].append(wait)
            wait.remaining += 1
            return
        if (wait.changes or node in self.graph) and node not in self.forced and (node not in self.maybe or all(
                self.done.get(each, each in self.maybe) is False for each in self.graph[node][DEPENDENCIES])):
            self.done[node] = False
            return
        self.waits[node] = [wait]
        wait.remaining += 1
        self.ready.append((self.evaluate(node), None))

    def answer(self, wait: Wait) -> list:
        if wait.changes:
            return [self.done[node] for node in wait.nodes]
        return [self.graph[node][VALUE] for node in wait.nodes]

    def evaluate(self, node: tuple) -> Generator:
        entry = self.graph.get(node)
        if entry is not None and node not in self.forced:
            first, read = 0, entry[DEPENDENCIES]
            for count in entry[STEPS]:
                changed = yield ("changes", read[first:first + count])
                if any(changed):
                    break
                first += count
            else:
                return self.finish(node, entry[VALUE], entry[DEPENDENCIES], entry[ACTIONS], entry[STEPS])
        rule = self.rules[node[0]](*node[1:])
        dependencies, steps, sent = {}, [], None
        while True:
            self.current = node
            try:
                request = rule.send(sent)
            except StopIteration as stop:
                value = stop.value
                break
            finally:
                self.current = None
            if isinstance(request, Peek):
                sent = [self.peek(other) for other in request]
            elif isinstance(request, Start):
                # What starts before the marks are complete could take a stale value for a good one.
                sent = None if self.held else self.ready.append((self.ask(list(request)), None))
            elif isinstance(request, Job):
                if request.key:
                    self.use(node, request.key)
                sent = yield ("job", request)
            else:
                if not isinstance(request, Untracked):
                    before = len(dependencies)
                    dependencies.update(dict.fromkeys(request))
                    steps += [len(dependencies) - before] * (len(dependencies) > before)
                sent = yield ("values", list(request))
        self.ran.add(node)
        self.touched.append(node)
        self.finish(node, value, tuple(dependencies), sorted(self.used.pop(node, ())), tuple(steps))

    def finish(self, node: tuple, value, dependencies: tuple, actions: list, steps: tuple) -> None:
        entry = self.graph.get(node)
        changed = entry is None or entry[VALUE] != value
        dependents, before = (entry[DEPENDENTS], entry[DEPENDENCIES]) if entry is not None else ({}, ())
        if dependencies != before:
            for gone in set(before).difference(dependencies):
                if not self.graph.lent(gone) and gone in self.graph:
                    self.graph.to_change(gone)[DEPENDENTS].pop(node, None)
                    self.touched.append(gone)
            for new in set(dependencies).difference(before):
                self.graph.to_change(new)[DEPENDENTS][node] = None
        if node in self.ran:  # equal values can have their keys in another order, so nothing is compared here
            self.graph.to_change(node)
            self.graph[node] = [value, dependencies, dependents, actions, steps]
        self.done[node] = changed
        for wait in self.waits.pop(node, ()):
            wait.remaining -= 1
            if wait.remaining == 0:
                self.ready.append((wait.task, self.answer(wait)))

    def peek(self, node: tuple):
        """A node's value if this build finished it, or if nothing that changed can reach it."""
        if node in self.done or (node in self.graph and node not in self.maybe):
            return self.graph[node][VALUE]
        return None

    def use(self, node: tuple, action: str) -> None:
        self.used.setdefault(node, set()).add(action)

    # After the build

    def stale(self) -> list[tuple]:
        """Nodes a change may have reached that this build never asked for. They stay maybe stale, so
        a later build that asks for them checks them first."""
        return [node for node in self.maybe if node not in self.done and node in self.graph]

    def prune(self, roots: set) -> list[tuple]:
        """Deletes nodes nothing reads any more, like the functions of a deleted file, and returns them."""
        removed, pending = [], [node for node in self.touched if node in self.graph]
        while pending:
            node = pending.pop()
            entry = self.graph.get(node)
            if entry is None or entry[DEPENDENTS] or node in roots:
                continue
            self.graph.to_change(node)
            del self.graph[node]
            removed.append(node)
            for dependency in entry[DEPENDENCIES]:
                if not self.graph.lent(dependency) and dependency in self.graph:
                    self.graph.to_change(dependency)[DEPENDENTS].pop(node, None)
                    pending.append(dependency)
        return removed
