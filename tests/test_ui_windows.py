"""A settings window of Win32, `tests/windows_ui`, which uses itself as a person does."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc import build
from tests import native_sdks, real_headers

SECONDS = 180
PRINTED = """\
at first: Speakers, 80%, muted false, reset 0 times
the slider clicked in the middle: Speakers, 50%, muted false, reset 0 times
a step to the right: Speakers, 51%, muted false, reset 0 times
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
            with real_headers.system("windows", self) as sdk:
                with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(Path(root, "cc"), sdk.compiler)}):
                    result = build.build(folder, Path(root, "store"), target="windows", processor=sdk.processor, jobs=4)
                self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
                sources = result.outputs or sorted(map(str, (folder / "build").rglob("*.c")))
                program = sdk.link(sources, Path(root), "ui.exe")
            with mock.patch.dict(os.environ, {"BTRC_GUI_BACKGROUND": "1"}):
                done = real_headers.run_windows(self, program, Path(root), SECONDS)
            if done is not None:
                self.assertEqual((done.stdout.replace("\r\n", "\n"), done.returncode), (PRINTED, 0), done.stderr)


if __name__ == "__main__":
    unittest.main()
