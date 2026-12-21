"""Live function hot-reload orchestration over target-defined `live` and `patch` profiles.

Knows no target compiler flags or C syntax: reads `patch` flags directly from the loaded target
declaration, rebuilds edited modules incrementally, compiles reloadable patch libraries, and
atomically publishes manifest updates read by the running process.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from . import jobs
from .build import LANGUAGE, build, executable_on_path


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


def write_manifest(path: Path, generation: int, patch_lib: Path) -> None:
    """Atomically publishes a new live-reload generation and patch library path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}"
    tmp.write_text(f"{generation}\n{patch_lib}\n")
    os.replace(tmp, path)


def compile_patch(source_path: Path, output_lib: Path, language: Path = Path(LANGUAGE),
                  target_name: str = "") -> str | None:
    """Compiles one generated target module file into a reloadable shared library."""
    cc = executable_on_path("cc")
    if cc is None:
        return "no C compiler named cc on PATH"
    tgt = jobs.target_of({"language": str(language.resolve()), "identity": "live", "target": target_name})
    flags = tgt.flags_for("patch")
    if flags is None:
        return f"target '{tgt.name}' has no patch profile"
    output_lib.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([cc, *flags, str(source_path), "-o", str(output_lib)],
                          capture_output=True, text=True, timeout=120)
    return None if proc.returncode == 0 else proc.stderr.strip()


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
        self.manifest = self.package / "build" / "live" / "manifest.txt"
        self.generation = 0
        self.proc: subprocess.Popen | None = None
        self.last_snap: dict[str, tuple[int, int]] = {}

    def start(self) -> list[str]:
        """Builds the live executable, primes debug module sources, and launches the process."""
        res = build(self.package, self.store, jobs=self.parallel, language=self.language,
                    target=self.target, profile="live")
        if res.diagnostics or res.executable is None:
            return res.diagnostics or ["error E0004: live target produced no executable"]
        build(self.package, self.store, jobs=self.parallel, language=self.language,
              target=self.target, profile="debug")
        if self.manifest.exists():
            self.manifest.unlink()
        self.last_snap = snapshot_sources(self.package, self.suffix)
        env = {**os.environ, "BTRC_LIVE_MANIFEST": str(self.manifest)}
        self.proc = subprocess.Popen([res.executable], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=env)
        return []

    def poll(self) -> tuple[bool, list[str]]:
        """Checks for source edits; if changed, rebuilds and publishes a live patch library."""
        now = snapshot_sources(self.package, self.suffix)
        if now == self.last_snap:
            return False, []
        self.last_snap = now
        res = build(self.package, self.store, jobs=self.parallel, language=self.language,
                    target=self.target, profile="debug")
        if res.diagnostics:
            return False, res.diagnostics
        compiled = [step.name for step in res.steps if step.ran and step.stage == "compile"]
        if not compiled:
            return False, []
        out_dir = self.package / "build" / f"{self.tgt.name}-debug"
        errors: list[str] = []
        reloaded = False
        for mod in compiled:
            mod_file = out_dir / f"{mod}.{self.tgt.extension}"
            if not mod_file.exists():
                continue
            self.generation += 1
            patch_lib = self.package / "build" / "live" / f"patch_{self.generation}_{mod}.lib"
            err = compile_patch(mod_file, patch_lib, self.language, self.tgt.name)
            if err is not None:
                errors.append(err)
            else:
                write_manifest(self.manifest, self.generation, patch_lib)
                reloaded = True
        return reloaded, errors

    def run_loop(self, interval_ms: int = 100, max_cycles: int = 0) -> int:
        """Polls for changes while the child process runs."""
        errs = self.start()
        if errs:
            return 1
        cycles = 0
        try:
            while self.proc is not None and self.proc.poll() is None:
                self.poll()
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
        return out, err
