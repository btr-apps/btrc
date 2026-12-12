"""CoreAudio's interleaved buffer operations use only portable C."""

import subprocess
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("compiler", HOST_C_COMPILERS)
def test_capture_and_playback_blocks(compiler: str, tmp_path: Path) -> None:
    executable = tmp_path / "blocks"
    source = ROOT / "tests/native/audio/AudioBlocks.c"
    include = ROOT / "src/stdlib/Media/Audio/Native"
    flags = ["-std=c11", "-pedantic-errors", "-O2", "-Wall", "-Wextra", "-Werror"]
    for sanitizer in ([], ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]):
        command = [compiler, *flags, *sanitizer, "-I", include, source, "-o", executable]
        subprocess.run(command, check=True, timeout=60)
        ran = subprocess.run([executable], capture_output=True, text=True, check=True, timeout=10)
        assert ran.stdout == "PASS\n"
        assert ran.stderr == ""
