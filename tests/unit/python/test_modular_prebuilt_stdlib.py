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
from tests.harness.native import NativeBindingPackage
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

    _, (seed_units, _, _, _) = build(first, "seed", "shared")
    # The consumer calls fromHalf only. Reclassifying independent groups
    # after weaving would silently prune the other methods before validation.
    assert any("Float_toHalf(" in unit for unit in seed_units.values())
    log, reused = build(second, "consumer", "shared")
    assert "prebuilt-stdlib=2" in log, log
    clean_log, clean = build(second, "clean", "fresh")
    assert "prebuilt-stdlib=" not in clean_log
    assert reused == clean


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_prebuilt_instance_methods_and_template_interfaces_with_effect_checks(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    def build(name: str, scalar: str, cache: str):
        root = tmp_path / scalar
        root.mkdir(exist_ok=True)
        (root / "Checks.btrc").write_text(
            "import Library.Core.Memory.RuntimeCounters;\n@nothrow int checked() { return 1; }\n"
        )
        (root / "Main.btrc").write_text(
            'import "./Checks.btrc";\n'
            "import Library.Core.AOP.CallSite;\n"
            "import Library.Core.Collections.Array;\n"
            "int main() {\n"
            '    CallSite site = CallSite("C", "run", "C.run");\n'
            f"    Array<{scalar}> values = Array(1);\n"
            f"    values[0] = ({scalar})checked();\n"
            "    return (int)values[0] - 1;\n"
            "}\n"
        )
        proc, units, headers, primary = _run_compile(
            frontend, request, root, "Main.btrc", tmp_path / name, tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    build("first", "int", "shared")
    log, reused = build("second", "double", "shared")
    # Checks needs real bodies from RuntimeCounters, not CallSite. Array
    # and Iterable supply complete syntax with a fresh demand for double.
    assert "prebuilt-stdlib=1" in log, log
    assert "prebuilt-stdlib-interfaces=2" in log, log
    _, clean = build("clean", "double", "fresh")
    assert reused == clean


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_prebuilt_cross_group_names_preserve_dependencies_and_reject_stale_summaries(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    def build(name: str, app: str, cache: str, extra: str = ""):
        root = tmp_path / app
        root.mkdir(exist_ok=True)
        (root / "Main.btrc").write_text(
            "import Library.UI.Canvas.Text;\n"
            "import Library.Core.Text.Strings;\n"
            f'int main() {{ return UIText.scalarCount("abc", 3) - 3{extra}; }}\n'
        )
        proc, units, headers, primary = _run_compile(
            frontend, request, root, "Main.btrc", tmp_path / name, tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    build("seed", "first", "shared")
    log, reused = build("consumer", "second", "shared")
    assert "prebuilt-stdlib=1" in log, log
    assert any("UTF8_width(" in unit for unit in reused[0].values())
    assert not any("UTF8_previousWord(" in unit for unit in reused[0].values())
    _, clean = build("clean", "second", "fresh")
    assert reused == clean

    # The imports and stdlib sources match. This app reaches another method
    # in UTF8's group, changing the summary that UIText was checked against.
    extra = ' + UTF8.previousWord("word", 4, 4)'
    log, fallback = build("stale", "third", "shared", extra)
    assert "prebuilt-stdlib-miss=dependency" in log, log
    assert "prebuilt-stdlib=" not in log, log
    assert any("UTF8_previousWord(" in unit for unit in fallback[0].values())
    _, clean = build("clean-stale", "third", "fresh-stale", extra)
    assert fallback == clean
    log, _ = build("refreshed", "fourth", "shared", extra)
    assert "prebuilt-stdlib=1" in log, log


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_unrelated_native_import_does_not_disable_prebuilt_groups(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    NativeBindingPackage.require_reader()
    (tmp_path / "Counter.h").write_text("static inline int counter(void) { return 1; }\n")
    (tmp_path / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "TestCounter"\n'
        '[[native.bindings]]\nmodule = "Peer"\nheader = "Counter.h"\n'
        'language = "c"\nstandard = "c11"\nsymbols = ["counter"]\n'
    )
    root = tmp_path / "src"
    root.mkdir()
    (root / "Peer.btrc").write_text("int readCount() { return counter(); }\n")
    for entry in ("Seed.btrc", "Use.btrc"):
        (root / entry).write_text(
            'import "./Peer.btrc";\n'
            "import Library.Core.Math.Float;\n"
            "int main() { return readCount() - (int)Float.fromHalf(15360); }\n"
        )

    def build(name: str, entry: str, cache: str):
        proc, units, headers, primary = _run_compile(
            frontend, request, root, entry, tmp_path / name, tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    build("first", "Seed.btrc", "shared")
    log, reused = build("second", "Use.btrc", "shared")
    assert "prebuilt-stdlib=2" in log, log
    _, clean = build("clean", "Use.btrc", "fresh")
    assert reused == clean


def test_prebuilt_group_bodies_are_absent_and_corrupt_payloads_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _write_app(tmp_path / "first", "int")
    second = _write_app(tmp_path / "second", "double")
    for entry in (first, second):
        entry.write_text("import Library.Core.Collections.Iterable;\n" + entry.read_text())
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "app"), profile=True)
    cache = RecordingCache()

    def build(entry, store):
        result = Compiler(cache=store).compile(entry.read_text(), str(entry), options)
        assert result.successful, (result.failure, result.diagnostics)
        return result

    build(first, cache)
    assert any(row[0] == PrebuiltStdlib.KIND for row in cache.records.values())
    assert any(row[0] == PrebuiltStdlib.INTERFACE_KIND for row in cache.records.values())
    clean = build(second, RecordingCache())
    analyze = SemanticAnalyzer.analyze
    observed = set()

    def check_lex(text, *args, **kwargs):
        assert "class BitPattern32" not in text and "class Float {" not in text
        assert "interface Iterable<" not in text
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

    for kind in (
        PrebuiltStdlib.KIND,
        PrebuiltStdlib.INTERFACE_KIND,
        ModularGroupRecord.BTRI_KIND,
        ModularGroupRecord.BTRS_KIND,
        "unit",
    ):
        damaged = RecordingCache(cache.records)
        for key, row in list(damaged.records.items()):
            if row[0] == kind or (kind == "unit" and len(row) == 4):
                damaged.records[key] = [row[0], "damaged", *row[2:]]
        fallback = build(second, damaged)
        if kind != PrebuiltStdlib.INTERFACE_KIND:
            assert not any(name.startswith("prebuilt-stdlib=") for name in fallback.profile)
        if kind in (PrebuiltStdlib.INTERFACE_KIND, ModularGroupRecord.BTRI_KIND):
            assert not any(name.startswith("prebuilt-stdlib-interfaces=") for name in fallback.profile)
        assert emitted(fallback) == emitted(clean)
