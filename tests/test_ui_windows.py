"""A window of Win32 has the icon of its app, which only a bundle has in its program. The other tests of Win32 are in tests/packages/Win32."""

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


class TestWindowsUI(unittest.TestCase):
    def test_a_window_has_the_icon_of_its_app(self) -> None:
        with tempfile.TemporaryDirectory(prefix="btrc-ui-", ignore_cleanup_errors=True) as root:
            app, out = Path(root, "app"), Path(root, "out")
            shutil.copytree(Path(__file__).parent / "windows_ui", app, ignore=shutil.ignore_patterns("build"))
            (app / "icon.png").write_bytes(square(1024))
            with real_headers.system("windows", self) as sdk:
                with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(Path(root, "cc"), sdk.compiler)}):
                    self.assertEqual(cli.main(["bundle", str(app), "--target", "windows", "--jobs", "4", "--store", str(Path(root, "store")), "--out", str(out)]), 0)
            program, = out.rglob("*.exe")
            with mock.patch.dict(os.environ, {"BTRC_GUI_BACKGROUND": "1"}):
                done = real_headers.run_windows(self, program, Path(root), SECONDS)
            if done is not None:
                said = "icons in the title bar and in the taskbar: true, true"
                self.assertEqual((done.stdout.strip(), done.returncode), (said, 0), done.stderr)


if __name__ == "__main__":
    unittest.main()
