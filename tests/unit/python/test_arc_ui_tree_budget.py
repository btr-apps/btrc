"""Budget for building a UI-shaped object graph (tests/benchmarks/arc/UITreeBuild.btrc).

A panel build makes 1,025 views, each in a two-object cycle with its node,
plus actions that hold the panel. Every release during the build leaves
rc == edge_rc on some object, so each one asks the witness walk for a proof
of liveness. The budget is that every proof succeeds: no suspect and no
cycle collection in the whole run (before the witness rules a five-round run
made 24,280 suspects and 1,990 collections). The timing check compares the
build with the same program built without cycle collection, which costs the
allocations and count updates alone.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS

REPO = Path(__file__).resolve().parents[3]
BENCHMARK = REPO / "tests" / "benchmarks" / "arc" / "UITreeBuild.btrc"
VIEWS = 1025
# A build may cost at most this many times the build without cycle
# collection. Measured best-of-20 ratios: 5.8 on an M1 Max and 6.3 on a
# Ryzen 9 7950X after the witness rules, 17.5 and 26 before.
BUILD_TO_FLOOR_BUDGET = 12.0

COUNTERS = r"""
__attribute__((destructor)) static void ui_tree_counters(void) {
    fprintf(stderr, "ARC_COUNTERS|%llu|%llu\n",
        (unsigned long long)__BTRC_AL(&__btrc_cycle_collections_atomic, memory_order_relaxed),
        (unsigned long long)__BTRC_AL(&__btrc_s_adds, memory_order_relaxed));
}
"""


def _compiler() -> str:
    if not HOST_C_COMPILERS:
        pytest.skip("no host C compiler")
    return HOST_C_COMPILERS[0]


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("ui-tree")
    output = out / "UITreeBuild.c"
    result = subprocess.run(
        [sys.executable, "-m", "src.compiler.python.main", str(BENCHMARK), "--no-cache", "-o", str(output)],
        cwd=REPO,
        env={**os.environ, "BTRC_CACHE_DIR": str(out / "cache")},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    return output


def _build(source: Path, output: Path, *flags: str) -> Path:
    result = subprocess.run(
        [
            _compiler(),
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            *flags,
            str(source),
            "-pthread",
            "-lm",
            "-o",
            str(output),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    return output


def _run(executable: Path, rounds: int) -> tuple[list[str], str]:
    result = subprocess.run([str(executable), str(rounds)], capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    fields = result.stdout.strip().split("|")
    assert fields[0] == "UI_TREE", result.stdout
    assert int(fields[1]) == VIEWS
    return fields, result.stderr


def test_ui_tree_build_needs_no_cycle_collection(generated: Path, tmp_path: Path) -> None:
    source = tmp_path / "UITreeBuild.counters.c"
    source.write_text(generated.read_text(encoding="utf-8") + COUNTERS, encoding="utf-8")
    executable = _build(source, tmp_path / "ui-tree-counters")
    _, stderr = _run(executable, 5)
    counters = [line for line in stderr.splitlines() if line.startswith("ARC_COUNTERS|")]
    assert counters == ["ARC_COUNTERS|0|0"], stderr


def test_ui_tree_build_stays_near_allocation_cost(generated: Path, tmp_path: Path) -> None:
    full = _build(generated, tmp_path / "ui-tree")
    floor = _build(generated, tmp_path / "ui-tree-floor", "-DBTRC_SINGLE_THREADED=1", "-DBTRC_BATCH_FAST_RUNTIME=1")
    full_fields, _ = _run(full, 20)
    floor_fields, _ = _run(floor, 20)
    assert full_fields[-1] == floor_fields[-1]
    best_build_us = max(int(full_fields[3]), 1)
    best_floor_us = max(int(floor_fields[3]), 1)
    ratio = best_build_us / best_floor_us
    print(f"UITreeBuild best build {best_build_us} us, without cycle collection {best_floor_us} us, ratio {ratio:.1f}")
    assert ratio <= BUILD_TO_FLOOR_BUDGET, (full_fields, floor_fields)
