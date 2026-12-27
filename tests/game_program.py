"""Builds a program that uses the library's games and runs it."""

import tempfile
from pathlib import Path

from btrc.build import build
from manifests import manifest
from test_build import run_program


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
