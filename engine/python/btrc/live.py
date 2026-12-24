"""Live function hot-reload orchestration over target-defined `live` and `patch` profiles.

A patch changes what functions do. Code from before it goes on beside it: a function that runs, one that an
inline call was given, the main module. So the program starts again after an edit of anything that such code
was compiled with: a function's parameters, result and restrictions, a type's fields and methods, what fields.py
says of them, or a constant.

Knows no target compiler flags or C syntax: reads `patch` flags directly from the loaded target
declaration, rebuilds edited modules incrementally, compiles changed emitted files (including
generic instances and cached reverts) via `toolchain.compile_shared`, and atomically publishes
all patches for each generation in one manifest read by the running process.
"""

import marshal
import os
import subprocess
import sys
import time
from pathlib import Path

from . import bind_gen, conventions, jobs, reader, toolchain
from .build import LANGUAGE, build, resolve_cc, tagged
from .store import digest


def snapshot_sources(root: Path, suffix: str) -> dict[str, tuple[int, int]]:
    """Returns `{path: (size, mtime_ns)}` for all source files under `root`, excluding `build/`."""
    found: dict[str, tuple[int, int]] = {}
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "build" and not d.startswith(".")]
        for name in files:
            if name.endswith(suffix) or name == "package.btrd":
                p = os.path.join(base, name)
                try:
                    st = os.stat(p)
                    found[p] = (st.st_size, st.st_mtime_ns)
                except OSError:
                    pass
    return found


def snapshot_emitted(out_dir: Path, extension: str) -> dict[Path, str]:
    """Returns `{emitted_file: sha256_digest}` across all emitted target files and `instances/`."""
    if not out_dir.exists():
        return {}
    return {p: digest(p.read_bytes()) for p in sorted(out_dir.rglob(f"*.{extension}")) if p.is_file()}


def interfaces(graph: dict) -> dict[tuple, object]:
    """What code outside the bodies of the program's functions was compiled with, by a build's graph: each function
    and each type as the module that declares it shows it to others, and each constant."""
    found = {(node, kind, word): said for node, (value, *_) in graph.items() if node[0] == "signatures"
             for kind, all in value.items() for word, said in all.items()}
    return found | {node: value["hash"] for node, (value, *_) in graph.items()
                    if node[0] == "declaration" and value and value["declares"].get("kind") == "Variable"}


def write_manifest(path: Path, generation: int, patch_libs: list[Path]) -> None:
    """Atomically publishes a new live-reload generation and all of its patch library paths."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}"
    tmp.write_text(f"{generation}\n" + "".join(f"{lib}\n" for lib in patch_libs))
    os.replace(tmp, path)


def compile_patch(source_path: Path, output_lib: Path, language: Path = Path(LANGUAGE),
                  target_name: str = "", program: str = "") -> str | None:
    """Compiles one generated target module file into a library that `program` can load, via `toolchain`."""
    cc = resolve_cc()
    if cc is None:
        custom = os.environ.get("BTRC_CC", "").strip()
        return f"no C compiler '{custom or 'cc'}' found"
    lang_job = {"language": str(language.resolve()), "identity": "live"}
    loaded = jobs.language(lang_job)
    tgt = jobs.target_of({**lang_job, "target": target_name})
    if not tgt.extends and loaded.surfaces:
        host = bind_gen.active_os(conventions.load_surface(loaded))
        try:
            cand = jobs.target_of({**lang_job, "target": host})
            if cand.extends == tgt.name:
                tgt = cand
        except reader.LanguageError:
            pass
    flags = tgt.flags_for("patch")
    if flags is None:
        return f"target '{tgt.name}' has no patch profile"
    output_lib.parent.mkdir(parents=True, exist_ok=True)
    return toolchain.compile_shared({"cc": cc, "flags": flags, "source": str(source_path), "output": str(output_lib),
                                     "program": program})


class LiveSession:
    """Runs a package built with `profile = live` and hot-reloads edited modules without restarting."""

    def __init__(self, package: str | Path, store: str | Path, language: str | Path = LANGUAGE,
                 target: str = "", parallel: int = 1):
        self.package = Path(package).resolve()
        self.store = Path(store).resolve()
        self.language = Path(language).resolve()
        self.target = target
        self.parallel = parallel
        loaded = jobs.language({"language": str(self.language), "identity": "live", "target": target})
        self.tgt = jobs.target_of({"language": str(self.language), "identity": "live", "target": target})
        self.suffix = f".{loaded.name}"
        self.out_dir = self.package / "build" / f"{self.tgt.name}-debug"
        self.manifest = self.package / "build" / "live" / "manifest.txt"
        self.generation = 0
        self.proc: subprocess.Popen | None = None
        self.last_snap: dict[str, tuple[int, int]] = {}
        self.emitted_digests: dict[Path, str] = {}
        self.interfaces: dict[tuple, object] = {}  # what the running code was compiled with
        self.entry_mods: set[str] = set()  # which must not be patched
        self.capture = True

    def start(self, capture: bool = True) -> list[str]:
        """Builds the live executable, primes debug module sources, and launches the process."""
        res = build(self.package, self.store, jobs=self.parallel, language=self.language,
                    target=self.target, profile="live")
        if res.diagnostics or res.executable is None:
            return res.diagnostics or ["error E0004: live target produced no executable"]
        dbg = build(self.package, self.store, jobs=self.parallel, language=self.language,
                    target=self.target, profile="debug")
        if dbg.diagnostics:
            return dbg.diagnostics
        if self.manifest.exists():
            self.manifest.unlink()
        self.last_snap = snapshot_sources(self.package, self.suffix)
        self.emitted_digests = snapshot_emitted(self.out_dir, self.tgt.extension)
        graph = self.graph()
        self.interfaces = interfaces(graph)
        self.entry_mods = {graph["module", node[1]][0] for node, (value, *_) in graph.items()
                           if node[0] == "declarations" and any(entry for *_, entry in value)}
        self.capture = capture
        env = {**os.environ, "BTRC_LIVE_MANIFEST": str(self.manifest)}
        pipe = subprocess.PIPE if capture else None
        self.proc = subprocess.Popen([res.executable], stdout=pipe, stderr=pipe, text=True, env=env)
        return []

    def graph(self) -> dict:
        """The queries of the last debug build with their answers: queries.py."""
        path = self.package / "build" / tagged("graph", self.tgt.name, "debug")
        return marshal.loads(path.read_bytes())[0]

    def poll(self) -> tuple[bool, list[str]]:
        """Checks for source edits; if changed, rebuilds and publishes all changed live patches atomically, or starts
        the program again."""
        now = snapshot_sources(self.package, self.suffix)
        if now == self.last_snap:
            return False, []
        self.last_snap = now
        res = build(self.package, self.store, jobs=self.parallel, language=self.language,
                    target=self.target, profile="debug")
        if res.diagnostics:
            return False, res.diagnostics
        seen = interfaces(self.graph())
        if any(said != self.interfaces.get(name, said) for name, said in seen.items()):
            self.stop()
            errors = self.start(self.capture)
            return not errors, errors
        self.interfaces = seen
        after = snapshot_emitted(self.out_dir, self.tgt.extension)
        changed = [p for p, d in after.items() if d != self.emitted_digests.get(p)
                   and not (p.parent == self.out_dir and p.stem in self.entry_mods)]
        self.emitted_digests = after
        if not changed:
            return False, []
        self.generation += 1
        errors: list[str] = []
        patches: list[Path] = []
        for idx, mod_file in enumerate(changed):
            tag = mod_file.relative_to(self.out_dir).with_suffix("").as_posix().replace("/", "__")
            patch_lib = self.package / "build" / "live" / f"patch_{self.generation}_{idx}_{tag}.lib"
            err = compile_patch(mod_file, patch_lib, self.language, self.target, self.proc.args[0])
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
            while self.proc is not None and self.proc.poll() is None:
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
