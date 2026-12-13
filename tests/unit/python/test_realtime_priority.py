"""Linux RealtimeWorkerPool SCHED_FIFO priority above ALSA with RLIMIT_RTPRIO fallback."""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.python.test_native_realtime_pool import _build_c


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses the Linux linker's --wrap option")
def test_realtime_pool_linux_fifo_priority_and_rlimit_fallback(tmp_path: Path) -> None:
    executable = tmp_path / "priority"
    _build_c(
        executable,
        "WorkerPoolPriority.c",
        "-Wl,--wrap=pthread_setschedparam",
        "-Wl,--wrap=getrlimit",
        "-Wl,--wrap=socket",
    )
    ran = subprocess.run([executable], capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, (ran.returncode, ran.stderr)
    assert ran.stdout == "PASS\n"
