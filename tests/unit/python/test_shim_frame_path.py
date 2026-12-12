"""The Shim provider's frame path on Linux, in process CPU per frame.

ShimFramePath.btrc builds a typical window through the public GUI facade: a
sidebar and a scroll view of 200 cards, each a rounded panel with a row of
two labels and a button. It scrolls the list a frame at a time, then
resizes the window a frame at a time, and prints the 50th and 95th
percentile and the largest CPU time a frame took, from the change through
the frame it shows. At 120 Hz a frame has 8.33 ms; the frame path gets
under 2 ms of it on the first-party Wayland toolkit, in a headless session
whose output runs at 120 Hz.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.python.linux_provider_fixtures import build_provider_program, require_linux_reader
from tests.unit.python.test_headless_session import SESSION, _require_session_tools

REPO = Path(__file__).resolve().parents[3]
PROGRAM = REPO / "tests/native/gui/linux/ShimFramePath.btrc"
BUDGET_MS = 2.0


@pytest.mark.skipif(sys.platform != "linux", reason="the first-party Wayland toolkit runs on Linux")
@pytest.mark.parametrize("frontend", ["python", "selfhost"])
def test_scroll_and_resize_frames_stay_under_two_milliseconds(tmp_path, request, frontend):
    require_linux_reader()
    _require_session_tools("labwc")
    program = build_provider_program(PROGRAM, tmp_path, frontend, False, request)
    result = subprocess.run([SESSION, "--wayland", "--", program], capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    line = next((text for text in result.stdout.splitlines() if text.startswith("FRAME_PATH|")), "")
    assert line, result.stdout + result.stderr
    print(line)
    values = dict(field.split("=", 1) for field in line.split("|")[1:])
    for kind in ("scroll", "resize"):
        assert float(values[f"{kind}_p95_ms"]) < BUDGET_MS, line
