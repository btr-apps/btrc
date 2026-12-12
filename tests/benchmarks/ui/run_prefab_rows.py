"""Measure process CPU and allocations from a model snapshot to the UI command buffer.

The host counts native input writes. No window is opened and no GPU commands
are submitted. Run under nix develop with a compiler from this checkout.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SOURCE = Path(__file__).with_name("UIPrefabRows.btrc")
sys.path.insert(0, str(REPO))

from src.runtime.link_plan.native_plan import NativePlanBuilder  # noqa: E402
from tests.benchmarks.pools.run_pools import (  # noqa: E402
    ALLOC_COUNTER,
    cc_version,
    detect_host_provenance,
    git_sha,
    parse_alloc_stats,
)

CASES = (("meters", 1024), ("scroll", 1000), ("scroll", 100000), ("unchanged", 1024), ("text", 1024), ("level", 1024))
FRAMES = 1200


def build(work: Path, compiler: Path | None, cc: str) -> Path:
    generated = work / "rows.c"
    plan = work / "rows.json"
    counter = work / "counter.o"
    output = work / "rows"
    frontend = [str(compiler.resolve())] if compiler else [sys.executable, "-m", "src.compiler.python.main"]
    subprocess.run(
        [*frontend, str(SOURCE), "-o", str(generated), "--emit-link-plan", str(plan)],
        cwd=REPO,
        env={**os.environ, "BTRC_HOME": str(REPO / "src")},
        check=True,
        timeout=900,
    )
    subprocess.run([cc, "-O2", "-std=c11", "-c", str(ALLOC_COUNTER), "-o", str(counter)], check=True, timeout=60)
    flags = [str(counter)]
    if sys.platform == "linux":
        flags.extend(f"-Wl,--wrap={name}" for name in ("malloc", "calloc", "realloc", "free"))
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=generated,
        output=output,
        cc=cc,
        optimization=2,
        jobs=8,
        link_flags=flags,
    )
    return output


def measure(binary: Path, mode: str, rows: int) -> dict[str, int | float | str]:
    def run(frames: int, clock: str) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [str(binary), mode, f"{rows:06d}", str(frames), clock],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode:
            raise RuntimeError(f"{mode} failed ({result.returncode})\n{result.stdout}\n{result.stderr}")
        return result

    line = next(line for line in run(FRAMES, "cpu").stdout.splitlines() if line.startswith("PREFAB|"))
    _, case, size, frames, capacity, opened, p50, p99, maximum, per_bind, writes, rss, checksum = line.split("|")
    # Both runs perform the same setup, warm-up and teardown. Neither prints
    # a timing report or stores samples, so formatting and sorting cannot
    # affect the allocation delta.
    low, high = 120, 600
    first = parse_alloc_stats(run(low, "alloc").stderr)
    second = parse_alloc_stats(run(high, "alloc").stderr)
    if not first["total_allocs"] or not second["total_allocs"]:
        raise RuntimeError("The allocator probe did not observe setup")
    return {
        "mode": case,
        "rows": int(size),
        "frames": int(frames),
        "slots": int(capacity),
        "open_cpu_ns": int(opened),
        "p50_cpu_ns": int(p50),
        "p99_cpu_ns": int(p99),
        "max_cpu_ns": int(maximum),
        "mean_cpu_ns_per_bind": float(per_bind) if mode in ("unchanged", "text", "level") else 0,
        "native_input_writes": int(writes),
        "rss_bytes": int(rss),
        "checksum": int(checksum),
        "allocations_per_frame": (second["total_allocs"] - first["total_allocs"]) / (high - low),
        "setup_allocated_bytes": first["bytes"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--btrcc", type=Path, help="self-hosted compiler from this tree (default btrcpy)")
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if sys.platform not in ("linux", "darwin"):
        parser.error("The allocation counter needs Linux or macOS")
    with tempfile.TemporaryDirectory(prefix="prefab-rows-") as scratch:
        binary = build(Path(scratch), args.btrcc, args.cc)
        before = os.getloadavg()
        results = [measure(binary, mode, size) for mode, size in CASES]
        after = os.getloadavg()
    report = {
        "host": detect_host_provenance(),
        "commit": git_sha(),
        "compiler": str(args.btrcc or "btrcpy"),
        "cc": cc_version(args.cc),
        "load_before": before,
        "load_after": after,
        "scope": "process CPU through command recording, simulated native host, no GPU or display pacing",
        "results": results,
    }
    encoded = json.dumps(report, indent=2)
    print(encoded)
    if args.json:
        args.json.write_text(encoded + "\n", encoding="utf-8")
    failures = []
    for case in results:
        if case["allocations_per_frame"] != 0:
            failures.append(f"{case['mode']} {case['rows']} changed the heap allocation count")
        if case["max_cpu_ns"] >= 1_000_000:
            failures.append(f"{case['mode']} {case['rows']} reached 1 ms CPU")
        if case["mode"] == "scroll" and case["open_cpu_ns"] >= 1_000_000_000 / 120:
            failures.append(f"{case['rows']} exceeded the 120 Hz first-frame budget")
    small, large = results[1:3]
    if small["slots"] != large["slots"] or small["setup_allocated_bytes"] != large["setup_allocated_bytes"]:
        failures.append("Table storage grew with the model")
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
