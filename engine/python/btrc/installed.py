"""What is known of the standard library before anybody has built with it: the graph of a check of all its packages. A
package that has no graph yet starts from this one, so its first check does what is its own and nothing of the
library's. `make` writes it into a store for one target and profile. An installed btrc has such a store beside it, see
flake.nix, and BTRC_SHARED_STORE can name another one."""

import os
import tempfile
import time
from pathlib import Path

from .build import ROOT, Inputs, kept, packed
from .manifest import MANIFEST, stdlib_packages
from .store import Store, key, places, write


def name(run) -> str:
    """The name of a graph. It has the paths of the library's files in it, so another checkout has another graph."""
    return key("library", run.identity, ROOT, run.target_name, run.profile)


def begin(run) -> tuple[list, dict] | None:
    """The library's graph for a package that has none, if a store has it. What the build then knows of files is about
    those of the packages that it uses."""
    for path in places(run.store.root, "graphs", name(run)):
        record, saved = kept(path, True)
        if record is not None:
            read = {each for root in run.roots for each in record["reads"].get(root, ())}
            used = read.union(*(run.listing.get(root, ()) for root in run.roots))
            run.record = {**run.record, "extra_inputs": sorted(read), "saved": record["saved"], "inputs": {
                each: stamp for each, stamp in record["inputs"].items() if each in used}}
            return saved
    return None


def make(work: str, store: str, target: str = "", profile: str = "") -> list[str]:
    """Checks a package that uses all packages of the library, with the store `work`. Writes the graph into `store`,
    with the tables of the language and the parse of each file, which an instance for a program's own type needs.
    Returns the errors."""
    from .program import Program

    class Library(Program):
        def reachable(self):
            [table] = yield [("table",)]
            return [*table["modules"]]

    with tempfile.TemporaryDirectory(prefix="btrc-") as folder:
        package, language = os.path.realpath(folder), os.path.join(ROOT, "spec")
        names = ", ".join(f'"{name}"' for name in sorted(stdlib_packages()))
        Path(package, MANIFEST).write_text(f'[package]\nname = "All"\nstdlib = [{names}]\n')
        run = Library(package, work, os.cpu_count() or 1, Inputs(package, language, target, profile, True), 0, None)
        made = run.run(time.perf_counter())
    run.engine.keep(("build",))
    graph, made_in, reads = run.engine.graph, Store(Path(store)), {}
    for query, root, *_ in graph.nodes("bind entry", "libraries"):
        entry = graph[query, root, *_][0]
        reads.setdefault(root, set()).update(entry.get("deps", ()), entry.get("absent", ()))
    for node in graph.nodes("parse"):
        if (parsed := graph[node][0]) is not None:
            made_in.write_entry(parsed["key"], run.store.find(parsed["key"]))
    for each in Path(work, "lang").glob(f"{run.base['raw']}-*"):
        write(os.path.join(store, "lang", each.name), each.read_bytes())
    known = {path: stamp for path, stamp in run.stamps.items() if path not in {*run.inputs.engine}}
    write(os.path.join(store, "graphs", name(run)), packed(
        {"inputs": known, "reads": {root: sorted(each) for root, each in reads.items()}, "saved": time.time_ns()},
        run.engine.stale(), graph.packed()))
    return made.diagnostics
