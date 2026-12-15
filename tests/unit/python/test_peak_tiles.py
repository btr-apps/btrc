"""Bounded waveform ingestion and signed stereo tiles through both compilers."""

import subprocess
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

FIXTURES = Path(__file__).resolve().parents[3] / "tests/native/audio"


@pytest.mark.parametrize("probe", ["PeakPyramidCheck", "PeakTileCheck", "PeakCacheCheck"])
def test_waveform_tiles(compiler: str, tmp_path: Path, request: pytest.FixtureRequest, probe: str) -> None:
    source = FIXTURES / f"{probe}.btrc"
    generated = tmp_path / f"{probe}-{compiler}.c"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()
    executable = tmp_path / "waveform"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    result = subprocess.run([executable], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "PASS\n"
