"""The Wayland shared frame reads /proc once per buffer to choose its path, not once per frame.

A linear XRGB frame is sampled on the CPU only when its DMA-BUF lives in
system memory, which /proc/self/fdinfo tells. SharedFrameStorage.c drives the
answer cache with memfds standing in for a producer's ring of buffers and
counts the /proc reads through a wrapped fopen.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import C_COMPILE_TIMEOUT, RUN_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "tests/native/gui/linux/SharedFrameStorage.c"


@pytest.mark.skipif(sys.platform != "linux", reason="the Wayland provider's sources build on Linux")
def test_each_buffer_reads_proc_once(tmp_path: Path):
    executable = tmp_path / "storage"
    build = subprocess.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O1",
            str(HARNESS),
            "-o",
            str(executable),
            "-Wl,--wrap=fopen",
            "-lm",
        ],
        capture_output=True,
        text=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert run.returncode == 0, run.stderr
    assert run.stdout == "read /proc 10 times for 10 buffers\n"
