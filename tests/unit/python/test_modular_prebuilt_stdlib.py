"""Closed stdlib groups are reusable by a second app with no prior generation."""

import json
from pathlib import Path

import pytest

from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.modular import ModularGroupRecord, PrebuiltStdlib
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.frontend import stage
from src.compiler.python.lexer.lexer import Lexer
from tests.harness.module_records import RecordingCache
from tests.unit.python.test_modular_headers import _run_compile


def _write_app(root: Path, scalar: str) -> Path:
    root.mkdir()
    (root / "Box.btrc").write_text("class Box<T> { public T value; public Box(T v) { self.value = v; } }\n")
    entry = root / "Main.btrc"
    entry.write_text(
        "import Library.Core.Math.Float;\n"
        'import "./Box.btrc";\n'
        "int main() {\n"
        f"    Box<{scalar}> box = new Box<{scalar}>(({scalar})Float.fromHalf(15360));\n"
        "    return (int)box.value - 1;\n"
        "}\n"
    )
    return entry


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_another_cold_app_reuses_only_ordinary_stdlib_groups(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    first = _write_app(tmp_path / "first", "int")
    second = _write_app(tmp_path / "second", "double")

    def build(entry: Path, name: str, cache: str):
        out = tmp_path / name
        plan = out / "plan.json"
        proc, units, headers, primary = _run_compile(
            frontend,
            request,
            entry.parent,
            entry.name,
            out,
            tmp_path / cache,
            ["--no-stdlib", "--emit-link-plan", str(plan)],
        )
        assert proc.returncode == 0, proc.stderr
        native = json.loads(plan.read_text())
        native["emitted-units"] = [Path(path).name for path in native["emitted-units"]]
        return proc.stderr, (units, headers, primary, native)

    build(first, "seed", "shared")
    log, reused = build(second, "consumer", "shared")
    assert "prebuilt-stdlib=2" in log, log
    clean_log, clean = build(second, "clean", "fresh")
    assert "prebuilt-stdlib=" not in clean_log
    assert reused == clean


def test_prebuilt_group_bodies_are_absent_and_corrupt_payloads_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _write_app(tmp_path / "first", "int")
    second = _write_app(tmp_path / "second", "double")
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "app"), profile=True)
    cache = RecordingCache()

    def build(entry, store):
        result = Compiler(cache=store).compile(entry.read_text(), str(entry), options)
        assert result.successful, (result.failure, result.diagnostics)
        return result

    build(first, cache)
    assert any(row[0] == PrebuiltStdlib.KIND for row in cache.records.values())
    clean = build(second, RecordingCache())
    analyze = SemanticAnalyzer.analyze
    observed = set()

    def check_lex(text, *args, **kwargs):
        assert "class BitPattern32" not in text and "class Float {" not in text
        return Lexer(text, *args, **kwargs)

    def check_analysis(self, program, **kwargs):
        for decl in program.declarations:
            if getattr(decl, "name", None) in {"BitPattern32", "BitPattern64", "Float"}:
                observed.add(decl.name)
                assert all(id(m.body) in kwargs["elided_bodies"] and not m.body.statements for m in decl.members)
        return analyze(self, program, **kwargs)

    def emitted(result):
        return result.c_source, result.c_units, result.c_headers, result.native_plan

    with monkeypatch.context() as checks:
        # The resolver still discovers imports and validates conditioned file
        # content. Inspect only the source handed to the program parser.
        checks.setattr(stage, "Lexer", check_lex)
        checks.setattr(SemanticAnalyzer, "analyze", check_analysis)
        reused = build(second, RecordingCache(cache.records))
        assert observed == {"BitPattern32", "BitPattern64", "Float"}
        assert emitted(reused) == emitted(clean)

    for kind in (PrebuiltStdlib.KIND, ModularGroupRecord.BTRI_KIND, ModularGroupRecord.BTRS_KIND, "unit"):
        damaged = RecordingCache(cache.records)
        for key, row in list(damaged.records.items()):
            if row[0] == kind or (kind == "unit" and len(row) == 4):
                damaged.records[key] = [row[0], "damaged", *row[2:]]
        fallback = build(second, damaged)
        assert not any(name.startswith("prebuilt-stdlib=") for name in fallback.profile)
        assert emitted(fallback) == emitted(clean)
