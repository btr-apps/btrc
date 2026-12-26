"""Which tests read which files of the standard library, so that a change runs the tests that use what has changed.

    python3 -B -m tests.uses record <file> tests.test_net_codes.Codes ...
    python3 -B -m tests.uses since <file> main

`record` runs tests as `python3 -m unittest -v --durations 0` does, and notes in the file which files of stdlib/ and tests/corpus/ each
class has read. Several can note in one file at once. `since` prints the classes that use something that differs from a revision, for
`xargs python3 -B -m unittest`. A class that starts btrc as a program of its own is among them each time, and a change of the compiler
or of spec/ concerns all of them.

The tests in tests/packages need no list: `btrc-build test` runs them again if their program has changed.
"""

from __future__ import annotations

import collections
import fcntl
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = tuple(f"{ROOT / name}{os.sep}" for name in ("stdlib", "tests/corpus"))
EVERYTHING = "*"  # in place of a file: the class starts btrc itself, and what that reads isn't seen here


class Uses(unittest.TextTestResult):
    """Notes what is read from the start of a class to its end."""

    def __init__(self, *given, **named):
        super().__init__(*given, **named)
        self.read: dict[str, set[str]] = collections.defaultdict(set)
        self.now = ""
        sys.addaudithook(self.heard)

    def heard(self, event: str, given: tuple) -> None:
        if event == "open" and isinstance(given[0], (str, Path)):
            path = os.path.realpath(given[0])
            if path.startswith(FOLDERS):
                self.read[self.now].add(os.path.relpath(path, ROOT))
        elif event == "subprocess.Popen" and any("btrc." in str(word) for word in given[1]):
            self.read[self.now].add(EVERYTHING)

    def startTest(self, test) -> None:
        self.now = f"{type(test).__module__}.{type(test).__qualname__}"
        super().startTest(test)


def record(file: Path, names: list[str]) -> int:
    results = []
    kind = lambda *given, **named: results.append(Uses(*given, **named)) or results[-1]  # noqa: E731
    done = unittest.main(module=None, argv=["tests.uses", *names], exit=False, verbosity=2,
                         testRunner=unittest.TextTestRunner(resultclass=kind, verbosity=2, durations=0)).result
    before = done.read.pop("", set())  # what setUpClass of the first class has read, and what all of them share
    with file.open("a") as out:
        fcntl.flock(out, fcntl.LOCK_EX)
        out.writelines(json.dumps([name, sorted(read | before)]) + "\n" for name, read in done.read.items())
    return not done.wasSuccessful()


def since(file: Path, revision: str) -> int:
    changed = set(subprocess.run(["git", "diff", "--name-only", revision, "--"], cwd=ROOT, capture_output=True, text=True,
                                 check=True).stdout.split())
    changed |= set(subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True,
                                  check=True).stdout.split())
    uses = dict(map(json.loads, file.read_text().splitlines()))  # the last record of a class is the one that counts
    everyone = any(name.startswith(("engine/", "spec/")) for name in changed)
    print("\n".join(sorted(name for name, read in uses.items()
                           if everyone or EVERYTHING in read or changed & {*read, f"tests/{name.split('.')[1]}.py"})))
    return 0


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["record", file, *names] if names:
            sys.exit(record(Path(file), names))
        case ["since", file, revision]:
            sys.exit(since(Path(file), revision))
        case _:
            sys.exit(__doc__)
