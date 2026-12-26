"""Finds what the Python tests expect, without building anything.

A test is run with a build that only notes which package it was given, and with a program that only notes how it was
started. What the test compares their answers with is what it expects. A test whose every program is compared as a whole,
all its lines or all its errors, and that looks at nothing else is literal: programs and expected lines say all of it.

A test that looks for a part of the errors, such as their codes, doesn't say what they are. With a store for its builds it runs
again with the compiler's own errors in place of a stand-in, and if it passes, it expects these: the moved test compares all of them.
"""

from __future__ import annotations

import ast
import contextlib
import inspect
import io
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "engine" / "python")]

from btrc import build as engine  # noqa: E402

# What test_limits.py allows only in the files of the targets.
TARGET_TEXT = re.compile("@(?:%s)\\(" % "|".join(tomllib.loads((ROOT / "limits.toml").read_text())["target_text"]["annotations"]))
# What a person says about tests that move.
NOTES = tomllib.loads((Path(__file__).parent / "notes.toml").read_text())
MOST_LINES = 200  # a longer output is no text that somebody reads
MOST_DATA = 65536  # bytes in all the files that a program reads


class NotLiteral(Exception):
    """Why a test isn't literal."""


@dataclass
class Made:
    """A build that a test asked for, and what the test compared its answers with."""
    name: str
    files: dict[str, str]
    stdlib: list[str]
    corpus: list[str]
    line: int
    errors: list[str] | None = None
    printed: list[str] | None = None
    warned: list[str] = field(default_factory=list)  # the lines on its error output
    code: int = 0
    comment: list[str] = field(default_factory=list)
    data: dict[str, bytes] = field(default_factory=dict)  # the files that Python made for the program, by path below `room`
    room: str = ""  # the temporary folder that the program names


@dataclass
class Literal:
    """A test: its name, what it builds, and why it isn't literal, if it isn't."""
    name: str
    made: list[Made] = field(default_factory=list)
    why: list[str] = field(default_factory=list)
    refused: bool = False  # whether it does something that a moved test can't, and not only a check that failed
    recorded: list[str] = field(default_factory=list)  # the compiler's errors that it passes with


NOW = Literal("")
PROGRAMS: dict[str, Made] = {}
REAL = subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, engine.build
STORE = ""  # where the compiler keeps what it makes, while a test runs with its errors
SAME = {("BTRC_REPORT", "fail"), ("MALLOC_PERTURB_", "165"), ("MallocScribble", "1")}  # what the runner sets for every test


def refuse(why: str):
    NOW.why.append(why)
    NOW.refused = True
    raise NotLiteral(why)


def closed(*names: str):
    """Methods of an answer that tell a test more than whether the whole of it is what it expects."""
    def reads(name: str):
        return lambda *_, **__: refuse(f"looks into an answer with {name.strip('_')}")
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
    __ne__ = lambda self, other: refuse("wants other errors than some")

    def __bool__(self):
        self.made.errors = []
        return False


class Lines(list):
    made: Made
    isError = False

    def __eq__(self, other):
        setattr(self.made, "warned" if self.isError else "printed", [str(each) for each in other])
        return True

    __hash__ = None
    __ne__ = lambda self, other: refuse("wants other lines than some")
    __len__ = lambda self: refuse("counts the lines")
    __iter__ = lambda self: refuse("goes through the lines")


class Output(str):
    made: Made
    isError = False

    def lines(self):
        lines = Lines()
        lines.made, lines.isError = self.made, self.isError
        return lines

    def splitlines(self, *_):
        return self.lines()

    def split(self, separator=None, *_):
        return self.lines() if separator == "\n" else refuse("splits the output")

    def strip(self, *_):
        return self

    rstrip = strip

    def decode(self, *_, **__):
        return self

    def __eq__(self, other):
        return self.lines() == (other.decode() if isinstance(other, bytes) else str(other)).splitlines()

    __hash__ = None
    __ne__ = lambda self, other: refuse("wants another output than some")
    __len__ = lambda self: refuse("measures the output")
    __iter__ = lambda self: refuse("goes through the output")
    __bool__ = lambda self: False if self.isError else refuse("asks whether there is output")


class Code(int):
    made: Made

    def __eq__(self, other):
        self.made.code = int(other)
        return int(other) == 0 or refuse(f"wants exit code {int(other)}")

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


def place() -> int:
    """The line of the test that runs now."""
    method = NOW.name.rpartition(".")[2]
    return next((frame.lineno for frame in inspect.stack(0) if frame.function == method), 0)


def sources(package: Path) -> dict[str, bytes]:
    """The files of a package, without what a build has written."""
    return {str(path.relative_to(package)): path.read_bytes() for path in package.rglob("*")
            if path.is_file() and path.relative_to(package).parts[0] != "build"}


def corpus_packages(package: Path, manifest: dict) -> tuple[list[str], list[str]]:
    """The packages of the standard library and those of tests/corpus that a package names."""
    stdlib, corpus = list(manifest["package"].get("stdlib", [])), []
    for name, where in manifest.get("dependencies", {}).items():
        folder = (package / where.get("path", "?")).resolve()
        if name == "Library.Core" and folder.name == "Core":
            if folder != (known := ROOT / "stdlib" / "Core") and sources(folder) != sources(known):
                refuse("changes Library.Core")
            stdlib.append(name)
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
    if STORE and (errors := [str(each) for each in unreplaced(REAL[3], package, STORE, 4, check_only=True).diagnostics]):
        made.errors = answer.diagnostics = errors
        answer.executable = None
        NOW.recorded += errors
    return answer


def unreplaced(does, *arguments, **options):
    """Calls something with the functions of Python that `every` has replaced."""
    now = subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone
    subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone = REAL[:3]
    try:
        return does(*arguments, **options)
    finally:
        subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone = now


def take_data(made: Made) -> None:
    """Keeps the files that Python has made for a program, which names them by their path."""
    top = f"{tempfile.gettempdir()}/"
    named = {path for text in made.files.values() for path in re.findall(re.escape(top) + r'[^\s"\\{}]+', text)}
    if any(top.rstrip("/") in text for text in made.files.values()) and not named:
        refuse("names the folder for temporary files")
    rooms = {path.removeprefix(top).split("/")[0] for path in named}
    if len(rooms) > 1:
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
            made.data[inside.as_posix()] = file.read_bytes()


def started(command, *_, **options):
    """Stands in for `subprocess.run`."""
    words = [str(each) for each in ([command] if isinstance(command, (str, Path)) else command)]
    if words[:2] == ["sh", "-c"] and re.match(r"ulimit (-S )?-t ", words[2]):  # the runner has a time limit of its own
        words = words[3:]
    if words[0] not in PROGRAMS:
        refuse(f"runs {os.path.basename(words[0])}")
    made = PROGRAMS[words[0]]
    more = {name: value for name, value in (options.get("env") or {}).items()
            if os.environ.get(name) != value and (name, value) not in SAME}
    if words[1:] or more or options.get("input"):
        refuse("gives its program arguments, variables or input")
    if others := options.keys() - {"capture_output", "text", "timeout", "env", "cwd", "check", "encoding", "errors", "stdout", "stderr", "input"}:
        refuse(f"starts its program with {', '.join(sorted(others))}")
    if options.get("stderr") == subprocess.STDOUT:
        refuse("joins the two streams")
    take_data(made)
    done = subprocess.CompletedProcess(words, Code(0), Output(), Output())
    done.returncode.made = done.stdout.made = done.stderr.made = made
    done.stderr.isError = True
    return done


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


def every(files: list[str], store: str = "") -> list[Literal]:
    """The tests of these files. What they do when they are imported isn't replaced. With a store, a test that looks for a part of
    the errors runs again with those of the compiler."""
    global STORE, REAL
    REAL = subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone, engine.build
    engine.build = note
    found = []
    for file in files:
        module = __import__(file)
        subprocess.run, unittest.TestCase.assertIsNone = started, expects_no_program(REAL[2])
        subprocess.Popen = lambda command, *_, **__: refuse("starts a program and goes on")
        try:
            for name, kind in vars(module).items():
                if not (isinstance(kind, type) and issubclass(kind, unittest.TestCase) and kind.__module__ == file):
                    continue
                names, prepared = unittest.defaultTestLoader.getTestCaseNames(kind), None
                try:
                    kind.setUpClass()
                except (Exception, unittest.SkipTest) as error:
                    prepared = f"{type(error).__name__} before its class: {error}"
                for each in names:
                    test = Literal(f"{file}.{name}.{each}", why=[prepared]) if prepared else read(kind(each))
                    if store and test.why and not test.refused and test.made:
                        STORE = store
                        try:
                            again = read(kind(each))
                        finally:
                            STORE = ""
                        test = again if again.recorded and not again.why else test
                    found.append(test)
                if not prepared:
                    kind.tearDownClass()
                kind.doClassCleanups()
        finally:
            subprocess.run, subprocess.Popen, unittest.TestCase.assertIsNone = REAL[:3]
    engine.build = REAL[3]
    return found


if __name__ == "__main__":
    import collections
    tests = every(sys.argv[1:])
    literal = [each for each in tests if not each.why]
    print(f"{len(literal)} of {len(tests)} tests are literal, with {sum(len(each.made) for each in literal)} programs")
    for why, count in collections.Counter(each.why[0] for each in tests if each.why).most_common(25):
        print(f"{count:5} {why}")
