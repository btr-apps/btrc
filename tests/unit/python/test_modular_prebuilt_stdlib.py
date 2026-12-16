"""Closed stdlib and package groups are reusable by a second app with no prior generation."""

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.modular import (
    ModularAnalysisInputs,
    ModularCompiler,
    ModularGenerationRecord,
    ModularGroupRecord,
    ModularGroupScan,
    ModularImportedEffects,
    ModularPackageOwner,
    ModularPackageProofs,
    PrebuiltStdlib,
)
from src.compiler.python.application.modules import ForkedModuleUnitWorkers, ModuleUnitCompiler, ProgramInterface
from src.compiler.python.application.pipeline import CompilationPipeline
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.artifacts.cache import AtomicFileStore, CompilerCache, ModuleUnitStore
from src.compiler.python.frontend import stage
from src.compiler.python.frontend.sources import CompilerStdlibSource, StdlibRepository
from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.syntax.ast import generated as ast
from src.compiler.python.syntax.ast.summary_file import CallableSummary, SummaryFile
from tests.harness.module_records import RecordingCache
from tests.harness.native import NativeBindingPackage
from tests.unit.python import test_modular_headers
from tests.unit.python.test_auxiliary_executables import compiler_environment
from tests.unit.python.test_auxiliary_executables import package as auxiliary_package
from tests.unit.python.test_generic_instance_store import _run_cli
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
@pytest.mark.parametrize("via_bridge", [False, True])
def test_new_application_reuses_callers_only_after_checking_current_provider(
    frontend: str, via_bridge: bool, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    entry, package = _export_project(tmp_path)
    provider = package / "src/Internal.btrc"
    callers = 1
    if via_bridge:
        # The exported caller's direct import remains in the cache even
        # when its provider can only be checked against live source.
        (package / "src/Bridge.btrc").write_text(
            "import ./Internal.btrc;\nint throughBridge() { return hiddenValue(); }\n"
        )
        (package / "src/GUI.btrc").write_text(
            "import ./Bridge.btrc;\nint publicValue() { return throughBridge(); }\n"
        )
        callers += 1
    manifest = (entry.parent.parent / "btrc.toml").read_text()

    def build(name, cache="shared"):
        app = tmp_path / name
        src = app / "src"
        src.mkdir(parents=True, exist_ok=True)
        (app / "btrc.toml").write_text(manifest.replace('"application"', f'"{name}"'))
        (src / "Main.btrc").write_text("import widgets.GUI;\nint main() { return publicValue(); }\n")
        proc, units, headers, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / f"{name}-{cache}", tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    sibling = "int unrelated(int level = 9) { return level; }\n"
    provider.write_text("int hiddenValue(int level = 42) { return level; }\n" + sibling)
    _, cold = build("editor")
    # A different manifest and root see the edit before the producer rebuilds.
    # Only the provider needs live checking. The exported caller is unchanged.
    implementation = "int hiddenValue(int level = 42) { return level + 1; }\n"
    provider.write_text(implementation + sibling)
    log, edited = build("player")
    assert f"prebuilt-package={callers}" in log and "prebuilt-package-interfaces=" not in log, log
    assert edited == build("player", "fresh")[1]
    gui = next(name for name in cold[0] if name.startswith("program.unit-GUI-"))
    assert cold[0][gui] == edited[0][gui]

    # Every intermediary can replay when its dependency changed an unrelated
    # public entry, including a caller that imports only the bridge.
    sibling = sibling.replace("level = 9", "level = 10")
    provider.write_text(implementation + sibling)
    log, independent = build("preview")
    assert f"prebuilt-package={callers}" in log and "prebuilt-package-interfaces=" not in log, log
    assert independent == build("preview", "fresh-preview")[1]
    assert independent[0][gui] == edited[0][gui]

    # The old caller's source still matches, but its omitted argument does not.
    provider.write_text(implementation.replace("level = 42", "level = 7") + sibling)
    log, changed = build("exporter")
    assert f"prebuilt-package-interfaces={callers}" in log and "prebuilt-package=" not in log, log
    assert changed == build("exporter", "fresh-export")[1]
    affected = "Bridge" if via_bridge else "GUI"
    unit = next(name for name in edited[0] if name.startswith(f"program.unit-{affected}-"))
    assert edited[0][unit] != changed[0][unit]
    assert test_modular_headers._compile_and_run(tmp_path / "exporter-shared") == 8


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_mixed_package_keeps_specialization_live_and_replays_ordinary_callers(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    entry, package = _export_project(tmp_path, '["GUI", "Internal"]')
    manifest = (entry.parent.parent / "btrc.toml").read_text()
    provider = package / "src/Internal.btrc"
    template = (
        "class Cell<T> { public T value; public int bias; "
        "public Cell(T v) { self.value = v; self.bias = 3; } }\n"
    )
    utility = "class Pitch { class int level(int gain = 3) { return gain; } }\n"
    provider.write_text(template + utility)
    bridge = package / "src/Bridge.btrc"
    bridge.write_text("import ./Internal.btrc;\nint hiddenValue() { return Pitch.level(); }\n")
    (package / "src/GUI.btrc").write_text("import ./Bridge.btrc;\nint publicValue() { return hiddenValue(); }\n")

    def build(name, scalar="int", cache="shared"):
        root = tmp_path / name
        src = root / "src"
        src.mkdir(parents=True, exist_ok=True)
        (root / "btrc.toml").write_text(manifest.replace('"application"', f'"{name}"'))
        (src / "Main.btrc").write_text(
            "import widgets.GUI;\nimport widgets.Internal;\n"
            f"int main() {{ Cell<{scalar}> cell = new Cell<{scalar}>(({scalar})2); "
            "return publicValue() + (int)cell.value + cell.bias; }\n"
        )
        proc, *output = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / f"{name}-{cache}", tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, output

    build("editor")
    # The second application needs its own specialization. Only the mixed
    # owner supplies live syntax, even across the private bridge.
    log, player = build("player", "double")
    assert "prebuilt-package=2" in log and "prebuilt-package-interfaces=1" in log, log
    assert player == build("player", "double", "fresh")[1]

    utility = utility.replace("return gain;", "return gain + 1;")
    provider.write_text(template + utility)
    log, edited = build("playeredit")
    assert "prebuilt-package=2" in log, log
    assert edited == build("playeredit", cache="fresh-private")[1]

    # Only the application instantiates Cell. Rebuild its code while the
    # bridge and its importer keep their checked ordinary bodies.
    template = template.replace("self.bias = 3;", "self.bias = 7;")
    provider.write_text(template + utility)
    log, changed = build("templateedit")
    assert "prebuilt-package=2" in log, log
    assert changed == build("templateedit", cache="fresh-template")[1]
    assert test_modular_headers._compile_and_run(tmp_path / "templateedit-shared") == 13

    # The template layout and the ordinary utility default remain public
    # inputs. A change to either invalidates the entire caller chain.
    template = template.replace("public T value; public int bias;", "public int bias; public T value;")
    provider.write_text(template + utility)
    log, reordered = build("layoutedit")
    assert "prebuilt-package=" not in log, log
    assert reordered == build("layoutedit", cache="fresh-layout")[1]
    provider.write_text(template + utility.replace("gain = 3", "gain = 4"))
    log, refreshed = build("defaultedit")
    assert "prebuilt-package=" not in log, log
    assert refreshed == build("defaultedit", cache="fresh-default")[1]

    # Moving the instance demand into the bridge requires its body again.
    bridge.write_text(
        "import ./Internal.btrc;\nint hiddenValue() { Cell<int> c = new Cell<int>(Pitch.level()); return c.value; }\n"
    )
    build("consumer")
    log, explicit = build("another")
    assert "prebuilt-package=" not in log and "prebuilt-package-interfaces=3" in log, log
    assert explicit == build("another", cache="fresh-demand")[1]


def test_shared_package_imports_need_no_closure_rows_through_verification(tmp_path: Path, monkeypatch) -> None:
    entry, package = _export_project(tmp_path, '["GUI", "Peer"]')
    (package / "src/Peer.btrc").write_text("import ./Internal.btrc;\nint peerValue() { return hiddenValue(); }\n")
    shared = RecordingCache()
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "out"), profile=True)
    select = PrebuiltStdlib.select
    verify = PrebuiltStdlib.verify
    lookups = []
    checked = []

    def observe(self, declarations, prepared):
        select(self, declarations, prepared)
        assert self.scan.reached.resolved_count == 0
        lookups.append(bool(self._caller_scopes))

    def verify_owners(self, analyzed, prepared):
        accepted = verify(self, analyzed, prepared)
        assert self.scan.reached.resolved_count == 0
        checked.append(accepted)
        return accepted

    monkeypatch.setattr(PrebuiltStdlib, "select", observe)
    monkeypatch.setattr(PrebuiltStdlib, "verify", verify_owners)

    def build(name, cache=shared):
        app = entry.with_name(f"{name}.btrc")
        app.write_text("import widgets.GUI;\nimport widgets.Peer;\nint main() { return publicValue() + peerValue(); }\n")
        result = Compiler(cache=cache).compile(app.read_text(), str(app), options)
        assert result.successful, (result.failure, result.diagnostics)
        return result.profile, (result.c_source, result.c_units, result.c_headers)

    build("First")
    profile, _ = build("Second")
    assert "prebuilt-package=3" in profile
    assert lookups == [True, False]
    (package / "src/Internal.btrc").write_text("int hiddenValue() { return 43; }\n")
    profile, reused = build("Third")
    assert "prebuilt-package=2" in profile and lookups[-1]
    assert checked == [True, True]
    assert reused == build("Third", RecordingCache())[1]


def test_package_proofs_bind_shared_effects_layouts_and_native_inputs() -> None:
    class Imports:
        include_dependencies = ModularGroupScan.include_dependencies
        topo_order = ["shared", "left", "right", "caller", "other"]
        outgoing = {
            "shared": {"shared"},
            "left": {"shared"},
            "right": {"shared"},
            "caller": {"left", "right"},
            "other": set(),
        }

    scan = Imports()
    scan.source_digests = {name: "a" * 64 for name in scan.topo_order}
    scan.native_digests = {}
    scan.import_edge_digests = {name: "b" * 64 for name in scan.topo_order}
    records = {
        name: ModularGroupRecord(
            group=name, source_digest=scan.source_digests[name], interface_content_hash="c" * 64, btrs_digest="d" * 64
        )
        for name in scan.topo_order
    }

    def keys():
        proofs = ModularPackageProofs(scan)
        proofs.include({"left"}, records)
        proofs.include({"caller"}, records)
        assert not proofs.key("other", "e" * 64)
        return tuple(proofs.key(name, "e" * 64) for name in ("shared", "left", "right", "caller"))

    before = keys()
    assert all(before)
    raw = "a" * 64

    def bound():
        proofs = ModularPackageProofs(scan)
        proofs.include({"caller"}, records)
        return proofs.stdlib_key("caller", "e" * 64, raw)

    original = bound()
    assert original.startswith("s1:" + raw)
    # The ordinary interface proof alone cannot authenticate a projected key.
    records["shared"].entry_shape = "b" * 64
    assert bound() == raw
    records["shared"].entry_shape = ""
    scan.source_digests["shared"] = "f" * 64
    assert not any(keys())
    records["shared"].source_digest = scan.source_digests["shared"]
    private = keys()
    assert private[0] != before[0] and private[1:] == before[1:]
    records["shared"].btrs_digest = "1" * 64
    effects = keys()
    assert bound() != original
    assert all(a != b for a, b in zip(private, effects, strict=True))
    records["shared"].interface_content_hash = "2" * 64
    layout = keys()
    assert all(a != b for a, b in zip(effects, layout, strict=True))
    scan.native_digests["shared"] = "3" * 64
    assert not any(keys())
    records["shared"].native_digest = scan.native_digests["shared"]
    native = keys()
    assert all(native) and all(a != b for a, b in zip(layout, native, strict=True))
    del records["shared"]
    assert not any(keys())


def test_private_native_wrapper_edit_rebinds_only_checked_importers() -> None:
    class Imports:
        topo_order = ["device", "reader", "relay", "unrelated"]
        outgoing = {"device": set(), "reader": {"device"}, "relay": {"reader"}, "unrelated": set()}

    scan = Imports()
    scan.source_digests = {name: "a" * 64 for name in scan.topo_order}
    scan.import_edge_digests = {name: "b" * 64 for name in scan.topo_order}
    scan.files_by_group = {name: [name] for name in scan.topo_order}
    scan.native_digests = {"device": "c" * 64}
    exports = frozenset({"relay", "unrelated"})
    identity = "d" * 64
    previous = {
        name: ModularGroupRecord(
            group=name,
            source_digest=scan.source_digests[name],
            native_digest=scan.native_digests.get(name, ""),
            entry_shape="e" * 64,
            interface_content_hash="f" * 64,
            header_hash="1" * 64,
            btrs_digest="2" * 64,
        )
        for name in scan.topo_order
    }

    def receipts(reader=identity):
        native = PrebuiltStdlib._native_context(scan, reader)
        result = {}
        for name in scan.topo_order:
            syntax = PrebuiltStdlib.package_key(scan, "context", name)
            result[name] = PrebuiltStdlib._package_receipt(scan, name, syntax, exports, result, native)
        return result

    original = receipts()
    scan.source_digests["device"] = "3" * 64
    updated = receipts()
    assert {name for name in updated if updated[name] != original[name]} == {"device", "reader", "relay"}
    assert receipts("4" * 64)["unrelated"] != updated["unrelated"]

    def refresh(verified, **changes):
        generation = ModularGenerationRecord(native_identity=identity)
        generation.package_owners = {
            name: ModularPackageOwner(receipt, () if name == "device" else (name,))
            for name, receipt in original.items()
        }
        device = replace(previous["device"], source_digest="3" * 64, **changes)
        current = {**previous, "device": device}
        pending = PrebuiltStdlib.refresh_owners(generation, scan, "context", exports, previous, current, {}, verified)
        return pending, generation.package_owners

    pending, owners = refresh({"device"})
    assert set(pending) == {"reader", "relay"}
    assert {name: owner.receipt for name, owner in owners.items()} == updated
    assert not owners["device"].available
    assert refresh(set()) == ({}, {})
    for field in ("btrs_digest", "header_hash", "interface_content_hash", "native_digest"):
        assert refresh({"device"}, **{field: "5" * 64}) == ({}, {})
    scan.native_digests["device"] = "6" * 64
    assert receipts()["unrelated"] != updated["unrelated"]
    assert refresh({"device"}) == ({}, {})


def test_live_template_key_requires_exact_shape_effects_and_dependencies() -> None:
    class Imports:
        include_dependencies = ModularGroupScan.include_dependencies
        topo_order = ["base", "mixed", "reader"]
        outgoing = {"base": set(), "mixed": {"base"}, "reader": {"mixed"}}

    scan = Imports()
    scan.source_digests = {group: "a" * 64 for group in scan.topo_order}
    scan.import_edge_digests = {group: "b" * 64 for group in scan.topo_order}
    scan.native_digests = {}
    records = {
        group: ModularGroupRecord(
            group=group, source_digest=scan.source_digests[group], interface_content_hash="c" * 64, btrs_digest="d" * 64
        )
        for group in scan.topo_order
    }
    reader = records["reader"]
    reader.entry_shape = "e" * 64
    reader.symbol_names = ["read"]
    reader.entry_hashes = ["f" * 64]
    result = ast.IntLiteral(value=4)
    method = ast.MethodDecl(
        access="public",
        name="offset",
        return_type=ast.TypeExpr(base="int"),
        body=ast.Block(statements=[ast.ReturnStmt(value=result)]),
    )
    cell = ast.ClassDecl(name="Cell", generic_params=["T"], members=[method])
    utility = ast.FunctionDecl(
        name="pitch",
        return_type=ast.TypeExpr(base="int"),
        body=ast.Block(statements=[ast.ReturnStmt(value=ast.IntLiteral(value=1))]),
    )
    declarations = [cell, utility]

    def keys(*, complete=True):
        digest = ModularCompiler.compute_group_interface(declarations)[2]
        records["mixed"].interface_content_hash = digest if complete else "0" * 64
        proofs = ModularPackageProofs(scan)
        proofs.live_templates("mixed", declarations, {"Cell"})
        proofs.include({"reader"}, records)
        return proofs.package_key(reader, "1" * 64), proofs.key("reader", "1" * 64)

    projected, full = keys()
    assert projected and full and projected != full
    result.value = 8
    edited, new_full = keys()
    assert edited == projected and new_full != full
    records["mixed"].btrs_digest = "2" * 64
    assert keys()[0] != projected
    records["mixed"].btrs_digest = "d" * 64
    records["base"].interface_content_hash = "3" * 64
    assert keys()[0] != projected
    records["base"].interface_content_hash = "c" * 64
    assert keys()[0] == projected
    missing = keys(complete=False)
    assert missing[0] == missing[1]
    method.is_noalloc = True
    effect_reader = keys()
    assert effect_reader[0] == effect_reader[1]
    method.is_noalloc = False
    utility.body = ast.Block(statements=[ast.ReturnStmt(value=ast.Identifier(name="Cell"))])
    mentioned = keys()
    assert mentioned[0] == mentioned[1]


def test_package_keys_bind_indirect_reads_and_inherited_defaults() -> None:
    class Imports:
        include_dependencies = ModularGroupScan.include_dependencies
        topo_order = ["leaf", "reader", "relay"]
        outgoing = {"leaf": {"leaf"}, "reader": {"leaf"}, "relay": {"reader"}}
        reached = {"leaf": {"leaf"}, "reader": {"reader", "leaf"}, "relay": {"relay", "reader", "leaf"}}

    scan = Imports()
    scan.source_digests = {name: "a" * 64 for name in scan.topo_order}
    scan.native_digests = {}
    scan.import_edge_digests = {name: "b" * 64 for name in scan.topo_order}
    records = {
        name: ModularGroupRecord(
            group=name,
            source_digest=scan.source_digests[name],
            interface_content_hash="c" * 64,
            btrs_digest="d" * 64,
            entry_shape="e" * 64,
            symbol_names=[name],
            entry_hashes=["f" * 64],
        )
        for name in scan.topo_order
    }
    provider = records["leaf"]
    provider.symbol_names = ["read", "fallback", "other"]
    provider.entry_hashes = ["1" * 64, "2" * 64, "3" * 64]
    provider.exposed_entries = ["fallback"]
    records["reader"].used_entries = ["read"]
    records["relay"].used_entries = ["reader"]

    def keys():
        proofs = ModularPackageProofs(scan)
        proofs.include({"relay"}, records)
        return tuple(proofs.package_key(records[name], "0" * 64) for name in ("reader", "relay"))

    before = keys()
    assert all(before)
    provider.btrs_digest = "4" * 64
    provider.entry_hashes[2] = "5" * 64
    reader, relay = keys()
    assert (reader, relay) == before
    records["relay"].used_entries.append("other")
    direct, indirect = keys()
    provider.entry_hashes[2] = "9" * 64
    assert keys()[0] == direct and keys()[1] != indirect
    records["relay"].used_entries.pop()
    assert keys() == before
    provider.entry_hashes[1] = "6" * 64
    assert keys()[0] != reader and keys()[1] != relay
    provider.entry_hashes[1] = "2" * 64
    provider.entry_hashes[0] = "7" * 64
    assert keys()[0] != reader
    provider.entry_hashes[0] = "1" * 64
    assert keys()[0] == reader
    provider.entry_shape = "8" * 64
    assert keys()[0] != reader
    provider.entry_shape = "e" * 64
    provider.exposed_entries = ["notIndexed"]
    assert keys()[0] != reader and keys()[1] != relay

    # A default on the bridge can expose the same entry.
    provider.exposed_entries = []
    records["reader"].used_entries.append("fallback")
    records["reader"].exposed_entries = ["fallback"]
    inherited = keys()
    provider.entry_hashes[1] = "8" * 64
    assert all(a != b for a, b in zip(inherited, keys(), strict=True))
    records["relay"].used_entries = ["missing"]
    opaque = keys()
    provider.btrs_digest = "7" * 64
    assert keys()[0] == opaque[0] and keys()[1] != opaque[1]


def test_indexed_stdlib_receipt_binds_reads_and_reexports_once_per_owner() -> None:
    class Imports:
        include_dependencies = ModularGroupScan.include_dependencies
        topo_order = ["fields", "left", "right", "reader"]
        outgoing = {
            "fields": {"fields"},
            "left": {"fields"},
            "right": {"fields"},
            "reader": {"left", "right"},
        }

    scan = Imports()
    scan.source_digests = {group: "a" * 64 for group in scan.topo_order}
    scan.native_digests = {}
    scan.import_edge_digests = {group: "b" * 64 for group in scan.topo_order}
    records = {
        name: ModularGroupRecord(
            group=name, source_digest=scan.source_digests[name], interface_content_hash="c" * 64, btrs_digest="d" * 64
        )
        for name in scan.topo_order
    }
    fields = records["fields"]
    fields.entry_shape = "e" * 64
    fields.symbol_names = ["Point", "Policy"]
    fields.entry_hashes = ["1" * 64, "2" * 64]
    fields.method_names = ["Policy.read"]
    fields.method_hashes = ["3" * 64]
    records["left"].exposed_entries = ["Point"]
    records["reader"].used_entries = ["Policy.read"]
    raw = "4" * 64

    def bound(*, omit=None, key=raw):
        proofs = ModularPackageProofs(scan)
        proofs.include({"reader"}, records)
        for group in scan.topo_order:
            if group != omit:
                proofs.bind_entries(records[group])
        return proofs.stdlib_key("reader", "5" * 64, key)

    before = bound()
    assert before.startswith("s2:" + raw)
    # A summary-only arm is insufficient even when the other arm
    # already carries the same transitive dependency.
    assert bound(omit="right") == raw
    assert bound(omit="fields") == raw
    assert bound(key="6" * 64)[67:] != before[67:]
    for values, replacement in (
        (fields.entry_hashes, ["7" * 64, "2" * 64]),
        (fields.method_hashes, ["8" * 64]),
        (fields.symbol_names, ["Policy", "Point"]),
        (fields.method_names, ["Policy.other"]),
        (records["left"].exposed_entries, ["Policy"]),
        (records["reader"].used_entries, []),
    ):
        old = values.copy()
        values[:] = replacement
        assert bound() != before
        values[:] = old
        assert bound() == before
    fields.entry_shape = "9" * 64
    assert bound() != before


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
    assert "prebuilt-package=2" in log and "prebuilt-package-interfaces=" not in log, log
    assert "prebuilt-stdlib=" not in log, log
    assert reused == build("Second", "fresh")[1]
    build("PrivateAccess", forbidden=True)

    # The exported caller still has the same syntax. Its omitted argument
    # must be resolved again against the private function's changed default.
    private.write_text("int hiddenValue(int value = 43) { return value; }\n")
    log, edited = build("Third")
    assert "prebuilt-package-interfaces=1" in log and "prebuilt-package=" not in log, log
    assert edited == build("Third", "clean")[1]
    gui = next(name for name in reused[0] if name.startswith("program.unit-GUI-"))
    assert edited[0][gui] != reused[0][gui]

    # The same source now has a different exported surface. Both owners
    # require live checks, but the complete syntax remains valid.
    manifest = package / "btrc.toml"
    manifest.write_text(manifest.read_text().replace('["GUI"]', '["GUI", "Internal"]'))
    log, exported = build("Exported")
    assert "prebuilt-package-interfaces=2" in log and "prebuilt-package=" not in log, log
    assert exported == build("Exported", "fresh-exported")[1]

    # A stateful owner keeps its importers on the full syntax path.
    private.write_text("class State { public int value; }\nint hiddenValue() { return 44; }\n")
    build("WithState")
    log, stateful = build("Stateful")
    assert "prebuilt-package-interfaces=2" in log and "prebuilt-package=" not in log, log
    assert stateful == build("Stateful", "fresh-stateful")[1]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
@pytest.mark.parametrize("receiver", ["simple", "nested", "factory"])
def test_checked_record_package_rechecks_layout_before_reusing_a_reader(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path, receiver: str
) -> None:
    entry, package = _export_project(tmp_path)
    src = package / "src"
    nested = receiver != "simple"
    layout = src / ("Coordinates.btrc" if nested else "Internal.btrc")
    layout.write_text("struct Pair { int left; int right; };\n")
    if receiver == "factory":
        (src / "Internal.btrc").write_text(
            "import ./Coordinates.btrc;\nstruct Box { Pair item; };\n"
            "Box makeBox(int value) { Box result = {{value, 7}}; return result; }\n"
            "class Factory { class Box make(int value) { return makeBox(value); } }\n"
        )
        reader = "int publicValue() { return Factory.make(3).item.left + makeBox(3).item.left; }\n"
    elif nested:
        (src / "Internal.btrc").write_text("import ./Coordinates.btrc;\nstruct Box { Pair item; };\n")
        reader = (
            "int leftOf(Box value) { return value.item.left; }\n"
            "int publicValue() { Box p = {{3, 7}}; return leftOf(p) + p.item.left; }\n"
        )
    else:
        reader = (
            "int leftOf(Pair value) { return value.left; }\n"
            "int publicValue() { Pair p = {3, 7}; return leftOf(p) + p.left; }\n"
        )
    (src / "GUI.btrc").write_text("import ./Internal.btrc;\n" + reader)
    groups = 3 if nested else 2

    def build(name, cache="shared", *, missing=False, label=None):
        app = entry.with_name(f"{name}.btrc")
        app.write_text("import widgets.GUI;\nint main() { return publicValue(); }\n")
        output = tmp_path / (label or f"{name}-{cache}")
        proc, units, headers, primary = _run_compile(
            frontend, request, app.parent, app.name, output, tmp_path / cache, ["--no-stdlib"]
        )
        if missing:
            assert proc.returncode != 0 and "left" in proc.stderr, proc.stderr
        else:
            assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    build("First")
    log, reused = build("Second")
    assert f"prebuilt-package={groups}" in log and "prebuilt-package-interfaces=" not in log, log
    assert reused == build("Second", "fresh")[1]
    assert test_modular_headers._compile_and_run(tmp_path / "Second-shared") == 6

    # The reader's source is unchanged, but field order determines the
    # meaning of its positional initializer.
    layout.write_text("struct Pair { int right; int left; };\n")
    log, edited = build("Third")
    assert f"prebuilt-package-interfaces={groups - 1}" in log and "prebuilt-package=" not in log, log
    assert edited == build("Third", "clean")[1]
    assert test_modular_headers._compile_and_run(tmp_path / "Third-shared") == 14
    log, _ = build("Fourth")
    assert f"prebuilt-package={groups}" in log, log
    if nested:
        # A scoped body edit must revalidate the path against the saved
        # intermediate types before publishing the owner for another app.
        target = "Factory.make(3).item" if receiver == "factory" else "p.item"
        edited_reader = reader.replace(f"{target}.left", f"{target}.right")
        (src / "GUI.btrc").write_text("import ./Internal.btrc;\n" + edited_reader)
        log, _ = build("Fourth", label="scoped")
        assert test_modular_headers._parse_modular(log) == (1, groups, 1), log
        log, refreshed = build("Fifth")
        assert f"prebuilt-package={groups}" in log, log
        assert refreshed == build("Fifth", "fresh-reader")[1]
        assert test_modular_headers._compile_and_run(tmp_path / "Fifth-shared") == 10
    layout.write_text("struct Pair { int right; int other; };\n")
    build("MissingField", missing=True)


def test_package_owner_requires_a_visible_record_field_on_a_typed_receiver() -> None:
    available = (
        "struct Pair",
        "struct Pair.left=int",
        "struct Pair.right=int",
        "struct Other",
        "struct Other.item=Pair",
        "struct Other.inner=Hidden",
        "struct Hidden.left=int",
        "read",
    )
    receiver = ast.Identifier(name="value")
    field = ast.FieldAccessExpr(obj=receiver, field="left")

    def eligible(expr, base="Pair", *, locals_before=(), names=available):
        param = ast.Param(name="value", type=ast.TypeExpr(base=base))
        body = ast.Block(statements=[*locals_before, ast.ReturnStmt(value=expr)])
        read = ast.FunctionDecl(name="read", return_type=ast.TypeExpr(base="int"), params=[param], body=body)
        return PrebuiltStdlib.package_mentions([read], names) is not None

    assert eligible(field)
    assert not eligible(field, "Other")
    assert not eligible(field, "Missing")
    assert not eligible(ast.FieldAccessExpr(obj=receiver, field="absent"))
    assert not eligible(field, names=("struct Pair", "struct Pair.left", "read"))
    assert not eligible(field, names=(*available, "struct Pair.left=Other"))
    assert not eligible(ast.FieldAccessExpr(obj=receiver, field="left", arrow=True))
    assert not eligible(ast.FieldAccessExpr(obj=receiver, field="left", optional=True))
    assert not eligible(ast.CallExpr(callee=field))
    factory = ast.Identifier(name="Factory")
    make = ast.FieldAccessExpr(obj=factory, field="make")
    call = ast.CallExpr(callee=make)
    result = ast.FieldAccessExpr(obj=ast.FieldAccessExpr(obj=call, field="inner"), field="left")
    visible = (*available, "Factory", "Factory.make")
    typed = (*visible, "Factory.make()=Other")
    assert eligible(result, names=typed)
    assert not eligible(result, names=visible)
    assert not eligible(result, names=(*visible, "Factory.make()=Pair"))
    assert not eligible(result, names=(*typed, "Factory.make()=Other"))
    assert not eligible(result, names=(*available, "Factory", "Factory.make()=Other"))
    shadow_factory = ast.VarDeclStmt(name="Factory", type=ast.TypeExpr(base="Pair"))
    assert not eligible(result, names=typed, locals_before=[shadow_factory])
    call.generic_args.append(ast.TypeExpr(base="int"))
    assert not eligible(result, names=typed)
    call.generic_args.clear()
    call.args.append(ast.CallExpr(callee=ast.Identifier(name="unknownArgument")))
    assert not eligible(result, names=typed)
    item = ast.FieldAccessExpr(obj=receiver, field="item")
    inner = ast.FieldAccessExpr(obj=receiver, field="inner")
    assert eligible(ast.FieldAccessExpr(obj=item, field="left"), "Other")
    assert eligible(ast.FieldAccessExpr(obj=item, field="right"), "Other")
    assert eligible(ast.FieldAccessExpr(obj=inner, field="left"), "Other")
    assert not eligible(field, "Hidden")  # A reachable field never imports the type name.
    assert not eligible(ast.FieldAccessExpr(obj=inner, field="right"), "Other")
    assert not eligible(ast.FieldAccessExpr(obj=field, field="left"))
    indirect = ast.FieldAccessExpr(obj=receiver, field="item", arrow=True)
    assert not eligible(ast.FieldAccessExpr(obj=indirect, field="left"), "Other")
    shadow = ast.VarDeclStmt(name="value", type=ast.TypeExpr(base="Other"))
    assert not eligible(field, locals_before=[shadow])
    designated = ast.BraceInitializer(
        elements=[ast.IntLiteral(value=3)], entries=[ast.Designation(parts=[ast.FieldDesignator(field="left")])]
    )
    local = ast.VarDeclStmt(name="p", type=ast.TypeExpr(base="Pair"), initializer=designated)
    assert not eligible(field, locals_before=[local])


def test_scoped_package_edit_must_preserve_a_record_factory_result() -> None:
    available = ("make", "make()=Pair", "struct Pair", "struct Pair.left=int", "struct Other", "struct Other.left=int")
    make = ast.FunctionDecl(name="make", return_type=ast.TypeExpr(base="Pair"), body=ast.Block())
    assert PrebuiltStdlib.package_mentions([make], available) is not None
    # The same field spelling does not make distinct layouts interchangeable.
    make.return_type = ast.TypeExpr(base="Other")
    assert PrebuiltStdlib.package_mentions([make], available) is None
    make.return_type = ast.TypeExpr(base="Pair", pointer_depth=1)
    assert PrebuiltStdlib.package_mentions([make], available) is None


def test_a_reachable_field_cannot_supply_an_unimported_record_definition() -> None:
    pair = ast.StructDecl(name="Pair", fields=[ast.FieldDef(name="left", type=ast.TypeExpr(base="int"))])
    box = ast.StructDecl(name="Box", fields=[ast.FieldDef(name="item", type=ast.TypeExpr(base="Pair"))])
    indirect = ("struct Box", "struct Box.item=Pair", "struct Pair.left=int")
    direct = (*indirect, "struct Pair")
    assert PrebuiltStdlib.package_mentions([box], indirect) is None
    assert PrebuiltStdlib.package_mentions([box], direct) is not None
    assert PrebuiltStdlib.package_mentions([pair, box], direct) is not None
    assert PrebuiltStdlib.package_mentions([box, pair], direct) is None
    assert PrebuiltStdlib.package_mentions([pair], (*direct, "struct Pair.removed=int")) is None
    assert PrebuiltStdlib.package_mentions([pair], ("struct Pair", "struct Pair.left=double")) is None


def test_package_owner_cannot_bind_a_free_name_to_a_sibling_parameter() -> None:
    value = ast.TypeExpr(base="int")
    local = ast.Param(name="level", type=value)

    def function(name, params):
        body = ast.Block(statements=[ast.ReturnStmt(value=ast.Identifier(name="level"))])
        return ast.FunctionDecl(name=name, return_type=value, params=params, body=body)

    bound = function("bound", [local])
    unbound = function("unbound", [])
    assert PrebuiltStdlib._elidable([bound], set(), {"bound"})
    for declarations in ([bound, unbound], [unbound, bound]):
        assert not PrebuiltStdlib._elidable(declarations, set(), {"bound", "unbound"})


def test_package_owner_replay_skips_bodies_and_recovers_from_incomplete_records(tmp_path: Path, monkeypatch) -> None:
    entry, package = _export_project(tmp_path)
    (package / "src/Internal.btrc").write_text("class Pitch { class int selected() { return 42; } }\n")
    (package / "src/GUI.btrc").write_text("import ./Internal.btrc;\nint publicValue() { return Pitch.selected(); }\n")
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "out"), profile=True)

    def build(name, cache, extra=""):
        app = entry.with_name(f"{name}.btrc")
        app.write_text(f"import widgets.GUI;\n{extra}int main() {{ return publicValue() - 42; }}\n")
        result = Compiler(cache=cache).compile(app.read_text(), str(app), options)
        assert result.successful, (result.failure, result.diagnostics)
        return result.profile, (result.c_source, result.c_units, result.c_headers, result.native_plan)

    shared = RecordingCache()
    build("First", shared)
    assert sum(row[0] == PrebuiltStdlib.PACKAGE_OWNER_KIND for row in shared.records.values()) == 2
    _, expected = build("Second", RecordingCache())
    analyze = SemanticAnalyzer.analyze
    checked = set()

    def inspect(self, program, **kwargs):
        for declaration in program.declarations:
            if getattr(declaration, "name", None) in {"Pitch", "publicValue"}:
                assert not isinstance(declaration.source_file, CompilerStdlibSource)
                method = declaration.members[0] if declaration.name == "Pitch" else declaration
                assert id(method.body) in kwargs["elided_bodies"] and not method.body.statements
                checked.add(declaration.name)
        return analyze(self, program, **kwargs)

    with monkeypatch.context() as checks:
        checks.setattr(SemanticAnalyzer, "analyze", inspect)
        profile, actual = build("Second", RecordingCache(shared.records))
        assert checked == {"Pitch", "publicValue"} and "prebuilt-package=2" in profile
        assert actual == expected

    for kind in (PrebuiltStdlib.PACKAGE_OWNER_KIND, ModularGroupRecord.BTRS_KIND, "unit"):
        damaged = RecordingCache(shared.records)
        for key, row in shared.records.items():
            if row[0] == kind or (kind == "unit" and len(row) == 4 and "Pitch_selected(" in row[1]):
                damaged.records[key] = [row[0], "damaged", *row[2:]]
        assert damaged.records != shared.records
        profile, recovered = build("Second", damaged)
        assert "prebuilt-package=2" not in profile
        assert recovered == expected

    # A live effect check in the importing application needs the bodies.
    extra = "@nothrow int checkedValue() { return publicValue(); }\n"
    profile, actual = build("Effects", RecordingCache(shared.records), extra)
    assert "prebuilt-package-interfaces=2" in profile and "prebuilt-package=2" not in profile
    assert actual == build("Effects", RecordingCache(), extra)[1]

    # A damaged caller lookup cannot supply the older checked owner after
    # an implementation change, even when that owner's own record is intact.
    (package / "src/Internal.btrc").write_text("class Pitch { class int selected() { return 43; } }\n")
    damaged = RecordingCache(shared.records)
    for key, row in shared.records.items():
        if row[0] == PrebuiltStdlib.PACKAGE_CALLER_KIND:
            damaged.records[key] = [row[0], row[1][:64] + "0" * 64]
    assert damaged.records != shared.records
    profile, recovered = build("Changed", damaged)
    assert "prebuilt-package-interfaces=1" in profile and "prebuilt-package=1" not in profile
    assert recovered == build("Changed", RecordingCache())[1]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
@pytest.mark.parametrize("kind", ["functions", "methods", "imported-methods", "layout"])
def test_cold_entry_replays_only_readers_of_unchanged_package_entries(frontend, kind, request, tmp_path):
    entry, package = _export_project(tmp_path, '["GUI", "Peer"]')
    src = package / "src"
    leaf = src / "Internal.btrc"
    suppliers = 0
    if kind == "layout":
        original = "struct Pair { int left; int right; };\nint neutral() { return 4; }\n"
        edit = original.replace("int left; int right;", "int right; int left;")
        affected = "Pair item = {2, 5}; return item.left;"
        independent = "return neutral();"
    else:
        functions = (
            "int selected(int level = 2) { return level; }\n"
            "int neutral(int level = 4) { return level; }\n"
        )
        prefix = ""
        original = functions
        if kind in {"methods", "imported-methods"}:
            prefix = "Pitch."
            original = "class Pitch {\n" + "".join(f"class {line}\n" for line in functions.splitlines()) + "}\n"
        if kind == "imported-methods":
            (src / "Basis.btrc").write_text("int basisValue() { return 0; }\n")
            original = "import ./Basis.btrc;\n" + original.replace("return level;", "return level + basisValue();")
            suppliers = 1
        edit = original.replace("level = 2", "level = 5")
        affected = f"return {prefix}selected();"
        independent = f"return {prefix}neutral();"
    (src / "GUI.btrc").write_text(f"import ./Internal.btrc;\nint publicValue() {{ {affected} }}\n")
    (src / "Peer.btrc").write_text(f"import ./Internal.btrc;\nint peerValue() {{ {independent} }}\n")

    def build(name, cache="shared"):
        app = entry.with_name(f"{name}.btrc")
        app.write_text(
            "import widgets.GUI;\nimport widgets.Peer;\nint main() { return publicValue() + peerValue(); }\n"
        )
        proc, *output = _run_compile(
            frontend, request, app.parent, app.name, tmp_path / f"{name}-{cache}", tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, output

    leaf.write_text(original)
    _, before = build("Editor")
    leaf.write_text(edit)
    # No other process has built the new supplier. Its fresh index must
    # reject GUI without discarding the independently verified Peer.
    profile, changed = build("Player")
    assert f"prebuilt-package={1 + suppliers}" in profile and "prebuilt-package-interfaces=1" in profile, profile
    assert changed == build("Player", "fresh")[1]
    peer = next(name for name in before[0] if name.startswith("program.unit-Peer-"))
    assert changed[0][peer] == before[0][peer]
    profile, published = build("Mixer")
    assert f"prebuilt-package={3 + suppliers}" in profile and "prebuilt-package-interfaces=" not in profile, profile
    assert published == build("Mixer", "fresh-mixer")[1]
    leaf.write_text(original)
    profile, reverted = build("Reverted")
    assert f"prebuilt-package={3 + suppliers}" in profile, profile
    assert reverted == build("Reverted", "fresh-reverted")[1]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_package_layout_edit_refreshes_only_the_typed_reader(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    entry, package = _export_project(tmp_path, '["GUI", "Peer"]')
    src = package / "src"
    private = src / "Internal.btrc"
    original = "struct Pair { int left; int right; };\nint stableValue() { return 4; }\n"
    (src / "GUI.btrc").write_text(
        "import ./Internal.btrc;\nint publicValue() { Pair point = {3, 7}; return point.left; }\n"
    )
    (src / "Peer.btrc").write_text("import ./Internal.btrc;\nint peerValue() { return stableValue(); }\n")

    def build(name, label, cache="shared"):
        app = entry.with_name(f"{name}.btrc")
        app.write_text(
            "import widgets.GUI;\nimport widgets.Peer;\nint main() { return publicValue() + peerValue(); }\n"
        )
        proc, *output = _run_compile(
            frontend, request, app.parent, app.name, tmp_path / label, tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, output

    private.write_text(original)
    build("First", "cold")
    private.write_text(original.replace("int left; int right;", "int right; int left;"))
    log, edited = build("First", "edit")
    assert test_modular_headers._parse_modular(log) == (2, 2, 2), log
    assert "m2-package-interfaces=1" in log and "m2-package-units=1" in log, log
    assert edited == build("First", "clean-edit", "fresh")[1]
    log, reused = build("Second", "other")
    assert "prebuilt-package=3" in log and "prebuilt-package-interfaces=" not in log, log
    assert reused == build("Second", "clean-other", "fresh-other")[1]
    assert test_modular_headers._compile_and_run(tmp_path / "other") == 11


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_package_method_edits_restore_only_the_affected_caller(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    entry, package = _export_project(tmp_path, '["GUI", "Peer"]')
    entry.write_text("import widgets.GUI;\nimport widgets.Peer;\nint main() { return publicValue() + peerValue(); }\n")
    src = package / "src"
    (src / "GUI.btrc").write_text("import ./Internal.btrc;\nint publicValue() { return Pitch.selected(); }\n")
    (src / "Peer.btrc").write_text("import ./Internal.btrc;\nint peerValue() { return Pitch.neutral(); }\n")
    private = src / "Internal.btrc"
    original = (
        "class Pitch {\n"
        "    class int selected(int level = 2) { return level; }\n"
        "    class int neutral(int level = 3) { return level; }\n"
        "}\n"
    )

    def build(compiler, name, cache="shared"):
        return _run_compile(
            compiler, request, entry.parent, entry.name, tmp_path / name, tmp_path / cache, ["--no-stdlib"]
        )

    private.write_text(original)
    cold, *prior = build(frontend, "cold")
    assert cold.returncode == 0, cold.stderr
    first = original.replace("level = 2", "level = 5")
    second = first.replace("level = 3", "level = 7")
    for label, text, result in (("GUI", first, 8), ("Peer", second, 12)):
        private.write_text(text)
        edit, *actual = build(frontend, label)
        assert edit.returncode == 0 and test_modular_headers._parse_modular(edit.stderr) == (2, 2, 2), edit.stderr
        assert "m2-package-interfaces=1" in edit.stderr, edit.stderr
        assert "m2-package-units=1" in edit.stderr, edit.stderr
        clean, *expected = build("python", label + "-clean", label + "-fresh")
        assert clean.returncode == 0 and actual == expected, clean.stderr
        changed = {name for name, unit in actual[0].items() if prior[0][name] != unit}
        assert any(f"unit-{label}-" in name for name in changed)
        assert all(f"unit-{label}-" in name or "unit-Internal-" in name for name in changed)
        assert test_modular_headers._compile_and_run(tmp_path / label) == result
        prior = actual

    # A second entry point can read the updated owner even before a full rebuild.
    other = entry.with_name("Other.btrc")
    other.write_text(entry.read_text())
    restored, *_ = _run_compile(
        frontend, request, entry.parent, other.name, tmp_path / "other", tmp_path / "shared", ["--no-stdlib"]
    )
    assert restored.returncode == 0 and "prebuilt-package=3" in restored.stderr, restored.stderr
    assert "prebuilt-package-interfaces=" not in restored.stderr
    assert test_modular_headers._compile_and_run(tmp_path / "other") == 12

    # An unchanged caller still needs a live check when its target disappears.
    private.write_text(second.replace("selected(", "renamed("))
    missing, *_ = build(frontend, "missing")
    assert missing.returncode != 0 and "selected" in missing.stderr, missing.stderr


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_package_reuses_checked_bodies_with_the_default_prelude(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    entry, package = _export_project(tmp_path)
    private = package / "src/Internal.btrc"
    original = "import Library.Core.Math.Float;\nint hiddenValue() { return 41 + (int)Float.fromHalf(15360); }\n"
    private.write_text(original)

    def build(name, cache="shared"):
        app = entry.with_name(f"{name}.btrc")
        app.write_text("import widgets.GUI;\nint main() { return publicValue() - 42; }\n")
        proc, *output = _run_compile(
            frontend, request, app.parent, app.name, tmp_path / f"{name}-{cache}", tmp_path / cache
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, output

    # Both package groups implicitly import generic and mixed Core groups.
    # The only explicit dependency, Float, has a complete checked owner.
    build("First")
    log, reused = build("Second")
    assert "prebuilt-package=2" in log and "prebuilt-package-interfaces=" not in log, log
    assert reused == build("Second", "fresh")[1]

    # Keep the imports and signature fixed. A live provider call requires
    # fresh checks in the private owner and in its exported caller.
    private.write_text(original.replace("return 41", "return Math.abs(-41)"))
    log, _ = build("Third")
    assert "prebuilt-package=" not in log, log
    log, live = build("Fourth")
    assert "prebuilt-package-interfaces=2" in log and "prebuilt-package=" not in log, log
    assert live == build("Fourth", "fresh-live")[1]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_checked_package_importing_float_refreshes_after_a_scoped_edit(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    entry, package = _export_project(tmp_path)
    private = package / "src/Internal.btrc"
    original = (
        "import Library.Core.Math.Float;\n"
        "int hiddenValue(int offset = 2) { return offset + (int)Float.fromHalf(15360); }\n"
    )

    def build(name, label, cache="shared", extra=""):
        app = entry.with_name(f"{name}.btrc")
        app.write_text(f"import widgets.GUI;\nint main() {{ return publicValue(){extra}; }}\n")
        proc, *output = _run_compile(
            frontend, request, app.parent, app.name, tmp_path / label, tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, output

    private.write_text(original)
    build("First", "seed")
    log, actual = build("Second", "consumer")
    assert "prebuilt-stdlib=2" in log and "prebuilt-package=2" in log, log
    assert actual == build("Second", "clean-consumer", "fresh")[1]
    assert test_modular_headers._compile_and_run(tmp_path / "consumer") == 3

    # An intervening private edit to the app keeps its package visibility proof.
    log, _ = build("Second", "local", extra=" + 1")
    assert test_modular_headers._parse_modular(log) == (1, 4, 0), log
    changed = original.replace("offset = 2", "offset = 5")
    private.write_text(changed)
    log, edited = build("Second", "edit", extra=" + 1")
    assert test_modular_headers._parse_modular(log) == (2, 3, 1), log
    assert "m2-package-interfaces=1" in log, log
    assert edited == build("Second", "clean-edit", "fresh-edit", extra=" + 1")[1]
    log, refreshed = build("Third", "refreshed")
    assert "prebuilt-stdlib=2" in log and "prebuilt-package=2" in log, log
    assert refreshed == build("Third", "clean-refreshed", "fresh-refreshed")[1]
    assert test_modular_headers._compile_and_run(tmp_path / "refreshed") == 6

    # The signature stays fixed, but sizeof needs live name resolution.
    private.write_text(changed.replace("return offset", "return (int)sizeof(int) + offset"))
    log, body = build("Third", "body")
    assert test_modular_headers._parse_modular(log) == (1, 4, 2), log
    assert body == build("Third", "clean-body", "fresh-body")[1]
    log, fallback = build("Fourth", "fallback")
    assert "prebuilt-package-interfaces=2" in log and "prebuilt-package=" not in log, log
    assert fallback == build("Fourth", "clean-fallback", "fresh-fallback")[1]


def test_incremental_package_syntax_requires_an_intact_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entry, package = _export_project(tmp_path)
    entry.write_text("import widgets.GUI;\nint main() { return publicValue(); }\n")
    private = package / "src/Internal.btrc"
    private.write_text("int hiddenValue(int value = 42) { return value; }\n")
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "out"), profile=True)

    def build(cache):
        result = Compiler(cache=cache).compile(entry.read_text(), str(entry), options)
        assert result.successful, (result.failure, result.diagnostics)
        return result.c_source, result.c_units, result.c_headers, result.native_plan

    shared = RecordingCache()
    build(shared)
    damaged = RecordingCache(shared.records)
    for key, row in shared.records.items():
        if row[0] == PrebuiltStdlib.PACKAGE_KIND:
            damaged.records[key] = [row[0], "damaged"]
    private.write_text("int hiddenValue(int value = 43) { return value; }\n")
    expected = build(RecordingCache())
    parsed = []
    original = ModularCompiler._parse_single_group

    def observe(group, source, scan, filename):
        parsed.extend(Path(path).name.lower() for path in scan.files_by_group[group])
        return original(group, source, scan, filename)

    monkeypatch.setattr(ModularCompiler, "_parse_single_group", staticmethod(observe))
    assert build(shared) == expected
    assert parsed == ["internal.btrc"]
    parsed.clear()
    assert build(damaged) == expected
    assert parsed == ["internal.btrc", "gui.btrc"]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_another_cold_app_reuses_only_ordinary_stdlib_groups(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _write_app(tmp_path / "first", "int")
    second = _write_app(tmp_path / "second", "double")

    def build(entry: Path, name: str, cache: str):
        # btrc-build assigns different output and ordinary cache directories
        # to independent apps. Only the module root is shared.
        monkeypatch.setenv("BTRC_MODULE_CACHE_DIR", str(tmp_path / cache))
        local = entry.parent / "build" / "btrc-cache"
        out = tmp_path / name
        plan = out / "plan.json"
        proc, units, headers, primary = _run_compile(
            frontend,
            request,
            entry.parent,
            entry.name,
            out,
            local,
            ["--no-stdlib", "--emit-link-plan", str(plan)],
        )
        assert proc.returncode == 0, proc.stderr
        assert (tmp_path / cache / "modules-v1").is_dir()
        assert not (local / "modules-v1").exists()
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
    # CallSite can use its sealed owner. RuntimeCounters supplies full
    # bodies for Checks, while Array and Iterable get a new demand for double.
    assert "prebuilt-stdlib=1" in log, log
    assert "prebuilt-stdlib-interfaces=3" in log, log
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
    assert "prebuilt-stdlib-interfaces=2" in profile
    if frontend == "python":
        assert providers == ["Provider"]
    assert not any("Provider_extra(" in unit for unit in result[1])

    # Mixed owns a template. Its ordinary class still follows demand, and
    # both importers must discard receipts checked against the old summary.
    # Mixed and Slot provide complete syntax. Stable supplies a checked body.
    extra = " + Provider.extra() - 2"
    stale = RecordingCache(shared.records)

    def check_lex(text, *args, **kwargs):
        assert "class Stable" not in text and "class Slot<" not in text and "class Cell<" not in text
        return Lexer(text, *args, **kwargs)

    with monkeypatch.context() as checks:
        checks.setattr(stage, "Lexer", check_lex)
        profile, fallback = build("Extended", shared, extra)
    assert "prebuilt-stdlib-miss=dependency" in profile
    assert "prebuilt-stdlib=1" in profile
    assert "prebuilt-stdlib-interfaces=2" in profile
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

    # The mixed owner stays live. Its unmodified callers have a complete
    # template mention inventory and their current effect proof still matches.
    mixed.write_text(mixed.read_text().replace("return 1;", "return 3;"))
    profile, changed = build("Changed", shared, extra)
    assert "prebuilt-stdlib=3" in profile
    assert "prebuilt-stdlib-interfaces=1" in profile  # Slot only, Mixed changed.
    assert "prebuilt-stdlib-miss" not in profile
    _, clean = build("Changed", RecordingCache(), extra)
    assert changed == clean

    # A template body is a public input even when no argument changed.
    # Recheck both callers and preserve the unrelated checked owner.
    mixed.write_text(mixed.read_text().replace("self.item = item;", "T stored = item; self.item = stored;"))
    profile, specialized = build("TemplateEdit", shared, extra)
    assert "prebuilt-stdlib=1" in profile and "prebuilt-stdlib-miss=dependency" in profile
    assert specialized == build("TemplateEdit", RecordingCache(), extra)[1]


def _counter_binding(directory: Path, manifest: str) -> None:
    (directory / "src").mkdir(parents=True)
    (directory / "Counter.h").write_text("static inline int counter(void) { return 1; }\n")
    (directory / "btrc.toml").write_text(
        manifest + '[[native.bindings]]\nmodule = "Peer"\nheader = "Counter.h"\n'
        'language = "c"\nstandard = "c11"\nsymbols = ["counter"]\n'
    )
    (directory / "src/Peer.btrc").write_text("int readCount() { return (int)counter(); }\n")


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
@pytest.mark.parametrize("binding", [False, True], ids=["extern", "header"])
def test_new_app_reuses_only_the_checked_caller_of_a_live_provider(frontend, binding, request, tmp_path):
    widgets = tmp_path / "widgets"
    manifest = 'manifest-version = 1\n[package]\nname = "widgets"\nexports = ["GUI"]\n'
    peer = widgets / "src/Peer.btrc"
    if binding:
        NativeBindingPackage.require_reader()
        _counter_binding(widgets, manifest)
    else:
        peer.parent.mkdir(parents=True)
        (widgets / "btrc.toml").write_text(manifest)
        peer.write_text("extern int readCount();\n")
    (widgets / "src/GUI.btrc").write_text(
        'import "./Peer.btrc";\nint publicValue() { return (int)readCount(); }\n'
    )

    def build(name, cache="shared"):
        app = tmp_path / name
        src = app / "src"
        src.mkdir(parents=True, exist_ok=True)
        (app / "btrc.toml").write_text(
            f'manifest-version = 1\n[package]\nname = "{name}"\n'
            '[dependencies]\nwidgets = { path = "../widgets" }\n'
        )
        (src / "Main.btrc").write_text("import widgets.GUI;\nint main() { return publicValue(); }\n")
        return _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / f"{name}-{cache}", tmp_path / cache,
            ["--no-stdlib"], jobs=2 if cache == "shared" else 1,
        )

    seed, *_ = build("editor")
    assert seed.returncode == 0, seed.stderr
    replay, *files = build("player")
    assert replay.returncode == 0, replay.stderr
    assert "prebuilt-package=1" in replay.stderr and "prebuilt-package-interfaces=1" in replay.stderr, replay.stderr
    clean, *expected = build("player", "fresh")
    assert clean.returncode == 0 and files == expected, clean.stderr

    if binding:
        peer.write_text("int readCount() { return (int)counter() + 3; }\n")
        replay, *edited = build("monitor")
        assert replay.returncode == 0 and "prebuilt-package=1" in replay.stderr, replay.stderr
        assert "prebuilt-package-interfaces=" not in replay.stderr, replay.stderr
        clean, *expected = build("monitor", "fresh-wrapper")
        assert clean.returncode == 0 and edited == expected and edited != files, clean.stderr
        (widgets / "Counter.h").write_text("static inline long counter(void) { return 2; }\n")
    else:
        peer.write_text("extern long readCount();\n")
    changed, *files = build("preview")
    assert changed.returncode == 0 and "prebuilt-package=" not in changed.stderr, changed.stderr
    clean, *expected = build("preview", "fresh-signature")
    assert clean.returncode == 0 and files == expected, clean.stderr

    # A formerly valid caller must diagnose a new required argument.
    peer.write_text(
        "int readCount(int step) { return (int)counter() + step; }\n" if binding else "extern long readCount(int step);\n"
    )
    broken, *_ = build("exporter")
    assert broken.returncode != 0 and "step" in broken.stderr, broken.stderr


def test_consumers_share_only_immutable_summary_facts():
    rows = [
        CallableSummary("unaffected"),
        CallableSummary("reader", "blocking_io", "blocking", "read()", ("read",), borrow_only=(0, 2)),
        CallableSummary("exit", diverges=True),
    ]
    provider = ModularImportedEffects()
    provider.add(rows)
    restored = ModularImportedEffects()
    restored.add(SummaryFile.read(SummaryFile.write(rows)))
    assert provider == restored
    first, second = ModularImportedEffects(), ModularImportedEffects()
    first.merge(provider)
    second.merge(provider)
    assert first.borrow["reader"] is second.borrow["reader"]
    assert first.realtime["reader"] is second.realtime["reader"]
    first.blocking.clear()
    first.realtime.clear()
    first.diverges.clear()
    first.borrow.clear()
    assert second == provider == restored
    assert second.blocking == {"reader": "blocking_io"}
    assert second.realtime == {"reader": ("blocking", "read()", ("read",))}
    assert second.diverges == {"exit"} and second.borrow == {"reader": frozenset({0, 2})}


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_unrelated_native_import_does_not_disable_prebuilt_groups(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    NativeBindingPackage.require_reader()
    widgets = tmp_path / "widgets"
    (widgets / "src").mkdir(parents=True)
    (widgets / "btrc.toml").write_text('manifest-version = 1\n[package]\nname = "widgets"\nexports = ["GUI"]\n')
    (widgets / "src/GUI.btrc").write_text(
        "import Library.Core.Math.Float;\nint packageValue() { return (int)Float.fromHalf(15360); }\n"
    )
    _counter_binding(
        tmp_path,
        'manifest-version = 1\n[package]\nname = "TestCounter"\n'
        '[dependencies]\nwidgets = { path = "widgets" }\n',
    )
    root = tmp_path / "src"
    for entry in ("Seed.btrc", "Use.btrc", "Private.btrc", "Changed.btrc"):
        (root / entry).write_text(
            'import "./Peer.btrc";\n'
            "import Library.Core.Math.Float;\n"
            "import widgets.GUI;\n"
            "int main() { return readCount() - (int)Float.fromHalf(15360) + packageValue(); }\n"
        )

    def build(name: str, entry: str, cache: str):
        proc, units, headers, primary = _run_compile(
            frontend, request, root, entry, tmp_path / name, tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    build("first", "Seed.btrc", "shared")
    log, reused = build("second", "Use.btrc", "shared")
    assert "prebuilt-stdlib=2" in log and "prebuilt-package=1" in log, log
    # Widgets supplies a checked owner. Peer supplies its resolved source
    # alongside a fresh header projection.
    assert "prebuilt-package-interfaces=1" in log, log
    _, clean = build("clean", "Use.btrc", "fresh")
    assert reused == clean
    (root / "Peer.btrc").write_text("int readCount() { return (int)counter() + 4; }\n")
    log, private = build("private", "Private.btrc", "shared")
    assert "prebuilt-package=1" in log and "prebuilt-package-interfaces=" not in log, log
    assert private != reused and private == build("clean-private", "Private.btrc", "fresh-private")[1]
    (tmp_path / "Counter.h").write_text("static inline long counter(void) { return 2; }\n")
    log, changed = build("changed", "Changed.btrc", "shared")
    assert "prebuilt-package-interfaces=1" in log and "prebuilt-package=" not in log, log
    assert changed == build("clean-changed", "Changed.btrc", "fresh-changed")[1]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_native_package_wrapper_rechecks_policy_and_preserves_body_reads(frontend, request, tmp_path):
    NativeBindingPackage.require_reader()
    provider = tmp_path / "provider"
    _counter_binding(provider, 'manifest-version = 1\n[package]\nname = "provider"\nexports = ["Peer"]\n')
    root = tmp_path / "src"
    root.mkdir()
    (tmp_path / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "TestCounter"\n[dependencies]\nprovider = { path = "provider" }\n'
    )

    def build(label, app, value, *, clean=False):
        (root / app).write_text(
            "import provider.Peer;\n"
            f"@nothrow int checked() {{ return {value}; }}\n"
            "int main() { return readCount() + checked(); }\n"
        )
        cache = tmp_path / ("fresh-" + label if clean else "shared")
        proc, *files = _run_compile(
            frontend, request, root, app, tmp_path / label, cache, ["--no-stdlib"], jobs=1 if clean else 2
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, files

    build("seed-provider", "Seed.btrc", 0)
    log, reused = build("reused-provider", "Use.btrc", 1)
    assert "prebuilt-package-interfaces=1" in log and "prebuilt-package=" not in log, log
    assert reused == build("clean-reuse", "Use.btrc", 1, clean=True)[1]
    log, edit = build("rechecked", "Use.btrc", 2)
    assert "m2-binding-interfaces=1" in log and "m2-scoped-lower" in log, log
    assert edit == build("clean-recheck", "Use.btrc", 2, clean=True)[1]
    manifest = provider / "btrc.toml"
    manifest.write_text(manifest.read_text() + 'realtime-safe = ["counter"]\n')
    log, policy = build("policy", "Use.btrc", 3)
    assert "m2-binding-interfaces=" not in log and "prebuilt-package-interfaces=" not in log, log
    assert policy == build("clean-policy", "Use.btrc", 3, clean=True)[1]


def test_sdk_caller_keeps_generated_bindings_and_header_inputs_exact(compiler, request, tmp_path, monkeypatch):
    NativeBindingPackage.require_reader()
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Counter", "Offset", "Reader"])
    manifest = library / "btrc.toml"
    manifest.write_text(
        manifest.read_text()
        + '[[native.bindings]]\nmodule = "Counter"\nheader = "Counter.h"\n'
        'language = "c"\nstandard = "c11"\nsymbols = ["deviceCount"]\n'
    )
    (library / "Counter.h").write_text('#include "CounterApi.h"\n')
    api = library / "CounterApi.h"
    api.write_text("int deviceCount(void);\n")
    (library / "Counter.btrc").write_text("int readDevice() { return (int)deviceCount(); }\n")
    offset = library / "Offset.btrc"
    offset.write_text("int offset() { return 4; }\n")
    (library / "Reader.btrc").write_text(
        "import Library.Counter;\nimport Library.Offset;\nint total() { return readDevice() + offset(); }\n"
    )
    app = "import Library.Reader;\nint main() { return total(); }\n"
    build("Editor", app)
    # Only the ordinary sibling changed. The binding owner stays live and
    # the caller rechecks both the header receipt and current effect summary.
    offset.write_text("int offset() { return 5; }\n")
    profile, replayed = build("Player", app, jobs=4)
    assert "prebuilt-stdlib=1" in profile and "prebuilt-stdlib-miss" not in profile, profile
    assert "prebuilt-stdlib-interfaces=1" in profile, profile
    assert replayed == build("Player", app, fresh=True)[1]
    profile, _ = build("Warm", app)
    assert "prebuilt-stdlib=2" in profile, profile
    assert "prebuilt-stdlib-interfaces=1" in profile, profile

    # No function name, language source or reader argument changed.
    # The selected binding's policy still invalidates its sole consumer.
    manifest.write_text(manifest.read_text() + 'realtime-safe = ["deviceCount"]\n')
    profile, policy = build("Policy", app)
    assert "prebuilt-stdlib=1" in profile, profile
    assert "prebuilt-stdlib-interfaces=" not in profile, profile
    assert policy == build("Policy", app, fresh=True)[1]

    # A declaration in an included header changes without modifying the
    # projected module. A private edit cannot hide this new native input.
    api.write_text("long deviceCount(void);\n")
    offset.write_text("int offset() { return 6; }\n")
    profile, changed = build("Header", app)
    assert "prebuilt-stdlib=" not in profile, profile
    assert "prebuilt-stdlib-interfaces=" not in profile, profile
    assert changed == build("Header", app, fresh=True)[1]

    # The updated projection can restore the original wrapper on another
    # cold root. Native declarations must still come from the current header.
    shifted = "// new entry point\n\n" + app
    profile, warm = build("Shifted", shifted)
    assert "prebuilt-stdlib-interfaces=1" in profile, profile
    assert warm == build("Shifted", shifted, fresh=True)[1]
    (library / "Counter.btrc").write_text("int readDevice() { return (int)deviceCount() + 1; }\n")
    profile, edited = build("Wrapper", app)
    # Counter stays live. Both ordinary owners survive its private edit.
    assert "prebuilt-stdlib=2" in profile and "prebuilt-stdlib-miss" not in profile, profile
    assert "prebuilt-stdlib-interfaces=" not in profile, profile
    assert edited != changed and edited == build("Wrapper", app, fresh=True)[1]

    # The same locator can find the old reader after a public edit, but its
    # proof must fail before that reader supplies a unit to the new app.
    (library / "Counter.btrc").write_text("int readDevice(int bias = 2) { return (int)deviceCount() + bias; }\n")
    profile, signature = build("Signature", app)
    assert "prebuilt-stdlib=1" in profile, profile
    assert signature != edited and signature == build("Signature", app, fresh=True)[1]


def test_native_wrapper_syntax_depends_only_on_the_selected_module(compiler, request, tmp_path, monkeypatch):
    NativeBindingPackage.require_reader()
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["East", "West"])
    manifest = library / "btrc.toml"
    bindings = []
    for side in ("East", "West"):
        bindings.append(
            f'[[native.bindings]]\nmodule = "{side}"\nheader = "{side}.h"\n'
            f'language = "c"\nstandard = "c11"\nsymbols = ["count{side}"]\n'
        )
        (library / f"{side}.h").write_text(f'#include "{side}Api.h"\n')
        (library / f"{side}Api.h").write_text(f"int count{side}(void);\n")
        (library / f"{side}.btrc").write_text(f"int read{side}() {{ return (int)count{side}(); }}\n")
    manifest.write_text(manifest.read_text() + "".join(bindings))
    app = "import Library.East;\nimport Library.West;\nint main() { return readEast() + readWest(); }\n"
    build("First", app)
    profile, same = build("Second", app)
    assert "prebuilt-stdlib-interfaces=2" in profile and "prebuilt-stdlib=" not in profile, profile
    assert same == build("Second", app, fresh=True)[1]
    (library / "WestApi.h").write_text("long countWest(void);\n")
    profile, changed = build("Another", app, jobs=2)
    assert "prebuilt-stdlib-interfaces=1" in profile and "prebuilt-stdlib=" not in profile, profile
    assert changed == build("Another", app, fresh=True)[1]
    east = "import Library.East;\nint main() { return readEast(); }\n"
    profile, single = build("Standalone", east)
    assert "prebuilt-stdlib-interfaces=1" in profile and "prebuilt-stdlib=" not in profile, profile
    assert single == build("Standalone", east, fresh=True)[1]
    checked = (
        "import Library.East;\n@nothrow int checked() { return 3; }\n"
        "int main() { return readEast() + checked(); }\n"
    )
    build("Checked", checked)
    edit = checked.replace("return 3", "return 4")
    profile, changed = build("Checked", edit)
    assert "m2-binding-interfaces=1" in profile and "m2-stdlib-interfaces=1" in profile, profile
    assert changed == build("Checked", edit, fresh=True)[1]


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

    key = ModularCompiler.group_analysis_key
    hashed = set()

    def check_once(context, group, *args, **kwargs):
        path = Path(group).name
        if path in {"BitPattern.btrc", "Float.btrc"}:
            assert path not in hashed, f"computed {path} twice during one build"
            hashed.add(path)
        return key(context, group, *args, **kwargs)

    with monkeypatch.context() as checks:
        checks.setattr(ModularCompiler, "group_analysis_key", staticmethod(check_once))
        build(first, cache)
        assert hashed == {"BitPattern.btrc", "Float.btrc"}
    hashed.clear()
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
        checks.setattr(ModularCompiler, "group_analysis_key", staticmethod(check_once))
        reused = build(second, RecordingCache(cache.records))
        assert not hashed
        assert "prebuilt-stdlib=2" in reused.profile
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


def _prebuilt_project(compiler, request, tmp_path, monkeypatch, exports, *, children=(), target=None, app_root=None):
    library = tmp_path / "src" / "stdlib"
    library.mkdir(parents=True)
    if compiler != "python":
        compiler_environment(library)
        monkeypatch.setattr(test_modular_headers, "ROOT", tmp_path)
    (library / "btrc.toml").write_text(
        f'manifest-version = 1\n[package]\nname = "btrc_stdlib_runtime"\nexports = {json.dumps(exports)}\n'
        + (f"children = {json.dumps(children)}\n" if children else "")
    )
    shared = RecordingCache()

    def build(app, source, *, fresh=False, jobs=1, debug=False):
        entry = (app_root or tmp_path) / f"{app}.btrc"
        entry.write_text(source)
        if compiler == "python":
            options = CompilerOptions(
                include_stdlib=False,
                module_units=True,
                module_jobs=jobs,
                debug=debug,
                units_prefix=str(tmp_path / (app if debug else "app")),
                generated_c_path=str(tmp_path / app / "program.c") if debug else None,
                profile=True,
                target=target,
            )
            pipeline = CompilationPipeline(frontend=stage.FrontendStage(StdlibRepository(directory=str(library))))
            result = Compiler(pipeline, RecordingCache() if fresh else shared).compile(
                entry.read_text(), str(entry), options
            )
            assert result.successful, (result.failure, result.diagnostics)
            return "\n".join(result.profile), (result.c_unit_names, result.c_units, result.c_headers, result.c_source)
        store = f"fresh-{app}" if fresh else "shared"
        flags = ["--no-stdlib"]
        if debug:
            flags.append("--debug")
        if target:
            flags.extend(["--target", target])
        proc, units, headers, primary = _run_compile(
            compiler, request, entry.parent, entry.name, tmp_path / (app if debug else f"{app}-{store}"),
            tmp_path / store, flags, jobs=jobs
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (tuple(units), tuple(units.values()), headers, primary)

    return library, build


def test_value_sdk_reuses_helpers_and_their_package_reader(compiler, request, tmp_path, monkeypatch):
    entry, widgets = _export_project(tmp_path)
    library, build = _prebuilt_project(
        compiler, request, tmp_path, monkeypatch, ["Curve"], app_root=entry.parent
    )
    curve = library / "Curve.btrc"
    original = """const int CURVE_UNIT = 3;
struct CurvePoint { int left; int right; };
CurvePoint samplePoint(int value) {
    CurvePoint point = {value, CURVE_UNIT};
    return point;
}
int firstPoint(CurvePoint point) { return point.left; }
"""
    curve.write_text(original)
    (widgets / "src" / "GUI.btrc").write_text(
        "import Library.Curve;\n"
        "int publicValue() { return samplePoint(5).right + CURVE_UNIT; }\n"
    )
    app = "import widgets.GUI;\nint main() { return publicValue(); }\n"
    build("Seed", app)
    log, reused = build("Player", app, jobs=2)
    assert "prebuilt-stdlib=1" in log and "prebuilt-package=1" in log, log
    assert "prebuilt-stdlib-interfaces=" not in log, log
    assert reused == build("Player", app, fresh=True)[1]

    # Only the helper's implementation changed. Its consumer still reads
    # the same factory signature, ordered record layout and scalar constant.
    curve.write_text(original.replace("return point.left;", "return point.right;"))
    log, implementation = build("Editor", app)
    assert "prebuilt-stdlib=" not in log and "prebuilt-package=1" in log, log
    assert implementation == build("Editor", app, fresh=True)[1]
    for label, change in (
        ("Value", original.replace("CURVE_UNIT = 3", "CURVE_UNIT = 7")),
        ("Layout", original.replace("int left; int right;", "int right; int left;")),
    ):
        curve.write_text(change)
        log, changed = build(label, app)
        assert "prebuilt-stdlib=" not in log and "prebuilt-package=" not in log, log
        assert changed != reused and changed == build(label, app, fresh=True)[1]

    curve.write_text(original)
    log, restored = build("Revert", app)
    assert "prebuilt-stdlib=1" in log and "prebuilt-package=1" in log, log
    assert restored == build("Revert", app, fresh=True)[1]


def test_sdk_value_helpers_keep_full_bodies_for_foreign_readers(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Scale"])
    (library / "Scale.btrc").write_text(
        "const int SCALE = 9;\nint readScale() { return SCALE; }\n"
    )
    app = "import Library.Scale;\nint main() { return readScale(); }\n"
    checked = (
        "import Library.Scale;\n@nothrow int checkedScale() { return readScale(); }\n"
        "int main() { return checkedScale(); }\n"
    )
    build("Seed", app)
    log, live = build("Checked", checked)
    assert "prebuilt-stdlib=" not in log, log
    assert live == build("Checked", checked, fresh=True)[1]
    log, shared = build("Ordinary", app)
    assert "prebuilt-stdlib=1" in log, log
    assert shared == build("Ordinary", app, fresh=True)[1]


def test_device_and_dsp_readers_require_live_helper_bodies():
    void = ast.TypeExpr(base="void")
    for options in ({"gpu": ast.GpuStage(kind="compute")}, {"dsp_mode": "elementwise"}):
        function = ast.FunctionDecl(name="process", return_type=void, **options)
        method = ast.MethodDecl(name="process", return_type=void, **options)
        assert ModularCompiler.declaration_needs_foreign_bodies(function)
        assert ModularCompiler.declaration_needs_foreign_bodies(ast.ClassDecl(name="Processor", members=[method]))
    assert ModularCompiler.declaration_needs_foreign_bodies(ast.ClassDecl(name="Processor", dsp_mode="graph"))
    realtime = ast.FunctionDecl(name="run", return_type=void, is_realtime=True)
    assert not ModularCompiler.declaration_needs_foreign_bodies(realtime)


@pytest.mark.parametrize("declaration", ["int amount = 3;", "const int amount = 2 + 1;", "struct Row { int v[2]; };"])
def test_sdk_value_helpers_with_unproven_data_stay_live(compiler, request, tmp_path, monkeypatch, declaration):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Scale"])
    (library / "Scale.btrc").write_text(declaration + "\nint readScale() { return 3; }\n")
    app = "import Library.Scale;\nint main() { return readScale(); }\n"
    build("Seed", app)
    log, restored = build("Client", app)
    assert "prebuilt-stdlib-interfaces=1" in log and "prebuilt-stdlib=" not in log, log
    assert restored == build("Client", app, fresh=True)[1]


def test_nested_sdk_layouts_and_package_readers_share_only_checked_records(compiler, request, tmp_path, monkeypatch):
    entry, widgets = _export_project(tmp_path)
    library, build = _prebuilt_project(
        compiler, request, tmp_path, monkeypatch, ["Point", "Box", "Reader"], app_root=entry.parent
    )
    point = library / "Point.btrc"
    original = "struct Point { int left; int right; };\n"
    point.write_text(original)
    (library / "Box.btrc").write_text("import Library.Point;\nstruct Box { Point item; };\n")
    (library / "Reader.btrc").write_text(
        "import Library.Box;\nint firstCoordinate(Box value) { return value.item.left; }\n"
    )
    reader = widgets / "src" / "GUI.btrc"
    reader.write_text(
        "import Library.Box;\nimport Library.Reader;\n"
        "int publicValue() { Box box = {{3, 7}}; return firstCoordinate(box) + box.item.left; }\n"
    )
    app = "import widgets.GUI;\nint main() { return publicValue(); }\n"
    build("Seed", app)
    client = "// independent entry\n" + app
    key = ModularCompiler.group_analysis_key

    def only_fresh_keys(context, group, *args, **kwargs):
        assert Path(group).stem not in {"Point", "Box", "Reader"}, "rehashed a sealed SDK inventory"
        return key(context, group, *args, **kwargs)

    with monkeypatch.context() as checks:
        if compiler == "python":
            checks.setattr(ModularCompiler, "group_analysis_key", staticmethod(only_fresh_keys))
        else:
            owners = [
                path.with_name("unit.c").read_text()
                for path in (tmp_path / "shared").glob("modules-v1/*/record.txt")
                if path.read_text().split("\n", 3)[-1] == PrebuiltStdlib.KIND
            ]
            assert len(owners) == 3
            assert all(text[128:].startswith("131:s2:") for text in owners)
        log, reused = build("Client", client, jobs=2)
    assert "prebuilt-stdlib=3" in log and "prebuilt-package=1" in log, log
    assert reused == build("Client", client, fresh=True)[1]

    # Identical field spellings do not imply an identical ABI. The new
    # order must flow through Box, the SDK reader and the ordinary package.
    point.write_text("struct Point { int right; int left; };\n")
    log, changed = build("Changed", app)
    assert "prebuilt-stdlib=" not in log and "prebuilt-package=" not in log, log
    assert changed[2] != reused[2]
    assert changed == build("Changed", app, fresh=True)[1]
    point.write_text(original)
    log, reverted = build("Reverted", app)
    assert "prebuilt-stdlib=3" in log and "prebuilt-package=1" in log, log
    assert reverted == build("Reverted", app, fresh=True)[1]


def test_sdk_layout_hashes_distinguish_sibling_record_edits(request, tmp_path, monkeypatch):
    library, build = _prebuilt_project("python", request, tmp_path, monkeypatch, ["Dimensions"])
    source = library / "Dimensions.btrc"
    app = "import Library.Dimensions;\nint main() { Dimensions bounds = {2, 3}; return bounds.width; }\n"
    bind = ModularCompiler._record_uses
    captured = {}

    def observe(record, *args, **kwargs):
        bind(record, *args, **kwargs)
        captured[Path(record.group).stem.lower()] = record

    monkeypatch.setattr(ModularCompiler, "_record_uses", staticmethod(observe))

    def snapshot(fields):
        source.write_text("struct Dimensions { int width; int height; };\n" + f"struct Padding {{ {fields} }};\n")
        build("Client", app, fresh=True)
        assert "Dimensions" in captured["client"].used_entries
        assert "Padding" not in captured["client"].used_entries
        return captured["dimensions"]

    before = snapshot("int start; int end;")
    after = snapshot("int end; int start;")
    assert ModularAnalysisInputs.changed_entries(before, after) == {"Padding"}


def test_sdk_array_layout_stays_on_live_analysis(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Window"])
    (library / "Window.btrc").write_text("struct Window { int values[2]; };\n")
    app = "import Library.Window;\nint main() { return 0; }\n"
    build("Seed", app)
    log, restored = build("Client", app)
    assert "prebuilt-stdlib-interfaces=1" in log and "prebuilt-stdlib=" not in log, log
    assert restored == build("Client", app, fresh=True)[1]


def test_parallel_inputs_share_complete_alias_and_variant_syntax(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Readings"])
    module = library / "Readings.btrc"
    declarations = (
        "typedef int SampleValue;\n"
        "typedef SampleValue ReadingValue;\n"
        "enum class Reading { Value(ReadingValue amount), Empty }\n"
    )
    module.write_text(declarations)
    app = (
        "import Library.Readings;\n"
        "int main() { Reading value = Reading.Value((ReadingValue)42); return (int)value.data.Value.amount; }\n"
    )
    build("First", app)
    other = "// café\n" + app
    profile, reused = build("Second", other, jobs=2)
    if hasattr(os, "fork") and (compiler != "python" or not ForkedModuleUnitWorkers.other_threads_running()):
        assert "modular-input-workers=2" in profile, profile
    assert "prebuilt-stdlib-interfaces=1" in profile and "prebuilt-stdlib=" not in profile, profile
    assert reused == build("Second", other, fresh=True)[1]

    module.write_text(declarations.replace("typedef int", "typedef long long"))
    profile, changed = build("Third", app, jobs=2)
    assert "prebuilt-stdlib-interfaces=" not in profile, profile
    assert changed != reused and changed == build("Third", app, fresh=True)[1]
    module.write_text(declarations)
    profile, reverted = build("Fourth", other)
    assert "prebuilt-stdlib-interfaces=1" in profile, profile
    assert reverted == build("Fourth", other, fresh=True)[1]


def test_broad_edit_reuses_the_scoped_input_scan(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Leaf"])
    leaf = library / "Leaf.btrc"
    leaf.write_text("int leaf() { return 1; }\n")
    app = "import Library.Leaf;\nint main() { return leaf(); }\n"
    build("Main", app)

    # Changing every group selects whole-program analysis after the
    # incremental lookup has already hashed the resolved inputs.
    leaf.write_text("// naïve\nint leaf() { return 2; }\n")
    edited = app.replace("return leaf()", "return leaf() + 1")
    scanned = []
    initialize = ModularGroupScan.__init__

    def observe(self, source, *args, **kwargs):
        initialize(self, source, *args, **kwargs)
        expected, _ = ModuleUnitCompiler._group_sources(source, self.groups)
        assert self.source_digests == expected
        scanned.append(self)

    with monkeypatch.context() as patches:
        patches.setattr(ModularGroupScan, "__init__", observe)
        profile, updated = build("Main", edited, jobs=2)
    if compiler == "python":
        assert len(scanned) == 1
    elif hasattr(os, "fork"):
        assert profile.count("modular-input-workers=2") == 1, profile
    assert updated == build("Main", edited, fresh=True)[1]


def test_effect_edits_reuse_sdk_syntax_without_reusing_another_apps_instances(
    compiler, request, tmp_path, monkeypatch
):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Scale", "Sample"])
    scale = library / "Scale.btrc"
    scale.write_text("class Scale { class int amount() { return 4; } }\n")
    (library / "Sample.btrc").write_text(
        "class Sample<T> { public T value; public Sample(T value) { self.value = value; } }\n"
    )

    def app(scalar, increment):
        return (
            "import Library.Scale;\nimport Library.Sample;\n"
            f"@nothrow int checked() {{ return Scale.amount() + {increment}; }}\n"
            f"int main() {{ var sample = new Sample<{scalar}>(({scalar})checked()); return (int)sample.value; }}\n"
        )

    build("First", app("int", 1))
    log, second = build("Second", app("double", 2))
    assert "prebuilt-stdlib-interfaces=2" in log and "prebuilt-stdlib=" not in log, log
    assert second == build("Second", app("double", 2), fresh=True)[1]
    log, edited = build("Second", app("double", 3))
    assert "m2-stdlib-interfaces=2" in log and "m2-scoped-lower" in log, log
    assert edited != second and edited == build("Second", app("double", 3), fresh=True)[1]

    # The application that has no effect reader should still get the
    # checked owner even after a body reader imported the same module.
    plain = "import Library.Scale;\nint main() { return Scale.amount(); }\n"
    log, sealed = build("Plain", plain)
    assert "prebuilt-stdlib=1" in log, log
    assert sealed == build("Plain", plain, fresh=True)[1]
    scale.write_text("class Scale { class int amount() { return 9; } }\n")
    log, changed = build("Third", app("int", 2))
    assert "prebuilt-stdlib-interfaces=1" in log, log
    assert changed == build("Third", app("int", 2), fresh=True)[1]


def test_effect_reader_reuses_private_transitive_imports(compiler, request, tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    leaf = root / "Leaf.btrc"
    leaf.write_text("int baseValue() { return 4; }\n")
    (root / "Bridge.btrc").write_text('import "./Leaf.btrc";\nint value() { return baseValue(); }\n')

    def build(label, offset, *, clean=False):
        (root / "Main.btrc").write_text(
            'import "./Bridge.btrc";\n'
            f"@nothrow int readValue() {{ return value() + {offset}; }}\n"
            "int main() { return readValue(); }\n"
        )
        cache = tmp_path / ("fresh-" + label if clean else "shared")
        proc, *files = _run_compile(
            compiler, request, root, "Main.btrc", tmp_path / label, cache, ["--no-stdlib"], jobs=1 if clean else 2
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, files

    build("cold", 0)
    log, edited = build("caller", 1)
    assert "m2-local-interfaces=2" in log and "m2-scoped-lower" in log, log
    assert edited == build("clean-caller", 1, clean=True)[1]
    leaf.write_text("int baseValue() { return 9; }\n")
    _, changed = build("leaf", 1)
    assert changed != edited and changed == build("clean-leaf", 1, clean=True)[1]
    log, again = build("next-caller", 2)
    assert "m2-local-interfaces=2" in log, log
    assert again == build("clean-next", 2, clean=True)[1]


@pytest.mark.parametrize("private", [False, True])
def test_effect_reader_repairs_damaged_syntax_only_after_success(tmp_path, monkeypatch, private):
    library = tmp_path / "stdlib"
    library.mkdir()
    (library / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "btrc_stdlib_runtime"\nexports = ["Scale"]\n'
    )
    module = tmp_path if private else library
    module.joinpath("Scale.btrc").write_text("class Scale { class int amount() { return 1; } }\n")
    directive = 'import "./Scale.btrc";' if private else "import Library.Scale;"
    kind = PrebuiltStdlib.PACKAGE_KIND if private else PrebuiltStdlib.INTERFACE_KIND
    phase = "m2-local-interfaces=1" if private else "m2-stdlib-interfaces=1"
    entry = tmp_path / "Main.btrc"
    options = CompilerOptions(
        include_stdlib=False, module_units=True, units_prefix=str(tmp_path / "program"), profile=True
    )
    shared = RecordingCache()

    def build(value):
        entry.write_text(
            f"{directive}\n"
            f"@nothrow int checked() {{ return Scale.amount() + {value}; }}\n"
            "int main() { return checked(); }\n"
        )
        pipeline = CompilationPipeline(frontend=stage.FrontendStage(StdlibRepository(directory=str(library))))
        return Compiler(pipeline, shared).compile(entry.read_text(), str(entry), options)

    assert build(1).successful
    key = next(k for k, row in shared.records.items() if row[0] == kind)
    shared.records[key] = [kind, "damaged"]
    parsed = []
    original = ModularCompiler._parse_single_group

    def observe(group, source, scan, filename):
        parsed.extend(Path(path).name.lower() for path in scan.files_by_group[group])
        return original(group, source, scan, filename)

    monkeypatch.setattr(ModularCompiler, "_parse_single_group", staticmethod(observe))
    assert not build("unknownName").successful
    assert shared.records[key][1] == "damaged"
    parsed.clear()
    repaired = build(2)
    assert repaired.successful and "scale.btrc" in parsed
    assert shared.records[key][1] != "damaged"
    parsed.clear()
    reused = build(3)
    assert reused.successful and phase in reused.profile
    assert parsed == ["main.btrc"]


def test_closed_stdlib_imports_verify_without_transitive_rows(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Value", "Reader", "Relay"])
    value = library / "Value.btrc"
    value.write_text("class Value { class int count() { return 1; } }\n")
    (library / "Reader.btrc").write_text(
        "import Library.Value;\nclass Reader { class int read() { return Value.count(); } }\n"
    )
    (library / "Relay.btrc").write_text(
        "import Library.Reader;\nclass Relay { class int read() { return Reader.read(); } }\n"
    )
    app = "import Library.Relay;\nint main() { return Relay.read(); }\n"
    build("Seed", app)
    verify = PrebuiltStdlib.verify
    verified = []

    def observe(self, analyzed, prepared):
        accepted = verify(self, analyzed, prepared)
        assert self.scan.reached.resolved_count == 0
        verified.append(accepted)
        return accepted

    with monkeypatch.context() as patches:
        patches.setattr(PrebuiltStdlib, "verify", observe)
        profile, reused = build("ReaderApp", app)
        if compiler == "python":
            assert verified == [True]
    assert "prebuilt-stdlib=3" in profile, profile
    assert reused == build("ReaderApp", app, fresh=True)[1]
    # The provider has not published this revision yet. The next process
    # checks it live and reuses only the callers with matching proofs.
    value.write_text("class Value { class int count() { return 2; } }\n")
    profile, edited = build("Player", app, jobs=4)
    assert "prebuilt-stdlib=2" in profile and "prebuilt-stdlib-miss" not in profile, profile
    assert edited != reused and edited == build("Player", app, fresh=True)[1]
    profile, published = build("PlayerAgain", app)
    assert "prebuilt-stdlib=3" in profile, profile
    assert published == build("PlayerAgain", app, fresh=True)[1]

    # A default changes the caller's proof even at the same path. The
    # previous callers must not become valid by following their locators.
    value.write_text("class Value { class int count(int fallback = 2) { return fallback; } }\n")
    profile, changed = build("Other", app)
    assert "prebuilt-stdlib=" not in profile, profile
    assert changed != reused and changed == build("Other", app, fresh=True)[1]
    value.write_text("class Value { class int count() { return 1; } }\n")
    profile, reverted = build("Reverted", app)
    assert "prebuilt-stdlib=3" in profile, profile
    assert reverted == build("Reverted", app, fresh=True)[1]

    # A newly mixed provider needs live specialization and reachability.
    # The old closed callers did not retain a template mention inventory.
    value.write_text(
        "class Cell<T> { public T item; public Cell(T value) { self.item = value; } }\n" + value.read_text()
    )
    profile, mixed = build("Mixed", app)
    assert "prebuilt-stdlib=" not in profile, profile
    assert mixed == build("Mixed", app, fresh=True)[1]


@pytest.mark.parametrize("direct", [False, True])
def test_package_callers_follow_a_checked_sdk_receipt_across_apps(compiler, request, tmp_path, monkeypatch, direct):
    entry, widgets = _export_project(tmp_path)
    library, build = _prebuilt_project(
        compiler, request, tmp_path, monkeypatch, ["Value", "Reader"], app_root=entry.parent
    )
    value = library / "Value.btrc"
    original = "class Value { class int count(int level = 2) { return level; } }\n"
    value.write_text(original)
    (library / "Reader.btrc").write_text(
        "import Library.Value;\nclass Reader { class int read() { return Value.count(); } }\n"
    )
    provider, call = ("Value", "Value.count()") if direct else ("Reader", "Reader.read()")
    (widgets / "src/Internal.btrc").write_text(f"import Library.{provider};\nint hiddenValue() {{ return {call}; }}\n")
    app = "import widgets.GUI;\nint main() { return publicValue(); }\n"
    build("Editor", app)

    # Neither package source changed. An independent SDK build must not
    # displace the last supplier receipt used by a checked package.
    body = original.replace("return level;", "return level + 1;")
    value.write_text(body)
    if direct:
        build("SdkOnly", "import Library.Value;\nint main() { return Value.count(); }\n")
    profile, player = build("Player", app, jobs=4)
    assert "prebuilt-stdlib=1" in profile and "prebuilt-package=2" in profile, profile
    assert "prebuilt-stdlib-miss" not in profile and "prebuilt-package-interfaces=" not in profile, profile
    assert player == build("Player", app, fresh=True)[1]
    profile, published = build("Tool", app)
    assert f"prebuilt-stdlib={1 if direct else 2}" in profile and "prebuilt-package=2" in profile, profile
    assert published == build("Tool", app, fresh=True)[1]

    # Replacing the omitted argument must invalidate the complete chain.
    value.write_text(body.replace("level = 2", "level = 7"))
    profile, changed = build("Export", app)
    assert "prebuilt-stdlib=" not in profile and "prebuilt-package=" not in profile, profile
    assert changed == build("Export", app, fresh=True)[1]
    reader_name = "int hiddenValue(" if direct else "int Reader_read("
    reader = next(unit for unit in player[1] if reader_name in unit)
    assert reader not in changed[1]


def test_mixed_sdk_diamond_preserves_live_template_provenance(compiler, request, tmp_path, monkeypatch):
    entry, widgets = _export_project(tmp_path)
    checked = {"Left", "Right", "Mixer"}
    library, build = _prebuilt_project(
        compiler, request, tmp_path, monkeypatch, ["Slot", "Source", "Bridge", *sorted(checked)], app_root=entry.parent
    )
    slot = library / "Slot.btrc"
    slot.write_text("class Slot<T> { public T item; public Slot(T v) { self.item = v; } }\n")
    source = library / "Source.btrc"
    source.write_text(
        "import Library.Slot;\n"
        "class Cell<T> { public T item; public Cell(T v) { self.item = v; } }\n"
        "class Source { class int level() { return 4; } }\n"
    )
    (library / "Bridge.btrc").write_text(
        "import Library.Source;\n"
        "class Holder<T> { public T value; public Holder(T v) { self.value = v; } }\n"
        "class Bridge { class int readLevel() { return Source.level(); } }\n"
    )
    for side in ("Left", "Right"):
        (library / f"{side}.btrc").write_text(
            f"import Library.Bridge;\nclass {side} {{ class int read() {{ return Bridge.readLevel(); }} }}\n"
        )
    (library / "Mixer.btrc").write_text(
        "import Library.Left;\nimport Library.Right;\n"
        "class Mixer { class int total() { return Left.read() + Right.read(); } }\n"
    )
    (widgets / "src/Internal.btrc").write_text("import Library.Mixer;\nint hiddenValue() { return Mixer.total(); }\n")
    app = "import widgets.GUI;\nint main() { return publicValue(); }\n"
    build("Editor", app)
    source.write_text(source.read_text().replace("return 4;", "return 6;"))

    select = PrebuiltStdlib.select
    observed = []

    def observe(self, declarations, prepared):
        select(self, declarations, prepared)
        # The joins use only the direct imports. Keep all three template
        # owners live, including the shared ancestor above both branches.
        assert self.scan.reached.resolved_count == 0
        observed.append({Path(group).stem for group in self.records if group in self.stdlib})

    with monkeypatch.context() as patches:
        patches.setattr(PrebuiltStdlib, "select", observe)
        profile, saved = build("Player", app, jobs=4)
    if compiler == "python":
        assert observed == [checked]
    assert "prebuilt-stdlib=3" in profile and "prebuilt-package=2" in profile, profile
    assert "prebuilt-stdlib-miss" not in profile, profile
    assert saved == build("Player", app, fresh=True)[1]

    # A generic implementation above the ordinary callers changed. Each
    # branch must reject its prior proof, including the package after the join.
    slot.write_text(slot.read_text().replace("self.item = v;", "T itemCopy = v; self.item = itemCopy;"))
    profile, changed = build("Export", app)
    assert "prebuilt-stdlib-miss=dependency" in profile, profile
    assert "prebuilt-stdlib=" not in profile and "prebuilt-package=" not in profile, profile
    assert changed == build("Export", app, fresh=True)[1]


def test_direct_sdk_package_receipt_checks_ordered_layout(compiler, request, tmp_path, monkeypatch):
    entry, widgets = _export_project(tmp_path)
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Point"], app_root=entry.parent)
    point = library / "Point.btrc"
    point.write_text("struct Point { int left; int right; };\n")
    (widgets / "src/GUI.btrc").write_text(
        "import Library.Point;\nint publicValue() { Point point = {3, 7}; return point.left; }\n"
    )
    app = "import widgets.GUI;\nint main() { return publicValue(); }\n"
    build("Editor", app)
    point.write_text("// body-neutral edit\n" + point.read_text())
    profile, warm = build("Player", app)
    assert "prebuilt-package=1" in profile and "prebuilt-stdlib=" not in profile, profile
    assert warm == build("Player", app, fresh=True)[1]
    point.write_text("struct Point { int right; int left; };\n")
    profile, changed = build("Reordered", app)
    assert "prebuilt-package=" not in profile, profile
    assert changed == build("Reordered", app, fresh=True)[1]


def test_debug_client_reuses_release_syntax_with_its_own_line_directives(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Mixed"])
    (library / "Mixed.btrc").write_text(
        "class Cell<T> { public T item; public Cell(T value) { self.item = value; } }\n"
        "class Provider { class int first() { return 1; } class int second() { return 2; } }\n"
    )
    imports = "import Library.Mixed;\n"
    build("Seed", imports + "int main() { return Provider.first(); }\n")
    source = imports + "int main() { var cell = new Cell<int>(Provider.second()); return cell.item; }\n"
    profile, reused = build("Player", source, debug=True, jobs=2)
    assert "prebuilt-stdlib-interfaces=1" in profile and "prebuilt-stdlib=" not in profile, profile
    assert any("Provider_second(" in unit for unit in reused[1])
    assert any("#line" in unit and "Player.btrc" in unit for unit in (*reused[1], reused[3]))
    assert reused == build("Player", source, fresh=True, debug=True)[1]


def test_auxiliary_client_reuses_syntax_but_recomputes_reachability(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(
        compiler, request, tmp_path, monkeypatch, ["Mixed", "Stable"], target="windows-x86_64"
    )
    (library / "Mixed.btrc").write_text(
        "class Cell<T> { public T item; public Cell(T value) { self.item = value; } }\n"
        "class Provider { class int first() { return 1; } class int second() { return 2; } }\n"
    )
    (library / "Stable.btrc").write_text(
        "class Stable { class int read() { return 1; } class int unused() { return 0; } }\n"
    )
    imports = "import Library.Mixed;\nimport Library.Stable;\n"
    build("Seed", imports + "int main() { return Provider.first() - Stable.read(); }\n")

    # The auxiliary forces live reachability on this target. Mixed needs a
    # new specialization and method. Stable cannot use its old checked body.
    auxiliary_package(tmp_path)
    app = imports + "int main() { var cell = new Cell<int>(Provider.second()); return cell.item - Stable.read(); }\n"
    profile, reused = build("Main", app)
    assert "prebuilt-stdlib-interfaces=1" in profile and "prebuilt-stdlib=" not in profile, profile
    assert any("Provider_second(" in unit for unit in reused[1])
    assert all("Provider_first(" not in unit and "Stable_unused(" not in unit for unit in reused[1])
    assert reused == build("Main", app, fresh=True)[1]


def test_nested_leaf_reuses_only_its_own_import_closure(compiler, request, tmp_path, monkeypatch):
    """A child imports its parent. An independent sibling should keep its receipt."""
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, [], children=["Media"])

    def package(path, exports, children=(), dependency=""):
        directory = library / path
        directory.mkdir(parents=True)
        identity = path.replace("/", "_").lower()
        (directory / "btrc.toml").write_text(
            f'manifest-version = 1\n[package]\nname = "btrc_stdlib_{identity}"\n'
            f"exports = {json.dumps(exports)}\nchildren = {json.dumps(children)}\n{dependency}"
        )
        return directory

    package("Media", [], ["Meter", "Studio"])
    meter = package("Media/Meter", ["Level"]) / "Level.btrc"
    meter.write_text("class Level { class int unit() { return 2; } }\n")
    parent = package("Media/Studio", ["Scale"], ["Filter", "Other"]) / "Scale.btrc"
    parent.write_text("class Scale { class int gain() { return 7; } }\n")
    child = package("Media/Studio/Filter", ["Filter"], dependency='[dependencies]\nstudio = { path = ".." }\n')
    (child / "Filter.btrc").write_text(
        "import Library.Media.Studio.Scale;\nclass Filter { class int input() { return Scale.gain(); } }\n"
    )
    cold = package("Media/Studio/Other", ["Other"]) / "Other.btrc"
    cold.write_text("class Other { class int unused() { return 1; } }\n")
    app = (
        "import Library.Media.Studio.Filter;\nimport Library.Media.Meter.Level;\n"
        "int main() { return Filter.input() - Level.unit(); }\n"
    )
    _, seed = build("Seed", app)
    assert not any("Other_unused" in unit for unit in seed[1])
    cold.write_text(cold.read_text().replace("return 1;", "return 9;"))
    profile, warm = build("Warm", app)
    assert "prebuilt-stdlib=3" in profile, profile
    assert warm == build("Warm", app, fresh=True)[1]

    parent.write_text(parent.read_text().replace("return 7;", "return 8;"))
    profile, changed = build("Changed", app)
    assert "prebuilt-stdlib=2" in profile and "prebuilt-stdlib-miss" not in profile, profile
    assert changed == build("Changed", app, fresh=True)[1]
    assert next(unit for unit in warm[1] if "int Level_unit(" in unit) in changed[1]
    assert next(unit for unit in warm[1] if "int Filter_input(" in unit) in changed[1]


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
    lookup = PrebuiltStdlib._direct_types
    decisions = set()

    def observe(self, group, required):
        before = self.scan.reached.resolved_count
        accepted = lookup(self, group, required)
        if "Value" in required:
            assert self.scan.reached.resolved_count == before
            decisions.add(accepted)
        return accepted

    with monkeypatch.context() as patches:
        patches.setattr(PrebuiltStdlib, "_direct_types", observe)
        profile, reused = build("Client", app)
    if compiler == "python":
        assert decisions == {True, False}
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


def test_unreachable_stdlib_function_does_not_move_live_shards(immutable_btrcc, tmp_path, monkeypatch):
    """The first reachable free function belongs to shard zero in both compilers."""
    root = tmp_path.resolve()
    library = root / "src" / "stdlib"
    library.mkdir(parents=True)
    monkeypatch.setenv("BTRC_HOME", compiler_environment(library)["BTRC_HOME"])
    (library / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "btrc_stdlib_runtime"\nexports = ["Heavy"]\n'
    )
    source = library / "Heavy.btrc"
    # The template keeps this mixed owner subject to reachability pruning.
    test_modular_headers._write_heavy_multishard_file(
        source,
        "class Marker<T> { public T item; }\n"
        "int discarded() { return 0; }\n"
        "int firstLive() { return 1; }\n"
        "int secondLive() { return 2; }",
        "x",
    )
    calls = " + ".join(f"h.work{i}(1)" for i in range(10))
    entry = root / "Main.btrc"
    entry.write_text(
        "import Library.Heavy;\nint main() { var h = new HeavyController(); "
        f"return firstLive() + secondLive() + {calls}; }}\n"
    )
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(root / "program"))
    pipeline = CompilationPipeline(frontend=stage.FrontendStage(StdlibRepository(directory=str(library))))
    result = Compiler(pipeline, RecordingCache()).compile(entry.read_text(), str(entry), options)
    assert result.successful, (result.failure, result.diagnostics)
    expected = {"program.c": result.c_source.encode()}
    for name, text in zip(result.c_unit_names, result.c_units, strict=True):
        expected[f"program.{name}.c"] = text.encode()
    for name, text in zip(result.c_header_names, result.c_headers, strict=True):
        expected[name] = text.encode()
    assert len([name for name in result.c_unit_names if name.startswith("unit-Heavy-")]) > 1
    primary = f"program.{ModuleUnitCompiler.unit_name(str(source))}.c"
    assert b"firstLive(" in expected[primary]
    assert all(b"discarded(" not in text for text in expected.values())
    parallel, _ = _run_cli(
        [str(immutable_btrcc)], entry, root / "parallel", root / "cache", jobs=2, extra_args=("--no-stdlib",)
    )
    assert parallel == expected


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
    for name in ("Seed", "Client", "Legacy", "Tampered", "Invalid", "Recovery"):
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

    analysis, count, body = row[1][128:].split("\n", 2)
    assert analysis.startswith("131:s1:")
    key = analysis.removeprefix("131:s1:")[:64]

    def replace_analysis(line):
        text = f"{line}\n{count}\n{body}"
        publish(ProgramInterface.input_receipt(identity, hashlib.sha256(text.encode()).hexdigest()) + text)

    # An old owner remains readable via full key validation.
    replace_analysis(f"64:{key}")
    log, legacy = build("Legacy", "reuse")
    assert "prebuilt-stdlib=1" in log, log
    assert legacy == build("Legacy", "fresh")[1]

    # Rebinding the outer checksum cannot authenticate a different generation key.
    altered = ("0" if key[0] != "0" else "1") + key[1:]
    replace_analysis(analysis.replace(key, altered, 1))
    log, fallback = build("Tampered", "reuse")
    assert "prebuilt-stdlib=" not in log, log
    assert fallback == build("Tampered", "fresh")[1]

    # Even with a valid checksum the count must not wrap to the real layout.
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
