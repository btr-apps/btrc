"""Both compilers grant runtime primitives by provider path alone, with identical C.

The reference compiler runs in process with its runtime root pointed at a
temporary SDK. btrcc reads the same SDK through BTRC_HOME. A source outside
that SDK's runtime tree gets the same diagnostic from both.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python import Compiler, CompilerOptions
from src.compiler.python.runtime import primitives
from tests.harness.toolchains import RUN_TIMEOUT
from tests.unit.btrc.dual_frontend_harness import REPO

PROVIDER = """struct Header { int count; };
ThreadLocal<int> depth;

@noThrow
int retained(ObjectRef object) { return object.strong().load(MemoryOrder.ACQUIRE); }

@noThrow
uintptr_t slot(FieldSlot field, ObjectRef owner) { return field.identity() + field.offset(owner); }

@noThrow
int first(NativeBlock block) { return block.view<Header>().count; }

@noThrow
int enter() {
    depth.set(depth.get() + 1);
    return depth.get();
}
"""


def _sdk(tmp_path: Path) -> Path:
    """A data root btrcc accepts, whose runtime tree is temporary."""
    home = tmp_path / "sdk"
    stdlib = home / "stdlib"
    for relative in ("Core/Collections/Vector.btrc", "Core/Text/Strings.btrc"):
        (stdlib / relative).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(REPO / "src/stdlib" / relative, stdlib / relative)
    os.symlink(REPO / "src/language", home / "language")
    (home / "runtime" / "core").mkdir(parents=True)
    return home


def _selfhost(btrcc: Path, home: Path, source: Path, output: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(btrcc), "--bootstrap-runtime", "--strict-imports", "--no-stdlib", str(source), "-o", str(output)],
        cwd=REPO,
        env={**os.environ, "BTRC_HOME": str(home), "BTRC_CACHE_DIR": str(home.parent / "cache")},
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
    )


def _reference(source: Path, home: Path, monkeypatch):
    monkeypatch.setattr(primitives, "runtime_root", lambda _stdlib_root: str(home / "runtime"))
    return Compiler().compile(source.read_text(), str(source), CompilerOptions(bootstrap_runtime=True))


def test_runtime_provider_emits_identical_c(tmp_path: Path, semantic_btrcc: Path, monkeypatch) -> None:
    home = _sdk(tmp_path)
    source = home / "runtime" / "core" / "Probe.btrc"
    source.write_text(PROVIDER)
    reference = _reference(source, home, monkeypatch)
    assert reference.successful, reference.failure
    output = tmp_path / "selfhost.c"
    selfhost = _selfhost(semantic_btrcc, home, source, output)
    assert selfhost.returncode == 0, selfhost.stderr
    assert output.read_bytes() == reference.c_source.encode()
    for operation in ("__btrc_rt_object_strong(", "__btrc_rt_slot_offset(", "__btrc_rt_block_view(", "__btrc_rt_tls_get("):
        assert operation in reference.c_source
    assert "_Thread_local int" in reference.c_source


@pytest.mark.parametrize("placement", ("outside", "linked"))
def test_forged_provider_is_rejected_by_both(tmp_path: Path, semantic_btrcc: Path, monkeypatch, placement: str) -> None:
    home = _sdk(tmp_path)
    outside = tmp_path / "Probe.btrc"
    outside.write_text(PROVIDER)
    source = outside
    if placement == "linked":
        # A link into the runtime tree from elsewhere grants nothing.
        source = home / "runtime" / "core" / "Probe.btrc"
        os.symlink(outside, source)
    expected = primitives.PRIVILEGE.format(name="ObjectRef")
    reference = _reference(source, home, monkeypatch)
    assert not reference.successful
    assert expected in str(reference.failure)
    output = tmp_path / "selfhost.c"
    selfhost = _selfhost(semantic_btrcc, home, source, output)
    assert selfhost.returncode != 0
    assert expected in selfhost.stderr
    assert not output.exists()


@pytest.mark.parametrize(
    ("body", "diagnostic"),
    (
        ("int* p = null; return 0;", "Raw pointer use requires @unsafe"),
        ("int a = 0; long word = (long)(&a); return 0;", "Raw pointer use requires @unsafe"),
        ("free(null); return 0;", "Raw pointer use requires @unsafe"),
        ("ThreadLocal<int> local; return 0;", primitives.THREAD_LOCAL_PLACEMENT),
    ),
)
def test_runtime_provider_diagnostics_match(tmp_path: Path, semantic_btrcc: Path, monkeypatch, body: str, diagnostic: str) -> None:
    home = _sdk(tmp_path)
    source = home / "runtime" / "core" / "Probe.btrc"
    source.write_text("@noThrow\nint probe() { " + body + " }\n")
    reference = _reference(source, home, monkeypatch)
    assert not reference.successful
    assert diagnostic in str(reference.failure)
    selfhost = _selfhost(semantic_btrcc, home, source, tmp_path / "selfhost.c")
    assert selfhost.returncode != 0
    assert diagnostic in selfhost.stderr


@pytest.mark.parametrize(
    "source",
    (
        "void probe(ObjectRef object) {} int main() { return 0; }",
        "int main() { NativeBlock.allocate(64, 16); return 0; }",
    ),
)
def test_app_code_is_rejected_by_both(tmp_path: Path, semantic_btrcc: Path, source: str) -> None:
    program = tmp_path / "program.btrc"
    program.write_text(source)
    environment = {**os.environ, "BTRC_CACHE_DIR": str(tmp_path / "cache")}
    results = [
        subprocess.run(
            [*command, "--no-stdlib", "--unsafe", str(program), "-o", str(tmp_path / "out.c")],
            cwd=REPO,
            env=environment,
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT,
        )
        for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(semantic_btrcc)])
    ]
    for result in results:
        assert result.returncode != 0
        assert "is reserved for compiler runtime providers" in result.stderr
