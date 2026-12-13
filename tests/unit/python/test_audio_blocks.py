"""CoreAudio and cross-platform interleaved buffer operations use only portable C."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS

ROOT = Path(__file__).resolve().parents[3]
# Nix's developer variables select a toolchain that does not match Apple's
# clang, and its sanitizer runtimes deadlock in dyld under them.
NIX_ON_APPLE = {
    "DEVELOPER_DIR",
    "SDKROOT",
    "NIX_CFLAGS_COMPILE",
    "NIX_LDFLAGS",
    "MACOSX_DEPLOYMENT_TARGET",
}


def _plain_apple_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in NIX_ON_APPLE}


@pytest.mark.parametrize("compiler", HOST_C_COMPILERS)
def test_capture_and_playback_blocks(compiler: str, tmp_path: Path) -> None:
    executable = tmp_path / "blocks"
    source = ROOT / "tests/native/audio/AudioBlocks.c"
    include = ROOT / "src/stdlib/Media/Audio/Native"
    flags = ["-std=c11", "-pedantic-errors", "-O2", "-Wall", "-Wextra", "-Werror"]
    sanitizers = (
        [[]]
        if sys.platform == "darwin"
        else [[], ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]]
    )
    for sanitizer in sanitizers:
        command = [
            compiler,
            *flags,
            *sanitizer,
            "-I",
            include,
            source,
            "-o",
            executable,
        ]
        subprocess.run(command, check=True, timeout=60)
        ran = subprocess.run(
            [executable], capture_output=True, text=True, check=True, timeout=10
        )
        assert ran.stdout == "PASS\n"
        assert ran.stderr == ""


@pytest.mark.skipif(
    sys.platform != "darwin",
    reason="macOS ASan/UBSan uses Apple clang outside Nix wrappers",
)
def test_capture_and_playback_blocks_sanitized_darwin(tmp_path: Path) -> None:
    executable = tmp_path / "blocks-asan"
    source = ROOT / "tests/native/audio/AudioBlocks.c"
    include = ROOT / "src/stdlib/Media/Audio/Native"
    command = [
        "/usr/bin/clang",
        "-std=c11",
        "-pedantic-errors",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fsanitize=address,undefined",
        "-fno-sanitize-recover=all",
        "-I",
        str(include),
        str(source),
        "-o",
        str(executable),
    ]
    env = _plain_apple_env()
    subprocess.run(command, env=env, check=True, timeout=60)
    ran = subprocess.run(
        [executable], env=env, capture_output=True, text=True, check=True, timeout=10
    )
    assert ran.stdout == "PASS\n"
    assert ran.stderr == ""
