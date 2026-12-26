"""Library.Game for every system: what it draws and computes is tested in tests/packages/Game.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_limits.py tests/test_stdlib_game.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import real_headers  # noqa: E402
from btrc.build import build  # noqa: E402


class TestStdlibGame(unittest.TestCase):
    def test_game_cross_target_windows_web_and_apple_check_only(self):
        """Library.Game compiles with 0 diagnostics on every target whose system headers this computer has. Only a Mac has Apple's."""
        import shutil
        with tempfile.TemporaryDirectory(prefix="btrc-game-xtarget-") as raw:
            td = Path(raw)
            game_copy = td / "GameCopy"
            shutil.copytree(ROOT / "stdlib" / "Game", game_copy, ignore=shutil.ignore_patterns("build"))
            for tgt in (("macos", "ios", "ipados") if sys.platform == "darwin" else ()) + ("linux", "android", "windows", "web"):
                with self.subTest(target=tgt), real_headers.for_target(tgt, self):
                    res = build(game_copy, td / f"store_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"Library.Game check_only failed on target={tgt}: {res.diagnostics}")
            self.assertFalse((game_copy / "build").exists())


if __name__ == "__main__":
    unittest.main()
