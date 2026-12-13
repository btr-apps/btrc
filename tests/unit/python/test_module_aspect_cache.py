"""A woven hook is part of a caller's input even when its signature stays the same."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.artifacts.cache import CompilerCache

ROOT = Path(__file__).resolve().parents[3]


def _reference(entry: Path, output: Path, cached: bool):
    options = CompilerOptions(
        units_prefix=str(output / "program"),
        generated_c_path=str(output / "program.c"),
        module_units=True,
        use_cache=cached,
    )
    result = Compiler(cache=CompilerCache()).compile(entry.read_text(), str(entry), options)
    assert result.successful, (result.failure, result.diagnostics)
    files = {f"program.{name}.c": text for name, text in zip(result.unit_names, result.c_units, strict=True)}
    files["program.c"] = result.c_source
    return files, len(result.module_units_lowered), len(result.module_units_reused)


def _selfhost(binary: Path, entry: Path, output: Path, cached: bool):
    completed = subprocess.run(
        [
            str(binary),
            "--strict-imports",
            "--module-units",
            "--jobs",
            "1",
            "--emit-units",
            str(output / "program"),
            *([] if cached else ["--no-cache"]),
            str(entry),
            "-o",
            str(output / "program.c"),
        ],
        cwd=entry.parent,
        env={**os.environ, "BTRC_HOME": str(ROOT / "src"), "BTRC_TIMING": "1"},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr
    files = {unit.name: unit.read_text() for unit in output.glob("program*.c")}
    if not cached:
        return files, 0, 0
    counters = re.search(r"module-units=lowered:(\d+),reused:(\d+)", completed.stderr)
    assert counters, completed.stderr
    return files, int(counters[1]), int(counters[2])


@pytest.mark.parametrize("frontend", ["reference", "selfhost"])
def test_aspect_edit_reweaves_cached_caller_without_global_invalidation(frontend, tmp_path, monkeypatch, request):
    if frontend == "selfhost" and not os.environ.get("BTRC_NATIVE_HEADER_READER"):
        pytest.skip("self-hosted artifact reuse needs the native header reader identity")
    root = tmp_path.resolve()
    monkeypatch.setenv("BTRC_CACHE_DIR", str(root / "cache"))
    entry = root / "Main.btrc"
    entry.write_text("import ./Worker.btrc;\nint main() { return observed(); }\n")
    (root / "Worker.btrc").write_text("import ./Advice.btrc;\n@TraceCall\nint observed() { return ordinary(); }\n")

    def build(phase, message, value, *, cached=True):
        (root / "Advice.btrc").write_text(
            "import Library.Core.AOP.CallSite;\n"
            "@aspect\nclass TraceCall {\n"
            f'    public void enter(CallSite call) {{ print("{message}"); }}\n'
            "}\n"
            f"int ordinary() {{ return {value}; }}\n"
        )
        output = root / phase
        output.mkdir()
        if frontend == "reference":
            return _reference(entry, output, cached)
        return _selfhost(request.getfixturevalue("immutable_btrcc"), entry, output, cached)

    first, _, _ = build("cold", "hook_old_452", 1)
    (caller,) = [name for name in first if ".unit-Worker-" in name]
    assert "hook_old_452" in first[caller]

    # A normal function in the same file has a separate definition.
    ordinary, lowered, reused = build("ordinary", "hook_old_452", 2)
    assert lowered == 1 and reused > 0
    assert ordinary != first
    assert ordinary[caller] == first[caller]

    edited, lowered, reused = build("hook", "hook_new_994", 2)
    assert lowered >= 2 and reused > 0
    assert "hook_new_994" in edited[caller] and "hook_old_452" not in edited[caller]
    clean, _, _ = build("clean", "hook_new_994", 2, cached=False)
    assert edited == clean
