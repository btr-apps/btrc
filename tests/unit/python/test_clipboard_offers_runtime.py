"""Private clipboard transfer fixtures, with no connection to a desktop."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.skipif(sys.platform != "linux", reason="Wayland transport")
@pytest.mark.parametrize("driver", ["gcc", "clang"])
def test_wayland_clipboard_private_transfer(tmp_path: Path, driver: str) -> None:
    source = ROOT / "tests/native/gui/clipboard_offers/WaylandTransfer.c"
    output = tmp_path / "transfer"
    subprocess.run(
        [
            driver,
            "-Wall",
            "-Wextra",
            "-Werror",
            "-std=c11",
            "-pedantic-errors",
            "-pthread",
            "-ffunction-sections",
            "-fdata-sections",
            "-Wl,--gc-sections",
            "-fsanitize=address,undefined",
            str(source),
            "-o",
            str(output),
        ],
        check=True,
        timeout=90,
    )
    subprocess.run([str(output)], check=True, timeout=10)
