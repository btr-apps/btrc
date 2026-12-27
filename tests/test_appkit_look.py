"""The look window of `tests/ui_look` with AppKit's controls: it takes a picture after each of its steps and looks at the pixels. It shows nothing.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_appkit_look
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from native_macos import live_session


class AppKitLook(unittest.TestCase):
    @live_session
    def test_the_look(self):
        with tempfile.TemporaryDirectory(prefix="btrc-look-") as folder:
            for each in ("appkit_look", "ui_look"):
                shutil.copytree(Path(__file__).parent / each, Path(folder, each), ignore=shutil.ignore_patterns("build"))
            result = build(Path(folder, "appkit_look"), Path(folder, "store"), jobs=4)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], cwd=folder, capture_output=True, text=True, timeout=120,
                                  env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertIn("20 of 20 steps", done.stdout, done.stdout + done.stderr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
