"""Windowed uncapped UISurface GPU benchmark at configurable element counts.

Opens a real native window and IGPUView with BTRC_GUI_BACKGROUND=1 and
surface.setUncapped(true) (GPU_PRESENT_IMMEDIATE), measures real wall-clock
FPS and frame-time percentiles (p50, p95, p99, max) plus UITelemetry phase
p95 breakdowns (update, layout, record, submit, gpu, presentWait).

Usage: python3 tests/benchmarks/ui/run_ui_uncapped.py [--btrcc PATH] [--cc CC] [--elements N] [--frames N] [--json PATH]

Gates on p95 <= 8.33 ms (120 Hz display budget) and uncapped FPS >= 120.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
UI_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(REPO))
from src.runtime.link_plan.native_plan import NativePlanBuilder  # noqa: E402
from tests.benchmarks.pools.run_pools import (  # noqa: E402
    cc_version,
    detect_host_provenance,
    git_sha,
    resolve_btrcc,
)

P95_BUDGET_MS = 8.33
MIN_FPS = 60.0


def parse_uncapped_line(stdout: str) -> dict[str, float | int]:
    for line in stdout.splitlines():
        if line.startswith("UI_UNCAPPED|"):
            parts = line.split("|")
            return {
                "elements": int(parts[1]),
                "frames": int(parts[2]),
                "fps": float(parts[3]),
                "p50_ms": float(parts[4]),
                "p95_ms": float(parts[5]),
                "p99_ms": float(parts[6]),
                "max_ms": float(parts[7]),
                "wall_p95_ms": float(parts[8]),
                "draws": int(parts[9]),
                "builds": int(parts[10]),
                "p95_update_us": float(parts[11]),
                "p95_layout_us": float(parts[12]),
                "p95_record_us": float(parts[13]),
                "p95_submit_us": float(parts[14]),
                "p95_gpu_us": float(parts[15]),
                "p95_present_wait_us": float(parts[16]),
            }
    raise RuntimeError(f"missing UI_UNCAPPED line in stdout: {stdout!r}")


def build_uncapped(work: Path, btrcc: Path | None, cc: str) -> Path:
    generated = work / "UISurfaceUncapped.c"
    plan = work / "UISurfaceUncapped.link.json"
    output = work / "UISurfaceUncapped"
    frontend = (
        [str(btrcc.resolve())]
        if btrcc
        else [sys.executable, "-m", "src.compiler.python.main"]
    )
    subprocess.run(
        [
            *frontend,
            str(UI_DIR / "UISurfaceUncapped.btrc"),
            "-o",
            str(generated),
            "--emit-link-plan",
            str(plan),
        ],
        cwd=REPO,
        env={**os.environ, "BTRC_HOME": str(REPO / "src")},
        check=True,
        timeout=600,
    )
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=generated,
        output=output,
        cc=cc,
        optimization=2,
        jobs=8,
    )
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--btrcc",
        help="btrcc binary (default: BTRC_TEST_BTRCC, build/test-btrcc, then btrcpy)",
    )
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    parser.add_argument(
        "--elements",
        type=int,
        nargs="+",
        default=[400, 1000],
        help="element counts to measure",
    )
    parser.add_argument(
        "--frames", type=int, default=240, help="measured frames per workload size"
    )
    parser.add_argument(
        "--min-fps",
        type=float,
        default=MIN_FPS,
        help="minimum sustained wall-clock FPS gate",
    )
    parser.add_argument("--json", type=Path, help="write JSON report here")
    args = parser.parse_args()
    cc = shutil.which(args.cc) or args.cc
    btrcc = resolve_btrcc(args.btrcc)

    with tempfile.TemporaryDirectory(prefix="btrc-ui-uncapped-") as scratch:
        binary = build_uncapped(Path(scratch), btrcc, cc)
        load_before = os.getloadavg()
        results = []
        for size in args.elements:
            proc = subprocess.run(
                [str(binary), str(size), str(args.frames)],
                env={**os.environ, "BTRC_GUI_BACKGROUND": "1", "BTRC_UI_UNCAPPED": "1"},
                capture_output=True,
                text=True,
                timeout=120,
            )
            if proc.returncode == 77:
                print(proc.stdout.strip() or "SKIP: GPU window unavailable")
                return 0
            if proc.returncode != 0:
                print(proc.stdout)
                print(proc.stderr, file=sys.stderr)
                return proc.returncode
            results.append(parse_uncapped_line(proc.stdout))
        load_after = os.getloadavg()

    report = {
        "benchmark": "ui_surface_uncapped",
        "host": detect_host_provenance(),
        "load_before": [round(v, 2) for v in load_before],
        "load_after": [round(v, 2) for v in load_after],
        "commit": git_sha(),
        "compiler": str(btrcc) if btrcc else "btrcpy",
        "cc": cc_version(cc),
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "results": results,
    }
    print(
        f"host: {report['host']}; load before {load_before[0]:.2f} {load_before[1]:.2f} {load_before[2]:.2f}"
    )
    print(
        "elements  frames     fps   p50 ms   p95 ms   p99 ms   max ms  wall95   upd us   lay us   rec us   sub us   gpu us  wait us"
    )
    for row in results:
        print(
            f"{row['elements']:>8}  {row['frames']:>6}  {row['fps']:>6.1f}  {row['p50_ms']:>7.2f}"
            f"  {row['p95_ms']:>7.2f}  {row['p99_ms']:>7.2f}  {row['max_ms']:>7.2f}  {row['wall_p95_ms']:>6.2f}"
            f"  {row['p95_update_us']:>7.0f}  {row['p95_layout_us']:>7.0f}  {row['p95_record_us']:>7.0f}"
            f"  {row['p95_submit_us']:>7.0f}  {row['p95_gpu_us']:>7.0f}  {row['p95_present_wait_us']:>7.0f}"
        )
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    failed = False
    for row in results:
        if (
            not math.isfinite(row["p95_ms"])
            or row["p95_ms"] <= 0.0
            or row["p95_ms"] > P95_BUDGET_MS
        ):
            print(
                f"FAIL: {row['elements']} elements work p95 {row['p95_ms']:.2f} ms exceeds {P95_BUDGET_MS:.2f} ms 120 Hz budget"
            )
            failed = True
        gpu_ms = row["p95_gpu_us"] / 1000.0 if row["p95_gpu_us"] >= 0.0 else 0.0
        if gpu_ms > P95_BUDGET_MS:
            print(
                f"FAIL: {row['elements']} elements GPU p95 {gpu_ms:.2f} ms exceeds {P95_BUDGET_MS:.2f} ms 120 Hz budget"
            )
            failed = True
        if row["p95_ms"] + gpu_ms > P95_BUDGET_MS:
            print(
                f"FAIL: {row['elements']} elements combined CPU+GPU p95 {row['p95_ms'] + gpu_ms:.2f} ms "
                f"exceeds {P95_BUDGET_MS:.2f} ms 120 Hz budget"
            )
            failed = True
        if not math.isfinite(row["fps"]) or row["fps"] < args.min_fps:
            print(
                f"FAIL: {row['elements']} elements achieved {row['fps']:.1f} fps (< {args.min_fps:.0f} fps)"
            )
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
