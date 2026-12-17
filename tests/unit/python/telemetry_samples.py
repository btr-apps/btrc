"""Generate one pair of traces per test session, then isolate mutating CLI runs."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.toolchains import RUN_TIMEOUT, TRANSPILE_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="session")
def telemetry_samples(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("telemetry-samples")
    source = Path(__file__).with_name("fixtures") / "TelemetrySample.btrc"
    generated = directory / "sample.c"
    plan = directory / "sample.json"
    binary = directory / ("sample.exe" if os.name == "nt" else "sample")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--strict-imports",
            "--emit-link-plan",
            str(plan),
            str(source),
            "-o",
            str(generated),
        ],
        cwd=ROOT,
        env={**os.environ, "BTRC_HOME": str(ROOT / "src")},
        check=True,
        timeout=TRANSPILE_TIMEOUT,
    )
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=binary, optimization=0)
    subprocess.run([str(binary)], cwd=directory, check=True, timeout=RUN_TIMEOUT)
    return directory
