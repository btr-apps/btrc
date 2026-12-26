"""One program, `tests/net`, that checks TCP, UDP, name lookup, HTTP, its server and Unix sockets of `Library.Net` on the machine
itself: built for Windows, where Wine runs it, for this machine and for phones. Whom TLS trusts isn't in it.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_windows

On real Windows 11: with the `bin` folder of a guest first on PATH and BTRC_WINDOWS_LIVE set, as for `test_system_checks`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc import build
from test_build import run_program
from test_net_limits import certificate
from tests import devices, native_sdks, real_headers

PROGRAM = Path(__file__).parent / "net"
CHECKS = 34
# The megabytes of a large body on a phone. Elsewhere the program has a number of its own.
PHONE_MEGABYTES = 100
# Each step of a check has its own limit, so this only ends a run that hangs.
WINE_SECONDS = 1200


class TestNetOnWindows(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="btrc-net-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        shutil.copytree(PROGRAM, self.dir / "NetChecks", ignore=shutil.ignore_patterns("build"))
        certificate(self, self.dir)

    def build(self, target: str = "") -> build.Result:
        result = build.build(self.dir / "NetChecks", self.dir / "store", target=target, jobs=4)
        self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
        return result

    def check(self, done: subprocess.CompletedProcess) -> None:
        """The program prints a line for each check when it ends, and last how many passed."""
        lines = done.stdout.splitlines()
        for line in lines:
            if line.startswith("NOT TESTED: "):
                real_headers.not_tested(f"{self.id()}: {line.removeprefix('NOT TESTED: ')}")
        self.assertEqual((lines[-1:], done.returncode), ([f"{CHECKS} passed, 0 failed"], 0), done.stdout + done.stderr)

    def test_on_windows(self) -> None:
        """zig compiles it with its checks for undefined behaviour, which end the program at what is misaligned or overflows."""
        with real_headers.system("windows", self) as sdk:
            compiler = native_sdks._script(self.dir / "cc", sdk.compiler)
            with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
                result = self.build("windows")
            sources = result.outputs or sorted(map(str, (self.dir / "NetChecks" / "build").rglob("*.c")))
            sdk.libraries += ("-lws2_32", "-lcrypt32")
            program = sdk.link(sources, self.dir, "net.exe")
        done = real_headers.run_windows(self, program, self.dir, WINE_SECONDS)
        if done is not None:
            self.check(done)

    def test_on_phones(self) -> None:
        for name in ("iphone", "android"):
            with self.subTest(name):
                if why := devices.device(name).missing():
                    real_headers.not_tested(f"{self.id()}: no {name} here: {why}")
                    continue
                files = [self.dir / "cert.pem", self.dir / "key.pem"]
                done = devices.run_on(name, self.dir / "NetChecks", [PHONE_MEGABYTES], timeout=WINE_SECONDS, files=files)
                self.check(subprocess.CompletedProcess(name, done.exit, done.output, ""))

    def test_on_this_machine(self) -> None:
        self.check(run_program(self.build().executable, cwd=self.dir, encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
