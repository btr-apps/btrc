"""Library.Media.DSP's realtime kernels: RealFft, PitchDetector and TimeStretcher.

The BTRC program checks the three kernels against reference signals through
both frontends, from @realtime functions, so the compiler proves the hot calls
free of allocation, locks and I/O. It checks every instruction set
the machine runs (scalar, SSE2, AVX2, NEON) against references and against the
scalar table, under AddressSanitizer and UndefinedBehaviorSanitizer, and on
glibc with the C allocator counted around every hot call. The benchmarks run
in a short mode, which checks that they build and agree, not their timing.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder, NativePlanReader
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "dsp"
RUN_TIMEOUT = 240
COMPILE_TIMEOUT = 240
# Nix's developer variables select a toolchain that does not match Apple's
# clang, and its sanitizer runtimes deadlock in dyld under them.
NIX_ON_APPLE = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
GLIBC = sys.platform.startswith("linux")
CONFORMANCE = (
    "PASS: RealFft round trips, Parseval and known spectra from 2 to 8192\n"
    "PASS: PitchDetector reads 55 semitones, harmonics, noise and silence by MPM and YIN\n"
    "PASS: TimeStretcher keeps length and pitch at six speeds, and speed 1 is the input\n"
)


def _plain_environment() -> dict[str, str]:
    if sys.platform != "darwin":
        return dict(os.environ)
    return {key: value for key, value in os.environ.items() if key not in NIX_ON_APPLE}


def _build_c(executable: Path, program: str, driver: str, *flags: str) -> None:
    if driver == "clang" and sys.platform == "darwin":
        driver = "/usr/bin/clang"
    command = [
        driver,
        "-std=c11",
        "-pedantic-errors",
        "-Wall",
        "-Wextra",
        "-Werror",
        *flags,
        str(FIXTURE / program),
        "-o",
        str(executable),
        *([] if "-c" in flags else ["-lm"]),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT, env=_plain_environment())
    assert built.returncode == 0, built.stderr


def _run(executable: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(executable), *arguments], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )


def _counter_object(directory: Path, driver: str, *, intercept: bool) -> str:
    # ASan supplies its own allocator. Interpose only on plain glibc builds.
    path = directory / "dsp-allocations.o"
    flags = ("-DCOUNT_ALLOCATIONS",) if intercept and GLIBC else ()
    _build_c(path, "DspKernelsCore.c", driver, "-c", "-O2", *flags)
    return str(path)


def test_conformance_program_on_both_frontends(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """All available instruction sets against scalar and the direct DFT on both frontends."""
    generated = tmp_path / f"dsp-{compiler}.c"
    executable = tmp_path / f"dsp-{compiler}"
    plan = _transpile(compiler, FIXTURE / "DspConformance.btrc", generated, request)
    driver = "gcc" if compiler == "python" else "clang"
    if sys.platform == "darwin":
        driver = f"/usr/bin/{driver}"
    NativePlanBuilder().build(
        plan_path=plan, generated_c=generated, output=executable, cc=driver, optimization=2,
        link_flags=(_counter_object(tmp_path, driver, intercept=True),),
    )
    targets = {"arm64": "neon", "aarch64": "neon", "x86_64": "x86", "amd64": "x86"}
    ran = _run(executable, targets.get(os.uname().machine.lower(), "auto"))
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == CONFORMANCE
    assert ran.stderr == ""


def test_conformance_program_is_the_same_c_and_plan_on_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Both frontends emit the same vector kernels without a linked DSP provider."""
    generated = tmp_path / f"dsp-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "DspConformance.btrc", generated, request)
    assert not any(unit.package == "btrc_stdlib_media_dsp" for unit in NativePlanReader().read(plan).units)
    if compiler == "btrc":
        reference = tmp_path / "dsp-reference.c"
        reference_plan = _transpile("python", FIXTURE / "DspConformance.btrc", reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()


def test_realtime_kernels_under_sanitizers(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Exercise the detector, stretch ring and in-place FFTs with ASan and UBSan."""
    generated = tmp_path / "dsp-sanitized.c"
    executable = tmp_path / "dsp-sanitized"
    plan = _transpile("python", FIXTURE / "DspConformance.btrc", generated, request)
    sanitizers = ("-fsanitize=address,undefined", "-fno-sanitize-recover=all")
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc="/usr/bin/clang" if sys.platform == "darwin" else "clang",
        optimization=1,
        compile_flags=(*sanitizers, "-fno-omit-frame-pointer"),
        link_flags=(*sanitizers, _counter_object(tmp_path, "clang", intercept=False)),
    )
    ran = _run(executable)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == CONFORMANCE
    assert ran.stderr == ""


def test_benchmarks_run(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """The C and BTRC benchmarks build and run once each in short mode."""
    executable = tmp_path / "dsp-bench"
    _build_c(executable, "DspBench.c", "clang", "-O2")
    ran = _run(executable, "short")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.endswith("PASS: benchmarks ran\n")
    generated = tmp_path / f"dsp-bench-{compiler}.c"
    program = tmp_path / f"dsp-bench-{compiler}"
    _transpile(compiler, FIXTURE / "DspBench.btrc", generated, request)
    NativePlanBuilder().build(plan_path=generated.with_suffix(".json"), generated_c=generated, output=program)
    ran = _run(program, "short")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.endswith("PASS: benchmarks ran\n")
