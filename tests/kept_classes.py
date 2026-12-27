"""Runs tests again only if something that they read has changed since they last passed.

    python3 -B tests/kept_classes.py run tests.test_a.ClassName     runs a class, or one test of it, as `python3 -m unittest -v` does,
                                                                    and keeps what it read
    python3 -B tests/kept_classes.py list <times> [test_a ...]      prints what has to run, and what took longest first
    python3 -B tests/kept_classes.py why tests.test_a.ClassName     what it read the last time, and what of that has changed

`run` watches what the process opens and lists and which programs it starts, and so do the processes that it forks. What has passed goes
into a file with a hash of the content of each. `list` leaves out a test when a record that names it says the same as the repository does
now. No time is compared, so checkouts and branches can share the folder, which BTRC_KEPT_CLASSES names.

What a test needs is in units: a file, the names in a folder, the whole of `engine/` or `spec/`, a package of `stdlib/` or `tools/`. A build
opens every file of the packages that it uses, but the engine never reads a module that nothing in the program leads to. Its steps name those
that it has read, so only these count, with the manifests and the names of all files. Of the world outside it is
the system's version, the variables that btrc and compilers look at, each program and library that it starts or loads, and what it found
with a pattern, such as the headers in the Nix store. A file or a program that wasn't there when it asked counts too.

No program that a test starts is watched. For one in Python, what it can reach counts: the engine, the language, the tools that the engine
runs, and each library package that the packages in its arguments name, with all that those use, or all of `stdlib/` if it has no package
there. For a tool of btrc it is that tool with what it uses. A program that a test has built counts by the build, which is watched, and by
the files of the repository that its arguments and its source name. Of any other program it is the program itself, and all of the repository
for one that searches there, such as git or grep. So nobody sees what such a program finds by itself outside of the repository, a file that
it makes up the name of, or a server that it asks.

A test that skips itself while it runs always runs, since nothing else shows whether it still has to. So does one with a line
`RUNS_ALWAYS = "why"` in its class or file. `READS = ["docs"]` there names what this can't see: what a program reads that isn't named in
its arguments or its source.

A class that took more than LONG seconds is divided, so that its tests run side by side. One with a common start is after ALIKE,
unless a line `EACH_ALONE = True` in it says that its tests share nothing that took time.
BTRC_FORGET=1 lists every test. The run that decides about a release uses it.
"""

from __future__ import annotations

import ast
import collections
import contextlib
import functools
import glob
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("BTRC_KEPT_ROOT") or Path(__file__).resolve().parents[1])
KEPT = Path(os.environ.get("BTRC_KEPT_CLASSES") or "~/.cache/btrc/kept-classes").expanduser()
RECORDS = 8  # of the same tests, for as many branches
LONG, ALIKE = 60, 600  # seconds. Tests with a common start often share a store too, and alone each fills its own.
IGNORED = {"build", "__pycache__", ".git", ".suite", ".ruff_cache"}
# The packages of tools/ that the engine itself runs. Those behind a command of btrc-build are in `TOOLS` of its cli.py.
RUN_BY_ENGINE = ("binder", "declarations", "declaration-readers", "formatter", "packages", "shader-writer", "tool-requests")
IN_STORE = re.compile(r"(?P<package>(?P<store>.*)/tools/\w{16,}/(?P<name>[\w-]+))(/build/|$)")  # a tool in the copy that a store has of tools/
# Variables that say where something is kept, and not what a test finds.
PLACES = {"BTRC_SHARED_STORE", "BTRC_TOOL_STORE", "BTRC_JOB_TIMES", "BTRC_KEPT_CLASSES", "BTRC_KEPT_ROOT", "BTRC_KEPT_STATE", "BTRC_FORGET",
          "BTRC_DEVICES_HOME", "BTRC_DEVICES_PORT", "BTRC_SUITE_PHONES", "BTRC_SUITE_MEMORY"}
WORLD = ("PATH", "SDKROOT", "DEVELOPER_DIR", "LANG", "LC_ALL", "DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "LD_LIBRARY_PATH")


def hidden(path: str) -> bool:
    """Whether a place outside of the repository is no need: what tests write, and what the system makes up."""
    ours = [os.environ[each] for each in PLACES if each in os.environ and each != "BTRC_KEPT_ROOT"]
    return path.startswith(("/dev/", "/proc/", "/sys/", tempfile.gettempdir(), os.path.realpath(tempfile.gettempdir()), str(KEPT),
                            os.path.expanduser("~/.cache/btrc/store/"), os.path.expanduser("~/.cache/btrc/devices/"), *(each for each in ours if os.path.isabs(each))))


# What a class reads: lines of JSON in one file, from its process and from those that it forks.

class Watch:
    """Notes what this process opens, lists and starts from now on. Nothing can take an audit hook away, so there's one for each process."""

    def __init__(self, log: Path):
        self.log, self.root, self.seen, self.busy = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND), str(ROOT) + os.sep, set(), False
        self.building = threading.local()  # what the build of this thread has opened, and its process
        sys.addaudithook(self.hook)
        sys.meta_path.insert(0, self)
        for name in ("stat", "lstat", "access"):  # these raise no event
            self.wrap(name, getattr(os, name))

    def wrap(self, name: str, asked) -> None:
        """Notes the paths for which a function of `os` says that nothing is there."""
        @functools.wraps(asked)
        def wrapped(path, *arguments, **options):
            try:
                found = asked(path, *arguments, **options)
            except OSError:
                self.absent(path, options)
                raise
            if found is False:
                self.absent(path, options)
            return found

        for each in (os.supports_dir_fd, os.supports_effective_ids, os.supports_fd, os.supports_follow_symlinks):
            if asked in each:
                each.add(wrapped)
        setattr(os, name, wrapped)

    def find_spec(self, name: str, path=None, target=None):
        """Wraps the engine's `build` when something imports it."""
        if name != "btrc.build":
            return None
        sys.meta_path.remove(self)
        found = importlib.util.find_spec(name)
        run = found.loader.exec_module

        def loaded(module) -> None:
            run(module)
            module.build = self.built(module.build)

        found.loader.exec_module = loaded
        return found

    def built(self, build):
        @functools.wraps(build)
        def wrapped(package, *arguments, **options):
            if getattr(self.building, "read", None) is not None:  # a tool, for a build that needs it
                return build(package, *arguments, **options)
            self.building.read, self.building.process, result = set(), os.getpid(), None
            try:
                result = build(package, *arguments, **options)
                return result
            finally:
                read, self.building.read = self.building.read, None
                if os.getpid() == self.building.process:
                    was, self.busy = self.busy, True
                    parsed = {step.name for step in result.steps if step.stage == "parse"} if result else set()
                    own = os.path.realpath(package) + os.sep
                    for each in read:
                        path = each.removeprefix(self.root)
                        self.note("file" if each.startswith(own) or read_by(path, parsed) else "unread", path)
                    self.busy = was
        return wrapped

    def absent(self, path, options: dict) -> None:
        if self.busy or options.get("dir_fd") is not None or not isinstance(path, (str, bytes, os.PathLike)):
            return
        self.busy = True
        path = os.path.abspath(os.fsdecode(path))
        if (path.startswith(self.root) or not hidden(path)) and not os.path.lexists(path):
            if not IGNORED & {*path.removeprefix(self.root).split("/")}:
                self.note("absent", path.removeprefix(self.root))
        self.busy = False

    def note(self, *what) -> None:
        if what not in self.seen:
            self.seen.add(what)
            os.write(self.log, json.dumps(what).encode() + b"\n")

    def hook(self, event: str, arguments: tuple) -> None:
        if event not in EVENTS or self.busy:
            return
        self.busy = True
        try:
            getattr(self, EVENTS[event])(*arguments)
        except (OSError, ValueError, TypeError):
            pass  # what the test itself will hear of
        finally:
            self.busy = False

    def opened(self, path, *_) -> None:
        if isinstance(path, (str, bytes, os.PathLike)):
            # `shutil.rmtree` opens names in a folder that it has open, and the event doesn't say which folder that is.
            if not os.path.isabs(path := os.fsdecode(path)) and called_by(sys._getframe(2), "shutil.py", "_rmtree"):
                return
            path = os.path.abspath(path)
            if not path.startswith(self.root):
                if not path.startswith("/nix/store/") and not hidden(path):
                    self.note("outside", path)
            elif not (path.startswith(self.root + "tools" + os.sep) and from_tools(sys._getframe(2))):
                if path.endswith(".btrc") and (read := getattr(self.building, "read", None)) is not None:
                    if self.building.process == os.getpid():
                        read.add(path)
                    else:  # a worker, which opens what the build has opened before
                        self.note("worker", os.path.relpath(path, ROOT))
                else:
                    self.note("file", os.path.relpath(path, ROOT))

    def listed(self, path=".", *_) -> None:
        if isinstance(path, (str, bytes, os.PathLike)):
            path, frame = os.path.abspath(os.fsdecode(path or ".")), sys._getframe(2)
            if (path + os.sep).startswith(self.root):
                # Which modules a process has is known, so a look for them is none.
                if not from_tools(frame) and not called_by(frame, "importlib._bootstrap_external>"):
                    self.note("names", os.path.relpath(path, ROOT))
            elif not (path + os.sep).startswith("/nix/store/") and not hidden(path):
                self.note("outside", path)

    def globbed(self, pattern, *_) -> None:
        if os.path.isabs(pattern := os.fsdecode(pattern)) and not pattern.startswith((self.root, tempfile.gettempdir())):
            self.note("pattern", pattern)

    def path_globbed(self, path, pattern) -> None:
        self.globbed(os.path.join(os.path.abspath(path), str(pattern)))

    def started(self, program, arguments, cwd=None, _environment=None) -> None:
        """The packages in its arguments and its own source are read now, since a test deletes them when it ends."""
        words = [os.fsdecode(each) for each in (arguments if isinstance(arguments, (list, tuple)) else [arguments])]
        program, cwd = shutil.which(os.fsdecode(program)) or os.fsdecode(program), os.path.abspath(os.fsdecode(cwd or "."))
        given = [Path(cwd, each) for each in words[1:] if each and not each.startswith("-") and len(each) < 1000]
        manifests = tuple((str(each), (each / "btrc.toml").read_text()) for each in given if (each / "btrc.toml").is_file())
        built = Path(program.partition("/build/")[0]) if "/build/" in program else None
        source = "\n".join(each.read_text(errors="replace") for each in sorted(built.rglob("*.btrc"))) if built and built.is_dir() else ""
        self.note("program", program, tuple(words), cwd, manifests, tuple(sorted({*named(" ".join([*words[1:], source]), cwd)})))

    def replaced(self, program, arguments, _environment=None) -> None:
        self.started(program, arguments)

    def loaded(self, name) -> None:
        if name and os.path.isabs(os.fsdecode(name)):
            self.opened(name)


EVENTS = {"open": "opened", "os.listdir": "listed", "os.scandir": "listed", "glob.glob": "globbed", "pathlib.Path.glob": "path_globbed",
          "pathlib.Path.rglob": "path_globbed", "subprocess.Popen": "started", "os.exec": "replaced", "os.posix_spawn": "replaced",
          "ctypes.dlopen": "loaded"}


def from_tools(frame) -> bool:
    """Whether the engine looks through tools/ for the name of the store's copy, which has all of them. Which one it runs is seen when that
    starts."""
    return called_by(frame, os.path.join("btrc", "tools.py"))


def called_by(frame, file: str, function: str = "") -> bool:
    """Whether one of the last calls is in a function of this file whose name begins so."""
    for _ in range(6):
        if frame is None:
            return False
        if frame.f_code.co_filename.endswith(file) and frame.f_code.co_name.startswith(function):
            return True
        frame = frame.f_back
    return False


def named(text: str, cwd: str) -> list[str]:
    """The files and folders of the repository that a text names."""
    beside = r"|\b(?:docs|engine|spec|stdlib|tests|tools)/[\w.+@/-]+" if Path(cwd).is_relative_to(ROOT) else ""
    found = {os.path.relpath(os.path.join(ROOT, each), ROOT) for each in re.findall(re.escape(str(ROOT)) + r"(?:/[\w.+@-]+)*" + beside, text)}
    return [each for each in found if (ROOT / each).exists()]


# Units of the repository

@functools.cache
def packages(folder: str) -> dict[str, tuple[str, dict]]:
    """The packages below a folder of the repository, by name: where each is, and its manifest."""
    found = {}
    for path in sorted((ROOT / folder).rglob("btrc.toml")):
        if not IGNORED & {*path.relative_to(ROOT).parts}:
            with contextlib.suppress(tomllib.TOMLDecodeError):
                manifest = tomllib.loads(path.read_text())
                found[manifest.get("package", {}).get("name", "")] = (path.parent.relative_to(ROOT).as_posix(), manifest)
    return found


def reached(manifest: dict, folder: Path, found: set[str]) -> set[str]:
    """The units of all that a package uses: packages of the library, and those in other folders."""
    for name in manifest.get("package", {}).get("stdlib", []):
        if (known := packages("stdlib").get(name)) and known[0] not in found:
            found.add(known[0])
            reached(known[1], ROOT / known[0], found)
    for each in manifest.get("dependencies", {}).values():
        if isinstance(each, dict) and "path" in each and (path := Path(os.path.realpath(folder / each["path"])) / "btrc.toml").is_file():
            inside = path.parent.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)
            if inside not in found:
                found.add(inside)
                reached(tomllib.loads(path.read_text()), path.parent, found)
    return {each for each in found if not os.path.isabs(each)}


def tool(name: str) -> set[str]:
    """The units of a package in tools/."""
    folder = ROOT / "tools" / name
    return {f"tools/{name}", "stdlib/Core"} | reached(tomllib.loads((folder / "btrc.toml").read_text()), folder, set())


@functools.cache
def roots() -> list[str]:
    """The folders that are units of their own, the longest first."""
    return sorted({"engine", "spec", *(place for folder in ("stdlib", "tools") for place, _ in packages(folder).values())}, key=len, reverse=True)


def unit(path: str) -> str:
    """The unit that a file is in, or the file itself. An engine's module that a test imports alone is a file."""
    return next((each for each in roots() if each != "engine" and (path + "/").startswith(each + "/")), path)


@functools.cache
def modules_in(folder: str) -> dict[str, set[str]]:
    """The names that the files of a package have as modules. In [platform] a file can have the name of another one."""
    manifest = tomllib.loads((ROOT / folder / "btrc.toml").read_text())
    name, found = manifest.get("package", {}).get("name", ""), {}
    for path in sorted((ROOT / folder).rglob("*.btrc")):
        found[path.relative_to(ROOT).as_posix()] = {".".join([name, *path.relative_to(ROOT / folder).with_suffix("").parts])}
    for each in manifest.get("platform", {}).get("modules", []):
        if "file" in each:
            found.setdefault(f"{folder}/{each['file']}", set()).add(each.get("module", ""))
    return found


def read_by(path: str, parsed: set[str]) -> bool:
    """Whether a build that has read these modules has read a file, or may have."""
    folder = unit(path)
    return not parsed or folder == path or not modules_in(folder).get(path) or not parsed.isdisjoint(modules_in(folder)[path])


def of_tool(program: str) -> set[str]:
    """The units of a tool that the engine has built: what that build has read."""
    found = IN_STORE.match(program)
    name, engine = found["name"], sys.modules.get("btrc.build")
    known = engine and engine.build.__wrapped__(found["package"], found["store"], profile="release", only_look=True)
    parsed = {step.name for step in known.steps if step.stage == "parse"} if known else set()
    found = set()
    for each in tool(name):
        found |= {f"{each}/btrc.toml", f"list:{each}", *(file for file in modules_in(each) if read_by(file, parsed))} if parsed else {each}
    return found


def imports(path: Path, found: set[str]) -> set[str]:
    """A Python file of the tests and those that it imports, followed through."""
    if not path.is_file() or (name := path.relative_to(ROOT).as_posix()) in found:
        return found
    found.add(name)
    for each in ast.walk(ast.parse(path.read_text())):
        names = [alias.name for alias in each.names] if isinstance(each, ast.Import) else [
            each.module or "", *(f"{each.module}.{alias.name}" for alias in each.names)] if isinstance(each, ast.ImportFrom) else []
        for part in names:
            for start in (ROOT, ROOT / "tests"):
                place = start.joinpath(*part.split("."))
                imports(place.with_suffix(".py"), found)
                imports(place / "__init__.py", found)
            if part.partition(".")[0] == "btrc":
                found |= {"engine", "spec"}
    return found


def of_python(words: list[str], cwd: str, manifests: list[list[str]], test: Path) -> set[str]:
    """What a Python program can reach that a test starts, which nothing watches."""
    found, rest = set(), words[1:]
    while rest and rest[0].startswith("-") and rest[0] not in ("-m", "-c"):
        rest = rest[2 if rest[0] in ("-X", "-W") else 1:]
    if not rest:
        return {"engine", "spec"}
    if rest[0] == "-c":
        code, rest = rest[1], rest[2:]
        if not re.search(r"\bbtrc\b", code):
            return {name for each in re.findall(r"^\s*(?:from|import) (\w+)", code, re.M) for name in imports(ROOT / "tests" / f"{each}.py", set())}
        found |= {"engine", "spec"}
    elif rest[0] == "-m":
        name, rest = rest[1], rest[2:]
        if name == "btrc.build" and rest and in_store(rest[0]):  # the engine builds a tool
            return {"engine", "spec"} | of_tool(rest[0])
        if name.partition(".")[0] != "btrc":
            for start in (Path(cwd), ROOT):
                place = start.joinpath(*name.split("."))
                for file in (place.with_suffix(".py"), place / "__init__.py", place / "__main__.py"):
                    if file.is_relative_to(ROOT):
                        imports(file, found)
            if not found:
                return found  # a module of Python itself
            return found | {unit(file.relative_to(ROOT).as_posix()) for file in (place.rglob("*") if place.is_dir() else ()) if file.is_file()}
    else:
        script, rest = Path(cwd, rest[0]), rest[1:]
        if not script.is_relative_to(ROOT):
            found |= {"engine", "spec"} if script.is_file() and re.search(r"\bbtrc\b", script.read_text(errors="replace")) else set()
        else:
            imports(script, found)
        if "engine" not in found:
            return found
    found |= {"engine", "spec", "stdlib/Core"}.union(*map(tool, RUN_BY_ENGINE))
    found |= {f"{place}/btrc.toml" for place, _ in packages("stdlib").values()}  # for the names
    known = re.search(r"^TOOLS = (\{.*?\})", (ROOT / "engine/python/btrc/cli.py").read_text(), re.M | re.S)
    for each in {*rest} & {*(tools := ast.literal_eval(known[1]) if known else {})}:
        found |= tool(tools[each])
    for folder, text in manifests:
        with contextlib.suppress(tomllib.TOMLDecodeError):
            found |= reached(tomllib.loads(text), Path(folder), set())
        if Path(folder).is_relative_to(ROOT):
            found.add(unit(os.path.relpath(folder, ROOT)))
    # A test can change the package afterwards, or name others in what it writes to the program.
    library = {*re.findall(r"\bLibrary(?:\.[A-Z]\w*)+", test.read_text())}
    for name, (_, manifest) in packages("stdlib").items():
        if any((each + ".").startswith(name + ".") for each in library):
            found |= {packages("stdlib")[name][0]} | reached(manifest, ROOT, set())
    return found if manifests else found | {place for place, _ in packages("stdlib").values()}


def in_store(path: str) -> bool:
    """Whether this is a tool in the copy that a store has of tools/."""
    found = IN_STORE.match(path)
    return bool(found) and (ROOT / "tools" / found["name"] / "btrc.toml").is_file()


def of_program(program: str, words: list[str], cwd: str, manifests: list[list[str]], names: list[str], test: Path) -> set[str]:
    """The units that a program that a test starts can reach, and the program itself if it's one of the system."""
    found, name = {unit(each) for each in names if each != "."}, os.path.basename(program)
    if in_store(program):
        found |= of_tool(program)
    elif re.match(r"python[\d.]*$", name):
        found |= of_python(words, cwd, manifests, test)
    elif not hidden(program) and not program.startswith(str(ROOT)):
        found.add(f"program:{program}")
        looks = name in ("git", "find", "grep", "rg") or name in ("sh", "bash") and re.search(r"\b(git|find|grep|rg|ls)\b", " ".join(words[1:]))
        if looks and (Path(cwd).is_relative_to(ROOT) or "." in names):
            found.add(".")
    return found


def units(log: Path, test: str) -> set[str]:
    """All that a class needs, from what its processes noted and the modules that this one has."""
    _, module, *rest = test.split(".")
    file, found, listed = ROOT / "tests" / f"{module}.py", set(), set()
    for place in (sys.modules[f"tests.{module}"], *(getattr(sys.modules[f"tests.{module}"], each) for each in rest[:1])):
        found |= {unit(each) for each in getattr(place, "READS", ())}
    noted = [json.loads(line) for line in log.read_text().splitlines()]
    opened, unread, by_worker = ({what[0] for kind, *what in noted if kind == each} for each in ("file", "unread", "worker"))
    found |= {unit(each) if unit(each).split("/")[0] in ("engine", "spec") else each for each in opened | by_worker - unread}
    for kind, *what in noted:
        match kind:
            case "names":
                listed.add(what[0])
            case "outside" | "pattern" | "absent":
                found.add(f"{kind}:{what[0]}")
            case "program":
                found |= of_program(*what, file)
    for module in [*sys.modules.values()]:
        path = getattr(module, "__file__", None)
        if path and os.path.abspath(path).startswith(str(ROOT) + os.sep) and path.endswith(".py"):
            found.add(unit(os.path.relpath(path, ROOT)))
    # A build looks through all of the engine, so then it's one unit.
    if "engine/python/btrc" in listed:
        found.add("engine")
    found |= {f"names:{each}" for each in listed if each.split("/")[0] not in ("engine", "spec")}
    return {each for each in found if not ("engine" in found and each.startswith("engine/")) and not IGNORED & {*each.split("/")}}


# What is in a unit

def state() -> dict[str, list]:
    """Every file of the repository, with its stamps and a hash of its content. `list` writes it to BTRC_KEPT_STATE for the many that `run`
    follows it with, so that the repository is read once."""
    global STATE
    if STATE is None:
        kept = os.environ.get("BTRC_KEPT_STATE")
        STATE = json.loads(Path(kept).read_text()) if kept and os.path.isfile(kept) else {
            path.relative_to(ROOT).as_posix(): [*stamps(path), of_file(path)] for path in files(ROOT)}
    return STATE


STATE = None


def stamps(path: Path) -> list[int]:
    try:
        now = path.stat()
    except OSError:
        return []
    return [now.st_size, now.st_mtime_ns, now.st_ctime_ns]


def files(folder: Path) -> list[Path]:
    found = []
    for place, folders, names in os.walk(folder):
        folders[:] = sorted(each for each in folders if each not in IGNORED)
        found += [Path(place, each) for each in sorted(names) if not each.endswith(".pyc") and each not in IGNORED]
    return found


@functools.cache
def inside(name: str) -> list[str]:
    """The files of a unit."""
    return [name] if name in state() else [each for each in state() if name == "." or each.startswith(name + "/")]


@functools.cache
def digest(name: str) -> str:
    """A hash of what a unit has in it, or nothing if it isn't there."""
    kind, _, what = name.partition(":")
    if what and kind == "pattern":
        return of(sorted(glob.glob(what, recursive=True)))
    if what and kind == "list":
        return of([each for each in inside(what) if each.endswith(".btrc")])
    if what and kind == "names":
        return of(sorted({each[len(what) + 1:].partition("/")[0] for each in inside(what)}))
    if what and kind == "program":
        path = os.path.realpath(what)
        return of(path) if path.startswith("/nix/store/") else of_file(Path(path))
    if what and kind == "absent":
        return "it is there" if os.path.lexists(ROOT / what) else ""
    if what and kind == "outside":
        return of(sorted(os.listdir(what))) if os.path.isdir(what) else of_file(Path(what))
    return of([(each, state()[each][-1]) for each in inside(name)]) if inside(name) else ""


def of(value) -> str:
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()[:20]


def of_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:20]
    except OSError:
        return ""


@functools.cache
def system() -> str:
    """What the computer is, as far as a test can find out: its system and the variables that btrc or a compiler looks at. On a Mac the
    programs in /usr/bin only start those of the developer tools."""
    names = sorted(each for each in os.environ if each in WORLD or each.startswith(("BTRC_", "NIX_CFLAGS", "NIX_LDFLAGS")) and each not in PLACES)
    apple = ("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk/SDKSettings.json", "/Applications/Xcode.app/Contents/version.plist")
    return of([platform.system(), platform.release(), platform.machine(), platform.mac_ver()[0], sys.version, os.path.realpath("/run/opengl-driver"),
               [of_file(Path(each)) for each in apple], [(each, os.environ[each]) for each in names]])


# Records

@functools.cache
def records(name: str) -> list[dict]:
    """What is known of the tests of a class, the newest first."""
    found = sorted((KEPT / name).glob("*.json"), key=lambda each: each.stat().st_mtime, reverse=True)
    return [json.loads(each.read_text()) for each in found]


def keep(name: str, needs: set[str], tests: list[str], skipped: dict[str, str]) -> str:
    """Writes the record of tests that have passed, or returns why it didn't."""
    for each in sorted(needs):
        if not each.startswith(("pattern:", "names:", "list:", "program:", "outside:", "absent:")):
            if other := next((file for file in inside(each) if stamps(ROOT / file) != state()[file][:-1]), ""):
                return f"{other} has changed since the tests began"
    record = {"system": system(), "tests": sorted(tests), "skipped": skipped, "needs": {each: digest(each) for each in sorted(needs)}}
    text = json.dumps(record, indent=1)
    folder = KEPT / name
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=folder, delete=False) as file:
        file.write(text)
    os.replace(file.name, folder / f"{of(sorted(tests))}-{of(text)}.json")
    for old in sorted(folder.glob(f"{of(sorted(tests))}-*.json"), key=lambda each: each.stat().st_mtime, reverse=True)[RECORDS:]:
        old.unlink(missing_ok=True)
    return ""


def changed(record: dict) -> list[str]:
    """What is another now than in a record."""
    return ([] if record["system"] == system() else ["the system or its variables"]) + [
        each for each, was in record["needs"].items() if digest(each) != was]


# Commands

class Result(unittest.TextTestResult):
    """Notes which tests have passed. One that skips itself hasn't. One that skips a part, such as a device that isn't here, has passed, and
    why it did is in the record, so that each run says it again."""

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.passed, self.whole, self.parts = set(), set(), {}

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.add(test.id())

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self.passed.add(test.id())

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if part := getattr(test, "test_case", None):
            self.parts[part.id()] = reason
        else:
            self.whole.add(test.id())

    def run_here(self) -> list[str]:
        return sorted((self.passed | {*self.parts}) - self.whole)


class Runner(unittest.TextTestRunner):
    resultclass = Result


def said(test, name: str):
    """What a class or its file says in the line `name = ...`."""
    return getattr(test, name, None) or getattr(sys.modules.get(type(test).__module__), name, None)


def decorated(test: unittest.TestCase) -> str | None:
    """Why a decorator skips a test, or null if none does."""
    method = getattr(test, getattr(test, "_testMethodName", ""), None)
    for each in (method, type(test)):
        if getattr(each, "__unittest_skip__", False):
            return getattr(each, "__unittest_skip_why__", "")
    return None


def of_class(name: str) -> str:
    """The class of `tests.test_a.Class.test_b`, or of the class itself."""
    return ".".join(name.split(".")[:3])


def run(name: str) -> int:
    """Runs a class or a test and keeps what it has read, if everything passes."""
    state()  # as it is before the first test
    with tempfile.NamedTemporaryFile(prefix="btrc-kept-") as log:
        watch = Watch(Path(log.name))
        sys.path[:0] = [each for each in (str(ROOT), str(ROOT / "tests")) if each not in sys.path]
        program = unittest.main(module=None, argv=["kept_classes", name], exit=False, verbosity=2, durations=0, testRunner=Runner)
        result, watch.busy = program.result, True  # what follows is this tool's own reading
        if result.wasSuccessful() and result.run_here():
            try:
                why = keep(of_class(name), units(Path(log.name), name), result.run_here(), result.parts)
            except Exception as error:  # what it needs can't be read, so it runs the next time
                why = f"what it needs can't be read: {type(error).__name__}: {error}"
            if why:
                print(f"runs again the next time, since {why}", file=sys.stderr)
        return 0 if result.wasSuccessful() else 1


def classes(only: list[str]) -> dict[str, list[unittest.TestCase | None]]:
    """The classes of the test files, each with its tests. A class that a file imports from another test file runs there."""
    names = sorted(each.stem for each in (ROOT / "tests").glob("test_*.py"))
    found = collections.defaultdict(list)

    def walk(suite, file: str) -> None:
        for each in suite:
            if isinstance(each, unittest.TestSuite):
                walk(each, file)
            elif (home := type(each).__module__.rpartition(".")[2]) == file or home not in names:
                whole = type(each).__module__.startswith("unittest")  # something that it imports isn't there
                found[file if whole else f"{file}.{type(each).__qualname__}"].append(each)

    for file in only or names:
        try:
            walk(unittest.defaultTestLoader.loadTestsFromName(f"tests.{file}"), file)
        except Exception:  # its first lines fail: running it says why
            found[file] = [None]
    return found


def shared_start(test: unittest.TestCase) -> bool:
    """Whether the tests of a class share something that is made before the first one."""
    return type(test).setUpClass.__func__ is not unittest.TestCase.setUpClass.__func__ or hasattr(sys.modules[type(test).__module__], "setUpModule")


def show(times: str, only: list[str]) -> None:
    """Prints what has to run, a class or a test and the number of tests, and says on the error output what has passed already."""
    took = {name: float(seconds) for name, seconds in map(str.split, Path(times).read_text().splitlines())} if Path(times).is_file() else {}
    out, sys.stdout = sys.stdout, sys.stderr  # a file can print something when it's imported
    sys.path[:0] = [each for each in (str(ROOT), str(ROOT / "tests")) if each not in sys.path]
    if kept := os.environ.get("BTRC_KEPT_STATE"):
        Path(kept).unlink(missing_ok=True)
        Path(kept).write_text(json.dumps(state()))
    lines, before = [], 0
    for name, tests in classes(only).items():
        if None in tests or name.count(".") != 1:
            lines.append((took.get(name, 1e9), name, len(tests)))
            continue
        single = {f"{name}.{test._testMethodName}": test for test in tests}
        same = [] if os.environ.get("BTRC_FORGET") else [each for each in records(f"tests.{name}") if not changed(each)]
        passed = {test for record in same for test in record["tests"]}
        parts = {test: why for record in reversed(same) for test, why in record["skipped"].items()}
        left = {each: test for each, test in single.items() if f"tests.{each}" not in passed or said(test, "RUNS_ALWAYS")}
        before += len(single) - len(left)
        for why in (why for test, why in parts.items() if test.removeprefix("tests.") not in left):
            print(f"skipped {why!r}", file=sys.stderr)
        for each in [each for each, test in left.items() if len(left) < len(single) and decorated(test) is not None]:
            print(f"skipped {decorated(left.pop(each))!r}", file=sys.stderr)  # it would only say again why it doesn't run here
        whole = max(took.get(name, 0), sum(took.get(each, 0) for each in single))
        if len(left) == len(single) and (len(single) == 1 or whole < (ALIKE if shared_start(tests[0]) and not said(tests[0], "EACH_ALONE") else LONG)):
            lines.append((whole or 1e9, name, len(single)))
        elif left:
            lines += [(took.get(each, whole / len(single) or 1e9), each, 1) for each in left]
    for _, name, count in sorted(lines, key=lambda each: (-each[0], each[1])):
        print(name, count, file=out)
    print(f"{before} tests have passed with all that they read as it is now", file=sys.stderr)


def explain(name: str) -> None:
    known = [each for each in records(of_class(name)) if name == of_class(name) or name in each["tests"]]
    if not known:
        print("it hasn't passed here yet, or it skips itself")
    for record in known[:1]:
        other = changed(record)
        print(*(f"{'changed ' if each in other else '        '}{each}" for each in record["needs"]), sep="\n")
        print("it runs, since these have changed: " + ", ".join(other) if other else "it doesn't run")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["run", each]:
            sys.exit(run(each))
        case ["list", times, *some]:
            show(times, some)
        case ["why", each]:
            explain(each)
        case _:
            sys.exit(__doc__)
