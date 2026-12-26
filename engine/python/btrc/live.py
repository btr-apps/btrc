"""What an edit changes for a program that runs, and the libraries that change it there: a target's `live` and `patch`
profiles. The command `live` of tools/btrc-dev runs the program and asks for both.

A patch changes what functions do. Code from before it goes on beside it: a function that runs, one that an
inline call was given, the main module. So the program starts again after an edit of the main module and of anything
that such code was compiled with: a function's parameters, result and restrictions, a type's fields and methods,
what fields.py says of them, or a constant.

A build finds out by itself whether a file that the last one read has changed since, in the package or in one that it
uses, and is done in a few milliseconds if none has. So the tool asks again and again, and this looks whether there is
a new record. Another process can have made that too.
"""

import os
from contextlib import suppress

from . import bind_gen, conventions, jobs, toolchain
from .build import kept, resolve_cc, state_path
from .queries import Graph
from .reader import LanguageError
from .run import BuildError


def interfaces(graph: Graph) -> dict[tuple, object]:
    """What code outside the bodies of the program's functions was compiled with, by a build's graph: each function
    and each type as the module that declares it shows it to others, and the text of all that a patch doesn't replace,
    which is the main module, and everything but a function that isn't inline, a method or one with default
    arguments."""
    entry = entries(graph)
    found = {(node, kind, word): said for node in graph.nodes("signatures")
             for kind, all in graph[node][0].items() for word, said in all.items()}
    return found | {node: value["hash"] for node in graph.nodes("declaration") if (value := graph[node][0]) and (
        node[1] in entry or "kind" in (said := value["declares"]) and (
            said["kind"] != "Function" or said["object"] or said.get("inline") or said["defaults"]))}


def entries(graph: Graph) -> set[str]:
    """The files of the main module, which must not be patched."""
    return {node[1] for node in graph.nodes("declarations") if any(entry for *_, entry in graph[node][0])}


def patch_flags(language: str, target: str) -> list[str] | None:
    """The C compiler's flags for a patch, of this system's own target if that extends the program's."""
    job = {"language": language, "identity": "live"}
    loaded, chosen = jobs.language(job), jobs.target_of({**job, "target": target})
    if loaded.surfaces and not chosen.extends:
        with suppress(LanguageError):  # a system that the language has no target for
            own = jobs.target_of({**job, "target": bind_gen.active_os(conventions.load_surface(loaded))})
            chosen = own if own.extends == chosen.name else chosen
    return chosen.flags_for("patch")


class Edits:
    """What each debug build of a package changes for the program that runs."""

    def __init__(self, package: str, store: str, language: str, target: str):
        self.target = jobs.target_of({"language": language, "identity": "live", "target": target})
        if (flags := patch_flags(language, target)) is None:
            raise BuildError("E0004", f"target '{self.target.name}' has no patch profile")
        self.flags, self.store, self.state = flags, store, state_path(package, self.target.name, "debug")
        self.seen: tuple = ()  # when the build was finished that this has last looked at, and its errors
        self.interfaces: dict[tuple, object] = {}  # what the running code was compiled with
        self.emitted: dict[str, str] = {}

    def next(self, diagnostics: list[str]) -> dict | None:
        """What is new since the last time, now that the package was built with these errors: what makes the program start
        again, or an empty text, and else the target's files that changed. None if nothing was built since then."""
        record = kept(self.state, trust=self.store)[0] or {"saved": 0}
        last, self.seen = self.seen, (record["saved"], diagnostics)
        if last == self.seen or diagnostics:
            return None if last == self.seen else {"diagnostics": diagnostics, "restart": "", "files": []}
        graph = Graph(kept(self.state, True, self.store)[1][1])
        now, out = interfaces(graph), os.path.dirname(self.state) + os.sep + f"{self.target.name}-debug"
        own = {os.path.join(out, f"{graph['module', path][0]}.{self.target.extension}") for path in entries(graph)}
        emitted = {path: entry[3] for path, entry in record["outputs"].items()
                   if path.endswith(f".{self.target.extension}") and path not in own}
        found = {"diagnostics": [], "files": [path for path in emitted if emitted[path] != self.emitted.get(path)],
                 "restart": next((str(name[-1] if name[0] != "declaration" else name[2]) for name, said in now.items()
                                  if said != self.interfaces.get(name, said)), "")}
        self.interfaces, self.emitted = now, emitted
        return found

    def patch(self, source: str, output: str, program: str) -> str | None:
        """Compiles one of the files into a library that the running program can load. Returns what is wrong with it."""
        return toolchain.compile_shared(
            {"cc": resolve_cc(), "flags": self.flags, "source": source, "output": output, "program": program})
