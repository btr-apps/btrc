"""GPUSurfaceRenderer.configure: color space fallback, depth and multisample attachments.

``ViewConfiguration.btrc`` runs against the recording fake driver, whose
surfaces present exactly the color spaces the program names. Every step of the
fallback chain is therefore reached on a machine with any display or none:
extended linear float16 and BT.2020 fall back to Display P3, and Display P3 to
sRGB. The live Metal lane is test_native_gpu_view_configuration.py.
"""

import sys

import pytest

from tests.unit.python.gpu_library_fixtures import FRONTENDS, GpuLibraryProgram

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake GPU driver waits on POSIX threads")


@pytest.mark.parametrize("frontend", FRONTENDS)
def test_view_configuration_falls_back_in_order_and_keeps_its_attachments(frontend: str, tmp_path, request) -> None:
    output = GpuLibraryProgram.create("ViewConfiguration", tmp_path, fake=True).run(frontend, request)
    values = GpuLibraryProgram.values(output)
    # A renderer nobody configured asks the surface for no color space and never queries it.
    assert values["unconfigured"] == "srgb bgra8 depth=none samples=1"
    assert values["capability queries before configure"] == "0"
    assert values["srgb on srgb"] == "srgb bgra8 hdr=false supported=true"
    assert values["p3 on p3"] == "display-p3 bgra8 hdr=false supported=true"
    assert values["p3 on srgb"] == "srgb bgra8 hdr=false supported=false"
    assert values["rec2020 on rec2020"] == "rec2020 rgb10a2 hdr=true supported=true"
    assert values["rec2020 on p3"] == "display-p3 bgra8 hdr=false supported=false"
    assert values["rec2020 on srgb"] == "srgb bgra8 hdr=false supported=false"
    assert values["extended on extended"] == "extended-linear-float16 rgba16f hdr=true supported=true"
    assert values["extended on p3"] == "display-p3 bgra8 hdr=false supported=false"
    assert values["extended on srgb"] == "srgb bgra8 hdr=false supported=false"
    assert values["display gained the range"] == "extended-linear-float16 rgba16f"
    # One multisampled color target and one depth target, kept between frames and remade for a new size.
    assert values["attachments made for two frames"] == "2"
    assert values["depth and samples"] == "depth32f-stencil8 4 srgb"
    assert values["attachments after a resize"] == "4"
    assert "1 or 4 samples, not 2" in values["two samples"]
    # Four capture+normal pairs configure the swapchain readable once and reuse one readback buffer.
    assert values["capture surface configures"] == "1"
    assert values["capture readback buffers"] == "1"
    # Six readbacks run in three concurrent pairs reuse the two-slot readback pool.
    assert values["concurrent readback buffers"] == "2"
    # Six DEVICE buffer reads reuse one pooled staging buffer (0 or 1 newly allocated) and SHARED reads never call device_wait_idle.
    assert int(values["device read staging buffers"]) <= 1
    assert values["buffer read wait idles"] == "0"
    # Offscreen beginFrameDamaged clears frame 1, then preserves frame 2 with a scissor; window surface sends batch_present_damaged.
    assert values["offscreen partial frames"] == "no yes scissors=1"
    assert values["damaged presents"] == "1"
    assert output.rstrip().endswith("PASS: view configuration")
