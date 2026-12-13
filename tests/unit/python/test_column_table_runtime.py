"""Library.System.FileSystem.ColumnTable through both frontends, and its C side from threads.

The BTRC program checks the refusals, follows a writer process from a reader
process through growth rewrites and a compaction, and kills a writer to
show that the next one opens a whole table. The C program drives
ColumnTable.c from a writer thread and three reader threads under
ThreadSanitizer and AddressSanitizer.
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
FIXTURE = ROOT / "tests" / "native" / "column_table"
PACKAGE = ROOT / "src" / "stdlib" / "System" / "FileSystem"
RUN_TIMEOUT = 240
COMPILE_TIMEOUT = 240
EXPECTED = (
    "PASS: refusals: schema, absence, second writer, other schema, wrong type, range and read-only\n"
    "PASS: cross-process: a reader followed 20000 rows through rewrites; compaction kept them whole\n"
    "PASS: killed writer: the next writer opens the table with every committed row\n"
    "PASS: column table processes\n"
)


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_column_table_between_processes_on_both_frontends(
    compiler: str, c_compiler: str, sanitized: bool, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Refusals, a reader process following a writer process, and a killed writer."""
    generated = tmp_path / f"table-{compiler}.c"
    executable = tmp_path / f"table-{compiler}"
    _transpile(compiler, FIXTURE / "ColumnTableProcesses.btrc", generated, request)
    _compile(c_compiler, generated, executable, sanitized=sanitized)
    ran = subprocess.run(
        [str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == EXPECTED
    assert ran.stderr == ""


def test_column_table_program_is_the_same_from_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Both frontends plan the same native sources and emit byte-identical C."""
    generated = tmp_path / f"table-{compiler}.c"
    plan = _transpile(compiler, FIXTURE / "ColumnTableProcesses.btrc", generated, request)
    sources = {
        Path(unit.path).resolve().relative_to(PACKAGE.resolve()).as_posix()
        for unit in NativePlanReader().read(plan).units
        if unit.package == "btrc_stdlib_system_filesystem"
    }
    assert "ColumnTable.c" in sources
    if compiler == "btrc":
        reference_c = tmp_path / "table-reference.c"
        reference = _transpile("python", FIXTURE / "ColumnTableProcesses.btrc", reference_c, request)
        assert plan.read_bytes() == reference.read_bytes()
        assert generated.read_bytes() == reference_c.read_bytes()


@pytest.mark.parametrize("sanitizer", ["thread", "address,undefined"])
def test_column_table_from_threads(sanitizer: str, tmp_path: Path) -> None:
    """A writer thread and three reader threads, each reader with its own handle, through rewrites."""
    executable = tmp_path / "table-threads"
    driver = "/usr/bin/clang" if sys.platform == "darwin" else "clang"
    sources = ProviderSources.of(None, "System/FileSystem/ColumnTable.btrc").sources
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
        f"-I{PACKAGE}",
        *(str(source) for source in sources),
        str(FIXTURE / "ColumnTableThreads.c"),
        "-o",
        str(executable),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT, env=_plain_environment())
    assert built.returncode == 0, built.stderr
    ran = subprocess.run(
        [str(executable), str(tmp_path)], capture_output=True, text=True, timeout=RUN_TIMEOUT, env=_plain_environment()
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == (
        "PASS: 200000 rows from a writer thread followed by 3 reader threads through rewrites; compaction kept them\n"
    )
    assert ran.stderr == ""


def test_column_table_windows_backend_is_strict_c11(tmp_path: Path) -> None:
    """The table's Windows file, mapping and rename code compiles warning-free for x86_64 Windows."""
    sources = ProviderSources.of("windows-x86_64", "System/FileSystem/ColumnTable.btrc").sources
    assert sources
    for index, source in enumerate(sources):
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
            str(tmp_path / f"unit-{index}.o"),
        ]
        built = subprocess.run(command, capture_output=True, text=True, timeout=COMPILE_TIMEOUT)
        assert built.returncode == 0, built.stderr
