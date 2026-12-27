"""What a program prints, for tests/test_system_symbols.py."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System"), args: list[str] = (), run_in_tempdir: bool = False, extra_env: dict[str, str] | None = None) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "SysNetTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("SysNetTest", *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        run_env = {**os.environ, **extra_env} if extra_env else None
        proc = subprocess.run([res.executable, *args], check=True, capture_output=True, text=True, timeout=30, cwd=td if run_in_tempdir else None, env=run_env)
        return proc.stdout.splitlines()
