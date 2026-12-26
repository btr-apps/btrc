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
from shared_tools import thread_sanitizer
from test_build import run_program
from tests import devices, native_sdks, real_headers

PROGRAM = Path(__file__).parent / "system"
# What Wine does otherwise than Windows, where these pass.
ONLY_WINE = ("FAILED a program with a long path: CreateProcessW", "FAILED process numbers ",
             "FAILED replacing a file while others read it: SetFileInformationByHandle",
             "FAILED half a surrogate pair in the name of a new file",
             "FAILED a replaced file keeps its attributes: AS, A",
             "FAILED run in a folder that a child can't start in: no error", "FAILED spawn in a folder that a child can't start in: no error",
             # Windows tells of the end of a connection at once. Wine's server looks for it with a read that takes nothing out (`sock_poll_event` in
             # server/sock.c), and finds it only when everything that came before has been read.
             "FAILED a socket: the end", "FAILED a place that leaves something unread hears of the end every time")
# Wine starts every process with the help of others, so nothing tells how much time the program itself used. This only ends a run that hangs.
WINE_SECONDS = 900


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
                sdk.libraries += ("-lws2_32",) if target == "windows" else ()
                # Use the same compiler to read the headers and compile the program. This also selects
                # musl on a glibc host and the right sysroot for each Android ABI.
                cc = native_sdks._script(self.dir / f"cc-{processor}", sdk.compiler)
                with mock.patch.dict(os.environ, {"BTRC_CC": cc}):
                    result = self.build(target, processor)
                folder = self.dir / "SystemChecks" / "build" / f"{target}-{processor}"
                sources = result.outputs or sorted(map(str, folder.rglob("*.c")))
                programs[processor] = sdk.link(sources, self.dir, name)
        return programs

    def passes(self, executable) -> None:
        self.check(run_program(executable, cwd=self.dir, encoding="utf-8", errors="replace"))

    def check(self, done: subprocess.CompletedProcess, known: tuple[str, ...] = (), least: int = 80) -> None:
        """The program prints a line for each check that fails and, last, how many passed."""
        lines = done.stdout.splitlines()
        self.assertTrue(lines and " passed, " in lines[-1], done.stdout + done.stderr)
        self.assertEqual([line for line in lines if line.startswith("FAILED") and not line.startswith(known)], [])
        self.assertGreater(int(lines[-1].split()[0]), least, lines[-1])
        for line in lines:
            if line.startswith("NOT TESTED: "):
                real_headers.not_tested(f"{self.id()}: {line.removeprefix('NOT TESTED: ')}")

    def test_on_this_machine(self):
        self.passes(self.build().executable)

    def test_the_thread_sanitizer_finds_nothing_in_the_poller(self):
        (self.dir / "SystemChecks" / "Main.btrc").write_text("""import SystemChecks.{Checks, HandleChecks, PollerChecks};

i32 main() {
	Checks check = Checks();
	checkPoller(check);
	checkHandles(check);
	Console.print(f"{check.passed} passed, {check.failed} failed");
	return check.failed == 0 ? 0 : 1;
}
""")
        with thread_sanitizer(self, self.dir):
            executable = self.build().executable
        done = run_program(executable, cwd=self.dir, seconds=600)
        self.assertEqual(done.stderr, "")
        self.check(done, least=20)

    def test_on_linux_with_musl(self):
        programs = self.programs("linux", "checks")
        if sys.platform == "linux" and platform.machine() in programs:
            self.passes(programs[platform.machine()])
        else:
            real_headers.not_tested(f"{self.id()}: built, but only Linux can run it")

    def test_on_windows(self):
        programs = self.programs("windows", "checks.exe")
        done = real_headers.run_windows(self, programs["x86_64"], self.dir, WINE_SECONDS)
        if done is not None:
            self.check(done, known=() if real_headers.REAL_WINDOWS else ONLY_WINE)

    def test_on_android(self):
        self.programs("android", "checks")

    def test_on_devices(self):
        for name in ("iphone", "android", "android-10", "windows"):
            with self.subTest(name):
                if why := devices.device(name).missing():
                    real_headers.not_tested(f"{self.id()}: no {name} here: {why}")
                    continue
                done = devices.run_on(name, self.dir / "SystemChecks", timeout=600)
                self.check(subprocess.CompletedProcess(name, done.exit, done.output, ""), least=60)


if __name__ == "__main__":
    unittest.main()
