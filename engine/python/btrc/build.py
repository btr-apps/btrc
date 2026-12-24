"""Builds a package. This module decides, from one stat of each file, whether anything changed
since the package's last build. Only when something did does it load the rest of the engine (run.py
and the queries on top of it), so a build that changes nothing imports nothing but `os`, `sys`, `time`
and `marshal`.
"""

import marshal
import os
import sys
import time

ENGINE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(ENGINE)))
META = os.path.join(ROOT, "spec", "schema.btrd")
LANGUAGE = os.path.join(ROOT, "spec")

# Environment the C compiler reads besides its arguments: Nix's compiler wrapper takes flags from some of
# these, and others say where headers, libraries and programs are, so they're part of the compiler's identity.
COMPILER_ENVIRONMENT = ("BTRC_CC", "NIX_CFLAGS", "NIX_LDFLAGS", "NIX_CC", "NIX_HARDENING", "SDKROOT", "DEVELOPER_DIR",
                        "MACOSX_DEPLOYMENT_TARGET", "CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH")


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
        self.package, self.language, self.roots, self.target, self.profile, self.check_only = (
            package, language, (package,), target, profile, check_only)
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
    last = read_state(state_path(package, resolved, profile))[0] if resolved and not check_only else None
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
    lock = None if check_only else alone(os.path.join(package, "build"))
    try:
        return Program(package, store, jobs, inputs, keep_days * 86400, last).run(started)
    finally:
        if lock is not None:
            os.close(lock)


def alone(folder: str) -> int:
    """Waits until no other build writes to this folder. The next one waits until the file that this returns is closed,
    and the system closes it when the process dies."""
    os.makedirs(folder, exist_ok=True)
    path, tries, refused = os.path.join(folder, "lock"), 0, 0
    lock = None if os.name == "nt" else os.open(path, os.O_CREAT | os.O_RDWR)
    while True:
        try:
            if lock is None:  # Windows deletes the file when it's closed, and until then nobody else can make it
                return os.open(path, os.O_CREAT | os.O_EXCL | os.O_TEMPORARY)
            os.lockf(lock, os.F_TLOCK, 0)
            return lock
        except (FileExistsError, BlockingIOError, PermissionError) as error:
            # Windows deletes the file of a build that has ended, and refuses it (errno 13) until that is done. A folder
            # where nobody can write refuses it every time.
            refused = refused + 1 if isinstance(error, PermissionError) else 0
            if refused == 20:
                raise
            tries += 1
            if tries == 100:
                print("waiting for another build of this package", file=sys.stderr)
            time.sleep(0.015)


def unchanged(last: dict, inputs: Inputs, store: str, target: str, profile: str = "") -> bool:
    """Whether every file the last build read or wrote is as it left them. As in git's index, a file
    stamped no earlier than the record counts as changed, so an edit in the same clock tick as the
    last build is never missed."""
    compiles = last.get("compiles", True)
    cur_env = (inputs.environment if compiles else
               ({"SDKROOT": os.environ.get("SDKROOT", "")} if last.get("environment") else {}))
    if (last["roots"][-1] != inputs.package  # a copy of a package can have the build folder of another
            or last.get("store") != store or last.get("target", "") != target or last.get("profile", "") != profile
            or last.get("list") != inputs.files(compiles)
            or last.get("environment") != cur_env
            or any(os.path.exists(p) for p in last.get("absent_inputs", ()))):
        return False
    saved = last["saved"]
    for stamps in (last["inputs"], last["outputs"], last["watched"], last["tools"][0]):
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


def tagged(*parts: str) -> str:
    return ".".join(filter(None, parts))


def state_path(package: str, target: str = "", profile: str = "") -> str:
    return os.path.join(package, "build", tagged("state", target, profile))


def read_state(path: str, whole: bool = False) -> tuple:
    """What the last build of a folder saved: the record of what it read, wrote and reported, and with `whole` its
    graph. They're one file, the length of the record, the record and the graph, so they're always of one build when
    several run at once."""
    try:
        with open(path, "rb") as file:
            record = marshal.loads(file.read(int.from_bytes(file.read(8), "little")))
            return record, marshal.loads(file.read()) if whole else None
    except (OSError, EOFError, ValueError, TypeError):
        return None, None


def stamp_of(file: str | int) -> list | None:
    """What shows that a file or a folder is another one now, or was written."""
    try:
        status = os.stat(file)
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns, status.st_ino]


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


def stdlib_files(folder: str = os.path.join(ROOT, "stdlib")) -> list[str]:
    """Each package file under `stdlib/`, and each folder on the way there, where there can be more of them."""
    file = os.path.join(folder, "package.btrd")
    if os.path.isfile(file) or not os.path.isdir(folder):
        return [file]
    inside = sorted(each.path for each in os.scandir(folder) if each.is_dir(follow_symlinks=False))
    return [folder, *(path for each in inside for path in stdlib_files(each) if os.path.basename(each) != "build")]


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
