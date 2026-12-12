"""Library.System.Process.DetachedProcess through both frontends.

The BTRC program starts a shell detached, checks from its report that the
caller is neither its parent nor in its process group, that the environment
changes reach it and that it outlives the call, then that it leaves no
zombie once it exits; and checks the refusals. The Windows side compiles
strict for x86_64 and arm64.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanReader
from tests.unit.python.test_native_shm_ring import _compile, _plain_environment
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "detached_process"
PACKAGE = ROOT / "src" / "stdlib" / "System" / "Process"
RUN_TIMEOUT = 120
COMPILE_TIMEOUT = 240
EXPECTED = (
    "PASS: detached: own group, not the caller's child, environment applied, no zombie\n"
    "PASS: refusals: missing program, directory and output file, and an unrunnable file\n"
    "PASS: detached process\n"
)


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_detached_process_on_both_frontends(
    compiler: str, c_compiler: str, sanitized: bool, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """A detached program in its own session, with its environment, that leaves no zombie."""
    generated = tmp_path / f"detached-{compiler}.c"
    executable = tmp_path / f"detached-{compiler}"
    _transpile(compiler, FIXTURE / "DetachedProcessRun.btrc", generated, request)
    _compile(c_compiler, generated, executable, sanitized=sanitized)
    ran = subprocess.run(
        [str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == EXPECTED
    assert ran.stderr == ""


def test_detached_process_program_is_the_same_from_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Both frontends plan the same native sources and emit byte-identical C."""
    generated = tmp_path / f"detached-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "DetachedProcessRun.btrc", generated, request)
    sources = {
        Path(unit.path).resolve().relative_to(PACKAGE.resolve()).as_posix()
        for unit in NativePlanReader().read(plan).units
        if unit.package == "btrc_stdlib_system_process"
    }
    assert "DetachedSpawn.c" in sources
    if compiler == "btrc":
        reference_c = tmp_path / "detached-reference.c"
        reference = _transpile("python", FIXTURE / "DetachedProcessRun.btrc", reference_c, request)
        assert plan.read_bytes() == reference.read_bytes()
        assert generated.read_bytes() == reference_c.read_bytes()


@pytest.mark.parametrize("target", ["x86_64-windows-gnu", "aarch64-windows-gnu"])
def test_detached_process_windows_backend_is_strict_c11(target: str, tmp_path: Path) -> None:
    """CreateProcessW with DETACHED_PROCESS, a handle list and the job breakaway compiles warning-free."""
    command = [
        "zig", "cc", "-target", target, "-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror",
        "-c", str(PACKAGE / "DetachedSpawn.c"), "-o", str(tmp_path / "unit.o"),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT)
    assert built.returncode == 0, built.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX double fork")
def test_detached_process_posix_backend_is_strict_c11(tmp_path: Path) -> None:
    """The double fork compiles warning-free with the host compiler."""
    driver = "/usr/bin/clang" if sys.platform == "darwin" else "cc"
    command = [
        driver, "-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror", "-Wshadow",
        "-c", str(PACKAGE / "DetachedSpawn.c"), "-o", str(tmp_path / "unit.o"),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT, env=_plain_environment())
    assert built.returncode == 0, built.stderr
