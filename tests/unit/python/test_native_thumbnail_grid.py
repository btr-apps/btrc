"""Library.UI.Collections.ThumbnailGrid and its residency layer, through both frontends.

ThumbnailGridCheck runs the GPU-free layer checks (SlotPool, RingWindow,
TaskScheduler, GridLayout in each arrangement) and, with a GPU, a tile
written through the upload ring, a grid frame read back pixel by pixel, and
an allocation count around a flinging grid's update. The benchmark's alloc
and layout scenarios run in short modes: update allocates nothing, and the
layouts of 100,000 items stay inside their budgets.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "thumbnail_grid"
RUN_TIMEOUT = 300
NO_DEVICE = "requires a GPU device"
LAYERS = "PASS: slot pools, ring window, scheduler, layouts and content cache\n"
GPU = "PASS: ring uploads, grid pixels, whole-texture assets and an allocation-free update\n"


def _cc() -> str:
    return "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")


def _build(compiler: str, program: str, tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    generated = tmp_path / f"{program}-{compiler}.c"
    executable = tmp_path / f"{program}-{compiler}"
    _transpile(compiler, FIXTURE / f"{program}.btrc", generated, request)
    NativePlanBuilder().build(
        plan_path=generated.with_suffix(".json"), generated_c=generated, output=executable, cc=_cc()
    )
    return executable


def test_grid_check_passes_on_both_frontends(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Layer checks always; ring uploads, pixels and a zero-allocation update where a GPU opens."""
    executable = _build(compiler, "ThumbnailGridCheck", tmp_path, request)
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert ran.stdout.startswith(LAYERS), ran.stdout + ran.stderr
    if ran.returncode == 77:
        pytest.skip(NO_DEVICE)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert GPU in ran.stdout


def test_grid_check_is_the_same_c_on_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """The self-hosted compiler emits the reference compiler's bytes for the check and the benchmark."""
    if compiler != "btrc":
        pytest.skip("compares the self-hosted output with the reference")
    for program in ("ThumbnailGridCheck", "ThumbnailGridBench", "ThumbnailGridLive"):
        generated = tmp_path / f"{program}.c"
        plan = _transpile(compiler, FIXTURE / f"{program}.btrc", generated, request)
        reference = tmp_path / f"{program}-reference.c"
        reference_plan = _transpile("python", FIXTURE / f"{program}.btrc", reference, request)
        assert generated.read_bytes() == reference.read_bytes(), program
        assert plan.read_bytes() == reference_plan.read_bytes(), program


def _fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split("|") if "=" in part)


def test_benchmark_update_allocates_nothing(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """A 10,000-item fling: the frame thread's update makes no allocator call."""
    executable = _build("python", "ThumbnailGridBench", tmp_path, request)
    ran = subprocess.run(
        [str(executable), "alloc", "10000", "120"], capture_output=True, text=True, timeout=RUN_TIMEOUT
    )
    if ran.returncode != 0 and "GPU" in ran.stderr:
        pytest.skip(NO_DEVICE)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    summary = _fields([line for line in ran.stdout.splitlines() if "update_allocs_per_frame" in line][-1])
    if summary["probe"] == "true":
        assert float(summary["update_allocs_per_frame"]) == 0.0, ran.stdout
    measured = subprocess.run(
        [str(executable), "pinch", "100000", "36", "masonry", "phases"],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
    )
    assert measured.returncode == 0, measured.stdout + measured.stderr
    timing = _fields(measured.stdout.splitlines()[-1])
    assert 0 <= int(timing["slow_frame"]) < 36
    elapsed = sum(int(timing[f"slow_{phase}_ns"]) for phase in ("update", "record", "submit"))
    assert elapsed == int(timing["slow_wall_ns"]) > 0
    assert elapsed / 1_000_000 == pytest.approx(float(timing["cpu_frame_max"]), abs=0.00051)


@pytest.mark.parametrize("arrangement", ["justified", "masonry"])
def test_layout_of_100000_items_fits_its_budget(
    arrangement: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """A full layout of 100,000 items in under 25 ms here (5 ms on the acceptance machines), and a smaller reflow."""
    executable = _build("python", "ThumbnailGridBench", tmp_path, request)
    ran = subprocess.run(
        [str(executable), "layout", "100000", "1", arrangement], capture_output=True, text=True, timeout=RUN_TIMEOUT
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    fields = _fields(ran.stdout.splitlines()[0])
    assert float(fields["full_ms"]) < 25.0, ran.stdout
    assert float(fields["reflow_ms"]) <= float(fields["full_ms"]) * 1.5, ran.stdout
    assert fields["anchor_stable"] == "true", ran.stdout
    assert 0 < int(fields["resize_frame_max_items"]) < 4096, ran.stdout
