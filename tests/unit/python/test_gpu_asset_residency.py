"""Standalone C11 tests for src/stdlib/GPU/AssetResidency.h (no btrc runtime).

Verifies deterministic state transitions, generation-tagged cancellation,
frame-budgeted band slicing, RGBA8 mipmap halving, backpressure, and LRU
eviction under ASan+UBSan, plus a 4-worker concurrent stress test under
ThreadSanitizer.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tests.unit.python.test_native_shm_ring import _plain_environment

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "gpu" / "asset_residency_threads.c"
COMPILE_TIMEOUT = 120
RUN_TIMEOUT = 120


def _build(tmp_path: Path, name: str, sanitizer: str) -> Path:
    executable = tmp_path / name
    driver = "/usr/bin/clang" if sys.platform == "darwin" else "clang"
    command = [
        driver,
        "-std=c11",
        "-pedantic-errors",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O1",
        "-g",
        "-pthread",
        f"-fsanitize={sanitizer}",
        str(FIXTURE),
        "-o",
        str(executable),
    ]
    built = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT,
        env=_plain_environment(),
    )
    assert built.returncode == 0, built.stderr
    return executable


def test_asset_residency_unit_under_asan_ubsan(tmp_path: Path) -> None:
    executable = _build(tmp_path, "asset-residency-unit", "address,undefined")
    ran = subprocess.run(
        [str(executable), "unit"],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
        env=_plain_environment(),
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == "PASS: unit\n"
    assert ran.stderr == ""


def test_asset_residency_threads_under_tsan(tmp_path: Path) -> None:
    executable = _build(tmp_path, "asset-residency-tsan", "thread")
    ran = subprocess.run(
        [str(executable), "threads"],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
        env=_plain_environment(),
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.startswith("PASS: threads (submitted=4000 "), ran.stdout
    assert ran.stderr == ""
