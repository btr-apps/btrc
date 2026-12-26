"""A settings window of Win32, `tests/windows_ui`, which uses itself as a person does."""

from __future__ import annotations

import os
import shutil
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
    def test_a_settings_window_is_used(self) -> None:
        with tempfile.TemporaryDirectory(prefix="btrc-ui-", ignore_cleanup_errors=True) as root:
            folder = Path(root, "WindowsUI")
            shutil.copytree(Path(__file__).parent / "windows_ui", folder, ignore=shutil.ignore_patterns("build"))
            (folder / "icon.png").write_bytes(square(1024))
            out = Path(root, "out")
            with real_headers.system("windows", self) as sdk:
                with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(Path(root, "cc"), sdk.compiler)}):
                    # Only a bundle has the app's icon in the program.
                    self.assertEqual(cli.main(["bundle", str(folder), "--target", "windows", "--jobs", "4", "--store", str(Path(root, "store")), "--out", str(out)]), 0)
            program, = out.rglob("*.exe")
            with mock.patch.dict(os.environ, {"BTRC_GUI_BACKGROUND": "1"}):
                done = real_headers.run_windows(self, program, Path(root), SECONDS)
            if done is not None:
                self.assertEqual((done.stdout.replace("\r\n", "\n"), done.returncode), (PRINTED, 0), done.stderr)


if __name__ == "__main__":
    unittest.main()
