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
from collections.abc import Callable
from functools import cache
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

# Keep the module fixtures on one worker under CI's --dist=loadgroup.
pytestmark = pytest.mark.xdist_group(name="thumbnail_grid")
GridSources = Callable[[str, str], tuple[Path, Path]]

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "thumbnail_grid"
RUN_TIMEOUT = 300
NO_DEVICE = "requires a GPU device"
LAYERS = "PASS: slot pools, ring window, scheduler, layouts and content cache\n"
GPU = "PASS: ring uploads, grid pixels, whole-texture assets and an allocation-free update\n"


def _cc() -> str:
    return "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")


@pytest.fixture(scope="module")
def grid_sources(tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest) -> GridSources:
    """Use the same C and link plan for parity and execution, once per program and frontend."""
    directory = tmp_path_factory.mktemp("thumbnail-grid")

    @cache
    def transpile(compiler: str, program: str) -> tuple[Path, Path]:
        generated = directory / f"{program}-{compiler}.c"
        plan = _transpile(compiler, FIXTURE / f"{program}.btrc", generated, request)
        return generated, plan

    return transpile


def _build(generated: Path, plan: Path) -> Path:
    executable = generated.with_suffix("")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=_cc())
    return executable


@pytest.fixture(scope="module")
def grid_benchmark(grid_sources: GridSources) -> Path:
    return _build(*grid_sources("python", "ThumbnailGridBench"))


def test_grid_check_passes_on_both_frontends(compiler: str, grid_sources: GridSources) -> None:
    """Layer checks always; ring uploads, pixels and a zero-allocation update where a GPU opens."""
    executable = _build(*grid_sources(compiler, "ThumbnailGridCheck"))
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert ran.stdout.startswith(LAYERS), ran.stdout + ran.stderr
    if ran.returncode == 77:
        pytest.skip(NO_DEVICE)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert GPU in ran.stdout


@pytest.mark.usefixtures("immutable_btrcc")
def test_grid_check_is_the_same_c_on_both_frontends(grid_sources: GridSources) -> None:
    """Compare both compilers once for each check, benchmark and live program."""
    for program in ("ThumbnailGridCheck", "ThumbnailGridBench", "ThumbnailGridLive"):
        generated, plan = grid_sources("btrc", program)
        reference, reference_plan = grid_sources("python", program)
        assert generated.read_bytes() == reference.read_bytes(), program
        assert plan.read_bytes() == reference_plan.read_bytes(), program


def _fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split("|") if "=" in part)


def test_benchmark_update_allocates_nothing(grid_benchmark: Path) -> None:
    """A 10,000-item fling: the frame thread's update makes no allocator call."""
    ran = subprocess.run(
        [str(grid_benchmark), "alloc", "10000", "120"], capture_output=True, text=True, timeout=RUN_TIMEOUT
    )
    if ran.returncode != 0 and "GPU" in ran.stderr:
        pytest.skip(NO_DEVICE)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    summary = _fields([line for line in ran.stdout.splitlines() if "update_allocs_per_frame" in line][-1])
    if summary["probe"] == "true":
        assert float(summary["update_allocs_per_frame"]) == 0.0, ran.stdout
    measured = subprocess.run(
        [str(grid_benchmark), "pinch", "100000", "36", "masonry", "phases"],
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
def test_layout_of_100000_items_fits_its_budget(arrangement: str, grid_benchmark: Path) -> None:
    """A full layout of 100,000 items in under 25 ms here (5 ms on the acceptance machines), and a smaller reflow."""
    ran = subprocess.run(
        [str(grid_benchmark), "layout", "100000", "1", arrangement], capture_output=True, text=True, timeout=RUN_TIMEOUT
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    fields = _fields(ran.stdout.splitlines()[0])
    assert float(fields["full_ms"]) < 25.0, ran.stdout
    assert float(fields["reflow_ms"]) <= float(fields["full_ms"]) * 1.5, ran.stdout
    assert fields["anchor_stable"] == "true", ran.stdout
    assert 0 < int(fields["resize_frame_max_items"]) < 4096, ran.stdout
