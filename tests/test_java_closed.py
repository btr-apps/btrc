"""An object of Java that can be closed is closed when the program closes it or lets go of it, once, and not when somebody else goes on using it.

It runs an app on Android's emulator, which only runs on Linux. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_java_closed
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc.build import build
from tests.devices import HOME, ROOT, device, run_on, script

APP, STORE = Path(__file__).parent / "java_closed", os.environ.get("BTRC_DEVICES_STORE") or HOME / "store"


class JavaClosed(unittest.TestCase):
    def built(self, package: Path, **more) -> str:
        made = build(package, Path(STORE), 4, **more)
        self.assertEqual([*map(str, made.diagnostics)], [])
        self.assertIsNotNone(made.executable, made.why)
        return str(made.executable)

    def test_files_that_java_opens(self):
        phone = device("android")
        if why := phone.missing():
            self.skipTest(f"no android here: {why}")
        with tempfile.TemporaryDirectory(prefix="btrc-closed-") as folder:
            with mock.patch.dict(os.environ, BTRC_CC=script(phone.home / phone.cc, phone.compiler()[0]), SDKROOT=str(HOME / "android/headers")):
                program = self.built(APP, target="android", processor=phone.processor, profile="app")
            apk = Path(folder, "closed.apk")
            subprocess.run([self.built(ROOT / "tools/android-package"), "apk", APP, program, "--out", apk], check=True)
            done = run_on("android", apk, timeout=600)
        lines = [each for each in done.output.splitlines() if not each.startswith("s_gl")]
        self.assertEqual((done.exit, lines), (0, [
            "before close: true, after: false", "let go of: false", "with closes = false: true",
            "its channel has 0 bytes", "after letting go of its channel: true", "after closing its channel: false",
            "after 1 call of a listener: true"]))


if __name__ == "__main__":
    unittest.main()
