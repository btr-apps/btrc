"""Exercise public wrapped label sizing and compare the full native compositor image."""

import shutil
import subprocess
import sys
from xml.sax.saxutils import escape

import pytest

from tests.unit.python.test_first_party_wayland_window import (
    NATIVE,
    SESSION,
    client,  # noqa: F401
    input_device,  # noqa: F401
    native_wayland_root,  # noqa: F401
    wayland_session_env,
)
from tests.unit.python.test_wayland_button_titles import build_layout_probe, compare


@pytest.mark.parametrize("frontend", ["python", "selfhost"])
def test_public_wayland_label_layout_and_compositor(frontend, native_wayland_root, input_device, tmp_path, request):  # noqa: F811
    program = build_layout_probe("WaylandLabels", tmp_path, frontend, request, native_wayland_root)
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    shutil.copyfile(NATIVE.parent / "fixtures/shaping-fixture.ttf", fonts / "ui.ttf")
    config = tmp_path / "fonts.conf"
    config.write_text(
        f"<fontconfig><dir>{escape(str(fonts))}</dir><alias><family>sans-serif</family><prefer><family>Test</family></prefer></alias></fontconfig>"
    )
    subprocess.run(
        [SESSION, "--wayland", "--", sys.executable, __file__, program, input_device, config],
        env=wayland_session_env(),
        check=True,
        timeout=40,
    )


if __name__ == "__main__":
    compare(*sys.argv[1:], click=(17, 12))
