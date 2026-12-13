"""Labels and a text field with symbols, emoji, CJK, Arabic, combining marks and a missing glyph, checked pixel by pixel on a headless compositor."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from tests.unit.python.synthetic_fonts import color_font, outline_font
from tests.unit.python.test_first_party_wayland_window import (
    SESSION,
    client,  # noqa: F401
    input_device,  # noqa: F401
    native_wayland_root,  # noqa: F401
    wayland_session_env,
)
from tests.unit.python.test_wayland_button_titles import build_layout_probe, compare


def _dejavu() -> Path | None:
    """DejaVu Sans covers the symbols, Arabic and combining marks; the dev shell's font configuration names it."""
    configuration = os.environ.get("BTRC_FONTS_CONFIG", "")
    if configuration and Path(configuration).is_file():
        for directory in re.findall(r"<dir>([^<]+)</dir>", Path(configuration).read_text(encoding="utf-8")):
            for found in Path(directory).glob("**/DejaVuSans.ttf"):
                return found
    return None


@pytest.mark.parametrize("frontend", ["python", "selfhost"])
def test_unicode_text_on_the_compositor(frontend, native_wayland_root, input_device, tmp_path, request):  # noqa: F811
    dejavu = _dejavu()
    if dejavu is None:
        pytest.skip("needs DejaVu Sans from the dev shell's BTRC_FONTS_CONFIG")
    program = build_layout_probe("WaylandUnicodeText", tmp_path, frontend, request, native_wayland_root)
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    shutil.copyfile(dejavu, fonts / "DejaVuSans.ttf")
    # Fallback faces the desktop font lacks: blocks for two ideographs, and
    # a color strike whose emoji is a red square.
    outline_font(
        fonts / "ideographs.ttf", "Test Ideographs", {0x4E2D: (100, -100, 900, 700), 0x6587: (200, 0, 800, 600)}
    )
    color_font(fonts / "emoji.ttf", "Test Emoji", {0x1F600: (230, 30, 30, 255)})
    config = tmp_path / "fonts.conf"
    config.write_text(
        f"<fontconfig><dir>{escape(str(fonts))}</dir>"
        "<alias><family>sans-serif</family><prefer><family>DejaVu Sans</family><family>Test Ideographs</family></prefer></alias>"
        "<alias><family>emoji</family><prefer><family>Test Emoji</family></prefer></alias></fontconfig>"
    )
    subprocess.run(
        [SESSION, "--wayland", "--", sys.executable, __file__, program, input_device, config],
        env=wayland_session_env(),
        check=True,
        timeout=60,
    )


if __name__ == "__main__":
    compare(*sys.argv[1:], size=(200, 168))
