"""Module planning and source directive selection before emission."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from src.compiler.python.application.modules import ModularHeaderIndex
from src.compiler.python.ir.nodes import IRInclude, IRMacroDef, IRModule

ROOT = Path(__file__).resolve().parents[3]


def _compile_both(tmp_path, immutable_btrcc, fixture: str, program: str) -> dict[str, bytes]:
    # The fixture must be a compiler-owned stdlib declaration to exercise pruning.
    home = tmp_path.resolve() / "home"
    for name in ("language", "runtime", "stdlib"):
        shutil.copytree(ROOT / "src" / name, home / name)
    core = home / "stdlib" / "Core"
    manifest = core / "btrc.toml"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text.replace("exports = [", 'exports = ["ParityProbe", ', 1), encoding="utf-8")
    (core / "ParityProbe.btrc").write_text(fixture, encoding="utf-8")
    source = tmp_path.resolve() / "Main.btrc"
    source.write_text("import Library.Core.ParityProbe;\n" + program, encoding="utf-8")

    results = {}
    for frontend, command in (
        ("reference", [sys.executable, "-m", "tests.harness.gui", "provider", str(home)]),
        ("selfhost", [str(immutable_btrcc)]),
    ):
        output = tmp_path.resolve() / frontend
        output.mkdir()
        completed = subprocess.run(
            [
                *command,
                "--strict-imports",
                "--no-cache",
                "--module-units",
                "--jobs",
                "3",
                "--emit-units",
                str(output / "program"),
                str(source),
                "-o",
                str(output / "program.c"),
            ],
            cwd=ROOT,
            env={**os.environ, "BTRC_HOME": str(home), "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert completed.returncode == 0, completed.stderr
        results[frontend] = {unit.name: unit.read_bytes() for unit in output.glob("program*.c")}
        assert "program.c" in results[frontend]
    assert results["reference"] == results["selfhost"]
    return results["reference"]


def test_skipped_aspect_keeps_callsite_in_the_reachability_closure(tmp_path, immutable_btrcc):
    units = _compile_both(
        tmp_path,
        immutable_btrcc,
        """import Library.Core.AOP.CallSite;
@aspect
class ProbeGuard {
    public void enter(CallSite call) {}
}
@ProbeGuard
class Guarded {
    @skip(ProbeGuard)
    public int poll() { return 1; }
}
""",
        """class Visitor {
    public int enter() { return 1; }
}
int main() {
    return Guarded().poll() - Visitor().enter();
}
""",
    )
    callsites = [text for name, text in units.items() if ".unit-CallSite-" in name]
    assert len(callsites) == 1
    assert b"CallSite_new(" in callsites[0]


def test_pruned_field_literal_preserves_live_vector_shard_assignment(tmp_path, immutable_btrcc):
    # An unused nested instance sorts ahead of the live one. Its body disappears
    # after planning, but missing it during planning moves the live instance.
    declarations = "".join(f"class Item{i} {{}}\n" for i in range(34))
    vectors = "".join(f"    Vector<Item{i}> v{i} = [];\n" for i in range(34))
    lengths = " + ".join(f"v{i}.length" for i in range(34))
    units = _compile_both(
        tmp_path,
        immutable_btrcc,
        """import Library.Core.Collections.Vector;
class UnusedRecorder {
    private Vector<Vector<int>> _frames = [];
}
""",
        "import Library.Core.Collections.Vector;\n"
        + declarations
        + "class LongerName {}\nint main() {\n"
        + vectors
        + "    Vector<Vector<LongerName>> live = [[]];\n"
        + f"    return {lengths} + live.length - 1;\n}}\n",
    )
    assert any(".unit-Vector-btrc-shard-1-" in name for name in units)
    assert all(b"UnusedRecorder_new(" not in text for text in units.values())


def test_provisional_runtime_headers_do_not_hide_identical_source_includes():
    shared_thread = IRInclude("pthread.h")
    gpu = IRInclude("btrc_gpu_driver.h", is_system=False)
    local = IRInclude("source.h", is_system=False)
    macro = IRMacroDef("FEATURE", replacement="1")
    temporary = [IRInclude("pthread.h"), IRInclude("stdatomic.h")]
    unit = IRModule(preprocessor_decls=[*temporary, macro, local, macro, shared_thread, gpu])
    unit.record_generated_runtime_preprocessor(temporary)

    source = ModularHeaderIndex._peek_source_directives(unit)

    assert source == [macro, local, macro, shared_thread, gpu]
    assert source[-2] is shared_thread
    assert ModularHeaderIndex._peek_source_directives(unit) == source
    assert unit.take_generated_runtime_preprocessor() == tuple(temporary)
