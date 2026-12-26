"""Builds a package. This module decides, from one stat of each file, whether anything changed
since the package's last build. Only when something did does it load the rest of the engine (run.py
and the queries on top of it), so a build that changes nothing imports nothing but `os`, `sys`, `time`
and `marshal`.
"""

import hashlib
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
COMPILER_ENVIRONMENT = ("BTRC_CC", "BTRC_AR", "NIX_CFLAGS", "NIX_LDFLAGS", "NIX_CC", "NIX_HARDENING", "SDKROOT",
                        "DEVELOPER_DIR", "MACOSX_DEPLOYMENT_TARGET", "CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH",
                        "LIBRARY_PATH", "PKG_CONFIG")

# How a file begins that btrc keeps for itself, in a store or in a build folder. What begins in another way counts as
# not there, so this is another number whenever one of those files has something else in it.
FORM = b"btrc 4.%d\n" % marshal.version
HEAD = len(FORM) + 56  # with the lengths of the three parts and the hash of the second
UNLOCKED: set[str] = set()  # the packages of which this process said that nothing keeps other builds apart


class Step:
    __slots__ = ("stage", "name", "ran")

    def __init__(self, stage: str, name: str, ran: bool):
        self.stage, self.name, self.ran = stage, name, ran


class Result:
    __slots__ = ("steps", "diagnostics", "executable", "files_read", "lookups", "seconds", "in_workers", "outputs",
                 "why")

    def __init__(self, steps, diagnostics, executable, files_read, lookups, seconds, in_workers=0, outputs=(),
                 why=""):
        self.steps, self.diagnostics, self.executable = steps, diagnostics, executable
        self.files_read, self.lookups, self.seconds = files_read, lookups, seconds
        self.in_workers, self.outputs, self.why = in_workers, tuple(outputs), why

    def ran(self) -> list[str]:
        return [f"{step.stage} {step.name}" for step in self.steps if step.ran]


class Inputs:
    """Every file a build reads: the engine, the language, each package's sources and the C compiler."""

    def __init__(self, package: str, language: str, target: str = "", profile: str = "", check_only: bool = False,
                 processor: str = ""):
        self.package, self.language, self.roots, self.target, self.profile, self.check_only, self.processor = (
            package, language, (package,), target, profile, check_only, processor)
        python = sorted(sources(ENGINE, ENGINE, (".py",)))
        schemas = tuple(os.path.join(language, name) for name in ("schema" + os.sep, "schema.btrd"))
        btrd = sorted(p for p in sources(language, language, (".btrd", ".toml")) if not p.startswith(schemas))
        schema = [META, *sorted(sources(META[:-5], META[:-5], (".btrd", ".toml")))]
        # What writes a target's files belongs to the engine, although it's a program in btrc.
        writer = sorted(file for name in ("shader-writer", "tool-requests")
                        for folder in [os.path.join(ROOT, "tools", name)] for file in sources(folder, folder, ("",)))
        self.engine, self.from_language, self.from_schema = python + writer + schema + btrd, btrd, schema
        self.suffixes, self.packages, self.cc = (), [], resolve_cc()
        self.environment = {name: value for name, value in os.environ.items() if name.startswith(COMPILER_ENVIRONMENT)}

    def find(self, suffixes: tuple | list, roots: tuple | list | None = None) -> None:
        """Lists each package's sources: its files that end in one of `suffixes`. `roots` are the
        folders of the package and of the packages it depends on, with the package last."""
        self.suffixes, self.roots = tuple(suffixes), tuple(roots or self.roots)
        self.packages = [
            (root, sorted(sources(root, root, self.suffixes)) if os.path.isdir(root) else []) for root in self.roots
        ]

    def labels(self) -> dict[str, str]:
        """What each engine file is called in the engine's identity, the same in every checkout."""
        return {**{p: os.path.relpath(p, ENGINE) for p in self.engine},
                **{p: os.path.relpath(p, self.language) for p in self.from_language},
                **{p: os.path.relpath(p, os.path.dirname(META)) for p in self.from_schema}}

    def files(self, compiles: bool = True) -> list[str]:
        return self.engine + [path for _, paths in self.packages for path in paths] + (
            self.cc[:1] if compiles and self.cc else [])


def build(package, store, jobs: int = 1, language=LANGUAGE, keep_days: float = 30, target: str = "",
          profile: str = "", check_only: bool = False, processor: str = "", only_look: bool = False) -> Result | None:
    """Builds a package. With `only_look` it does nothing but look: the last build's result, if that still holds."""
    started = time.perf_counter()
    package, store, language = (os.path.realpath(path) for path in (package, store, language))
    lock = seen = None
    try:
        while True:
            named = target or read_target(os.path.join(package, "build", "default-target"))
            st = state_path(package, joined(named, processor), profile) if named and not check_only else None
            before, seen = seen, st and stamp_of(st)
            if before and before == seen:  # no other build has finished since it looked
                break
            last = kept(st, trust=store)[0] if st else None
            inputs = Inputs(package, language, target, profile, check_only, processor)
            # The extension of a package's source files comes from the language, which this module doesn't
            # read: the last build recorded it, and a build that has work to do reads it again.
            if last is not None:
                inputs.find(last["suffixes"], last["roots"])
                if unchanged(last, inputs, store, joined(named, processor), profile):
                    steps = [Step(stage, name, False) for stage, name in last["steps"]]
                    return Result(steps, last["diagnostics"], last["executable"], 0, 0,
                                  time.perf_counter() - started, outputs=last["outputs_list"], why=last["why"])
            if only_look:
                return None
            if check_only or lock is not None:
                break
            lock = alone(package)  # and then it looks again: the build that it waited for can have done its work
        from .program import Program
        return Program(package, store, jobs, inputs, keep_days * 86400, last).run(started)
    finally:
        if lock is not None:
            os.close(lock)


def alone(package: str) -> int:
    """Waits until no other build writes to a package's build folder. The next one waits until the file that this
    returns is closed, and the system closes it when the process dies. It keeps processes apart, and not two threads of
    one process that build the same package. All targets and profiles have one lock, since the profiles of a target
    share `build/bindings`."""
    os.makedirs(os.path.join(package, "build"), exist_ok=True)
    path, tries, refused = os.path.join(package, "build", "lock"), 0, 0
    lock = None if os.name == "nt" else os.open(path, os.O_CREAT | os.O_RDWR)
    while True:
        try:
            if lock is not None:
                os.lockf(lock, os.F_TLOCK, 0)
                return lock
            # Windows deletes no file that a process has open. So this deletes what a build left that has ended, and
            # only one process can make the file again.
            if os.path.exists(path):
                os.unlink(path)
            return os.open(path, os.O_CREAT | os.O_EXCL)
        except (BlockingIOError, PermissionError, FileExistsError, FileNotFoundError) as error:
            # Windows' error 32 is a file that a process has open. It refuses one that is being deleted too, but not for
            # long, and a folder where nobody can write each time.
            shut = lock is None and isinstance(error, PermissionError) and error.winerror != 32
            refused = refused + 1 if shut else 0
            if refused == 20:
                raise
            tries += 1
            if tries == 100:
                print(f"waiting for another build of {package}", file=sys.stderr)
            time.sleep(0.015)
        except OSError as error:  # a network drive can have no locks
            if lock is None:
                raise
            if package not in UNLOCKED:
                UNLOCKED.add(package)
                print(f"{error.strerror}: nothing keeps another build of {package} apart from this one",
                      file=sys.stderr)
            return lock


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
            or any(os.path.exists(p) for p in last.get("absent_inputs", ()))
            or any(folder_of(p) != folder for p, folder in last["folders"].items())):
        return False
    return not any((now := stamp_of(p)) != (s and s[:3]) or now and now[1] >= last["saved"]
                   for stamps in (last["inputs"], last["outputs"], last["watched"], last["tools"][0])
                   for p, s in stamps.items())


def tagged(*parts: str) -> str:
    return ".".join(filter(None, parts))


def joined(*parts: str) -> str:
    """The name of the folders with what a build made for this target, processor and profile."""
    return "-".join(filter(None, parts))


def state_path(package: str, target: str = "", profile: str = "") -> str:
    return os.path.join(package, "build", tagged("state", target, profile))


def state_key(store: str | os.PathLike, state: bytes) -> str:
    """The file with which a store says that it wrote a state. The state itself is in the package's folder, which can
    come from somebody else, and which can be moved. The name is the hash of the part in front, which has the hash of
    the rest in it, so a build with nothing to do reads and checks only that part."""
    front = HEAD + int.from_bytes(state[len(FORM):len(FORM) + 8])
    return os.path.join(store, "states", hashlib.sha256(state[:front]).hexdigest())


def read_target(path: str) -> str | None:
    try:
        with open(path, "rb") as file:
            text = file.read(65).decode("ascii").strip()
        return text if 0 < len(text) < 64 and all(c.isalnum() or c in "_-" for c in text) else None
    except (OSError, UnicodeDecodeError):
        return None


class Damaged(ValueError):
    """A piece of a file isn't what was written there."""


def packed(value, more=None, pieces: dict[str, tuple] | None = None) -> bytes:
    """What `kept` reads: a value, a second one that not every reader needs, and pieces that `opened` reads, each with
    its hash. In one file they are always of one build, when several run at once. A piece that `kept` left in another
    file stays there."""
    pieces = pieces or {}
    first, second = marshal.dumps(value), marshal.dumps((more, [(name, data if type(data) is tuple else len(
        data), hash) for name, (data, hash) in pieces.items()]))
    third = b"".join(data for data, _ in pieces.values() if type(data) is not tuple)
    sizes = (len(each).to_bytes(8) for each in (first, second, third))
    return b"".join((FORM, *sizes, hashlib.sha256(second).digest(), first, second, third))


def kept(path: str | os.PathLike, whole: bool = False, trust: str | os.PathLike | None = None,
         there: bool = False) -> tuple:
    """The value that this version of btrc keeps in a file, and with `whole` the second one with the pieces. Both are
    None if the file isn't there, if another version wrote it, if a part of it is missing or is another one, or if
    `trust` is a store that didn't write it. Nothing in a part is used before the part is checked: the store knows the
    first one, which has the hash of the second, which has that of each piece. The file is read once, here. What is
    hashed and what is unpacked later are the same bytes in memory, whatever happens to the file. With `there` the
    pieces stay in the file, and each is its path, its place and its size, for `opened` to read."""
    try:
        with open(path, "rb") as file:
            head = file.read(HEAD)
            sizes = [int.from_bytes(head[at:at + 8]) for at in range(len(FORM), HEAD - 32, 8)]
            if not head.startswith(FORM) or os.stat(file.fileno()).st_size != HEAD + sum(sizes):
                return None, None
            front, rest = head + file.read(sizes[0]), memoryview(
                file.read(sizes[1] if there else -1) if whole else b"")
        if (trust is None or os.path.exists(state_key(trust, front))) and (
                not whole or hashlib.sha256(rest[:sizes[1]]).digest() == head[-32:]):
            if not whole:
                return marshal.loads(front[HEAD:]), None
            (more, index), pieces, at = marshal.loads(rest[:sizes[1]]), {}, sizes[1]
            for name, size, hash in index:
                if type(size) is tuple:  # it's in another file already
                    pieces[name] = size, hash
                else:
                    pieces[name] = (str(path), HEAD + sizes[0] + at, size) if there else rest[at:at + size], hash
                    at += size
            return marshal.loads(front[HEAD:]), (more, pieces)
    except (OSError, EOFError, ValueError, TypeError, MemoryError):
        pass
    return None, None


def opened(piece: tuple):
    """What is in one of the pieces that `kept` returned: the bytes that are hashed here are those that are unpacked."""
    data, hash = piece
    if type(data) is tuple:
        path, place, size = data
        try:
            with open(path, "rb") as file:
                file.seek(place)
                data = file.read(size)
        except OSError:
            data = b""
    if hashlib.sha256(data).digest() != hash:
        raise Damaged("the saved graph is damaged")
    return marshal.loads(data)


def stamp_of(file: str | int) -> list | None:
    """What shows that a file or a folder is another one now, or was written."""
    try:
        status = os.stat(file)
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns, status.st_ino]


def folder_of(path: str) -> tuple | None:
    """Which folder a path leads to: its inode and its device. What is in it doesn't matter."""
    return os.stat(path)[1:3] if os.path.isdir(path) else None


def sources(directory: str, root: str, suffixes: tuple):
    """The files under a folder that end in one of `suffixes`, leaving out the folder's build directory."""
    for entry in os.scandir(directory):
        if entry.is_dir(follow_symlinks=False):
            if not (directory == root and entry.name == "build"):
                yield from sources(entry.path, root, suffixes)
        elif entry.name.endswith(suffixes):
            yield entry.path


def stdlib_files(folder: str = os.path.join(ROOT, "stdlib")) -> list[str]:
    """The folders under `stdlib/`, each with the manifest that is in it or can come to be in it."""
    inside = sorted(each.path for each in os.scandir(folder) if each.is_dir(follow_symlinks=False)
                    and each.name != "build") if os.path.isdir(folder) else []
    return [folder, os.path.join(folder, "btrc.toml"), *(path for each in inside for path in stdlib_files(each))]


def executable_on_path(name: str) -> str | None:
    """The file `name` runs, as the shell would find it, with links resolved."""
    for directory in [""] if os.sep in name else os.environ.get("PATH", os.defpath).split(os.pathsep):
        path = os.path.join(directory, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return os.path.realpath(path)
    return None


def resolve_cc() -> list[str] | None:
    """The C compiler in `BTRC_CC`, a path or a name on the PATH and the arguments that it always gets, or else `cc`."""
    custom = os.environ.get("BTRC_CC", "").strip() or "cc"
    return next(([found, *rest] for name, *rest in ([custom], custom.split()) if (found := executable_on_path(name))),
                None)


if __name__ == "__main__":  # `tool` in tools.py builds with this: it prints where the program is, or what is wrong
    result = build(sys.argv[1], sys.argv[2], os.cpu_count() or 1, profile="release")
    print(result.executable or "")
    print("\n".join(result.diagnostics) or result.why, file=sys.stderr)
    sys.exit(result.executable is None or bool(result.diagnostics))
