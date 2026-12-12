"""Steady frames on the machine's GPU allocate nothing that grows: RSS stays flat over 1,000 batches."""

from __future__ import annotations

import pytest

from tests.unit.python.gpu_library_fixtures import FRONTENDS, GpuLibraryProgram


@pytest.mark.parametrize("frontend", FRONTENDS)
def test_steady_frames_keep_resident_memory_flat(frontend: str, tmp_path, request) -> None:
    """1,000 frames on Vulkan, Metal or Direct3D 12 leak nothing, such as a command buffer per batch."""
    output = GpuLibraryProgram.create("RealSteadyFrames", tmp_path, fake=False).run(frontend, request)
    assert output.splitlines() == [
        "frames: 1000",
        "rss measured: true",
        "rss growth under 2 MiB: true",
        "ring pages flat: true",
        "PASS: steady frames",
    ]
