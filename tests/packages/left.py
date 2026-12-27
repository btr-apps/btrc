"""What becomes of the Python tests that haven't moved: `move.py --left`.

Each gets one of these words, by the first rule that fits:

- tool: `move.py <Package> <its file>` moves it, or can at least try. Try it first.
- anew: somebody writes it as a btrc test. The reason says what the Python form uses that a moved test can't.
- stays: it tests the compiler's own parts or needs a C header, and stays in Python.
- goes: nothing is lost without it. The reason names the tests that check the same.

The rules only see what a test does, and not what it's for. Whoever knows better says so in the notes.toml of the package: in `[stays]`
and `[goes]` with the reason, or in `[written]` with the names of the new tests. Then `--left` says that. In `[stays]`, the name of a
file stands for all of its tests that nothing else is said of.
"""

from __future__ import annotations

import ast
import collections
import re
import signal
import unittest
from concurrent.futures import ProcessPoolExecutor
from functools import cache
from multiprocessing import get_context

import literal
from literal import NOTES, ROOT
from own import lists

SECONDS = 30
SKIPPED: dict[str, str] = {}  # why a test or a class wants to be skipped here

# A pattern for the reasons that `literal.py` found, the word, and why in words.
RULES = [(re.compile(pattern), word, why) for pattern, word, why in (
    (r"has a language of its own|annotation that only the files of the targets", "stays", "changes the language's own files"),
    (r"reads what the build wrote|'/not-built/", "stays", "looks at what the compiler wrote"),
    (r"reads \w+ of a build|wants other errors than some|has a btrc.toml with mistakes|has no btrc.toml", "stays", "looks at how a build went"),
    (r"builds for another system", "stays", "looks at a build for another system"),
    (r"has a C compiler of its own|runs (\w+-)*(cc|clang|gcc|zig|xcrun|nm|objdump|otool|lldb|readelf|codesign|DevToolsSecurity|slow)\b", "stays",
     "runs a C compiler or looks at its output"),
    (r"runs (thread|address|undefined)-sanitizer", "stays", "runs a program with a sanitizer"),
    (r"builds with the profile", "stays", "builds with another profile"),
    (r"changes Library.Core|changes another package", "stays", "builds again with a changed package"),
    (r"builds a package of the repository", "stays", "builds a package of the repository"),
    (r"has a C header of its own", "stays", "a C header of its own"),
    (r"has more in its btrc.toml than names of packages", "stays", "a header, a library or an annotation in btrc.toml"),
    (r"BTRC_GUI_BACKGROUND", "anew", "a window"),
    (r"starts a program and goes on|waits longer than|runs (openssl|curl|nghttpx?|h2load|adb|ssh)\b", "anew", "the other side of a connection, or a program that runs beside it"),
    (r"runs (python\S*|sh|git|ffmpeg|None|\S+)", "anew", "another program"),
    (r"gives its program|joins the two streams|starts its program with", "anew", "variables, input or very many arguments"),
    (r"wants exit code", "anew", "how a program ends"),
    (r"uses another package that it writes", "anew", "a second package"),
    (r"reads large files|a file that isn't there|FileNotFoundError|IsADirectoryError|folder for temporary files|several folders|has files beside", "anew", "a file"),
    (r"needs (Wine|Windows|Linux|macOS|CUDA|a GPU|PipeWire|ALSA|qemu)|the emulator|qemu", "anew", "one system only: Test.needs"),
    (r"measures the time|prints very much", "anew", "a measurement or much output"),
    (r"builds nothing", "stays", "tests a part of the compiler or a tool, and builds no program"),
    (r"", "anew", "a value that Python computes, or a part of the output"),
)]


def unskipped(why: str):
    """Stands in for `unittest.skip`, which `skipIf` and `skipUnless` call: only what a test does counts here."""
    def mark(test):
        SKIPPED[test.__qualname__] = why
        return test
    return mark


def reasons(file: str) -> list[tuple[str, int, bool, str]]:
    """Each test of a file with its line, whether the mover could try it, and why it isn't literal."""
    unittest.skip = unittest.case.skip = unskipped
    unittest.TestCase.skipTest = lambda self, why: SKIPPED.setdefault(f"{type(self).__name__}.{self._testMethodName}", str(why))
    signal.signal(signal.SIGALRM, late)
    does = literal.read

    def read(test):
        try:
            return does(test)
        finally:
            arm(SECONDS)  # for the next one, and for what its class prepares
    literal.read = read
    arm(SECONDS)
    found = []
    try:
        tests = literal.every([file])
    except Exception as error:  # noqa: BLE001 - in what the file does when it's imported, or in what a class prepares
        why = str(error) if isinstance(error, TimeoutError) else f"can't be read: {type(error).__name__}: {error}"
        return [(f"{file}.{kind}.{name}", line, False, why) for (kind, name), line in lines(file).items() if name.startswith("test")]
    finally:
        arm(0)
    for test in tests:
        _, kind, name = test.name.split(".")
        skipped = SKIPPED.get(f"{kind}.{name}") or SKIPPED.get(kind)
        why = [*test.why[:1], *([f"skips itself: {skipped}"] if skipped else [])] if test.why else []
        found.append((test.name, lines(file).get((kind, name), 0), not test.refused and bool(test.made), " | ".join(" ".join(each.split())[:160] for each in why)))
    return found


def arm(seconds: int):
    """Calls `late` after so many seconds and then each second, since a test can wait again while it cleans up. 0 ends that."""
    signal.setitimer(signal.ITIMER_REAL, seconds, 1)


def late(*_):
    """Ends what waits for a program or a connection that isn't there."""
    raise TimeoutError(f"waits longer than {SECONDS} s")


@cache
def lines(file: str) -> dict[tuple[str, str], int]:
    """Where each test of a file begins."""
    return {(kind.name, each.name): each.lineno for kind in ast.parse((ROOT / "tests" / f"{file}.py").read_text()).body
            if isinstance(kind, ast.ClassDef) for each in kind.body if isinstance(each, ast.FunctionDef)}


def judged(test: str, canTry: bool, why: str, tried: set[str]) -> tuple[str, str, str]:
    """The word for a test, the kind of reason, and what else there is to say. `tried` has the files that the mover has gone through."""
    for word, table in (("stays", "stays"), ("goes", "goes")):
        if test in NOTES[table]:
            return word, "said in notes.toml", NOTES[table][test]
        if said := NOTES[table].get(test.partition(".")[0]):
            return word, said, ""
    if test in NOTES["compiled"]:
        return "goes", "once its tests have passed on a device", f"{', '.join(NOTES['compiled'][test]['on'])}: {', '.join(NOTES['compiled'][test]['runs'])}"
    first = why.partition(" | ")[0]
    word, short = next((word, short) for pattern, word, short in RULES if pattern.search(first))
    if not first or canTry and word != "stays" and test.partition(".")[0] not in tried:
        return "tool", "it may move with real answers" if first else "literal", why
    return word, short, why


def show(files: list[str]) -> None:
    """Prints a line for each test that hasn't moved, the sums for each file, and how often there is each reason."""
    moved = {test for each in lists(literal.ROOT / "tests" / "packages").values() for test in each["moved"]} | {*NOTES["written"]}
    tried = {test.partition(".")[0] for test in moved}
    files = files or sorted(path.stem for path in (ROOT / "tests").glob("test_*.py"))
    total, kinds = collections.Counter(), collections.Counter()
    with ProcessPoolExecutor(8, mp_context=get_context("spawn")) as pool:
        for file, tests in zip(files, pool.map(reasons, files)):
            words = [(judged(test, canTry, why, tried), test, line) for test, line, canTry, why in tests if test not in moved]
            count = collections.Counter(word for (word, *_), *_ in words)
            kinds.update((word, kind) for (word, kind, _), *_ in words)
            total += count + collections.Counter(moved=len(tests) - len(words))
            if words:
                print(f"{file}: {len(words)} of {len(tests)}: {', '.join(f'{number} {word}' for word, number in count.most_common())}")
            for (word, kind, why), test, line in words:
                print(f"  tests/{file}.py:{line}: {word}: {test.partition('.')[2]}: {kind}{f' ({why})' if why else ''}", flush=True)
    for (word, kind), number in sorted(kinds.items(), key=lambda each: (each[0][0], -each[1])):
        print(f"{number:5} {word}: {kind}")
    print(", ".join(f"{number} {word}" for word, number in total.most_common()))
