"""Build the GPU programs of tests/corpus/ml once and run them per backend.

A program opens its device with `MLChecks.open()`: the backend that
`BTRC_GPU_BACKEND` names, else CUDA when present, else the platform's
default. It exits with 77 when that backend has no device here, which a test
turns into the named skip of docs/design/gpu-native.md 9.7.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.native import NativeCorpusBuild

REPO = Path(__file__).resolve().parents[3]
CORPUS = REPO / "tests" / "corpus" / "ml"
SKIPPED = 77
BUILD_TIMEOUT_SECONDS = 900
RUN_TIMEOUT_SECONDS = 600


def host_configuration(platform: str) -> tuple[str, dict[str, str]]:
    """The shader targets to embed and the backend cases to collect on this host."""
    backends = {
        "metal": "requires a Metal device",
        "vulkan": "requires a Vulkan loader and device",
        "cuda": "requires an NVIDIA GPU with libcuda",
    }
    if platform == "win32":
        backends["d3d12"] = "requires a Direct3D 12 device"
        return "dxbc,spirv,ptx", backends
    if platform == "darwin":
        return "msl,spirv", backends
    if platform.startswith("linux"):
        return "spirv,ptx", backends
    return "auto", backends


HOST_GPU_TARGETS, BACKENDS = host_configuration(sys.platform)


def build_program(name: str, directory: Path) -> Path:
    """Compile tests/corpus/ml/<name>.btrc with the reference compiler and link its native plan."""

    directory.mkdir(parents=True, exist_ok=True)
    artifact = NativeCorpusBuild(
        directory / "program.c", directory / "program.json", (sys.executable, "-m", "src.compiler.python.main")
    )
    transpiled = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(CORPUS / f"{name}.btrc"),
            "--no-cache",
            "--gpu-target",
            HOST_GPU_TARGETS,
            "-o",
            str(artifact.primary),
            "--emit-link-plan",
            str(artifact.plan),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=BUILD_TIMEOUT_SECONDS,
    )
    assert transpiled.returncode == 0, transpiled.stderr
    binary = directory / name
    artifact.build(binary, cc="cc", compile_flags=("-std=c11",))
    assert binary.is_file(), f"{name} did not link"
    return binary


def run_program(binary: Path, backend: str | None) -> subprocess.CompletedProcess:
    """Run a built program on `backend` (None: the program's own choice)."""

    environment = dict(os.environ)
    environment.pop("BTRC_GPU_BACKEND", None)
    if sys.platform == "darwin":
        environment.setdefault("MVK_CONFIG_FAST_MATH_ENABLED", "0")
    if backend is not None:
        environment["BTRC_GPU_BACKEND"] = backend
    return subprocess.run(
        [str(binary)], capture_output=True, text=True, check=False, env=environment, timeout=RUN_TIMEOUT_SECONDS
    )


def expect_passed(ran: subprocess.CompletedProcess, backend: str | None) -> None:
    """Skip with the backend's reason when it had no device; otherwise require every check to pass."""

    if ran.returncode == SKIPPED:
        assert ran.stdout.splitlines() == ["SKIP: requires a GPU device"], ran.stdout + ran.stderr
        pytest.skip(BACKENDS[backend] if backend is not None else "requires a GPU device")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    lines = ran.stdout.splitlines()
    assert lines and all(line.startswith("PASS: ") for line in lines), ran.stdout
