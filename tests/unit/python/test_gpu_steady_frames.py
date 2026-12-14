"""Steady frames on the machine's GPU allocate nothing that grows: RSS stays flat over 1,000 batches."""

from __future__ import annotations

import pytest

from tests.unit.python.gpu_library_fixtures import FRONTENDS, ROOT, GpuLibraryProgram


@pytest.mark.parametrize("frontend", FRONTENDS)
def test_steady_frames_keep_resident_memory_flat(frontend: str, tmp_path, request, monkeypatch) -> None:
    """1,000 frames on Vulkan, Metal or Direct3D 12 leak nothing, such as a command buffer per batch."""
    monkeypatch.chdir(ROOT)  # Resolve the checked-in font on hosts without a system font.
    monkeypatch.setenv("BTRC_GPU_PIPELINE_CACHE_DIR", str(tmp_path / "pipeline-cache"))
    output = GpuLibraryProgram.create("RealSteadyFrames", tmp_path, fake=False).run(frontend, request)
    print(output, end="")
    values = GpuLibraryProgram.values(output)
    assert values["PASS"] == "steady frames"
    assert values["frames"] == values["uploads"] == "1000"
    assert 0 < int(values["warm ring bytes"]) == int(values["ring bytes"]) <= 4 * 1024 * 1024
    assert min(int(values["rss before"]), int(values["rss after"])) > 0
    assert int(values["rss growth bytes"]) < 2 * 1024 * 1024, output
