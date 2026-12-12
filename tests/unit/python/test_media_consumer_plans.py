"""Consumers must be able to link stdlib providers directly from their plans."""

import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder, NativePlanReader
from tests.unit.python.test_native_realtime_pool import _build_c
from tests.unit.python.test_network_runtime import _transpile


def test_realtime_pool_preserves_cpu_limits(tmp_path: Path) -> None:
    """An already promoted Linux thread must not ask RealtimeKit to lower RLIMIT_RTTIME."""
    executable = tmp_path / "limits"
    flags = ["-Wl,--wrap=socket"] if sys.platform.startswith("linux") else []
    _build_c(executable, "WorkerPoolLimits.c", *flags)
    ran = subprocess.run([executable], capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, (ran.returncode, ran.stderr)
    assert ran.stdout == "PASS\n"


def test_mapped_file_consumer_links_from_plan(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """A binary index only needs to import MappedFile. Its plan supplies the native reader."""
    source = tmp_path / "Index.btrc"
    source.write_text(
        "import Library.System.FileSystem.MappedFile;\n"
        "int main() {\n"
        '\tvar file = MappedFile.openReadOnly("library.index");\n'
        '\tbool ok = file.matchesAscii(0LL, "SEMULIB1") && file.readU32LE(8LL) == 2048U;\n'
        "\tfile.close();\n"
        "\treturn ok ? 0 : 1;\n"
        "}\n"
    )
    (tmp_path / "library.index").write_bytes(b"SEMULIB1" + (2048).to_bytes(4, "little"))
    generated = tmp_path / f"index-{compiler}.c"
    plan = _transpile(compiler, source, generated, request)
    units = NativePlanReader().read(plan).units
    assert sum(Path(unit.path).name == "MappedFileNative.c" for unit in units) == 1
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert reference.read_bytes() == generated.read_bytes()
        assert reference_plan.read_bytes() == plan.read_bytes()
    binary = tmp_path / "read-index"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=binary)
    subprocess.run([binary], cwd=tmp_path, check=True, timeout=30)
