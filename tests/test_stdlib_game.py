"""Game programs for clocks, collisions, cameras, scenes, tilemaps, input and rendering.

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
from manifests import manifest  # noqa: E402
from test_build import run_program  # noqa: E402


def _run_game_prog(code: str, extra_deps: tuple[str, ...] = ()) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="btrc-game-std-") as raw:
        root = Path(raw)
        pkg = root / "GameTestApp"
        pkg.mkdir()
        deps = ("Library.Core", "Library.System", "Library.Geometry", "Library.GPU", "Library.Hardware", "Library.Game")
        (pkg / "btrc.toml").write_text(manifest("GameTestApp", *deps, *extra_deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, root / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc.stdout.splitlines()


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
