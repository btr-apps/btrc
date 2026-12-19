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
PRELUDE = os.path.join(ROOT, "stdlib", "Core")
LANGUAGE = os.path.join(ROOT, "language")
SOURCES = (".btrc", ".btrd")

# Environment the C compiler reads besides its arguments: Nix's compiler wrapper takes flags from
# these, so they're part of the compiler's identity.
COMPILER_ENVIRONMENT = ("NIX_CFLAGS", "NIX_LDFLAGS", "NIX_CC", "NIX_HARDENING", "SDKROOT", "MACOSX_DEPLOYMENT_TARGET")


class Step:
    __slots__ = ("stage", "unit", "ran")

    def __init__(self, stage: str, unit: str, ran: bool):
        self.stage, self.unit, self.ran = stage, unit, ran


class Result:
    __slots__ = ("steps", "diagnostics", "executable", "files_read", "lookups", "seconds", "in_workers")

    def __init__(self, steps, diagnostics, executable, files_read, lookups, seconds, in_workers=0):
        self.steps: list[Step] = steps
        self.diagnostics: list[str] = diagnostics
        self.executable: str | None = executable
        self.files_read: int = files_read  # source files read from disk
        self.lookups: int = lookups  # units looked up in the store
        self.seconds: float = seconds
        self.in_workers: int = in_workers  # units run in subinterpreter workers

    def ran(self) -> list[str]:
        return [f"{step.stage} {step.unit}" for step in self.steps if step.ran]


class Inputs:
    """Every file a build reads: the engine, the language, each package's sources and the C compiler."""

    def __init__(self, package: str, language: str):
        self.language = language
        features = os.path.join(language, "features")
        btrd = [os.path.join(language, name) for name in os.listdir(language) if name.endswith(".btrd")]
        if os.path.isdir(features):
            btrd += [os.path.join(features, name) for name in os.listdir(features) if name.endswith(".btrd")]
        self.engine = sorted(engine_files(ENGINE)) + sorted(btrd)
        # What each engine file is called in the engine's identity, the same in every checkout.
        self.labels = {path: os.path.relpath(path, ENGINE if path.endswith(".py") else language) for path in self.engine}
        self.packages = [(root, sorted(sources(root, root))) for root in (PRELUDE, package)]
        self.cc = executable_on_path("cc")
        self.environment = {name: value for name, value in os.environ.items() if name.startswith(COMPILER_ENVIRONMENT)}

    def files(self) -> list[str]:
        return self.engine + [path for _, paths in self.packages for path in paths] + ([self.cc] if self.cc else [])


def build(package, store, jobs: int = 1, language=LANGUAGE, keep_days: float = 30) -> Result:
    started = time.perf_counter()
    package, store, language = (os.path.realpath(path) for path in (package, store, language))
    inputs = Inputs(package, language)
    last = read_record(package)
    if last is not None and unchanged(last, inputs, store):
        steps = [Step(stage, unit, False) for stage, unit in last["steps"]]
        return Result(steps, last["diagnostics"], last["executable"], 0, 0, time.perf_counter() - started)
    from .pipeline import Pipeline
    return Pipeline(package, store, jobs, inputs, keep_days * 86400, last).run(started)


def unchanged(last: dict, inputs: Inputs, store: str) -> bool:
    """Whether every file the last build read or wrote is as it left them. As in git's index, a file
    stamped no earlier than the record counts as changed, so an edit in the same clock tick as the
    last build is never missed."""
    if last.get("store") != store or last.get("list") != inputs.files() or last["environment"] != inputs.environment:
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


def record_path(package: str) -> str:
    return os.path.join(package, "build", "last-build")


def read_record(package: str) -> dict | None:
    try:
        with open(record_path(package), "rb") as file:
            record = marshal.loads(file.read())
    except (OSError, EOFError, ValueError, TypeError):
        return None
    return record if isinstance(record, dict) else None


def write_record(package: str, record: dict) -> None:
    """Saves what this build read, wrote and reported, in the package's build directory."""
    path = record_path(package)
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


def sources(directory: str, root: str):
    """The btrc and btrd files under a package, leaving out its build directory."""
    for entry in os.scandir(directory):
        if entry.is_dir():
            if not (directory == root and entry.name == "build"):
                yield from sources(entry.path, root)
        elif entry.name.endswith(SOURCES):
            yield entry.path


def executable_on_path(name: str) -> str | None:
    """The file `name` runs, as the shell would find it, with links resolved."""
    for directory in os.environ.get("PATH", os.defpath).split(os.pathsep):
        path = os.path.join(directory, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return os.path.realpath(path)
    return None
