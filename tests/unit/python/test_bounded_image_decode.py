"""Run the decode queue, size and storage checks through both compilers."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "image" / "BoundedImageDecode.btrc"


def test_bounded_image_decode(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    generated = tmp_path / f"bounded-{compiler}.c"
    executable = tmp_path / f"bounded-{compiler}"
    plan = _transpile(compiler, FIXTURE, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", FIXTURE, reference, request)
        assert reference.read_bytes() == generated.read_bytes()
        assert reference_plan.read_bytes() == plan.read_bytes()
    cc = "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc)
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.strip() == "PASS BoundedImageDecode"
