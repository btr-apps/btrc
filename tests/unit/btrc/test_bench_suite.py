"""The benchmark suite runs end to end on the shared self-host compiler."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from src.compiler.python import Compiler, CompilerOptions
from src.compiler.python.artifacts.cache import CompilerCache
from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.benchmarks.main import main
from tests.benchmarks.suite import PROGRAMS, REPO
from tests.harness.toolchains import RUN_TIMEOUT, TRANSPILE_TIMEOUT


def test_exception_benchmark_selects_one_runtime_in_both_compilers(immutable_btrcc: Path, tmp_path: Path) -> None:
    """Switch variants without clearing either compiler's cache or changing the source."""

    program = PROGRAMS / "RunExceptions.btrc"
    generated = tmp_path / "RunExceptions.c"
    plan = tmp_path / "RunExceptions.link.json"
    binary = tmp_path / "RunExceptions"
    compiler = Compiler(cache=CompilerCache())
    checksum = sum(len(f"holder-{i}") for i in range(150_000)) + 50_000 * len("divisible ")
    for batch in (False, True):
        options = CompilerOptions(batch_runtime=batch, map_stdlib_positions=True)
        reference = compiler.compile(program.read_text(), str(program), options)
        assert reference.failure is None and reference.c_source is not None, reference.failure
        flags = ["--batch-runtime"] if batch else []
        subprocess.run(
            [str(immutable_btrcc), *flags, "--emit-link-plan", str(plan), str(program), "-o", str(generated)],
            cwd=REPO,
            check=True,
            timeout=TRANSPILE_TIMEOUT,
        )
        emitted = generated.read_bytes()
        assert emitted == reference.c_source.encode("utf-8")
        assert b"BTRC_SINGLE_THREADED" not in emitted and b"BTRC_BATCH_FAST_RUNTIME" not in emitted
        assert (b"__btrc_string_slab_allocate" in emitted) == batch
        assert (b"__btrc_string_addr_bounds" in emitted) != batch
        NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=binary)
        run = subprocess.run([str(binary)], capture_output=True, check=True, timeout=RUN_TIMEOUT)
        assert run.stdout == f"{checksum}\n".encode()


def test_suite_measures_hello_and_checks_against_a_fresh_baseline(immutable_btrcc: Path, tmp_path: Path) -> None:
    results = tmp_path / "results.json"
    recorded = tmp_path / "baseline.json"
    common = [
        "--btrcc",
        str(immutable_btrcc),
        "--repeat",
        "1",
        "--programs",
        "BenchHello",
        "--out-dir",
        str(tmp_path / "out"),
    ]
    assert main(["baseline", *common, "--json", str(results), "--baseline", str(recorded)]) == 0
    metrics = json.loads(results.read_text())["metrics"]
    assert metrics["c.BenchHello.parity"] == 1
    assert metrics["btrcc.startup_ms"] > 0 and metrics["btrcc.compile.BenchHello_ms"] > 0
    assert metrics["c.BenchHello.bytes"] > 0 and metrics["binary.BenchHello.bytes"] > 0
    assert "btrcc.phase.BenchHello.lower_ms" in metrics and "run.BenchHello_ms" in metrics
    assert metrics["btrcc.compile.BenchHello_peak"] > 1 << 20  # the compile's own peak memory, in bytes
    assert main(["check", "--results", str(results), "--baseline", str(recorded)]) == 0
    # A metric that leaves its slack is a failure; a missing platform is only one under --strict.
    metrics["c.BenchHello.bytes"] = metrics["c.BenchHello.bytes"] * 2
    worse = tmp_path / "worse.json"
    worse.write_text(json.dumps({"meta": json.loads(results.read_text())["meta"], "metrics": metrics}))
    assert main(["check", "--results", str(worse), "--baseline", str(recorded)]) == 1
    assert main(["check", "--results", str(results), "--baseline", str(tmp_path / "none.json")]) == 0
    assert main(["check", "--results", str(results), "--baseline", str(tmp_path / "none.json"), "--strict"]) == 1


def test_module_entry_point_prints_help() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "tests.benchmarks", "--help"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=TRANSPILE_TIMEOUT,
    )
    assert completed.returncode == 0 and "bench-baseline" not in completed.stderr
