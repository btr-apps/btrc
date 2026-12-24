"""Live function hot-reload orchestration over target-defined `live` and `patch` profiles.

A patch changes what functions do. Code from before it goes on beside it: a function that runs, one that an
inline call was given, the main module. So the program starts again after an edit of anything that such code
was compiled with: a function's parameters, result and restrictions, a type's fields and methods, which of its
fields can't change (fields.py), or a constant.

Knows no target compiler flags or C syntax: reads `patch` flags directly from the loaded target
declaration, rebuilds edited modules incrementally, compiles changed emitted files (including
generic instances and cached reverts) via `toolchain.compile_shared`, and atomically publishes
all patches for each generation in one manifest read by the running process.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import bind_gen, conventions, jobs, reader, toolchain
from .build import LANGUAGE, build, resolve_cc
from .fields import mark
from .loader import split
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


def module_name(root: Path, path: str) -> str:
    """The name of a package's module (e.g. `Pkg.Program`), or nothing without a package."""
    declared = reader.read(root / "package.btrd", "package.btrd") if (root / "package.btrd").exists() else ()
    package = next((each.name for each in declared if each.keyword == "package"), "")
    return package and ".".join([package, *Path(path).relative_to(root).with_suffix("").parts])


def interface(path: str, language: Path) -> dict[tuple, object]:
    """What code outside the bodies of a file's functions is compiled with: each declaration without its body, what
    fields.py says of its types and methods, and the methods in a class's table."""
    declared = json.loads(jobs.parse({"source": Path(path).read_text(), "language": str(language),
                                      "identity": "live"})).get("declarations", ())
    types = {each["label"]: {"extends": None, **each["declares"], "functions": {}} for each in declared
             if each["declares"].get("kind") == "TypeName"}
    found: dict[tuple, object] = {}
    functions: dict[str, list] = {}
    for each in declared:
        function = found[each["label"], each["n"]] = {**each["declares"], "n": each["n"]}
        owner = types.get(split(each["owner"] or "")[0], {"functions": functions})
        owner["functions"].setdefault(function["name"], []).append(function)
    mark(declared, types, functions)
    return found | {(name,): [type.get("fixed"), type.get("immutable"), *(
        name for name, all in type["functions"].items() if any(each.get("virtual") for each in all))]
        for name, type in types.items()}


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
        self.interfaces: dict[str, tuple] = {}  # each file's size and time when it was read, and its interface
        self.entry_mods: set[str] = set()  # which must not be patched
        self.capture, self.printed = True, ("", "")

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
        self.interfaces = {}
        self.interfaces = self.edited()
        self.entry_mods = {module_name(self.package, path) for path, (_, found) in self.interfaces.items()
                           if any(isinstance(each, dict) and each["entry"] for each in found.values())}
        self.capture = capture
        env = {**os.environ, "BTRC_LIVE_MANIFEST": str(self.manifest)}
        pipe = subprocess.PIPE if capture else None
        self.proc = subprocess.Popen([res.executable], stdout=pipe, stderr=pipe, text=True, env=env)
        return []

    def edited(self) -> dict[str, tuple]:
        """The interfaces of the files that changed since they were read."""
        return {path: (stamp, interface(path, self.language)) for path, stamp in self.last_snap.items()
                if path.endswith(self.suffix) and self.interfaces.get(path, (None,))[0] != stamp}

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
        edited = self.edited()
        if any(said != self.interfaces[path][1].get(name, said) for path in edited.keys() & self.interfaces.keys()
               for name, said in edited[path][1].items()):
            self.printed = self.stop()
            errors = self.start(self.capture)
            return not errors, errors
        self.interfaces |= edited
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
        """Stops the live process cleanly and returns its `(stdout, stderr)`, after those of the ones before it."""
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
        (first, errors), self.printed = self.printed, ("", "")
        return first + (out or ""), errors + (err or "")
