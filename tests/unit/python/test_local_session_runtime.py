"""Library.Net.IPC's LocalSession between threads and processes, through both frontends.

The BTRC program covers calls with notices queued behind their replies,
payloads up to the limit, a descriptor carried with a message, a server
with three client processes (one killed), wakes and refusals. The C program
drives the session core from five threads under ThreadSanitizer.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanReader
from tests.harness.native import ProviderSources
from tests.unit.python.test_native_shm_ring import _compile, _plain_environment
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "local_session"
PACKAGE = ROOT / "src" / "stdlib" / "Net" / "IPC"
RUN_TIMEOUT = 240
COMPILE_TIMEOUT = 240
EXPECTED = (
    "PASS: refusals\n"
    "PASS: 200 calls up to 1 MiB in order, 67 notices queued behind the replies, timeouts and close\n"
    "PASS: a descriptor travels with a message and the sender's copy stays its own\n"
    "PASS: 1500 calls from 3 client processes, a broadcast to all, a killed client seen as disconnected\n"
    "PASS: shutdown wakes a receiver, wake ends a server's wait, an idle wait times out\n"
)


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_sessions_between_threads_and_processes_on_both_frontends(
    compiler: str, c_compiler: str, sanitized: bool, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Calls, notices, descriptors, a server with client processes, wakes and refusals."""
    generated = tmp_path / f"session-{compiler}.c"
    executable = tmp_path / f"session-{compiler}"
    _transpile(compiler, FIXTURE / "LocalSessionConformance.btrc", generated, request)
    _compile(c_compiler, generated, executable, sanitized=sanitized)
    ran = subprocess.run(
        [str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == EXPECTED
    assert ran.stderr == ""


def test_session_program_is_the_same_from_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Both frontends plan the framing core and the host's socket backend, with byte-identical C."""
    generated = tmp_path / f"session-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "LocalSessionConformance.btrc", generated, request)
    sources = {
        Path(unit.path).resolve().relative_to(PACKAGE.resolve()).as_posix()
        for unit in NativePlanReader().read(plan).units
        if unit.package == "btrc_stdlib_net_ipc"
    }
    assert sources == {"Session.c", "Unix/SessionPlatform.c"}
    if compiler == "btrc":
        reference_c = tmp_path / "session-reference.c"
        reference = _transpile("python", FIXTURE / "LocalSessionConformance.btrc", reference_c, request)
        assert plan.read_bytes() == reference.read_bytes()
        assert generated.read_bytes() == reference_c.read_bytes()


def test_session_core_from_threads_under_thread_sanitizer(tmp_path: Path) -> None:
    """Four sending threads and a calling thread on one end, a serving thread on the other."""
    executable = tmp_path / "session-threads"
    driver = "/usr/bin/clang" if sys.platform == "darwin" else "clang"
    sources = ProviderSources.of(None, "Net/IPC/LocalSession.btrc").sources
    command = [
        driver,
        "-std=c11",
        "-pedantic-errors",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O1",
        "-g",
        "-pthread",
        "-fsanitize=thread",
        *(str(source) for source in sources),
        str(FIXTURE / "SessionThreads.c"),
        "-o",
        str(executable),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT, env=_plain_environment())
    assert built.returncode == 0, built.stderr
    ran = subprocess.run(
        [str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == "PASS: 80000 notices from 4 threads in order and 2000 calls answered\n"
    assert ran.stderr == ""


@pytest.mark.parametrize(
    "source",
    ProviderSources.of("windows-x86_64", "Net/IPC/LocalSession.btrc").sources,
    ids=lambda path: path.name,
)
def test_session_windows_backend_is_strict_c11(source: Path, tmp_path: Path) -> None:
    """The Windows backend and the core compile warning-free for x86_64 Windows."""
    command = [
        "zig",
        "cc",
        "-target",
        "x86_64-windows-gnu",
        "-std=c11",
        "-pedantic-errors",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-c",
        str(source),
        "-o",
        str(tmp_path / "unit.o"),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT)
    assert built.returncode == 0, built.stderr
