"""Library.System.IPC's record ring, snapshot and allocation-free ring reads, through both frontends.

The BTRC program forks its peers: one and four producer processes against a
consumer that sleeps on its doorbell, a run loop that polls the doorbell, a
killed producer, snapshots published by another process, and ShmRingBuffer
reads into one reused buffer. The C program uses RecordRing.h and
SnapshotCell.h with no btrc runtime, as foreign C does: threads under
ThreadSanitizer, and a producer process killed while it holds a claim.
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
FIXTURE = ROOT / "tests" / "native" / "shm_record"
PACKAGE = ROOT / "src" / "stdlib" / "System" / "IPC"
RUN_TIMEOUT = 240
COMPILE_TIMEOUT = 240
EXPECTED = (
    "PASS: refusals\n"
    "PASS: ShmRingBuffer reads 300 messages of 0 to 20000 bytes into one buffer\n"
    "PASS: 200000 records from one producer process in order, consumer woken by its doorbell\n"
    "PASS: 200000 records from 4 producer processes, each in order\n"
    "PASS: a run loop sleeps on the doorbell until a record comes; a killed producer is reported gone\n"
    "PASS: 20000 snapshots published by another process, every copy whole\n"
)


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_records_and_snapshots_between_processes_on_both_frontends(
    compiler: str, c_compiler: str, sanitized: bool, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Order, many producers, doorbell wakes, a killed producer, whole snapshots, reads into one buffer."""
    generated = tmp_path / f"records-{compiler}.c"
    executable = tmp_path / f"records-{compiler}"
    _transpile(compiler, FIXTURE / "ShmRecordProcesses.btrc", generated, request)
    _compile(c_compiler, generated, executable, sanitized=sanitized)
    ran = subprocess.run(
        [str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == EXPECTED
    assert ran.stderr == ""


def test_record_program_is_the_same_from_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Both frontends plan the same native sources and emit byte-identical C."""
    generated = tmp_path / f"records-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "ShmRecordProcesses.btrc", generated, request)
    sources = {
        Path(unit.path).resolve().relative_to(PACKAGE.resolve()).as_posix()
        for unit in NativePlanReader().read(plan).units
        if unit.package == "btrc_stdlib_system_ipc"
    }
    assert sources == {"ShmRing.c", "ShmRecordRing.c", "ShmSnapshot.c", "Unix/ShmRegion.c"}
    if compiler == "btrc":
        reference_c = tmp_path / "records-reference.c"
        reference = _transpile("python", FIXTURE / "ShmRecordProcesses.btrc", reference_c, request)
        assert plan.read_bytes() == reference.read_bytes()
        assert generated.read_bytes() == reference_c.read_bytes()


def _build_raw(tmp_path: Path, name: str, sanitizer: str) -> Path:
    executable = tmp_path / name
    driver = "/usr/bin/clang" if sys.platform == "darwin" else "clang"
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
        f"-fsanitize={sanitizer}",
        str(FIXTURE / "RecordRingThreads.c"),
        "-o",
        str(executable),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT, env=_plain_environment())
    assert built.returncode == 0, built.stderr
    return executable


def test_raw_ring_and_snapshot_from_threads_under_thread_sanitizer(tmp_path: Path) -> None:
    """One and four producer threads with a parked consumer, and a snapshot writer with three readers."""
    executable = _build_raw(tmp_path, "record-threads", "thread")
    ran = subprocess.run(
        [str(executable), "threads"], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == (
        "PASS: 400000 records from 1 producer thread in order (single), consumer slept on the doorbell\n"
        "PASS: 400000 records from 4 producer threads in order (multi), consumer slept on the doorbell\n"
        "PASS: 200000 snapshots to 3 reader threads, every copy whole\n"
    )
    assert ran.stderr == ""


def test_raw_ring_steps_over_a_dead_producers_claim(tmp_path: Path) -> None:
    """A producer process killed between claiming and committing does not stop the consumer."""
    executable = _build_raw(tmp_path, "record-claims", "address,undefined")
    ran = subprocess.run(
        [str(executable), "claims"], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == "PASS: a claim held by a killed producer process is stepped over\n"
    assert ran.stderr == ""


@pytest.mark.parametrize(
    "source",
    ProviderSources.of(
        "windows-x86_64",
        "System/IPC/ShmRingBuffer.btrc",
        "System/IPC/ShmRecordRing.btrc",
        "System/IPC/ShmSnapshot.btrc",
    ).sources,
    ids=lambda path: path.name,
)
def test_record_ring_windows_backend_is_strict_c11(source: Path, tmp_path: Path) -> None:
    """The ring, record ring, snapshot and Windows region compile warning-free for x86_64 Windows."""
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
