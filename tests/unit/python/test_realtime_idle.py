"""Timed-out tasks retain the scratch lease, sleeping workers release it."""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.python.test_native_realtime_pool import _build_c, _plain_environment


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses the Linux linker's --wrap option")
@pytest.mark.parametrize("sanitizer", ["thread", "address,undefined"])
def test_realtime_idle_probe(tmp_path: Path, sanitizer: str) -> None:
    executable = tmp_path / "pool-idle"
    hooks = [f"-Wl,--wrap=btrcRealtimePlatform{hook}" for hook in ("Wait", "Wake", "Now", "Sleep")]
    _build_c(executable, "WorkerPoolIdle.c", *hooks, f"-fsanitize={sanitizer}", "-fno-sanitize-recover=all")
    ran = subprocess.run([executable], env=_plain_environment(), text=True, capture_output=True, timeout=30)
    assert ran.returncode == 0, (ran.returncode, ran.stderr)
    assert ran.stdout == "PASS\n"
    assert ran.stderr == ""
