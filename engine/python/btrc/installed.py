"""What is known of the standard library before anybody has built with it: the graph of a check of all its packages. A
package that has no graph yet starts from this one, so its first check does what is its own and nothing of the
library's. `make` writes it into a store for one target and profile. An installed btrc has such a store beside it, see
flake.nix, and BTRC_SHARED_STORE can name another one."""

import os
import tempfile
import time
from pathlib import Path

from .build import ROOT, Inputs, kept, opened, packed
from .manifest import MANIFEST, stdlib_packages
from .queries import DEPENDENCIES, VALUE, Graph, sealed
from .store import LIBRARY, Store, key, placed, places, write


def name(run) -> str:
    """The name of a graph. It has the paths of the library's files in it, so another checkout has another graph. Most
    profiles only give the C compiler other flags."""
    return LIBRARY + key(run.identity, ROOT, run.target_name, *run.emits())


def begin(run) -> Graph | None:
    """The library's graph for a package that has none, if a store has it: what is about the packages that this one
    uses. What the build then knows of files is about those of the same packages. The parts stay where they are, and
    the graph of the package names those that no build of it had to change."""
    for path in places(run.store.root, "graphs", name(run)):
        record, pieces = kept(path, True)
        if record is not None:
            pieces = {part: ((os.path.join(os.path.dirname(path), os.path.basename(data[0])), *data[1:]), hash)
                      for part, (data, hash) in pieces.items()}  # the store can have been moved
            used = [root for root in run.roots if root in record["parts"] and root != run.package]
            read = {each for root in used for each in record["reads"].get(root, ())}
            files = read.union(*(run.listing[root] for root in used))
            run.record = {**run.record, "extra_inputs": sorted(read), "saved": record["saved"], "inputs": {
                each: stamp for each, stamp in record["inputs"].items() if each in files}}
            nodes = {node: entry for root in ("", *used) for node, entry in opened(pieces[f"all {root}"]).items()}
            return Graph({part: pieces[part] for root in used for part in record["parts"][root]}, nodes)
    return None


def shared(value, known: dict):
    """The same value with one object for all strings, and tuples of strings and numbers, that are equal. So marshal
    writes each of them once, and the names of nodes take little."""
    if type(value) is str:
        return known.setdefault(value, value)
    if type(value) is tuple:
        made = tuple([shared(each, known) for each in value])
        return known.setdefault(made, made) if {*map(type, made)} <= {str, int} else made
    if type(value) is list:
        return [shared(each, known) for each in value]
    if type(value) is dict:
        return {shared(name, known): shared(each, known) for name, each in value.items()}
    return value


def make(work: str, store: str, target: str = "", profile: str = "", packages: tuple = ()) -> list[str]:
    """Checks a package that uses these packages of the library, or all of them, with the store `work`. Writes the
    graph into `store`, with the tables of the language and the parse of each file, which an instance for a program's
    own type needs. Returns the errors."""
    from .program import Program

    class Library(Program):
        def reachable(self):
            [table] = yield [("table",)]
            return [*table["modules"]]

    with tempfile.TemporaryDirectory(prefix="btrc-") as folder:
        package, language = os.path.realpath(folder), os.path.join(ROOT, "spec")
        names = ", ".join(f'"{name}"' for name in packages or sorted(stdlib_packages()))
        Path(package, MANIFEST).write_text(f'[package]\nname = "All"\nstdlib = [{names}]\n')
        run = Library(package, work, os.cpu_count() or 1, Inputs(package, language, target, profile, True), 0, None)
        made = run.run(time.perf_counter())
    graph, made_in, reads = run.engine.graph, Store(Path(store)), {}
    for query, root, *_ in graph.nodes("bind entry", "libraries"):
        entry = graph[query, root, *_][0]
        reads.setdefault(root, set()).update(entry.get("deps", ()), entry.get("absent", ()))
    for node in graph.nodes("parse"):
        if (parsed := graph[node][0]) is not None:
            made_in.write_entry(parsed["key"], run.store.find(parsed["key"]))
    for each in Path(work, "lang").glob(f"{run.base['raw']}-*"):
        write(os.path.join(store, "lang", each.name), each.read_bytes())
    table = graph["table",][VALUE]
    owner = {**table["owner"], **{each: table["owner"][path] for each, path in table["names"].items()}}
    parts, wanted = {root: {} for root in ("", *run.roots) if root != package}, set()

    def home(node: tuple) -> str:
        """The package that a node is about, or nothing if it's about the whole program."""
        for each in node[1:]:
            if found := owner.get(each) or (each if each in parts else "") or next((
                    root for root in parts if root and str(each).startswith(root + os.sep)), ""):
                return found
        return ""

    for node, entry in graph.items():
        if (root := home(node)) in parts and (root or node[0] in ("file", "is replaced")):
            part = node[1] in table["owner"] and graph.part(node) or f"all {root}"
            parts[root].setdefault(part, {})[node] = entry
            wanted.update(each for each in entry[DEPENDENCIES] if not each[1:])
    parts[""].setdefault("all ", {}).update((node, graph[node]) for node in wanted)
    pieces = {name: sealed(shared(nodes, {})) for each in parts.values() for name, nodes in each.items()}
    path = os.path.join(store, "graphs", name(run))
    pieces = placed(path, pieces)
    write(path, packed(
        {"inputs": {path: stamp for path, stamp in run.stamps.items() if path not in {*run.inputs.engine}},
         "parts": {root: [each for each in names if each != f"all {root}"] for root, names in parts.items() if root},
         "reads": {root: sorted(each) for root, each in reads.items()}, "saved": time.time_ns()}, pieces))
    return made.diagnostics
