"""What an edit changes for a program that runs, and the libraries that change it there: a target's `live` and `patch`
profiles. The command `live` of tools/btrc-dev runs the program and asks for both.

A patch changes what functions do. Code from before it goes on beside it: a function that runs, one that an
inline call was given, the main module. So the program starts again after an edit of the main module and of anything
that such code was compiled with: a function's parameters, result and restrictions, what a type has, what fields.py
says of it, or a constant. It also starts again for what a patch can't bring, because the program has it once: a type,
or a generic function for other types.

A build finds out by itself whether a file that the last one read has changed since, in the package or in one that it
uses, and is done in a few milliseconds if none has. So the tool asks again and again, and this looks whether there is
a new record. Another process can have made that too. The build has the profile `patch`, which writes the target's files
and compiles none of them: only those that edits have changed are compiled, together into a library.
"""

import os
from contextlib import suppress

from . import bind_gen, conventions, jobs, toolchain
from .build import kept, opened, resolve_cc, state_path
from .reader import LanguageError
from .run import BuildError
from .templates import Target


def interfaces(nodes: dict, target: Target) -> tuple[dict, dict, dict[str, str], set[str]]:
    """What a part of a build's graph says of the code outside the bodies of functions. First what that was compiled
    with: each function and each type as the module that declares it shows it to others, and the text of all that a
    patch doesn't replace. It replaces a function whose template looks for the newest version, if it's not inline and
    has no default arguments. Then the text of those, which counts in the main module, and whether each is a function.
    Then the names of modules, and the main module's files."""
    shown, inner, names, entry = {}, {}, {}, set()
    for node, (value, *_) in nodes.items():
        if node[0] == "signatures":
            shown |= {(node, kind, word): said for kind, all in value.items() for word, said in all.items()}
        elif node[0] == "declaration" and value:
            said = value["declares"]
            forms = target.emits.get(said.get("feature")) or ()
            function = bool(forms) and all("profile_live" in each.named for each in forms)
            replaced = not (said.get("inline") or said["defaults"]) if function else not (
                "kind" in said or said["object"])  # an import, or what a binding asks the C compiler
            (inner if replaced else shown)[node] = value["hash"], function
        elif node[0] == "instances of":
            shown |= {("declaration", node[1], *each): True for each in value}
        elif node[0] == "module":
            names[node[1]] = value
        elif node[0] == "declarations" and any(starts for *_, starts in value):
            entry.add(node[1])
    return shown, inner, names, entry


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
    """What each build of a package changes for the program that runs."""

    def __init__(self, package: str, store: str, language: str, target: str):
        self.target = jobs.target_of({"language": language, "identity": "live", "target": target})
        if (flags := patch_flags(language, target)) is None:
            raise BuildError("E0004", f"target '{self.target.name}' has no patch profile")
        self.flags, self.store = flags, store
        self.state = state_path(package, self.target.name, "patch")
        self.seen: tuple = ()  # when the build was finished that this has last looked at, and its errors
        self.parts: dict[str, tuple] = {}  # of the last build's graph, each with its hash and its `interfaces`
        self.interfaces: dict[tuple, object] = {}  # what the running code was compiled with
        self.inner: dict[tuple, object] = {}  # and the text of what a patch replaces
        self.emitted: dict[str, str] = {}  # the target's files as the last build left them
        self.edited: set[str] = set()  # and which of them have changed since the program started

    def next(self, diagnostics: list[str]) -> dict | None:
        """What is new since the last time, now that the package was built with these errors: what makes the program
        start again, or an empty text, and else the names of the functions that changed, and the files for a patch.
        Those are all that changed since the program started, because one can use what is only new in another. None if
        nothing was built since."""
        record = kept(self.state, trust=self.store)[0] or {"saved": 0}
        last, self.seen = self.seen, (record["saved"], diagnostics)
        if last == self.seen or diagnostics:
            return None if last == self.seen else {
                "diagnostics": diagnostics, "restart": "", "files": [], "changed": []}
        known, out = self.parts, os.path.join(os.path.dirname(self.state), f"{self.target.name}-patch")
        self.parts = {
            name: known[name] if name in known and known[name][0] == part[1] else (
                part[1], *interfaces(opened(part), self.target))
            for name, part in kept(self.state, True, self.store)[1][1].items()}
        now, inner, names, entry = {}, {}, {}, {path for *_, each in self.parts.values() for path in each}
        for _, shown, replaced, named, _ in self.parts.values():
            now |= shown | {node: said for node, said in replaced.items() if node[1] in entry}
            inner |= replaced
            names |= named
        own = {os.path.join(out, f"{names[path]}.{self.target.extension}") for path in entry}
        emitted = {path: written[3] for path, written in record["outputs"].items()
                   if path.endswith(f".{self.target.extension}") and path not in own}
        restart = next((f"{name[2]} is new" if name not in self.interfaces | self.inner else
                        f"{name[2 if name[0] == 'declaration' else -1]} has changed" for name, said in now.items()
                        if said != self.interfaces.get(name, name[0] != "declaration" and said)), "")
        edited = {path for path, text in emitted.items() if text != self.emitted.get(path)}
        self.edited = set() if restart else (self.edited | edited) & {*emitted}
        changed = [node[2] for node, said in inner.items() if said[1] and said != self.inner.get(node)]
        self.interfaces, self.inner, self.emitted = now, inner, emitted
        return {"diagnostics": [], "restart": restart, "files": sorted(self.edited if edited else ()),
                "changed": changed}

    def patch(self, sources: list[str], output: str, program: str) -> str | None:
        """Compiles files into a library that the running program can load. Returns what is wrong with them. If somebody
        ends the C compiler, this asks it once more: nobody saves a file again for that."""
        job = {"cc": resolve_cc(), "flags": self.flags, "sources": sources, "output": output, "program": program}
        with suppress(toolchain.Stopped):
            return toolchain.compile_shared(job)
        return toolchain.compile_shared(job)
