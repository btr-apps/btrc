"""AudioDeviceWatcher against a fake platform: hot-plug events, latest() freshness and a poll that never waits.

The fixture changes a fake IAudioDevicePlatform's devices while the watcher's
thread lists them, and checks the events, their order, how soon latest()
follows, that a stale request still fails, and that poll() and latest() return
at once during a 300 ms listing. The C of both frontends runs plain and under
the address, undefined-behavior and thread sanitizers.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS

REPOSITORY = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).with_name("fixtures") / "AudioDeviceWatcherContract.btrc"
SHELL_ONLY = ("SDKROOT", "DEVELOPER_DIR", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET")
SANITIZERS = {
    "plain": ["-O2"],
    "address": ["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-fno-sanitize-recover=all"],
    "thread": ["-O1", "-g", "-fsanitize=thread", "-fno-omit-frame-pointer"],
}


def _run(command: list[str], timeout: int = 240) -> subprocess.CompletedProcess[str]:
    environment = {key: value for key, value in os.environ.items() if key not in SHELL_ONLY}
    return subprocess.run(command, cwd=REPOSITORY, env=environment, capture_output=True, text=True, timeout=timeout)


@pytest.fixture(scope="module")
def generated(semantic_btrcc: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    directory = tmp_path_factory.mktemp("audio-device-watcher")
    reference = directory / "reference.c"
    made = _run([sys.executable, "-m", "src.compiler.python.main", "--no-cache", str(FIXTURE), "-o", str(reference)])
    assert made.returncode == 0, made.stderr
    selfhost = _run([str(semantic_btrcc), str(FIXTURE)])
    assert selfhost.returncode == 0, selfhost.stderr
    (directory / "selfhost.c").write_text(selfhost.stdout)
    return {"reference": reference, "selfhost": directory / "selfhost.c"}


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
@pytest.mark.parametrize("frontend", ["reference", "selfhost"])
@pytest.mark.parametrize("sanitizer", sorted(SANITIZERS))
def test_audio_device_watcher_contract(
    generated: dict[str, Path], tmp_path: Path, frontend: str, sanitizer: str
) -> None:
    compiler = "/usr/bin/clang" if sys.platform == "darwin" and sanitizer != "plain" else HOST_C_COMPILERS[0]
    executable = tmp_path / f"watcher-{frontend}-{sanitizer}"
    strict = ["-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror"]
    source = generated[frontend]
    built = _run([compiler, *strict, *SANITIZERS[sanitizer], str(source), "-pthread", "-lm", "-o", str(executable)])
    assert built.returncode == 0, built.stderr
    ran = _run([str(executable)], timeout=120)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS AudioDeviceWatcherContract\n"
    assert ran.stderr == ""
