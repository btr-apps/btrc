"""Check batch reference ownership and allocation failures on a controlled Vulkan timeline."""

import os
from pathlib import Path

from tests.harness.gpu import PROBES, ShaderHeader, VulkanProbe


def test_vulkan_batch_references(tmp_path: Path) -> None:
    probe = VulkanProbe.build(PROBES / "BatchReferences.c", ShaderHeader(), tmp_path, includes_driver=True)
    result = probe.run("references", dict(os.environ))
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "PASS Vulkan inline references, spill, cancellation and retirement"
