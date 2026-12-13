"""Benchmark Library.UI.Collections.ThumbnailGrid headlessly, uncapped.

Builds tests/native/thumbnail_grid/ThumbnailGridBench.btrc through the link
plan and runs it into an offscreen 3840x2160 target at scale 2 over 300,
10,000 and 100,000 synthetic images:

- fling: kinetic scrolling at 12,000 points per second, turning at each end;
  per-frame CPU (update, and the whole recorded frame) and GPU time, uncapped
  frames per second, CPU and GPU samples over the 8.33 ms budget, and how long
  items entering the view wait for their coarse and display tiers.
- pinch: a zoom sweep from 180 pt cells to 40, up to 600 and back.
- cold: device open, time to the first usable frame, and time until every
  visible cell has its coarse and its display tier.
- rest: time to fill the view at rest after a jump, and after a fling stops.
- alloc: allocator calls per frame in update() (the component's frame path)
  on the frame thread and on all threads, and in the whole frame.
- layout: justified and masonry passes, reflow, append, resize sweep.

Usage: python3 tests/benchmarks/ui/run_thumbnail_grid.py [--compiler btrcpy|btrcc]
       [--sizes 300,10000,100000] [--frames 1500] [--paced] [--phases] [--json PATH]
       [--build-only PATH | --executable PATH]

--build-only links the benchmark and exits, so a shared build lock is held
only while it links; --executable then runs that build.

--phases times the slowest frame's update, recording and submission in
nanoseconds, with the frame thread's CPU time alongside elapsed time. The
fence wait maximum is separate. Offscreen timings cannot measure display drops.

Exits 1 when update() allocates in a steady-state frame.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from src.runtime.link_plan.native_plan import NativePlanBuilder

PROGRAM = REPO / "tests" / "native" / "thumbnail_grid" / "ThumbnailGridBench.btrc"
RUN_TIMEOUT = 600


def build(compiler: str, directory: Path) -> Path:
    """Transpiles and links the benchmark; returns the executable."""
    generated = directory / "bench.c"
    plan = directory / "bench.json"
    executable = directory / "bench"
    # A fresh checkout has no bin/btrcpy until `make build`; the module is the same compiler.
    wrapper = REPO / "bin" / compiler
    command = (
        [str(wrapper)]
        if compiler == "btrcc" or wrapper.exists()
        else [sys.executable, "-m", "src.compiler.python.main"]
    )
    transpiled = subprocess.run(
        [*command, str(PROGRAM), "-o", str(generated), "--emit-link-plan", str(plan)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
        check=False,
    )
    if transpiled.returncode != 0:
        raise SystemExit(f"{compiler} failed on {PROGRAM}:\n{transpiled.stdout}{transpiled.stderr}")
    cc = "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc)
    return executable


def run(executable: Path, *arguments: str) -> list[dict[str, str]]:
    """Runs one scenario and returns its THUMB lines as dictionaries."""
    ran = subprocess.run(
        [str(executable), *arguments], capture_output=True, text=True, timeout=RUN_TIMEOUT, check=False
    )
    if ran.returncode != 0:
        raise RuntimeError(f"{' '.join(arguments)} exited {ran.returncode}: {ran.stdout}{ran.stderr}")
    rows = []
    for line in ran.stdout.splitlines():
        if not line.startswith("THUMB|"):
            continue
        parts = line.split("|")
        row = {"scenario": parts[1], "items": parts[2], "arrangement": parts[3]}
        for field in parts[4:]:
            key, _, value = field.partition("=")
            row[key] = value
        rows.append(row)
    return rows


def table(title: str, rows: list[dict[str, str]], columns: list[str]) -> str:
    """A Markdown table of the chosen columns."""
    lines = [f"### {title}", "", "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for row in rows:
        lines.append("| " + " | ".join(row.get(column, "") for column in columns) + " |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--compiler", default="btrcpy", choices=["btrcpy", "btrcc"])
    parser.add_argument("--sizes", default="300,10000,100000")
    parser.add_argument("--frames", type=int, default=1500)
    parser.add_argument("--paced", action="store_true", help="pace frames at 120 Hz instead of uncapped")
    parser.add_argument("--phases", action="store_true", help="time each phase of the slowest frame")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--executable", type=Path, help="run this benchmark build instead of building one")
    parser.add_argument("--build-only", type=Path, help="build the benchmark to this path and exit")
    arguments = parser.parse_args()
    sizes = [int(size) for size in arguments.sizes.split(",")]
    pacing = ["paced"] if arguments.paced else []
    if arguments.phases:
        pacing.append("phases")
    results: dict[str, list[dict[str, str]]] = {}
    if arguments.build_only:
        arguments.build_only.parent.mkdir(parents=True, exist_ok=True)
        build(arguments.compiler, arguments.build_only.parent).replace(arguments.build_only)
        return 0
    with tempfile.TemporaryDirectory(prefix="thumbnail-grid-") as scratch:
        executable = arguments.executable or build(arguments.compiler, Path(scratch))
        for scenario in ("fling", "pinch"):
            results[scenario] = []
            for size in sizes:
                for arrangement in ("uniform", "justified", "masonry"):
                    results[scenario] += run(
                        executable, scenario, str(size), str(arguments.frames), arrangement, *pacing
                    )
        for scenario in ("cold", "rest"):
            results[scenario] = [row for size in sizes for row in run(executable, scenario, str(size), "0")]
        results["alloc"] = [row for size in sizes for row in run(executable, "alloc", str(size), "200")]
        results["layout"] = [
            row
            for size in sizes
            for arrangement in ("uniform", "justified", "masonry")
            for row in run(executable, "layout", str(size), "0", arrangement)
        ]
    frame_columns = [
        "items",
        "arrangement",
        "fps",
        "cpu_update_p50",
        "cpu_update_p99",
        "cpu_frame_p50",
        "cpu_frame_p99",
        "thread_cpu_p50",
        "thread_cpu_p99",
        "gpu_p50",
        "gpu_p99",
        "gpu_max",
        "over_8_33ms",
        "placeholder_pct",
        "display_pct",
        "coarse_latency_p95",
        "display_latency_p50",
        "display_latency_p95",
        "tile_mb",
        "scratch_mb",
        "ring_mb",
        "rss_mb",
    ]
    host = f"{platform.node()} {platform.system()} {platform.machine()}"
    print(f"## ThumbnailGrid on {host}, 3840x2160 at scale 2, {'paced at 120 Hz' if arguments.paced else 'uncapped'}\n")
    print("Times in ms. Latency is from an item entering the view to its tier drawing.\n")
    print(table("Fling at 12,000 pt/s", results["fling"], frame_columns))
    print(table("Pinch-zoom sweep", results["pinch"], frame_columns))
    if arguments.phases:
        phases = [
            "scenario",
            "items",
            "arrangement",
            "slow_frame",
            "slow_wall_ns",
            "slow_update_ns",
            "slow_record_ns",
            "slow_submit_ns",
            "slow_thread_update_ns",
            "slow_thread_record_ns",
            "slow_thread_submit_ns",
            "max_fence_wait_ns",
            "wall_over_1ms",
            "thread_over_1ms",
            "gpu_over_1ms",
        ]
        print(table("Slowest frame in each run", results["fling"] + results["pinch"], phases))
    print(
        table(
            "Cold start",
            results["cold"],
            [
                "items",
                "device_open_ms",
                "first_frame_ms",
                "launch_to_interactive_ms",
                "coarse_resident_ms",
                "display_resident_ms",
                "visible",
            ],
        )
    )
    print(
        table(
            "Residency at rest and after a fling",
            results["rest"],
            ["items", "rest_coarse_ms", "rest_display_ms", "after_fling_coarse_ms", "after_fling_display_ms"],
        )
    )
    alloc_rows = [row for row in results["alloc"] if "update_allocs_per_frame" in row]
    print(
        table(
            "Allocator calls per frame",
            alloc_rows,
            [
                "items",
                "probe",
                "update_allocs_per_frame",
                "update_allocs_all_threads_per_frame",
                "full_frame_allocs_per_frame",
            ],
        )
    )
    print(
        table(
            "Layout",
            results["layout"],
            [
                "items",
                "arrangement",
                "full_ms",
                "reflow_ms",
                "reflowed_items",
                "anchor_stable",
                "append_1000_ms",
                "resize_p50_ms",
                "resize_max_ms",
                "resize_frame_p50_ms",
                "resize_frame_max_ms",
                "resize_frame_max_items",
            ],
        )
    )
    if arguments.json:
        arguments.json.write_text(json.dumps({"host": host, "results": results}, indent=2) + "\n")
    leaking = [row for row in alloc_rows if row.get("probe") == "true" and float(row["update_allocs_per_frame"]) > 0]
    return 1 if leaking else 0


if __name__ == "__main__":
    sys.exit(main())
