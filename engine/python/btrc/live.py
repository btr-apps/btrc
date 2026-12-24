"""Live function hot-reload orchestration over target-defined `live` and `patch` profiles.

A patch changes what functions do. Code from before it goes on beside it: a function that runs, one that an
inline call was given, the main module. So the program starts again after an edit of the main module and of anything
that such code was compiled with: a function's parameters, result and restrictions, a type's fields and methods,
what fields.py says of them, or a constant.

A build finds out by itself whether a file that the last one read has changed since, in the package or in one that it
uses, and is done in a few milliseconds if none has. So a session builds again and again, and looks whether there is a
new record. Another process can have made that too.

Knows no target compiler flags or C syntax: reads `patch` flags directly from the loaded target
declaration, rebuilds edited modules incrementally, compiles changed emitted files (including
generic instances and cached reverts) via `toolchain.compile_shared`, and atomically publishes
all patches for each generation in one manifest read by the running process.
"""

import os
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

from . import bind_gen, conventions, jobs, toolchain
from .build import LANGUAGE, Result, build, kept, resolve_cc, state_path
from .reader import LanguageError


def interfaces(graph: dict) -> dict[tuple, object]:
    """What code outside the bodies of the program's functions was compiled with, by a build's graph: each function
    and each type as the module that declares it shows it to others, and the text of all that a patch doesn't replace,
    which is the main module, and everything but a function that isn't inline, a method or one with default
    arguments."""
    entry = entries(graph)
    found = {(node, kind, word): said for node, (value, *_) in graph.items() if node[0] == "signatures"
             for kind, all in value.items() for word, said in all.items()}
    return found | {node: value["hash"] for node, (value, *_) in graph.items()
                    if node[0] == "declaration" and value and (node[1] in entry or "kind" in (
                        said := value["declares"]) and (said["kind"] != "Function" or said["object"] or said.get(
                            "inline") or said["defaults"]))}


def entries(graph: dict) -> set[str]:
    """The files of the main module, which must not be patched."""
    return {node[1] for node, (value, *_) in graph.items()
            if node[0] == "declarations" and any(entry for *_, entry in value)}


def write_manifest(path: Path, generation: int, patch_libs: list[Path]) -> None:
    """Atomically publishes a new live-reload generation and all of its patch library paths."""
    tmp = path.parent / f".{path.name}.{os.getpid()}"
    tmp.write_text(f"{generation}\n" + "".join(f"{lib}\n" for lib in patch_libs))
    os.replace(tmp, path)


def patch_flags(language: Path, target: str) -> list[str] | None:
    """The C compiler's flags for a patch, of this system's own target if that extends the program's."""
    job = {"language": str(language), "identity": "live"}
    loaded, chosen = jobs.language(job), jobs.target_of({**job, "target": target})
    if loaded.surfaces and not chosen.extends:
        with suppress(LanguageError):  # a system that the language has no target for
            own = jobs.target_of({**job, "target": bind_gen.active_os(conventions.load_surface(loaded))})
            chosen = own if own.extends == chosen.name else chosen
    return chosen.flags_for("patch")


class LiveSession:
    """Runs a package built with `profile = live` and hot-reloads edited modules without restarting."""

    def __init__(self, package: str | Path, store: str | Path, language: str | Path = LANGUAGE,
                 target: str = "", parallel: int = 1):
        self.package = Path(package).resolve()
        self.store = Path(store).resolve()
        self.language = Path(language).resolve()
        self.target = target
        self.parallel = parallel
        self.tgt = jobs.target_of({"language": str(self.language), "identity": "live", "target": target})
        self.flags = patch_flags(self.language, target)
        self.out_dir = self.package / "build" / f"{self.tgt.name}-debug"
        self.manifest = self.package / "build" / "live" / "manifest.txt"
        self.generation = 0
        self.proc: subprocess.Popen | None = None
        self.seen: tuple = ()  # when the build was finished that this has last looked at, and its errors
        self.emitted_digests: dict[Path, str] = {}
        self.interfaces: dict[tuple, object] = {}  # what the running code was compiled with
        self.entry_mods: set[str] = set()
        self.capture = True

    def start(self, capture: bool = True) -> list[str]:
        """Builds the live executable, primes debug module sources, and launches the process."""
        if (made := self.built("debug")).diagnostics:  # first, so that an edit from here on is one after it
            return made.diagnostics
        if self.flags is None:
            return [f"target '{self.tgt.name}' has no patch profile"]
        self.seen, self.emitted_digests = (self.record()["saved"], []), self.emitted()
        graph = self.graph()
        self.interfaces = interfaces(graph)
        self.entry_mods = {graph["module", path][0] for path in entries(graph)}
        res = self.built("live")
        if res.diagnostics or res.executable is None:
            return res.diagnostics or ["error E0004: live target produced no executable"]
        self.manifest.unlink(missing_ok=True)
        self.capture = capture
        env = {**os.environ, "BTRC_LIVE_MANIFEST": str(self.manifest)}
        pipe = subprocess.PIPE if capture else None
        self.proc = subprocess.Popen([res.executable], stdout=pipe, stderr=pipe, text=True, env=env)
        return []

    def built(self, profile: str) -> Result:
        return build(self.package, self.store, jobs=self.parallel, language=self.language, target=self.target,
                     profile=profile)

    def emitted(self) -> dict[Path, str]:
        """The target's files that the last debug build has, each with the digest of its text."""
        return {Path(path): entry[3] for path, entry in self.record()["outputs"].items()
                if path.endswith(f".{self.tgt.extension}")}

    def record(self) -> dict:
        """What the last debug build has kept about itself."""
        return kept(state_path(str(self.package), self.tgt.name, "debug"))[0]

    def graph(self) -> dict:
        """The queries of the last debug build with their answers: queries.py."""
        return kept(state_path(str(self.package), self.tgt.name, "debug"), True)[1][0]

    def poll(self) -> tuple[bool, list[str]]:
        """Checks for source edits; if changed, rebuilds and publishes all changed live patches atomically, or starts
        the program again."""
        res = self.built("debug")
        last, self.seen = self.seen, (self.record()["saved"], res.diagnostics)
        if last == self.seen:
            return False, []
        if res.diagnostics:
            return False, res.diagnostics
        now = interfaces(self.graph())
        if self.proc is None or any(said != self.interfaces.get(name, said) for name, said in now.items()):
            self.stop()
            errors = self.start(self.capture)
            return not errors, errors
        self.interfaces = now
        after = self.emitted()
        changed = [p for p, d in after.items() if d != self.emitted_digests.get(p)
                   and not (p.parent == self.out_dir and p.stem in self.entry_mods)]
        self.emitted_digests = after
        if not changed:
            return False, []
        self.generation += 1
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        errors: list[str] = []
        patches: list[Path] = []
        for idx, mod_file in enumerate(changed):
            tag = mod_file.relative_to(self.out_dir).with_suffix("").as_posix().replace("/", "__")
            patch_lib = self.package / "build" / "live" / f"patch_{self.generation}_{idx}_{tag}.lib"
            err = toolchain.compile_shared({"cc": resolve_cc(), "flags": self.flags, "source": str(mod_file),
                                            "output": str(patch_lib), "program": self.proc.args[0]})
            if err is not None:
                errors.append(err)
            else:
                patches.append(patch_lib)
        if patches:
            write_manifest(self.manifest, self.generation, patches)
            return True, errors
        return False, errors

    def run_loop(self, interval_ms: int = 100, max_cycles: int = 0) -> int:
        """Polls for changes while the child process runs."""
        errs = self.start(capture=False)
        if errs:
            print("\n".join(errs), file=sys.stderr)
            return 1
        cycles = 0
        try:
            while self.proc is None or self.proc.poll() is None:  # none after a restart with an error in the code
                _, poll_errs = self.poll()
                if poll_errs:
                    print("\n".join(poll_errs), file=sys.stderr)
                cycles += 1
                if max_cycles and cycles >= max_cycles:
                    break
                time.sleep(interval_ms / 1000.0)
            return self.proc.returncode if self.proc and self.proc.returncode is not None else 0
        finally:
            self.stop()

    def stop(self) -> tuple[str, str]:
        """Stops the live process cleanly and returns its `(stdout, stderr)`."""
        if self.proc is None:
            return "", ""
        if self.proc.poll() is None:
            self.proc.terminate()
        try:
            out, err = self.proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            out, err = self.proc.communicate()
        self.proc = None
        return out or "", err or ""
