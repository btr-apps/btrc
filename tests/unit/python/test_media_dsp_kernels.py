"""Library.Media.DSP's realtime kernels: RealFft, PitchDetector and TimeStretcher.

The BTRC program checks the three kernels against reference signals through
both frontends, from @realtime functions, so the compiler proves the hot calls
free of allocation, locks and I/O. The C harness checks every instruction set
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
from tests.harness.native import ProviderSources
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "dsp"
NATIVE = ROOT / "src" / "stdlib" / "Media" / "DSP" / "Native"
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
    sources = ProviderSources.of(
        None,
        "Media/DSP/RealFft.btrc",
        "Media/DSP/PitchDetector.btrc",
        "Media/DSP/TimeStretcher.btrc",
    ).sources
    command = [
        driver,
        "-std=c11",
        "-pedantic-errors",
        "-Wall",
        "-Wextra",
        "-Werror",
        *flags,
        f"-I{NATIVE}",
        *(str(source) for source in sources),
        str(FIXTURE / program),
        "-o",
        str(executable),
        "-lm",
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT, env=_plain_environment())
    assert built.returncode == 0, built.stderr


def _run(executable: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(executable), *arguments], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )


def test_conformance_program_on_both_frontends(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Reference signals through the BTRC API pass, from @realtime callers."""
    generated = tmp_path / f"dsp-{compiler}.c"
    executable = tmp_path / f"dsp-{compiler}"
    _transpile(compiler, FIXTURE / "DspConformance.btrc", generated, request)
    NativePlanBuilder().build(plan_path=generated.with_suffix(".json"), generated_c=generated, output=executable)
    ran = _run(executable)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == CONFORMANCE
    assert ran.stderr == ""


def test_conformance_program_is_the_same_c_and_plan_on_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Both frontends plan the four kernel sources and emit the same bytes."""
    generated = tmp_path / f"dsp-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "DspConformance.btrc", generated, request)
    sources = {
        Path(unit.path).resolve().relative_to(NATIVE.resolve()).as_posix()
        for unit in NativePlanReader().read(plan).units
        if unit.package == "btrc_stdlib_media_dsp"
    }
    assert sources == {"DspSimd.c", "RealFft.c", "PitchDetector.c", "TimeStretcher.c"}
    if compiler == "btrc":
        reference = tmp_path / "dsp-reference.c"
        reference_plan = _transpile("python", FIXTURE / "DspConformance.btrc", reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()


@pytest.mark.parametrize("driver", ["gcc", "clang"])
def test_core_on_every_instruction_set(driver: str, tmp_path: Path) -> None:
    """Every table the machine runs matches the references and the scalar table, allocating nothing on glibc."""
    executable = tmp_path / f"dsp-core-{driver}"
    _build_c(executable, "DspKernelsCore.c", driver, "-O2", *(["-DCOUNT_ALLOCATIONS"] if GLIBC else []))
    ran = _run(executable)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    lines = ran.stdout.splitlines()
    assert lines[-1].startswith("PASS: "), ran.stdout
    if GLIBC:
        assert "allocations during hot calls: 0" in lines
    if os.uname().machine in {"arm64", "aarch64"}:
        assert lines[-1].endswith("on 2 instruction sets, best neon")
    assert ran.stderr == ""


def test_core_under_sanitizers(tmp_path: Path) -> None:
    """The same checks under AddressSanitizer and UndefinedBehaviorSanitizer, with nothing reported."""
    executable = tmp_path / "dsp-core-sanitized"
    _build_c(
        executable,
        "DspKernelsCore.c",
        "clang",
        "-O1",
        "-g",
        "-fsanitize=address,undefined",
        "-fno-sanitize-recover=all",
    )
    ran = _run(executable)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.splitlines()[-1].startswith("PASS: "), ran.stdout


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
