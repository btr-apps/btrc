"""Builds a package. This module decides, from one stat of each file, whether anything changed
since the package's last build. Only when something did does it load the rest of the engine (run.py
and the queries on top of it), so a build that changes nothing imports nothing but `os`, `time` and
`marshal`.
"""

import marshal
import os
import time

ENGINE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(ENGINE)))
META = os.path.join(ROOT, "spec", "schema.btrd")
LANGUAGE = os.path.join(ROOT, "spec")

# Environment the C compiler reads besides its arguments: Nix's compiler wrapper takes flags from
# these, so they're part of the compiler's identity.
COMPILER_ENVIRONMENT = ("BTRC_CC", "NIX_CFLAGS", "NIX_LDFLAGS", "NIX_CC", "NIX_HARDENING",
                        "SDKROOT", "MACOSX_DEPLOYMENT_TARGET")


class Step:
    __slots__ = ("stage", "name", "ran")

    def __init__(self, stage: str, name: str, ran: bool):
        self.stage, self.name, self.ran = stage, name, ran


class Result:
    __slots__ = ("steps", "diagnostics", "executable", "files_read", "lookups", "seconds", "in_workers", "outputs")

    def __init__(self, steps, diagnostics, executable, files_read, lookups, seconds, in_workers=0, outputs=()):
        self.steps: list[Step] = steps
        self.diagnostics: list[str] = diagnostics
        self.executable: str | None = executable
        self.files_read: int = files_read  # source files read from disk
        self.lookups: int = lookups  # jobs looked up in the cache
        self.seconds: float = seconds
        self.in_workers: int = in_workers  # jobs run in subinterpreter workers
        self.outputs: tuple[str, ...] = tuple(outputs)  # emitted target output files (for non-linked targets)

    def ran(self) -> list[str]:
        return [f"{step.stage} {step.name}" for step in self.steps if step.ran]


class Inputs:
    """Every file a build reads: the engine, the language, each package's sources and the C compiler."""

    def __init__(self, package: str, language: str, target: str = "", profile: str = "", check_only: bool = False):
        self.language, self.roots, self.target, self.profile, self.check_only = (
            language, (package,), target, profile, check_only)
        python = sorted(engine_files(ENGINE))
        btrd = sorted(p for p in sources(language, language, (".btrd",)) if p != os.path.join(language, "schema.btrd"))
        self.engine = python + [META] + btrd
        # What each engine file is called in the engine's identity, the same in every checkout.
        self.labels = {**{p: os.path.relpath(p, ENGINE) for p in python},
                       **{p: os.path.relpath(p, language) for p in btrd}, META: os.path.basename(META)}
        self.suffixes: tuple = ()
        self.packages: list[tuple] = []
        self._cc: str | None = None
        self._cc_done = False
        self._env: dict[str, str] | None = None

    @property
    def cc(self) -> str | None:
        if not self._cc_done:
            self._cc, self._cc_done = resolve_cc(), True
        return self._cc

    @property
    def environment(self) -> dict[str, str]:
        if self._env is None:
            self._env = {k: v for k, v in os.environ.items() if k.startswith(COMPILER_ENVIRONMENT)}
        return self._env

    def find(self, suffixes: tuple | list, roots: tuple | list | None = None) -> None:
        """Lists each package's sources: its files that end in one of `suffixes`. `roots` are the
        folders of the package and of the packages it depends on, with the package last."""
        self.suffixes, self.roots = tuple(suffixes), tuple(roots or self.roots)
        self.packages = [
            (root, sorted(sources(root, root, self.suffixes)) + [
                p for name in ("btrc.toml", "btrc.lock") if os.path.isfile(p := os.path.join(root, name))
            ] if os.path.isdir(root) else [])
            for root in self.roots
        ]

    def files(self, compiles: bool = True) -> list[str]:
        return self.engine + [path for _, paths in self.packages for path in paths] + (
            [self.cc] if compiles and self.cc else [])


def build(package, store, jobs: int = 1, language=LANGUAGE, keep_days: float = 30, target: str = "",
          profile: str = "", check_only: bool = False) -> Result:
    started = time.perf_counter()
    package, store, language = (os.path.realpath(path) for path in (package, store, language))
    resolved = target or read_default_target(package)
    last = None if check_only else (read_record(package, resolved, profile) if resolved else None)
    inputs = Inputs(package, language, target, profile, check_only)
    # The extension of a package's source files comes from the language, which this module doesn't
    # read: the last build recorded it, and a build that has work to do reads it again.
    suffixes = last and last.get("suffixes")
    if suffixes and not check_only:
        inputs.find(suffixes, last.get("roots"))
        if last is not None and unchanged(last, inputs, store, resolved, profile):
            steps = [Step(stage, name, False) for stage, name in last["steps"]]
            return Result(steps, last["diagnostics"], last["executable"], 0, 0, time.perf_counter() - started,
                          outputs=last.get("outputs_list", ()))
    from .program import Program
    return Program(package, store, jobs, inputs, keep_days * 86400, last).run(started)


def unchanged(last: dict, inputs: Inputs, store: str, target: str, profile: str = "") -> bool:
    """Whether every file the last build read or wrote is as it left them. As in git's index, a file
    stamped no earlier than the record counts as changed, so an edit in the same clock tick as the
    last build is never missed."""
    compiles = last.get("compiles", True)
    cur_env = (inputs.environment if compiles else
               ({"SDKROOT": os.environ.get("SDKROOT", "")} if last.get("environment") else {}))
    if (last.get("store") != store or last.get("target", "") != target or last.get("profile", "") != profile
            or last.get("list") != inputs.files(compiles)
            or last.get("environment") != cur_env
            or any(os.path.exists(p) for p in last.get("absent_inputs", ()))):
        return False
    saved = last["saved"]
    for stamps in (last["inputs"], last["outputs"]):
        for path, stamp in stamps.items():
            try:
                status = os.stat(path)
            except OSError:
                return False
            if status.st_size != stamp[0] or status.st_mtime_ns != stamp[1] or status.st_ino != stamp[2] \
                    or status.st_mtime_ns >= saved:
                return False
    return True


def read_default_target(package: str) -> str:
    try:
        with open(os.path.join(package, "build", "default-target"), "rb") as file:
            return file.read().decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def write_default_target(package: str, target: str) -> None:
    path = os.path.join(package, "build", "default-target")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "wb") as file:
        file.write(target.encode("ascii"))
    os.replace(tmp, path)


def tagged(*parts: str) -> str:
    return ".".join(filter(None, parts))


def record_path(package: str, target: str = "", profile: str = "") -> str:
    return os.path.join(package, "build", tagged("last-build", target, profile))


def read_record(package: str, target: str = "", profile: str = "") -> dict | None:
    """What the last build saved, if it built this folder: a copy of a package can have the build folder of another."""
    try:
        with open(record_path(package, target, profile), "rb") as file:
            record = marshal.loads(file.read())
    except (OSError, EOFError, ValueError, TypeError):
        return None
    return record if isinstance(record, dict) and record.get("roots", [""])[-1] == package else None


def write_record(package: str, record: dict, target: str = "", profile: str = "") -> None:
    """Saves what this build read, wrote and reported, in the package's build directory."""
    path = record_path(package, target, profile)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = f"{path}.{os.getpid()}"
    with open(temporary, "wb") as file:
        marshal.dump(record, file)
    os.replace(temporary, path)


def engine_files(directory: str):
    """The engine's Python files: those in its folder and in the folders inside it."""
    for entry in os.scandir(directory):
        if entry.name.endswith(".py"):
            yield entry.path
        elif entry.is_dir() and not entry.name.startswith(("_", ".")):
            yield from engine_files(entry.path)


def sources(directory: str, root: str, suffixes: tuple):
    """The files under a folder that end in one of `suffixes`, leaving out the folder's build directory."""
    for entry in os.scandir(directory):
        if entry.is_dir():
            if not (directory == root and entry.name == "build"):
                yield from sources(entry.path, root, suffixes)
        elif entry.name.endswith(suffixes):
            yield entry.path


def executable_on_path(name: str) -> str | None:
    """The file `name` runs, as the shell would find it, with links resolved."""
    for directory in os.environ.get("PATH", os.defpath).split(os.pathsep):
        path = os.path.join(directory, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return os.path.realpath(path)
    return None


def resolve_cc() -> str | None:
    """Resolves the active C compiler from `BTRC_CC` (path or name on PATH) or default `cc`."""
    custom = os.environ.get("BTRC_CC", "").strip()
    if not custom:
        return executable_on_path("cc")
    if os.sep in custom:
        return os.path.realpath(custom) if os.path.isfile(custom) and os.access(custom, os.X_OK) else None
    return executable_on_path(custom)
