"""Hitch sample stacks name the program's own functions on Linux and macOS.

The stall runs in a static function of a program linked without -rdynamic,
so its name is only in the full symbol table (or a separate debug file),
never in the dynamic symbols dladdr reads on Linux.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.native import ProviderSources

REPO = Path(__file__).resolve().parents[3]
SHIM = REPO / "src/stdlib/UI/Native/Shim"

HARNESS = r"""
#define _DARWIN_C_SOURCE 1
#define _POSIX_C_SOURCE 200809L

#include "ShimTelemetry.h"

#include <stdbool.h>
#include <stdio.h>
#include <time.h>

static bool wakeFn(void) { return true; }

static double nowMs(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1e6;
}

static volatile unsigned long gSpin = 0;

static __attribute__((noinline)) void hitchStallFrame(double ms) {
    double end = nowMs() + ms;
    while (nowMs() < end) {
        for (int i = 0; i < 1000; i++) {
            gSpin += (unsigned long)i;
        }
    }
}

static __attribute__((noinline)) void hitchStallCaller(void) {
    hitchStallFrame(220.0);
    gSpin++;
}

int main(int argc, char** argv) {
    if (argc != 2) {
        return 2;
    }
    btrcShimTelemetrySetWakeFn(wakeFn);
    if (!btrcShimTelemetryStart()) {
        return 3;
    }
    btrcShimTelemetryReset();
    struct timespec settle = {0, 15000000L};
    nanosleep(&settle, NULL);
    hitchStallCaller();
    (void)btrcShimDrainPosted(64);
    bool written = btrcShimTelemetryWriteSnapshot(argv[1]);
    btrcShimTelemetryStop();
    return written ? 0 : 4;
}
"""


def _host_clang() -> str:
    if Path("/usr/bin/clang").is_file():
        return "/usr/bin/clang"
    return shutil.which("clang") or shutil.which("cc") or "cc"


def _toolchain_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in ("SDKROOT", "DEVELOPER_DIR")}


def _build(tmp_path: Path, name: str) -> Path:
    harness = tmp_path / "harness.c"
    harness.write_text(HARNESS, encoding="utf-8")
    exe = tmp_path / name
    sources = ProviderSources.of("linux-x86_64", "UI/Native/UITelemetry.btrc").sources
    result = subprocess.run(
        [
            _host_clang(),
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O0",
            "-g",
            "-fno-omit-frame-pointer",
            "-I",
            str(SHIM),
            *(str(source) for source in sources),
            str(harness),
            "-lm",
            "-lpthread",
            "-o",
            str(exe),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env=_toolchain_env(),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return exe


def _stack_frames(exe: Path, tmp_path: Path) -> list[str]:
    snapshot = tmp_path / f"{exe.name}.json"
    result = subprocess.run(
        [str(exe), str(snapshot)],
        capture_output=True,
        text=True,
        timeout=60,
        env=_toolchain_env(),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    samples = json.loads(snapshot.read_text(encoding="utf-8"))["hitch_samples"]
    assert samples, "the 220 ms stall produced no hitch sample"
    return [frame for sample in samples for frame in sample["stack"]]


def _names_stall(frames: list[str]) -> bool:
    return any(frame.startswith(("hitchStallFrame + ", "hitchStallCaller + ")) for frame in frames)


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="POSIX stack sampling")
def test_hitch_stacks_name_static_functions(tmp_path: Path) -> None:
    exe = _build(tmp_path, "symbols")
    frames = _stack_frames(exe, tmp_path)
    assert _names_stall(frames), frames


@pytest.mark.skipif(sys.platform != "linux", reason="separate debug files are an ELF convention")
def test_hitch_stacks_use_separate_debug_file(tmp_path: Path) -> None:
    objcopy = shutil.which("objcopy")
    if objcopy is None:
        pytest.skip("objcopy is not installed")
    exe = _build(tmp_path, "stripped")
    debug = tmp_path / "stripped.debug"
    for args in (
        ["--only-keep-debug", str(exe), str(debug)],
        ["--strip-all", str(exe)],
        [f"--add-gnu-debuglink={debug}", str(exe)],
    ):
        result = subprocess.run([objcopy, *args], capture_output=True, text=True, timeout=60, cwd=tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr

    frames = _stack_frames(exe, tmp_path)
    assert _names_stall(frames), frames

    debug.unlink()
    frames = _stack_frames(exe, tmp_path)
    assert not _names_stall(frames), frames
