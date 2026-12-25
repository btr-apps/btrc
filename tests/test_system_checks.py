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
from unittest import mock

from btrc import build
from test_build import run_program
from tests import native_sdks, real_headers

PROGRAM = Path(__file__).parent / "system"
# What Wine does otherwise than Windows, where these pass.
ONLY_WINE = ("FAILED a program with a long path: CreateProcessW", "FAILED process numbers ",
             "FAILED replacing a file while others read it: SetFileInformationByHandle",
             "FAILED half a surrogate pair in the name of a new file",
             "FAILED a replaced file keeps its attributes: AS, A",
             "FAILED run in a folder that a child can't start in: no error", "FAILED spawn in a folder that a child can't start in: no error")
# Wine starts every process with the help of others, so nothing tells how much time the program itself used. This only ends a run that hangs.
WINE_SECONDS = 1800


class TestSystemChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-checks-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        shutil.copytree(PROGRAM, self.dir / "SystemChecks", ignore=shutil.ignore_patterns("build"))

    def build(self, target: str = "", processor: str = "") -> build.Result:
        result = build.build(self.dir / "SystemChecks", self.dir / "store", target=target, processor=processor, jobs=4)
        self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
        return result

    def programs(self, target: str, name: str) -> dict[str, Path]:
        """Read the headers and emit C for each processor before passing it to the matching compiler."""
        programs = {}
        for processor in real_headers.PROCESSORS:
            with real_headers.system(target, self, processor) as sdk:
                # Use the same compiler to read the headers and compile the program. This also selects
                # musl on a glibc host and the right sysroot for each Android ABI.
                cc = native_sdks._script(self.dir / f"cc-{processor}", sdk.compiler)
                with mock.patch.dict(os.environ, {"BTRC_CC": cc}):
                    result = self.build(target, processor if target != "android" else "")
                folder = self.dir / "SystemChecks" / "build" / (target if target == "android" else f"{target}-{processor}")
                sources = result.outputs or sorted(map(str, folder.rglob("*.c")))
                programs[processor] = sdk.link(sources, self.dir, name)
        return programs

    def passes(self, executable) -> None:
        self.check(run_program(executable, cwd=self.dir, encoding="utf-8", errors="replace"))

    def check(self, done: subprocess.CompletedProcess, known: tuple[str, ...] = ()) -> None:
        """The program prints a line for each check that fails and, last, how many passed."""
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
        programs = self.programs("linux", "checks")
        if sys.platform == "linux" and platform.machine() in programs:
            self.passes(programs[platform.machine()])
        else:
            real_headers.not_tested(f"{self.id()}: built, but only Linux can run it")

    def test_on_windows(self):
        programs = self.programs("windows", "checks.exe")
        real_headers.not_tested(f"{self.id()}: {'' if real_headers.REAL_WINDOWS else 'real Windows, and '}Windows on Arm")
        wine = real_headers.wine()
        if wine is None:
            real_headers.not_tested(f"{self.id()}: built, but there is no Wine to run it")
            return
        home = self.dir / "wine"
        home.mkdir()
        environment = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "HOME": str(home), "XDG_RUNTIME_DIR": str(home),
                       "WINEPREFIX": str(home / "prefix"), "WINEDEBUG": "-all",
                       "WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=d;mshtml=d"}
        # A run that is ended leaves the processes behind that Wine started for it.
        self.addCleanup(subprocess.run, [Path(wine).with_name("wineserver"), "-k"], env=environment, timeout=60, check=False)
        self.check(subprocess.run([wine, programs["x86_64"]], cwd=self.dir, env=environment, capture_output=True, encoding="utf-8",
                                  errors="replace", timeout=WINE_SECONDS), known=() if real_headers.REAL_WINDOWS else ONLY_WINE)

    def test_on_android(self):
        self.programs("android", "checks")
        real_headers.not_tested(f"{self.id()}: built, but only Android can run it")


if __name__ == "__main__":
    unittest.main()
