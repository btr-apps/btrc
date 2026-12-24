"""One program, `tests/system`, that checks files and child processes of `Library.System`: built for this machine and for others,
and run wherever this machine can run it.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_checks
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from btrc import build
from tests import real_headers

PROGRAM = Path(__file__).parent / "system"
# What Wine does otherwise than Windows, where these pass.
ONLY_WINE = ("FAILED a program with a long path: CreateProcessW", "FAILED process numbers ",
             "FAILED replacing a file while others read it: SetFileInformationByHandle",
             "FAILED half a surrogate pair in the name of a new file",
             "FAILED a replaced file keeps its attributes: AS, A")


class TestSystemChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-checks-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def build(self, target: str = "") -> build.Result:
        shutil.copytree(PROGRAM, self.dir / "SystemChecks", ignore=shutil.ignore_patterns("build"))
        result = build.build(self.dir / "SystemChecks", self.dir / "store", target=target, jobs=4)
        self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
        return result

    def sources(self, target: str) -> list[str]:
        """The C files of the program for `target`. The ones for this machine's own system are in the package."""
        return self.build(target).outputs or sorted(map(str, (self.dir / "SystemChecks" / "build").rglob("*.c")))

    def passes(self, *command, known: tuple[str, ...] = (), **options) -> None:
        """Runs the program, which prints a line for each check that fails and, last, how many passed."""
        done = subprocess.run([*map(str, command)], cwd=self.dir, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=300, **options)
        lines = done.stdout.splitlines()
        self.assertTrue(lines and " passed, " in lines[-1], done.stdout + done.stderr)
        self.assertEqual([line for line in lines if line.startswith("FAILED") and not line.startswith(known)], [])
        self.assertGreater(int(lines[-1].split()[0]), 100, lines[-1])
        for line in lines:
            if line.startswith("NOT TESTED: "):
                real_headers.not_tested(f"{self.id()}: {line.removeprefix('NOT TESTED: ')}")

    def test_on_this_machine(self):
        self.passes(self.build().executable)

    def test_on_linux_with_musl(self):
        with real_headers.system("linux", self) as linux:
            programs = linux.link(self.sources("linux"), self.dir, "checks")
        if sys.platform == "linux" and platform.machine() in programs:
            self.passes(programs[platform.machine()])
        else:
            real_headers.not_tested(f"{self.id()}: built, but only Linux can run it")

    def test_on_windows(self):
        with real_headers.system("windows", self) as windows:
            programs = windows.link(self.sources("windows"), self.dir, "checks.exe")
        real_headers.not_tested(f"{self.id()}: real Windows, and Windows on Arm")
        wine = real_headers.wine()
        if wine is None:
            real_headers.not_tested(f"{self.id()}: built, but there is no Wine to run it")
            return
        home = self.dir / "wine"
        home.mkdir()
        environment = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "HOME": str(home), "XDG_RUNTIME_DIR": str(home),
                       "WINEPREFIX": str(home / "prefix"), "WINEDEBUG": "-all",
                       "WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=d;mshtml=d"}
        self.passes(wine, programs["x86_64"], known=ONLY_WINE, env=environment)

    def test_on_android(self):
        with real_headers.system("android", self) as android:
            android.link(self.sources("android"), self.dir, "checks")
        real_headers.not_tested(f"{self.id()}: built, but only Android can run it")


if __name__ == "__main__":
    unittest.main()
