"""Closed stdlib groups are reusable by a second app with no prior generation."""

import hashlib
import json
from pathlib import Path

import pytest

from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.modular import ModularCompiler, ModularGroupRecord, PrebuiltStdlib
from src.compiler.python.application.modules import ProgramInterface
from src.compiler.python.application.pipeline import CompilationPipeline
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.artifacts.cache import AtomicFileStore, CompilerCache, ModuleUnitStore
from src.compiler.python.frontend import stage
from src.compiler.python.frontend.sources import StdlibRepository
from src.compiler.python.lexer.lexer import Lexer
from tests.harness.module_records import RecordingCache
from tests.harness.native import NativeBindingPackage
from tests.unit.python import test_modular_headers
from tests.unit.python.test_auxiliary_executables import compiler_environment
from tests.unit.python.test_modular_headers import _run_compile
from tests.unit.python.test_package_ownership import _export_project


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
def test_package_interfaces_recheck_private_imports_and_defaults(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    entry, package = _export_project(tmp_path)
    private = package / "src/Internal.btrc"
    private.write_text("int hiddenValue(int value = 42) { return value; }\n")

    def build(name, cache="shared", *, forbidden=False):
        app = entry.with_name(f"{name}.btrc")
        call = "hiddenValue" if forbidden else "publicValue"
        app.write_text(f"import widgets.GUI;\nint main() {{ return {call}() - 42; }}\n")
        proc, units, headers, primary = _run_compile(
            frontend, request, app.parent, app.name, tmp_path / f"{name}-{cache}", tmp_path / cache, ["--no-stdlib"]
        )
        if forbidden:
            assert proc.returncode != 0 and "does not import it" in proc.stderr, proc.stderr
        else:
            assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    build("First")
    log, reused = build("Second")
    assert "prebuilt-package-interfaces=2" in log, log
    assert reused == build("Second", "fresh")[1]
    build("PrivateAccess", forbidden=True)

    # The exported caller still has the same syntax. Its omitted argument
    # must be resolved again against the private function's changed default.
    private.write_text("int hiddenValue(int value = 43) { return value; }\n")
    log, edited = build("Third")
    assert "prebuilt-package-interfaces=1" in log, log
    assert edited == build("Third", "clean")[1]
    gui = next(name for name in reused[0] if name.startswith("program.unit-GUI-"))
    assert edited[0][gui] != reused[0][gui]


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
def test_prebuilt_cross_group_body_reuse_preserves_live_template_demand(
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
    # The allocation contracts on Strings require live body checks. Only
    # methods reached by UIText are present until the app adds direct calls.
    assert not any("UTF8_previousWord(" in unit or "Strings_split(" in unit for unit in reused[0].values())
    _, clean = build("clean", "second", "fresh")
    assert reused == clean

    extra = ' + UTF8.previousWord("word", 4, 4) + Strings.split("abc", ",").length - 1'
    log, extended = build("extended", "third", "shared", extra)
    assert "prebuilt-stdlib-miss=dependency" in log, log
    provider = next(unit for unit in extended[0].values() if "UTF8_previousWord(" in unit)
    assert "Strings_split(" in provider
    _, clean = build("clean-extended", "third", "fresh-extended", extra)
    assert extended == clean

    log, refreshed = build("refreshed", "fourth", "shared", extra)
    assert "prebuilt-stdlib=1" in log, log
    assert provider in refreshed[0].values()


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_mixed_owner_rechecks_one_summary_and_rejects_stale_dependents(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = tmp_path / "src" / "stdlib"
    library.mkdir(parents=True)
    if frontend == "btrcc":
        compiler_environment(library)
        monkeypatch.setattr(test_modular_headers, "ROOT", tmp_path)
    (library / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "btrc_stdlib_runtime"\n'
        'exports = ["Left", "Right", "Mixed", "Stable", "Slot"]\n'
    )
    mixed = library / "Mixed.btrc"
    mixed.write_text(
        "class Cell<T> { public T item; public Cell(T item) { self.item = item; } }\n"
        "class Provider { class int answer() { return 1; } class int extra() { return 2; } }\n"
    )
    for name in ("Left", "Right"):
        (library / f"{name}.btrc").write_text(
            f"import Library.Mixed;\nclass {name} {{ class int read() {{ return Provider.answer(); }} }}\n"
        )
    (library / "Stable.btrc").write_text("class Stable { class int offset() { return 2; } }\n")
    (library / "Slot.btrc").write_text("class Slot<T> { public T item; public Slot(T item) { self.item = item; } }\n")
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "app"), profile=True)
    shared = RecordingCache()

    def build(app: str, cache: RecordingCache, extra: str = ""):
        entry = tmp_path / f"{app}.btrc"
        entry.write_text(
            "import Library.Left;\nimport Library.Right;\nimport Library.Mixed;\n"
            "import Library.Stable;\nimport Library.Slot;\n"
            f"int main() {{ return Left.read() + Right.read() - Stable.offset(){extra}; }}\n"
        )
        if frontend == "btrcc":
            store = "shared" if cache is shared else f"clean-{app}"
            proc, units, headers, primary = _run_compile(
                frontend, request, tmp_path, entry.name, tmp_path / f"{app}-{store}", tmp_path / store, ["--no-stdlib"]
            )
            assert proc.returncode == 0, proc.stderr
            return proc.stderr, (primary, tuple(units.values()), headers, tuple(units))
        pipeline = CompilationPipeline(frontend=stage.FrontendStage(StdlibRepository(directory=str(library))))
        result = Compiler(pipeline, cache).compile(entry.read_text(), str(entry), options)
        assert result.successful, (result.failure, result.diagnostics)
        return "\n".join(result.profile), (result.c_source, result.c_units, result.c_headers, result.native_plan)

    build("Seed", shared)
    summaries = ModularCompiler.summaries_for_declarations
    providers = []

    def count_summaries(declarations, analyzed):
        if any(getattr(decl, "name", None) == "Provider" for decl in declarations):
            providers.append("Provider")
        return summaries(declarations, analyzed)

    with monkeypatch.context() as checks:
        checks.setattr(ModularCompiler, "summaries_for_declarations", staticmethod(count_summaries))
        profile, result = build("Reused", shared)
    assert "prebuilt-stdlib=3" in profile
    assert "prebuilt-stdlib-interfaces=1" in profile
    if frontend == "python":
        assert providers == ["Provider"]
    assert not any("Provider_extra(" in unit for unit in result[1])

    # Mixed owns a template. Its ordinary class still follows demand, and
    # both importers must discard receipts checked against the old summary.
    # Neither Stable nor the unrelated Slot template should be parsed again.
    extra = " + Provider.extra() - 2"
    stale = RecordingCache(shared.records)

    def check_lex(text, *args, **kwargs):
        assert "class Stable" not in text and "class Slot<" not in text
        return Lexer(text, *args, **kwargs)

    with monkeypatch.context() as checks:
        checks.setattr(stage, "Lexer", check_lex)
        profile, fallback = build("Extended", shared, extra)
    assert "prebuilt-stdlib-miss=dependency" in profile
    assert "prebuilt-stdlib=1" in profile
    assert "prebuilt-stdlib-interfaces=1" in profile
    assert any("Provider_extra(" in unit for unit in fallback[1])
    _, clean = build("Extended", RecordingCache(), extra)
    assert fallback == clean
    if frontend == "python":
        # A late unit failure during the selective retry must still take
        # the clean source path, without accepting any speculative output.
        damaged = False
        for key, row in list(stale.records.items()):
            if len(row) == 4 and "Stable_offset(" in row[1]:
                stale.records[key] = [row[0], "damaged", *row[2:]]
                damaged = True
        assert damaged
        profile, rebuilt = build("Extended", stale, extra)
        assert "prebuilt-stdlib-miss=dependency" in profile
        assert "prebuilt-stdlib=" not in profile
        assert rebuilt == clean
    profile, _ = build("Refreshed", shared, extra)
    assert "prebuilt-stdlib=3" in profile

    # Even a body-only edit of a transitive input rejects the receipt before
    # entering analysis. The updated source must produce the clean bytes.
    mixed.write_text(mixed.read_text().replace("return 1;", "return 3;"))
    profile, changed = build("Changed", shared, extra)
    assert "prebuilt-stdlib=1" in profile
    assert "prebuilt-stdlib-miss" not in profile
    _, clean = build("Changed", RecordingCache(), extra)
    assert changed == clean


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


def _prebuilt_project(compiler, request, tmp_path, monkeypatch, exports):
    library = tmp_path / "src" / "stdlib"
    library.mkdir(parents=True)
    if compiler != "python":
        compiler_environment(library)
        monkeypatch.setattr(test_modular_headers, "ROOT", tmp_path)
    (library / "btrc.toml").write_text(
        f'manifest-version = 1\n[package]\nname = "btrc_stdlib_runtime"\nexports = {json.dumps(exports)}\n'
    )
    shared = RecordingCache()

    def build(app, source, *, fresh=False):
        entry = tmp_path / f"{app}.btrc"
        entry.write_text(source)
        if compiler == "python":
            options = CompilerOptions(
                include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "app"), profile=True
            )
            pipeline = CompilationPipeline(frontend=stage.FrontendStage(StdlibRepository(directory=str(library))))
            result = Compiler(pipeline, RecordingCache() if fresh else shared).compile(
                entry.read_text(), str(entry), options
            )
            assert result.successful, (result.failure, result.diagnostics)
            return "\n".join(result.profile), (result.c_unit_names, result.c_units, result.c_headers, result.c_source)
        store = f"fresh-{app}" if fresh else "shared"
        proc, units, headers, primary = _run_compile(
            compiler, request, tmp_path, entry.name, tmp_path / f"{app}-{store}", tmp_path / store, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (tuple(units), tuple(units.values()), headers, primary)

    return library, build


def test_prebuilt_string_constants_and_jump_scopes(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Joined", "Jump"])
    (library / "Joined.btrc").write_text('class Joined { class string word() { return "a" "b"; } }\n')
    (library / "Jump.btrc").write_text("class Jump { class int value() { goto done; done: return 1; } }\n")
    literal = 'import Library.Joined;\nint main() { return Joined.word() == "ab" ? 0 : 1; }\n'
    jump = "import Library.Jump;\nint main() { return Jump.value() - 1; }\n"
    build("SeedLiteral", literal)
    build("SeedJump", jump)
    profile, reused = build("Literal", literal)
    assert "prebuilt-stdlib=1" in profile, profile
    assert reused == build("Literal", literal, fresh=True)[1]
    profile, analyzed = build("Branch", jump)
    assert "prebuilt-stdlib=" not in profile, profile
    assert analyzed == build("Branch", jump, fresh=True)[1]


def test_prebuilt_concrete_parameters_require_direct_current_owners(compiler, request, tmp_path, monkeypatch):
    """A changed owner invalidates the direct reader. A transitive reader stays live."""
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Value", "Reader", "Relay"])
    owner = library / "Value.btrc"
    owner.write_text(
        "class Slot<T> { public T value; }\n"
        "class Value { public int number; public Value(int n) { self.number = n; } }\n"
    )
    (library / "Reader.btrc").write_text(
        "import Library.Value;\nclass Reader { class int read(Value item) { return item.number; } }\n"
    )
    (library / "Relay.btrc").write_text(
        "import Library.Reader;\nclass Relay { class int forward(Value item) { return Reader.read(item); } }\n"
    )
    app = "import Library.Relay;\nimport Library.Value;\nint main() { return Relay.forward(Value(1)) - 1; }\n"
    build("Seed", app)
    profile, reused = build("Client", app)
    # Value shares a group with a template. Relay sees Value only transitively.
    assert "prebuilt-stdlib=1" in profile, profile
    assert reused == build("Client", app, fresh=True)[1]

    owner.write_text(owner.read_text().replace("public int number;", "public int prefix; public int number;"))
    profile, changed = build("Changed", app)
    assert "prebuilt-stdlib=" not in profile, profile
    assert changed == build("Changed", app, fresh=True)[1]


def test_full_provider_keeps_generic_demand_for_new_consumers(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Cell", "Provider", "Reader"])
    (library / "Cell.btrc").write_text("class Cell<T> { public T item; public Cell(T item) { self.item = item; } }\n")
    (library / "Provider.btrc").write_text(
        "import Library.Cell;\nclass Provider {\n"
        "    class int answer() { return 1; }\n"
        "    class Cell<int> box() { return new Cell<int>(1); }\n"
        "}\n"
    )
    (library / "Reader.btrc").write_text(
        "import Library.Provider;\nclass Reader { class int read() { return Provider.answer(); } }\n"
    )
    app = "import Library.Reader;\nimport Library.Provider;\nint main() { return Reader.read() - 1; }\n"
    build("Seed", app)
    profile, reused = build("Client", app)
    assert "prebuilt-stdlib=1" in profile, profile
    provider = next(unit for unit in reused[1] if "Provider_box(" in unit)
    assert "Provider_answer(" in provider
    assert reused == build("Client", app, fresh=True)[1]

    extended = app.replace(" - 1;", " - Provider.box().item;")
    profile, changed = build("Extended", extended)
    assert "prebuilt-stdlib=1" in profile, profile
    assert provider in changed[1]
    assert changed == build("Extended", extended, fresh=True)[1]


def test_prebuilt_shards_survive_body_elision(compiler, request, tmp_path, monkeypatch):
    """A fresh client must restore the splits chosen from the original method bodies."""
    library = tmp_path / "src" / "stdlib"
    library.mkdir(parents=True)
    (library / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "btrc_stdlib_runtime"\nexports = ["Heavy"]\n'
    )
    test_modular_headers._write_heavy_multishard_file(library / "Heavy.btrc", "", "x")
    if compiler != "python":
        compiler_environment(library)
        monkeypatch.setattr(test_modular_headers, "ROOT", tmp_path)
    for name in ("Seed", "Client", "Invalid", "Recovery"):
        (tmp_path / f"{name}.btrc").write_text(
            "import Library.Heavy;\nint main() { return (new HeavyController()).runAll(2); }\n"
        )

    shared = RecordingCache()
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "app"), profile=True)

    def reference(entry, cache):
        pipeline = CompilationPipeline(frontend=stage.FrontendStage(StdlibRepository(directory=str(library))))
        result = Compiler(pipeline, cache).compile(entry.read_text(), str(entry), options)
        assert result.successful, (result.failure, result.diagnostics)
        return "\n".join(result.profile), (result.c_unit_names, result.c_units, result.c_headers, result.c_source)

    def build(app, store):
        entry = tmp_path / f"{app}.btrc"
        if compiler == "python":
            return reference(entry, shared if store == "reuse" else RecordingCache())
        proc, units, headers, primary = _run_compile(
            compiler, request, tmp_path, entry.name, tmp_path / f"{app}-{store}", tmp_path / store, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (tuple(units), tuple(units.values()), headers, primary)

    _, seed = build("Seed", "reuse")
    assert len([name for name in seed[0] if "Heavy" in name]) > 1, seed[0]
    receipt = None
    if compiler != "python":
        records = {p: p.read_text().split("\n", 3)[-1] for p in (tmp_path / "reuse").glob("modules-v1/*/record.txt")}
        receipt = next(p for p, record in records.items() if record == PrebuiltStdlib.KIND)
        reference(tmp_path / "Seed.btrc", shared)

    identity, row = next((k, r) for k, r in shared.records.items() if r[0] == PrebuiltStdlib.KIND)

    def publish(payload):
        if receipt is None:
            shared.records[identity] = [PrebuiltStdlib.KIND, payload]
        else:
            store = ModuleUnitStore(AtomicFileStore(), CompilerCache.MAX_ENTRY_BYTES)
            store.store(tmp_path / "reuse", receipt.parent.name, PrebuiltStdlib.KIND, payload)

    # Both frontends write identical receipts. Reuse the reference writer's
    # bytes for an unrelated client, including in the self-hosted compiler.
    if receipt is not None:
        assert receipt.with_name("unit.c").read_text() == row[1]
        publish(row[1])
    log, reused = build("Client", "reuse")
    assert "prebuilt-stdlib=1" in log, log
    _, clean = build("Client", "fresh")
    assert reused == clean

    # Even with a valid checksum the count must not wrap to the real layout.
    analysis, count, body = row[1][128:].split("\n", 2)
    invalid = str((1 << 32) + int(count.split(":")[1]))
    changed = f"{analysis}\n{len(invalid)}:{invalid}\n{body}"
    bound = ProgramInterface.input_receipt(identity, hashlib.sha256(changed.encode()).hexdigest())
    publish(bound + changed)
    log, fallback = build("Invalid", "reuse")
    assert "prebuilt-stdlib=" not in log, log
    _, clean = build("Invalid", "fresh")
    assert fallback == clean

    # A valid owner receipt cannot cover a missing secondary shard.
    publish(row[1])
    if receipt is None:
        key = next(key for key, unit in shared.records.items() if "Heavy.btrc#shard:" in unit[0])
        del shared.records[key]
    else:
        shard = next(p for p, record in records.items() if "Heavy.btrc#shard:" in record)
        shard.with_name("unit.c").unlink()
    log, fallback = build("Recovery", "reuse")
    assert "prebuilt-stdlib=" not in log, log
    _, clean = build("Recovery", "fresh")
    assert fallback == clean
