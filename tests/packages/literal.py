"""Finds what the Python tests expect, without building anything.

A test is run with a build that only notes which package it was given, and with a program that only notes how it was
started. What the test compares their answers with is what it expects. A test whose every program is compared as a whole,
all its lines or all its errors, and that looks at nothing else is literal: programs and expected lines say all of it.

A test that looks for a part of the errors, such as their codes, or that reads numbers out of the lines, doesn't say what they are.
With a store for its builds it runs again with the compiler's own errors and what its programs print. Then it runs once more with
the same answers, and nothing is built or started. If it passes, all that it looks at is in these answers, and the moved test compares
the whole of them. A program that prints something else the next time stays in Python.
"""

from __future__ import annotations

import ast
import contextlib
import inspect
import io
import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "engine" / "python")]

from tests import native_sdks  # noqa: E402
from btrc import build as engine  # noqa: E402

# What test_limits.py allows only in the files of the targets.
TARGET_TEXT = re.compile("@(?:%s)\\(" % "|".join(tomllib.loads((ROOT / "limits.toml").read_text())["target_text"]["annotations"]))


def notes(folder: Path) -> dict[str, dict]:
    """What people say about tests that move: notes.toml in `folder`, and the one in each package, which has the same tables."""
    found = tomllib.loads((folder / "notes.toml").read_text())
    for path in sorted(folder.glob("*/notes.toml")):
        for table, tests in tomllib.loads(path.read_text()).items():
            if table not in found:
                raise SystemExit(f"{path}: there's no table '{table}'. The tables are {', '.join(found)}")
            found[table] |= tests
    return found


NOTES = notes(Path(__file__).parent)
MOST_LINES = 200  # a longer output is no text that somebody reads
MOST_DATA = 65536  # bytes in all the files that a program reads


class NotLiteral(Exception):
    """Why a test isn't literal."""


@dataclass
class Run:
    """A start of a program, and what the test compared its answers with."""
    made: "Made"
    arguments: list[str]
    printed: list[str] | None = None
    warned: list[str] = field(default_factory=list)  # the lines on its error output
    code: int = 0


@dataclass
class Made:
    """A build that a test asked for, and what the test compared its answers with."""
    name: str
    files: dict[str, str]
    stdlib: list[str]
    corpus: list[str]
    line: int
    errors: list[str] | None = None
    runs: list[Run] = field(default_factory=list)
    owner: str = ""  # the class of tests that share it, if it isn't the test's own
    comment: list[str] = field(default_factory=list)
    data: dict[str, bytes] = field(default_factory=dict)  # the files that Python made for the program, by path below `room`
    room: str = ""  # the temporary folder that the program names

    @property
    def printed(self) -> list[str] | None:
        """The lines of all runs, or None if the test didn't compare those of each."""
        return [line for run in self.runs for line in run.printed] if self.runs and all(run.printed is not None for run in self.runs) else None

    @property
    def warned(self) -> list[str]:
        return [line for run in self.runs for line in run.warned]

    @property
    def isPlain(self) -> bool:
        """Whether it runs at most once, and without arguments."""
        return len(self.runs) < 2 and not any(run.arguments or run.code for run in self.runs)


@dataclass
class Literal:
    """A test: its name, what it builds, and why it isn't literal, if it isn't."""
    name: str
    made: list[Made] = field(default_factory=list)
    why: list[str] = field(default_factory=list)
    refused: bool = False  # whether it does something that a moved test can't, and not only a check that failed
    recorded: list[str] = field(default_factory=list)  # the compiler's errors that it passes with
    outputs: list[tuple] = field(default_factory=list)  # and what its programs printed


@dataclass
class Recording:
    """What the compiler and the programs of one test really answered, in their order."""
    store: str  # where the compiler keeps what it makes
    errors: list[list[str]] = field(default_factory=list)
    outputs: list[tuple[str | bytes, str | bytes, int, str]] = field(default_factory=list)  # the two streams, the exit code, and the folder that they name
    asked: int = 0  # how many builds it has given again
    given: int = 0  # and how many outputs
    isReplay: bool = False  # whether the test gets these answers, and not new ones
    isSteady: bool = True  # whether each program printed the same when it ran again right away

    def texts(self) -> list[tuple[str, ...]]:
        """The outputs with the same name for each folder, since a test has another one every time."""
        return [tuple(str(each).replace(room or "\0", "") for each in streams) for *streams, room in self.outputs]


NOW = Literal("")
PROGRAMS: dict[str, Made] = {}
SHARED: list[Made] = []  # what the class of the test has built
REAL = subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, engine.build
RECORDING: Recording | None = None  # while a test runs with real answers
RETURNS = re.compile(r"\bi32 main\((Vector<string> \w+)?\)")
CLOCKS = ("time", "monotonic", "perf_counter", "process_time", "sleep")
SAME = {("BTRC_REPORT", "fail"), ("MALLOC_PERTURB_", "165"), ("MallocScribble", "1"), ("BTRC_GUI_BACKGROUND", "1")}  # the runner sets it
MOST_GIVEN = 400  # arguments in all the runs of a program


def refuse(why: str):
    NOW.why.append(why)
    NOW.refused = True
    raise NotLiteral(why)


def look(why: str):
    """Ends a test that looks into a stand-in for an answer. It can pass with a real one."""
    NOW.why.append(why)
    raise NotLiteral(why)


def closed(*names: str):
    """Methods of an answer that tell a test more than whether the whole of it is what it expects."""
    def reads(name: str):
        return lambda *_, **__: look(f"looks into an answer with {name.strip('_')}")
    return {name: reads(name) for name in names}


LIST = closed("__getitem__", "__contains__", "__add__", "__radd__", "index", "count", "copy", "pop", "sort", "__lt__")
TEXT = closed("__getitem__", "__contains__", "index", "count", "find", "startswith", "endswith", "partition",
              "rpartition", "replace", "lower", "upper", "encode", "splitlines_", "__lt__", "__int__", "__float__")


class Errors(list):
    """The diagnostics of a build. A message that a check shows when it fails can go through them."""
    made: Made

    def __eq__(self, other):
        self.made.errors = [str(each) for each in other]
        return True

    __hash__ = None
    __ne__ = lambda self, other: look("wants other errors than some")

    def __bool__(self):
        self.made.errors = []
        return False


class Lines(list):
    made: Made
    run: Run
    isError = False

    def __eq__(self, other):
        setattr(self.run, "warned" if self.isError else "printed", [str(each) for each in other])
        return True

    __hash__ = None
    __ne__ = lambda self, other: look("wants other lines than some")
    __len__ = lambda self: look("counts the lines")
    __iter__ = lambda self: look("goes through the lines")


class Output(str):
    made: Made
    run: Run
    isError = False

    def lines(self):
        lines = Lines()
        lines.made, lines.run, lines.isError = self.made, self.run, self.isError
        return lines

    def splitlines(self, *_):
        return self.lines()

    def split(self, separator=None, *_):
        return self.lines() if separator == "\n" else look("splits the output")

    def strip(self, *_):
        return self

    rstrip = strip

    def decode(self, *_, **__):
        return self

    def __eq__(self, other):
        return self.lines() == (other.decode() if isinstance(other, bytes) else str(other)).splitlines()

    __hash__ = None
    __ne__ = lambda self, other: look("wants another output than some")
    __len__ = lambda self: look("measures the output")
    __iter__ = lambda self: look("goes through the output")
    __bool__ = lambda self: False if self.isError else look("asks whether there is output")


class Code(int):
    made: Made
    run: Run

    def __eq__(self, other):
        self.run.code = int(other)  # what main returns, a test can compare
        return int(other) == 0 or int(other) > 0 and any(RETURNS.search(text) for text in self.made.files.values()) or refuse(
            f"wants exit code {int(other)}")

    __hash__ = None
    __ne__ = lambda self, other: not self == other


for kind, methods in ((Errors, LIST), (Lines, LIST), (Output, TEXT)):
    for method, does in methods.items():
        setattr(kind, method, does)


class Answer:
    """What a build answers. A test that reads how it was made isn't about the program alone."""

    def __init__(self, made: Made):
        self.diagnostics = Errors()
        self.diagnostics.made = made
        self.executable = f"/not-built/{len(PROGRAMS)}/program"
        PROGRAMS[self.executable] = made

    def __getattr__(self, name: str):
        refuse(f"reads {name} of a build")


def is_there(test: str) -> bool:
    """Whether tests/ has a Python test."""
    file, kind, name = test.split(".")
    path = ROOT / "tests" / f"{file}.py"
    return path.exists() and re.search(rf"\bclass {kind}\b", text := path.read_text()) is not None and f"def {name}(" in text


def place() -> int:
    """The line of the test that runs now."""
    method = NOW.name.rpartition(".")[2]
    return next((frame.lineno for frame in inspect.stack(0) if frame.function == method), 0)


def sources(package: Path) -> dict[str, bytes]:
    """The files of a package, without what a build has written."""
    return {str(path.relative_to(package)): path.read_bytes() for path in package.rglob("*")
            if path.is_file() and path.relative_to(package).parts[0] != "build"}


def corpus_packages(package: Path, manifest: dict) -> tuple[list[str], list[str]]:
    """The packages of the standard library that a package names, and those of tests/corpus. One of tools/ has its folder too."""
    stdlib, corpus = list(manifest["package"].get("stdlib", [])), []
    for name, where in manifest.get("dependencies", {}).items():
        folder = (package / where.get("path", "?")).resolve()
        if name == "Library.Core" and folder.name == "Core":
            if folder != (known := ROOT / "stdlib" / "Core") and sources(folder) != sources(known):
                refuse("changes Library.Core")
            stdlib.append(name)
        elif folder.is_relative_to(ROOT / "stdlib"):
            stdlib.append(name)
        elif folder.is_relative_to(ROOT / "tools"):
            corpus.append(f"{name} = {folder.relative_to(ROOT)}")
        elif (known := ROOT / "tests" / "corpus" / folder.name).is_dir():
            if folder != known and sources(folder) != sources(known):
                refuse("changes another package")
            corpus.append(folder.name)
        else:
            refuse("uses another package that it writes")
    return stdlib, corpus


def note(package, store=None, jobs=1, language=engine.LANGUAGE, keep_days=30, target="", profile="", check_only=False,
         processor="", only_look=False):
    """Stands in for `build`."""
    package = Path(package)
    from manifests import here
    if os.path.realpath(language) != os.path.realpath(engine.LANGUAGE):
        refuse("has a language of its own")
    if target not in ("", here()) or processor:
        refuse("builds for another system")
    if profile not in ("", "debug"):
        refuse(f"builds with the profile {profile}")
    if package.resolve().is_relative_to(ROOT):
        refuse("builds a package of the repository")
    if "BTRC_CC" in os.environ and not Path(os.environ["BTRC_CC"]).read_text().endswith('\nexec cc "$@"\n'):
        refuse("has a C compiler of its own")
    files = {}
    if any(path.relative_to(package).parts[0] != "build" for path in package.rglob("*.h")):
        refuse("has a C header of its own")
    for path in sorted(each for each in package.rglob("*") if each.is_file()):
        inside = path.relative_to(package)
        if inside.parts[0] == "build":
            continue
        if path.suffix != ".btrc" and path.name != "btrc.toml" or path.name == "btrc.toml" and len(inside.parts) > 1:
            refuse("has files beside its modules")
        files[inside.as_posix()] = path.read_text()
    if any(TARGET_TEXT.search(text) for text in files.values()):
        refuse("has an annotation that only the files of the targets may have")
    if "btrc.toml" not in files:
        refuse("has no btrc.toml")
    try:
        manifest = tomllib.loads(files.pop("btrc.toml"))
    except tomllib.TOMLDecodeError:
        refuse("has a btrc.toml with mistakes")
    if set(manifest) - {"package", "dependencies"} or set(manifest["package"]) - {"name", "stdlib"}:
        refuse("has more in its btrc.toml than names of packages")
    stdlib, corpus = corpus_packages(package, manifest)
    made = Made(manifest["package"]["name"], files, stdlib, corpus, place())
    NOW.made.append(made)
    answer = Answer(made)
    if RECORDING:
        if not RECORDING.isReplay:
            built = unreplaced(REAL[3], package, RECORDING.store, 4)
            RECORDING.errors.append([str(each) for each in built.diagnostics])
            if built.executable:
                answer.executable = str(built.executable)
                PROGRAMS[answer.executable] = made
        made.errors = answer.diagnostics = RECORDING.errors[RECORDING.asked]
        RECORDING.asked += 1
        answer.executable = None if made.errors else answer.executable
        NOW.recorded += made.errors
    return answer


def unreplaced(does, *arguments, **options):
    """Calls something with the functions of Python that `every` has replaced."""
    now = subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, engine.build
    subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, engine.build = REAL  # a build builds its tools
    try:
        return does(*arguments, **options)
    finally:
        subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, engine.build = now


def take_data(made: Made, arguments: list[str]) -> None:
    """Keeps the files that Python has made for a program, which names them by their path or gets it."""
    top, texts = f"{tempfile.gettempdir()}/", [*made.files.values(), *arguments]
    named = {path for text in texts for path in re.findall(re.escape(top) + r'[^\s"\\{}]+', text)}
    if any(top.rstrip("/") in text for text in texts) and not named:
        refuse("names the folder for temporary files")
    rooms = {path.removeprefix(top).split("/")[0] for path in named}
    if len({*rooms, *([made.room.removeprefix(top)] if made.room else [])}) > 1:
        refuse("reads files of several folders")
    for path in map(Path, sorted(named)):
        made.room = room = top + next(iter(rooms))
        if not path.exists():
            refuse("names a file that isn't there")
        for file in [path] if path.is_file() else [each for each in path.rglob("*") if each.is_file()]:
            inside = file.relative_to(room)
            if any(Path(room, folder, "btrc.toml").exists() for folder in inside.parents) or inside.parts[0] == "store":
                continue  # the program itself, and what its build would keep
            if sum(map(len, made.data.values())) + file.stat().st_size > MOST_DATA:
                refuse("reads large files")
            if made.data.setdefault(inside.as_posix(), content := file.read_bytes()) != content:
                refuse("reads a file that changes between its runs")


def started(command, *_, **options):
    """Stands in for `subprocess.run`."""
    words = [str(each) for each in ([command] if isinstance(command, (str, Path)) else command)]
    if words[:2] == ["sh", "-c"] and re.match(r"ulimit (-S )?-t ", words[2]):  # the runner has a time limit of its own
        words = words[3:]
    if words[0] not in PROGRAMS:
        refuse(f"runs {os.path.basename(words[0])}")
    made = mine(PROGRAMS[words[0]])
    more = {name: value for name, value in (options.get("env") or {}).items()
            if os.environ.get(name) != value and (name, value) not in SAME}
    if more or options.get("input"):
        refuse(f"gives its program {', '.join(sorted(more)) or 'input'}")
    made.runs.append(run := Run(made, words[1:]))
    if sum(len(each.arguments) for each in made.runs) > MOST_GIVEN:
        refuse("gives its program very many arguments")
    if others := options.keys() - {"capture_output", "text", "timeout", "env", "cwd", "check", "encoding", "errors", "stdout", "stderr", "input"}:
        refuse(f"starts its program with {', '.join(sorted(others))}")
    if options.get("stderr") == subprocess.STDOUT:
        refuse("joins the two streams")
    take_data(made, run.arguments)
    if RECORDING:
        return answered(run, command, options)
    done = subprocess.CompletedProcess(words, Code(0), Output(), Output())
    done.returncode.made = done.stdout.made = done.stderr.made = made
    done.returncode.run = done.stdout.run = done.stderr.run = run
    done.stderr.isError = True
    return done


def mine(made: Made) -> Made:
    """What a test's class has built, as this test uses it."""
    if made not in SHARED:
        return made
    if found := next((each for each in NOW.made if each.owner and each.files is made.files), None):
        return found
    NOW.made.append(copy := replace(made, runs=[], data={}, comment=[], line=place(), owner=NOW.name.split(".")[1]))
    return copy


def answered(run: Run, command, options: dict) -> subprocess.CompletedProcess:
    """Starts a test's program, or gives what it printed when it ran."""
    made = run.made
    if not RECORDING.isReplay:
        done = unreplaced(REAL[0], command, **options)
        if done.returncode != 0 and not (done.returncode > 0 and any(RETURNS.search(text) for text in made.files.values())):
            refuse(f"wants exit code {done.returncode}")
        RECORDING.outputs.append((done.stdout, done.stderr, done.returncode, made.room))
        for _ in range(2):
            again = unreplaced(REAL[0], command, **{**options, "check": False})
            RECORDING.isSteady &= (again.stdout, again.stderr, again.returncode) == (done.stdout, done.stderr, done.returncode)
    output, errors, run.code, room = RECORDING.outputs[RECORDING.given]
    RECORDING.given += 1
    NOW.outputs.append((output, errors))
    run.printed, run.warned = ((each.decode() if isinstance(each, bytes) else each or "").replace(room or "\0", made.room).splitlines()
                               for each in (output, errors))
    return subprocess.CompletedProcess(command, run.code, *(
        each.replace(room, made.room) if isinstance(each, str) and room else each for each in (output, errors)))


def expects_no_program(real):
    def check(self, value, msg=None):
        if not (isinstance(value, str) and value in PROGRAMS):
            real(self, value, msg)
    return check


def comments(method, line: int) -> list[str]:
    """What the comments say that stand right above the statement at `line` of a test."""
    source, first = inspect.getsourcelines(method)
    tree = ast.parse("if True:\n" + "".join(source) if source[0][:1].isspace() else "\n" + "".join(source))
    starts = [each.lineno - 2 for each in ast.walk(tree) if isinstance(each, ast.stmt)
              and each.lineno - 2 <= line - first <= each.end_lineno - 2]
    at, found = max(starts, default=0), []
    while at > 0 and source[at - 1].strip().startswith("#"):
        at -= 1
        found.insert(0, source[at].strip().lstrip("# "))
    return found


def prepares(kind: type) -> bool:
    """Whether a class does something before its tests."""
    return kind.setUpClass.__func__ is not unittest.TestCase.setUpClass.__func__


def prepare(kind: type) -> None:
    """Runs what a class does before its tests, and keeps what it builds for them."""
    global NOW
    NOW = Literal(f"{kind.__module__}.{kind.__name__}")
    SHARED.clear()
    kind.setUpClass()
    SHARED[:] = NOW.made


def tidy(kind: type) -> None:
    """Ends what a class has prepared."""
    kind.tearDownClass()
    kind.doClassCleanups()


def read(test: unittest.TestCase) -> Literal:
    """Runs one test in place of its builds, and returns what it expects."""
    global NOW
    NOW = Literal(test.id().removeprefix("tests."))
    result = unittest.TestResult()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        test.run(result)
    found, method = NOW, getattr(test, test._testMethodName)
    if result.skipped:
        found.why.append(f"skips itself: {result.skipped[0][1]}")
    for _, trace in [*result.errors, *result.failures]:
        last = trace.strip().splitlines()[-1]
        found.why.append("reads what the build wrote" if "FileNotFoundError" in last and "/build/" in last else last[:150])
    for made in found.made:
        if made.errors is None:
            found.why.append("doesn't compare the errors")
        elif not made.errors and made.printed is None:
            found.why.append("doesn't compare the output")
        elif made.printed is not None and len(made.printed) > MOST_LINES:
            found.why.append("prints very much")
        made.comment = comments(method, made.line)
    if not found.made:
        found.why.append("builds nothing")
    return found


def no_clock(real):
    """Refuses to tell a test the time, which says nothing when no program runs. `unittest` measures each test itself."""
    return lambda *given: real(*given) if "unittest" in sys._getframe(1).f_code.co_filename else refuse("measures the time")


def with_real_answers(kind: type, name: str, store: str) -> Literal | None:
    """What a test expects that passes with the compiler's errors and with what its programs print, and with nothing else."""
    global RECORDING
    clocks = {each: getattr(time, each) for each in CLOCKS}

    def once() -> Literal:
        """Reads the test, and has its class prepare anew what it builds."""
        if not prepares(kind):
            return read(kind(name))
        prepare(kind)
        try:
            return read(kind(name))
        finally:
            tidy(kind)
    try:
        RECORDING = first = Recording(store)
        if once().why:
            return None
        first.isReplay, first.asked, first.given = True, 0, 0
        for each, real in clocks.items():
            setattr(time, each, no_clock(real))
        found = once()
        for each, real in clocks.items():
            setattr(time, each, real)
        for _ in range(0 if first.isSteady or found.why else 2):  # one that writes a file can print something else only then
            RECORDING = again = Recording(store)
            once()
            if again.texts() != first.texts():
                return None
        return None if found.why else found
    finally:
        RECORDING = None
        for each, real in clocks.items():
            setattr(time, each, real)


def apart(function, files: list[str]):
    """What a function of a module of this folder says of each test file, as JSON has it. Each file is read in a process of its own, since
    its tests change that process, and can leave threads behind. The process ends without waiting for those."""
    module = function.__module__ if function.__module__ != "__main__" else Path(sys.argv[0]).stem
    code = (f"import json, os, sys; sys.path[:0] = {sys.path!r}; import {module}; "
            f"said = json.dumps({module}.{function.__name__}(sys.argv[1])); print(chr(10) + said, flush=True); os._exit(0)")

    def one(file: str):
        ran = subprocess.run([sys.executable, "-B", "-c", code, file], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, timeout=3600)
        if ran.returncode:
            raise SystemExit(f"{file}: it can't be read, and why is above")
        return json.loads(ran.stdout.splitlines()[-1])

    with ThreadPoolExecutor(8) as pool:
        yield from pool.map(one, files)


def every(files: list[str], store: str = "") -> list[Literal]:
    """The tests of these files. What they do when they are imported isn't replaced. With a store, a test that looks into an answer
    runs again with real ones."""
    global REAL
    REAL = subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, engine.build, os.fork, pty.fork
    engine.build = note
    native_sdks.host_audio = lambda *_: {}  # `nix develop` has the headers of ALSA and PipeWire
    found = []
    for file in files:
        module = __import__(file)
        subprocess.run, unittest.TestCase.assertIsNone = started, expects_no_program(REAL[2])
        # A copy of this process would go on reading the tests too.
        subprocess.Popen = os.fork = pty.fork = lambda *_, **__: refuse("starts a program and goes on")
        try:
            for name, kind in vars(module).items():
                if not (isinstance(kind, type) and issubclass(kind, unittest.TestCase) and kind.__module__ == file):
                    continue
                names, prepared = unittest.defaultTestLoader.getTestCaseNames(kind), None
                try:
                    prepare(kind)
                except (Exception, unittest.SkipTest) as error:
                    prepared = f"{type(error).__name__} before its class: {error}"
                for each in names:
                    test = Literal(f"{file}.{name}.{each}", why=[prepared]) if prepared else read(kind(each))
                    found.append(test)
                if not prepared:
                    kind.tearDownClass()
                kind.doClassCleanups()
                for test in found[len(found) - len(names):] if store else ():
                    if test.why and not test.refused and test.made:
                        found[found.index(test)] = with_real_answers(kind, test.name.rpartition(".")[2], store) or test
        finally:
            subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, _, os.fork, pty.fork = REAL
    engine.build = REAL[3]
    return found


if __name__ == "__main__":
    import collections
    tests = every(sys.argv[1:])
    literal = [each for each in tests if not each.why]
    print(f"{len(literal)} of {len(tests)} tests are literal, with {sum(len(each.made) for each in literal)} programs")
    for why, count in collections.Counter(each.why[0] for each in tests if each.why).most_common(25):
        print(f"{count:5} {why}")
