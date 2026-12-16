"""Fail a scheduler join and verify that each image client retains its resources until retry."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import NativeBindingPackage
from tests.unit.python.test_network_runtime import _transpile

NATIVE = Path(__file__).resolve().parents[2] / "native"
FAULTS = NATIVE / "background_jobs"


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="pthread fault injection requires a POSIX host")
def test_thumbnail_owner_shutdown(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    NativeBindingPackage.require_reader()
    fixture = NativeBindingPackage.write(
        NATIVE / "thumbnail_grid" / "ThumbnailOwnerShutdown.btrc",
        tmp_path / "package",
        FAULTS / "NativeThreadFaultControl.h",
        ("job_fault_at", "job_fault_calls", "job_fault_live_threads", "FAULT_JOIN"),
    )
    generated = tmp_path / f"owners-{compiler}.c"
    plan = _transpile(compiler, fixture, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", fixture, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")
    probe = tmp_path / "faults.o"
    subprocess.run(
        [cc, "-std=c11", "-pthread", "-c", str(FAULTS / "NativeThreadFaults.c"), "-o", str(probe)],
        check=True,
        timeout=90,
    )

    def instrument(command, **kwargs):
        # Other units, especially the GPU runtime, must use real pthreads.
        if "-c" in command and str(generated) in command:
            command = [*command, "-include", str(FAULTS / "NativeThreadFaults.h")]
        return subprocess.run(command, **kwargs)

    executable = tmp_path / "owners"
    NativePlanBuilder(runner=instrument).build(
        plan_path=plan, generated_c=generated, output=executable, cc=cc, link_flags=(str(probe),)
    )
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.stdout.startswith("PASS decode shutdown\n"), result.stdout + result.stderr
    if result.returncode == 77:
        pytest.skip("decode retry passed, grid shutdown requires a GPU device")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS grid shutdown" in result.stdout
