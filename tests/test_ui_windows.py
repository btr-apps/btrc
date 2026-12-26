"""Windows of Win32 that use themselves: the settings in `tests/windows_ui`, and `tests/win32_look`, which looks at its pictures."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc import cli
from tests import native_sdks, real_headers
from tests.test_app_facts import square

# It can wait for the programs of other tests in the guest.
SECONDS = 600
PRINTED = """\
icons in the title bar and in the taskbar: true, true
at first: Speakers, 80%, muted false, reset 0 times
the slider clicked in the middle: Speakers, 50%, muted false, reset 0 times
a step to the right: Speakers, 51%, muted false, reset 0 times
a page down: Speakers, 61%, muted false, reset 0 times
a page up: Speakers, 51%, muted false, reset 0 times
the switch clicked: Speakers, 51%, muted true, reset 0 times
Space: Speakers, 51%, muted false, reset 0 times
the button clicked: Speakers, 80%, muted false, reset 1 times
Tab: ComboBox
Tab: msctls_trackbar32
Tab: Start Muted
Tab: Reset Sound
Tab: ComboBox
Tab: msctls_trackbar32
while a menu is open: Speakers, 80%, muted false, reset 1 times
open before and after: true
while an edge moves: Speakers, 80%, muted false, reset 1 times
moving before and after: true
ends
returned
"""


class TestWindowsUI(unittest.TestCase):
    def _run(self, name: str, command: str) -> subprocess.CompletedProcess | None:
        """Makes the program of tests/`name` with `command` of btrc-build, and runs it where there is a Windows."""
        with tempfile.TemporaryDirectory(prefix="btrc-ui-", ignore_cleanup_errors=True) as root:
            for each in (name, "ui_look"):
                shutil.copytree(Path(__file__).parent / each, Path(root, each), ignore=shutil.ignore_patterns("build"))
            Path(root, name, "icon.png").write_bytes(square(1024))
            order = [command, str(Path(root, name)), "--target", "windows", "--jobs", "4", "--store", str(Path(root, "store"))]
            made = Path(root, name)
            if command == "bundle":
                made = Path(root, "out")
                order += ["--out", str(made)]
            with real_headers.system("windows", self) as sdk:
                with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(Path(root, "cc"), sdk.compiler)}):
                    self.assertEqual(cli.main(order), 0)
            program, = made.rglob("*.exe")
            with mock.patch.dict(os.environ, {"BTRC_GUI_BACKGROUND": "1"}):
                return real_headers.run_windows(self, program, Path(root), SECONDS)

    def test_a_settings_window_is_used(self) -> None:
        # Only a bundle has the app's icon in the program.
        done = self._run("windows_ui", "bundle")
        if done is not None:
            self.assertEqual((done.stdout.replace("\r\n", "\n"), done.returncode), (PRINTED, 0), done.stderr)

    def test_the_look(self) -> None:
        done = self._run("win32_look", "build")
        if done is not None:
            steps = done.stdout.strip().rpartition("\n")[2].partition(",")[0]
            self.assertEqual((steps, done.returncode), ("20 of 20 steps", 0), done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
