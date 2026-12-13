"""Run the inter-process primitive benchmarks and record their numbers as JSON.

Each benchmark prints ``IPC_BENCH|<case>|...`` lines and takes an iteration
count. It is built with ``alloc_counter.c`` and run twice, at N and 2N
iterations; the difference in heap allocations is what the steady state
allocates, reported per iteration.

    python3 -m tests.benchmarks.ipc.run_ipc [--btrcc PATH] [--iterations N] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from src.compiler.python.frontend.packages import PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.benchmarks.pools.run_pools import ALLOC_COUNTER, detect_host_provenance, git_sha, parse_alloc_stats

REPO = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
BENCHMARKS = ("SessionBench.btrc", "RingBench.btrc", "ColumnTableBench.btrc")
NIX_ON_APPLE = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}


def _environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in NIX_ON_APPLE}


def build(source: Path, work: Path, btrcc: str | None) -> Path:
    target = PackageTarget.parse(None)
    target_text = f"{target.operating_system}-{target.architecture}"
    generated = work / f"{source.stem}.c"
    plan = generated.with_suffix(".json")
    environment = {**os.environ, "BTRC_CACHE_DIR": str(work / "cache"), "BTRC_HOME": str(REPO / "src")}
    if btrcc:
        command = [btrcc, "--strict-imports", "--target", target_text, "--emit-link-plan", str(plan), str(source)]
    else:
        command = [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--strict-imports",
            "--target",
            target_text,
            "--emit-link-plan",
            str(plan),
            "--no-cache",
            "-o",
            str(generated),
        ]
    result = subprocess.run(command, cwd=REPO, env=environment, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(result.stderr)
    if btrcc:
        generated.write_text(result.stdout)
    executable = work / source.stem
    linker = ["-O2", "-DNDEBUG", str(ALLOC_COUNTER)]
    if platform.system() == "Linux":
        linker += ["-Wl,--wrap=malloc", "-Wl,--wrap=calloc", "-Wl,--wrap=realloc", "-Wl,--wrap=free"]
    cc = "/usr/bin/clang" if platform.system() == "Darwin" else "cc"

    def run(command, **options):
        return subprocess.run(command, **{**options, "env": _environment()})

    NativePlanBuilder(runner=run).build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc=cc,
        compile_flags=("-O2", "-DNDEBUG"),
        link_flags=tuple(linker),
    )
    return executable


def measure(executable: Path, iterations: int) -> tuple[list[list[str]], int]:
    ran = subprocess.run(
        [str(executable), str(iterations)], capture_output=True, text=True, timeout=600, env=_environment()
    )
    if ran.returncode != 0:
        raise RuntimeError(f"{executable.name} {iterations}: exit {ran.returncode}\n{ran.stderr}")
    lines = [line.split("|")[1:] for line in ran.stdout.splitlines() if line.startswith("IPC_BENCH|")]
    return lines, parse_alloc_stats(ran.stderr)["total_allocs"]


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--btrcc", help="transpile with this self-hosted compiler instead of the reference")
    parser.add_argument("--iterations", type=int, default=20000)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--only", help="run only the benchmark of this file name")
    options = parser.parse_args(arguments)
    report = {
        "host": detect_host_provenance(),
        "commit": git_sha(),
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "compiler": "btrcc" if options.btrcc else "reference",
        "benchmarks": {},
    }
    with tempfile.TemporaryDirectory(prefix="ipc-bench-") as scratch:
        for name in BENCHMARKS:
            if options.only and name != options.only:
                continue
            source = HERE / name
            if not source.is_file():
                continue
            work = Path(scratch) / source.stem
            work.mkdir()
            executable = build(source, work, options.btrcc)
            lines, single = measure(executable, options.iterations)
            _, double = measure(executable, options.iterations * 2)
            report["benchmarks"][source.stem] = {
                "iterations": options.iterations,
                "cases": [{"case": line[0], "values": line[1:]} for line in lines],
                "steady_state_allocations_per_iteration": (double - single) / options.iterations,
            }
            for line in lines:
                print("|".join(line))
            print(
                f"{source.stem}: {(double - single) / options.iterations:.4f} allocations per iteration in the steady state"
            )
    text = json.dumps(report, indent=2) + "\n"
    if options.out:
        options.out.write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
