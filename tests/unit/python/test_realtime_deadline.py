"""The callback cannot start a timed wait without a working clock."""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.python.test_native_realtime_pool import _build_c


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses the Linux linker's --wrap option")
def test_realtime_pool_clock_failure(tmp_path: Path) -> None:
    executable = tmp_path / "deadline"
    _build_c(executable, "WorkerPoolDeadline.c", "-Wl,--wrap=btrcRealtimePlatformNow")
    ran = subprocess.run([executable], capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, (ran.returncode, ran.stderr)
    assert ran.stdout == "PASS\n"
