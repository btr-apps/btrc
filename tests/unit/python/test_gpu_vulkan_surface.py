"""The Vulkan backend presents to a Wayland surface (docs/design/gpu-native.md, 9.4).

``tests/native/gui/linux/VulkanPresentation.c`` gives the driver the
session compositor's ``wl_display`` and a ``wl_surface`` as a
``BtrcGpuSurfaceSource``, presents one cleared frame and checks a readback
of it made in the same batch. It needs a Wayland compositor (the headless
session of .github/ci/headless-session.sh has one) and a Vulkan device
that can present to it.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.harness.gpu import (
    DRIVER_HEADER_DIRECTORY,
    NO_VULKAN,
    PROBE_TIMEOUT,
    STRICT_C11,
    VulkanRuntime,
    vulkan_probe_sources,
)
from tests.harness.toolchains import C_COMPILE_TIMEOUT, TOOL_TIMEOUT, configured_c_compiler

REPO = Path(__file__).resolve().parents[3]
PROBE = REPO / "tests" / "native" / "gui" / "linux" / "VulkanPresentation.c"
NO_COMPOSITOR = "requires a Wayland compositor"
UNAVAILABLE = 3
NO_DISPLAY = 4


@pytest.fixture(scope="module")
def presentation(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if platform.system() != "Linux" or not os.environ.get("WAYLAND_DISPLAY"):
        pytest.skip(NO_COMPOSITOR)
    pkg_config = shutil.which("pkg-config")
    assert pkg_config is not None, "the Linux dev shell provides pkg-config and wayland-client"
    flags = subprocess.run(
        [pkg_config, "--cflags", "--libs", "wayland-client"],
        capture_output=True,
        text=True,
        timeout=TOOL_TIMEOUT,
        check=False,
    )
    assert flags.returncode == 0, flags.stderr
    binary = tmp_path_factory.mktemp("vulkan-presentation") / "VulkanPresentation"
    built = subprocess.run(
        [
            *configured_c_compiler(),
            *STRICT_C11,
            f"-I{DRIVER_HEADER_DIRECTORY}",
            str(PROBE),
            "-DBTRC_GPU_NO_PLATFORM_BACKENDS",
            *map(str, vulkan_probe_sources()),
            *flags.stdout.split(),
            "-ldl",
            "-lpthread",
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
        timeout=C_COMPILE_TIMEOUT,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    return binary


def test_a_wayland_surface_presents_a_frame_that_reads_back(presentation: Path, tmp_path: Path) -> None:
    env = dict(VulkanRuntime.discover().environment)
    env.setdefault("BTRC_GPU_PIPELINE_CACHE_DIR", str(tmp_path / "pipeline-cache"))
    ran = subprocess.run(
        [str(presentation)],
        capture_output=True,
        text=True,
        env=env,
        timeout=PROBE_TIMEOUT,
        check=False,
    )
    if ran.returncode == NO_DISPLAY:
        pytest.skip(NO_COMPOSITOR)
    if ran.returncode == UNAVAILABLE:
        pytest.skip(NO_VULKAN)
    assert ran.returncode == 0 and ran.stdout.rstrip().endswith("PASS"), ran.stdout + ran.stderr
