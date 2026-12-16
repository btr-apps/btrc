"""Stage M2 modular compilation tests across both btrcpy and btrcc.

Verifies per-group modular DAG analysis, early cutoff on interface and summary
hashes, scoped incremental lowering, cross-group summary propagation, cached
warnings, visibility checks against unparsed groups, corrupt-record recovery,
and bidirectional cross-compiler cache interchange (btrcpy <-> btrcc).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.modular import (
    ModularAnalysisInputs,
    ModularCompiler,
    ModularGenerationRecord,
    ModularGenGroupRow,
    ModularGroupRecord,
    ModularGroupScan,
    ModularVisibilityIndex,
    PrebuiltStdlib,
)
from src.compiler.python.application.modules import ModuleGroupClosures
from src.compiler.python.application.results import CompilerOptions
from tests.harness.module_records import RecordingCache
from tests.unit.python.test_module_record_interchange import (
    _driver,
    module_record_driver,  # noqa: F401
)
from tests.unit.python.test_package_ownership import _export_project

ROOT = Path(__file__).resolve().parents[3]
MODULAR_RE = re.compile(r"modular-analysis=analyzed:(\d+),reused:(\d+),early-cutoff:(\d+)")
UNITS_RE = re.compile(r"module-units=lowered:(\d+),reused:(\d+)")


def _compiler_cmd(frontend: str, request: pytest.FixtureRequest) -> list[str]:
    if frontend == "python":
        return [sys.executable, "-m", "src.compiler.python.main"]
    return [str(request.getfixturevalue("immutable_btrcc"))]


def _run_compile(
    frontend: str,
    request: pytest.FixtureRequest,
    src_dir: Path,
    entry: str,
    out_dir: Path,
    cache_dir: Path,
    extra_flags: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
    *,
    jobs: int = 1,
    timing: bool = True,
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = out_dir / "program"
    cmd = [
        *_compiler_cmd(frontend, request),
        entry,
        "-o",
        str(out_dir / "program.c"),
        "--emit-units",
        str(prefix),
        "--module-units",
        "--jobs",
        str(jobs),
        *(extra_flags or []),
    ]
    env = {
        **os.environ,
        "BTRC_HOME": str(ROOT / "src"),
        "PYTHONPATH": str(ROOT),
        "BTRC_CACHE_DIR": str(cache_dir),
        "BTRC_TIMING": "1",
        **(extra_env or {}),
    }
    env.pop("BTRC_MODULAR_ANALYSIS_ALWAYS", None)
    if extra_env and "BTRC_MODULAR_ANALYSIS_ALWAYS" in extra_env:
        env["BTRC_MODULAR_ANALYSIS_ALWAYS"] = extra_env["BTRC_MODULAR_ANALYSIS_ALWAYS"]
    if not timing:
        env.pop("BTRC_TIMING", None)
    elif frontend == "python":
        cmd.append("--profile")
    proc = subprocess.run(cmd, cwd=src_dir, env=env, capture_output=True, text=True, timeout=180)
    units: dict[str, str] = {}
    primary = ""
    if proc.returncode == 0 and (out_dir / "program.c").exists():
        primary = (out_dir / "program.c").read_text(encoding="utf-8")
        for path in sorted(out_dir.glob("program.unit-*.c")):
            units[path.name] = path.read_text(encoding="utf-8")
    return proc, units, primary


def _parse_modular(stderr: str) -> tuple[int, int, int] | None:
    match = MODULAR_RE.search(stderr)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _parse_units(stderr: str) -> tuple[int, int] | None:
    match = UNITS_RE.search(stderr)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _write_dag(src_dir: Path) -> None:
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "Leaf.btrc").write_text("int leafValue() {\n\treturn 10;\n}\n", encoding="utf-8")
    (src_dir / "Mid.btrc").write_text(
        'import "./Leaf.btrc";\nint midValue() {\n\treturn leafValue() + 5;\n}\n',
        encoding="utf-8",
    )
    (src_dir / "Peer.btrc").write_text("int peerValue() {\n\treturn 20;\n}\n", encoding="utf-8")
    (src_dir / "Main.btrc").write_text(
        'import "./Mid.btrc";\nimport "./Peer.btrc";\nint main() {\n\treturn (midValue() + peerValue()) - 35;\n}\n',
        encoding="utf-8",
    )


def test_projected_owners_follow_cached_and_fresh_records_without_losing_other_groups() -> None:
    def record(owner, symbol, tag):
        return SimpleNamespace(symbol_names=[symbol], symbol_files=[owner], type_names=[tag], type_files=[owner])

    left = record("Left", "shared", "Record")
    right = record("Right", "shared", "Record")
    old = record("Old", "removed", "OldRecord")
    index = ModularVisibilityIndex({"A": old, "B": right}, {"A": left})
    assert not tuple(index.symbols.outside("removed", set()))
    assert not tuple(index.types.outside("OldRecord", set()))
    assert tuple(index.symbols.outside("shared", {"A"})) == ("Right",)
    assert tuple(index.types.outside("Record", {"B"})) == ("Left",)
    assert not tuple(index.types.outside("Record", {"A", "B"}))

    fresh = record("Changed", "replacement", "NewRecord")
    index.retire("A", left, fresh)
    assert tuple(index.symbols.outside("shared", set())) == ("Right",)
    assert tuple(index.types.outside("Record", set())) == ("Right",)
    assert tuple(index.symbols.outside("replacement", {"B"})) == ("Changed",)
    assert tuple(index.types.outside("NewRecord", {"B"})) == ("Changed",)
    index.retire("A", fresh, left)
    assert tuple(index.symbols.outside("shared", {"B"})) == ("Left",)
    assert not tuple(index.types.outside("NewRecord", set()))


def test_scoped_header_imports_do_not_materialize_unrelated_closures() -> None:
    graph = ModuleGroupClosures(
        {
            "Leaf": set(),
            "Cycle": {"Cycle", "Leaf"},
            "Peer": {"Leaf"},
            "Main": {"Peer", "Cycle"},
            "Other": set(),
        }
    )
    ranks = {name: i for i, name in enumerate(graph)}
    imports = graph.header_imports(ranks)
    assert graph.header_imports(ranks) is imports
    assert imports["Cycle"] == ("Leaf",)
    assert imports["Main"] == ("Cycle", "Peer")
    assert "Other" in graph and graph.resolved_count == 0
    assert graph["Cycle"] == {"Cycle", "Leaf"}
    assert graph.get("Cycle") is graph["Cycle"]
    assert graph.resolved_count == 1
    assert graph["Main"] == {"Main", "Cycle", "Peer", "Leaf"}
    assert graph.resolved_count == 2


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_shared_leaf_reuse_across_an_import_cycle(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Mid and Bridge form one group. Peer reaches the same leaf through a second branch."""
    src = tmp_path / "src"
    _write_dag(src)
    (src / "Mid.btrc").write_text(
        'import "./Bridge.btrc";\nint midValue() { return bridgeValue() + 5; }\n', encoding="utf-8"
    )
    (src / "Bridge.btrc").write_text(
        'import "./Mid.btrc";\nimport "./Leaf.btrc";\nint bridgeValue() { return leafValue(); }\n', encoding="utf-8"
    )
    (src / "Peer.btrc").write_text(
        'import "./Leaf.btrc";\nint peerValue() { return leafValue() * 2; }\n', encoding="utf-8"
    )

    def emit(label: str, store: str) -> tuple[str, dict[str, bytes]]:
        out = tmp_path / label
        result, _, _ = _run_compile(frontend, request, src, "Main.btrc", out, tmp_path / store, ["--no-stdlib"])
        assert result.returncode == 0, result.stderr
        return result.stderr, {p.name: p.read_bytes() for p in out.iterdir() if p.suffix in {".c", ".h"}}

    _, before = emit("cold", "cache")
    (src / "Leaf.btrc").write_text("int leafValue() { return 12; }\n", encoding="utf-8")
    stderr, warm = emit("warm", "cache")
    _, clean = emit("clean", "fresh")
    counts = _parse_modular(stderr)
    assert counts is not None, stderr
    analyzed, reused, cutoff = counts
    assert analyzed > 0 and reused == cutoff > 0, stderr
    assert "m2-closures=1" in stderr
    assert warm != before
    assert warm == clean


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_leaf_and_nonleaf_body_edits_cut_off_and_match_clean(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    src = tmp_path / "src"
    cache = tmp_path / "cache"
    _write_dag(src)

    cold, cold_units, cold_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "cold", cache, ["--no-stdlib"]
    )
    assert cold.returncode == 0, cold.stderr

    # Zero-change build into a fresh output prefix reuses every group without parsing/analyzing.
    zero, zero_units, zero_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "zero", cache, ["--no-stdlib"]
    )
    assert zero.returncode == 0, zero.stderr
    assert _parse_modular(zero.stderr) == (0, 4, 0), zero.stderr
    assert "m2-retained-keys=4" in zero.stderr
    assert "m2-closures=0" in zero.stderr
    assert zero_units == cold_units and zero_primary == cold_primary

    # Leaf body edit: analyzes only Leaf, cuts off both Mid and Main, reuses Peer.
    (src / "Leaf.btrc").write_text("int leafValue() {\n\treturn 12;\n}\n", encoding="utf-8")
    leaf, leaf_units, leaf_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "leaf", cache, ["--no-stdlib"]
    )
    assert leaf.returncode == 0, leaf.stderr
    assert _parse_modular(leaf.stderr) == (1, 3, 2), leaf.stderr
    assert "m2-retained-keys=3" in leaf.stderr
    assert "m2-closures=1" in leaf.stderr
    if frontend == "btrcc":
        assert _parse_units(leaf.stderr) == (1, 3), leaf.stderr

    clean_leaf, clean_leaf_units, clean_leaf_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "clean_leaf",
        tmp_path / "cache_clean_leaf",
        ["--no-stdlib"],
    )
    assert clean_leaf.returncode == 0, clean_leaf.stderr
    assert leaf_units == clean_leaf_units
    assert leaf_primary == clean_leaf_primary

    # Non-leaf body edit: analyzes only Mid, cuts off Main.
    (src / "Mid.btrc").write_text(
        'import "./Leaf.btrc";\nint midValue() {\n\treturn leafValue() + 7;\n}\n',
        encoding="utf-8",
    )
    mid, mid_units, mid_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "mid", cache, ["--no-stdlib"]
    )
    assert mid.returncode == 0, mid.stderr
    assert _parse_modular(mid.stderr) == (1, 3, 1), mid.stderr
    assert "m2-retained-keys=3" in mid.stderr
    assert "m2-closures=1" in mid.stderr

    clean_mid, clean_mid_units, clean_mid_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "clean_mid",
        tmp_path / "cache_clean_mid",
        ["--no-stdlib"],
    )
    assert clean_mid.returncode == 0, clean_mid.stderr
    assert mid_units == clean_mid_units
    assert mid_primary == clean_mid_primary

    # Revert Leaf back to original content (D0 -> D1 -> D0): reuses content-addressed records with 0 analyzed & 0 lowered!
    (src / "Leaf.btrc").write_text("int leafValue() {\n\treturn 10;\n}\n", encoding="utf-8")
    rev, rev_units, rev_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "rev", cache, ["--no-stdlib"]
    )
    assert rev.returncode == 0, rev.stderr
    assert _parse_modular(rev.stderr) == (0, 4, 2), rev.stderr
    assert "m2-retained-keys=3" in rev.stderr
    assert "m2-closures=1" in rev.stderr
    if frontend == "btrcc":
        assert _parse_units(rev.stderr) == (0, 4), rev.stderr
    clean_rev, clean_rev_units, clean_rev_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "clean_rev", tmp_path / "cache_clean_rev", ["--no-stdlib"]
    )
    assert clean_rev.returncode == 0, clean_rev.stderr
    assert rev_units == clean_rev_units
    assert rev_primary == clean_rev_primary


def test_private_edit_hashes_only_the_changed_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path.resolve() / "src"
    _write_dag(src)
    main = src / "Main.btrc"
    cache = RecordingCache()

    def build(label: str, store: RecordingCache):
        opts = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(tmp_path / label / "program"))
        result = Compiler(cache=store).compile(main.read_text(), str(main), opts)
        assert result.successful, (result.failure, result.diagnostics)
        return result.c_source, result.c_units, result.c_header_names, result.c_headers

    before = build("cold", cache)
    key = ModularCompiler.group_analysis_key
    hashed = []

    def count(context, group, *args, **kwargs):
        hashed.append(Path(group).name)
        return key(context, group, *args, **kwargs)

    with monkeypatch.context() as checks:
        checks.setattr(ModularCompiler, "group_analysis_key", staticmethod(count))
        assert build("unchanged", cache) == before
        assert hashed == []
        (src / "Leaf.btrc").write_text("int leafValue() { return 12; }\n")
        edited = build("edit", cache)
        assert hashed == ["Leaf.btrc"]
    assert edited != before and edited == build("clean", RecordingCache())


class _InputGraph(SimpleNamespace):
    include_importers = ModularGroupScan.include_importers


def test_key_reuse_checks_transitive_inputs_and_foreign_body_reads() -> None:
    # Mid's public interface stays fixed. A reader above it still observes
    # a change to Leaf's summary, entry index, exposed reads or native input.
    order = ["Leaf", "Mid", "Reader"]
    scan = _InputGraph(
        topo_order=order,
        outgoing={"Leaf": set(), "Mid": {"Leaf"}, "Reader": {"Mid"}},
        source_digests={"Leaf": "edited", "Mid": "same", "Reader": "same"},
        native_digests={},
        stdlib_source_digest="",
        file_order_digest="edges",
    )
    prior = ModularGenerationRecord(
        group_order=order,
        file_order_digest="edges",
        group_records=[ModularGroupRecord(group=name, source_digest="same") for name in order],
        group_rows=[ModularGenGroupRow(name, "same", "", "a" * 64, "", "", "", "", 1) for name in order],
    )
    leaf, mid, reader = prior.group_records
    leaf.entry_shape = "1" * 64
    leaf.symbol_names = ["Policy"]
    leaf.symbol_files = ["Leaf"]
    leaf.entry_hashes = ["2" * 64]
    leaf.method_names = ["Policy.read"]
    leaf.method_hashes = ["3" * 64]

    def retained(projected=None, **facts):
        inputs = ModularAnalysisInputs(scan, prior)
        inputs.retire("Leaf", replace(leaf, source_digest="edited", **facts), projected)
        inputs.retire("Mid", mid)
        return inputs.previous_key("Reader", reader)

    assert retained() == "a" * 64
    reader.needs_foreign_bodies = True
    assert not retained()
    reader.needs_foreign_bodies = False
    assert not retained(btrs_digest="new effects")
    assert not retained(native_digest="new provider")
    assert not retained(entry_hashes=["b" * 64])
    assert not retained(method_hashes=["c" * 64])
    assert not retained(exposed_entries=["other"])
    assert not ModularAnalysisInputs.same_reads(reader, replace(reader, used_entries=["other"]))
    # A changed method may be ignored only when neither the caller nor any
    # exposed declaration reads it. Foreign-body readers still need source.
    projection = {"projected": {"Policy.read"}, "method_hashes": ["c" * 64]}
    assert retained(**projection) == "a" * 64
    reader.used_entries = ["Policy.read"]
    assert not retained(**projection)
    reader.used_entries = []
    mid.exposed_entries = ["Policy.read"]
    assert not retained(**projection)
    mid.exposed_entries = []
    reader.needs_foreign_bodies = True
    assert not retained(**projection)
    reader.needs_foreign_bodies = False
    assert not retained(**projection, native_digest="new provider")
    assert not retained(**projection, entry_shape="different inventory")
    scan.file_order_digest = "new edges"
    assert not retained()
    scan.file_order_digest = "edges"
    prior.group_rows[0].analysis_key = "invalid"
    assert not retained()


def test_projected_keys_match_full_hashes_across_disjoint_and_joined_imports() -> None:
    edges = {
        "Provider": set(),
        "Caller": {"Provider"},
        "Exposer": {"Provider"},
        "Sibling": {"Exposer"},
        "Unrelated": set(),
        "Peer": {"Caller"},
        "Joined": {"Caller", "Sibling"},
    }
    scan = _InputGraph(
        topo_order=list(edges),
        outgoing=edges,
        reached=ModuleGroupClosures(edges),
        source_digests=dict.fromkeys(edges, "same"),
        native_digests={},
        import_edge_digests={},
        stdlib_source_digest="",
        file_order_digest="edges",
    )
    old = {name: ModularGroupRecord(group=name, source_digest="same") for name in edges}
    old["Provider"].entry_shape = "b" * 64
    old["Provider"].symbol_names = ["Layout"]
    old["Provider"].entry_hashes = ["c" * 64]
    old["Exposer"].exposed_entries = ["Layout"]
    old["Unrelated"].used_entries = ["Layout"]
    old["Unrelated"].needs_foreign_bodies = True

    def key(name, records):
        return ModularCompiler.group_analysis_key("ctx", name, scan, records, records[name].needs_foreign_bodies, "")

    prior = ModularGenerationRecord(
        group_order=list(edges),
        file_order_digest="edges",
        group_records=list(old.values()),
        group_rows=[ModularGenGroupRow(name, "same", "", key(name, old), "", "", "", "", 1) for name in edges],
    )
    scan.source_digests["Provider"] = "edit"
    current = dict(old, Provider=replace(old["Provider"], source_digest="edit", entry_hashes=["d" * 64]))
    inputs = ModularAnalysisInputs(scan, prior)
    retained = set()
    for name, record in current.items():
        previous = inputs.previous_key(name, record)
        if previous:
            retained.add(name)
            assert previous == key(name, current)
        else:
            assert inputs.rows[name].analysis_key != key(name, current)
        inputs.retire(name, record, {"Layout"} if name == "Provider" else None)
    # Only consumers above the exposure read the changed entry in their key.
    assert retained == {"Caller", "Exposer", "Unrelated", "Peer"}


def test_cross_compiler_modular_cache_interchange(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module_record_driver: Path,  # noqa: F811
) -> None:
    """btrcpy and btrcc write byte-identical M2 records and reuse each other's cache bidirectionally."""

    # 1. Verify btrcpy and btrcc emit 100% byte-identical M2 records on cold build.
    root = tmp_path.resolve()
    src = root / "src"
    _write_dag(src)
    main = src / "Main.btrc"
    py_store = RecordingCache({})
    py_compiler = Compiler(cache=py_store)
    py_opts = CompilerOptions(
        include_stdlib=False,
        module_units=True,
        units_prefix=str(root / "cold_py"),
        use_cache=True,
    )
    py_cold = py_compiler.compile(main.read_text(encoding="utf-8"), str(main), py_opts)
    assert py_cold.successful, py_cold.failure

    cc_req = root / "cold_cc.json"
    cc_req.write_text(
        json.dumps({"prefix": str(root / "cold_cc"), "use_cache": True, "records": {}}),
        encoding="utf-8",
    )
    cc_proc = _driver(module_record_driver, "pipeline", cc_req, str(main))
    assert cc_proc.returncode == 0, cc_proc.stderr
    cc_cold = json.loads(cc_proc.stdout)
    cc_records: dict[str, list[str]] = cc_cold["records"]

    m2_kinds = {
        "group-analysis-v3",
        "group-interface-v3",
        "group-summary-v2",
        "modular-generation-v2",
        ModularGenerationRecord.LATEST_KIND,
    }
    py_m2 = {k: v[:2] for k, v in py_store.records.items() if v[0] in m2_kinds}
    cc_m2 = {k: v[:2] for k, v in cc_records.items() if v[0] in m2_kinds}
    assert py_m2 == cc_m2 and len(py_m2) >= 10

    # 2. Direction 1: btrcpy populates store -> leaf edit -> btrcc hits btrcpy's M2 cache!
    (src / "Leaf.btrc").write_text("int leafValue() {\n\treturn 42;\n}\n", encoding="utf-8")
    inc_cc_req = root / "inc_cc.json"
    inc_cc_req.write_text(
        json.dumps(
            {
                "prefix": str(root / "inc_cc"),
                "use_cache": True,
                "records": py_store.records,
            }
        ),
        encoding="utf-8",
    )
    inc_cc_proc = _driver(module_record_driver, "pipeline", inc_cc_req, str(main))
    assert inc_cc_proc.returncode == 0, inc_cc_proc.stderr
    inc_cc = json.loads(inc_cc_proc.stdout)
    assert (inc_cc["lowered"], inc_cc["reused"]) == (1, 3)

    # 3. Direction 2: btrcc's updated store -> leaf edit -> btrcpy hits btrcc's M2 cache!
    (src / "Leaf.btrc").write_text("int leafValue() {\n\treturn 99;\n}\n", encoding="utf-8")
    py_from_cc = RecordingCache(inc_cc["records"])
    py_inc_opts = CompilerOptions(
        include_stdlib=False,
        module_units=True,
        units_prefix=str(root / "inc_py"),
        use_cache=True,
        profile=True,
    )
    py_inc = Compiler(cache=py_from_cc).compile(main.read_text(encoding="utf-8"), str(main), py_inc_opts)
    assert py_inc.successful, py_inc.failure
    assert (len(py_inc.module_units_lowered), len(py_inc.module_units_reused)) == (1, 3)
    assert py_inc.profile["m2-analyze(modular-analysis=analyzed:1,reused:3,early-cutoff:2)"] > 0
    assert py_inc.profile["m2-scoped-lower"] > 0

    # Verify byte-identical C against clean build.
    clean_opts = CompilerOptions(
        include_stdlib=False,
        module_units=True,
        units_prefix=str(root / "clean_py"),
        use_cache=False,
    )
    py_clean = Compiler(cache=RecordingCache({})).compile(main.read_text(encoding="utf-8"), str(main), clean_opts)
    assert py_clean.successful
    assert py_inc.c_source == py_clean.c_source
    assert py_inc.c_units == py_clean.c_units


def test_checked_package_records_transfer_across_entry_points(
    tmp_path: Path,
    module_record_driver: Path,  # noqa: F811
) -> None:
    root = tmp_path.resolve()
    entry, package = _export_project(root)
    (package / "src/Internal.btrc").write_text("int hiddenValue(int count = 42) { return count; }\n")
    entry.write_text("import widgets.GUI;\nint main() { return publicValue(); }\n")
    second = entry.with_name("Second.btrc")
    second.write_text("import widgets.GUI;\nint main() { return publicValue() - 42; }\n")
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(root / "out"), profile=True)

    def reference(path, cache):
        result = Compiler(cache=cache).compile(path.read_text(), str(path), options)
        assert result.successful, result.failure
        return result

    def selfhost(path, records):
        probe = root / "package.json"
        probe.write_text(json.dumps({"prefix": str(root / "out"), "use_cache": True, "records": records}))
        proc = _driver(module_record_driver, "pipeline", probe, str(path))
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    def owners(records):
        return {key: row for key, row in records.items() if row[0] == PrebuiltStdlib.PACKAGE_OWNER_KIND}

    shared = RecordingCache()
    reference(entry, shared)
    native = selfhost(entry, {})["records"]
    assert len(owners(native)) == 2 and owners(native) == owners(shared.records)
    clean = reference(second, RecordingCache())
    from_native = reference(second, RecordingCache(native))
    assert "prebuilt-package=2" in from_native.profile
    assert from_native.c_source == clean.c_source and from_native.c_units == clean.c_units
    assert from_native.c_header_names == clean.c_header_names and from_native.c_headers == clean.c_headers
    from_reference = selfhost(second, shared.records)
    assert (from_reference["lowered"], from_reference["reused"]) == (1, 2)
    assert from_reference["output"] == clean.c_source and tuple(from_reference["units"]) == clean.c_units
    assert from_reference["headers"] == dict(zip(clean.c_header_names, clean.c_headers, strict=True))

    # Both compilers can refresh the records starting from the other's generation.
    (package / "src/Internal.btrc").write_text("int hiddenValue(int count = 43) { return count; }\n")
    updated = RecordingCache(native)
    edited = reference(entry, updated)
    assert "m2-package-interfaces=1" in edited.profile
    rebuilt = selfhost(entry, shared.records)
    assert owners(rebuilt["records"]) == owners(updated.records)
    assert len(owners(updated.records).keys() - owners(native).keys()) == 2
    other = reference(second, RecordingCache(rebuilt["records"]))
    assert "prebuilt-package=2" in other.profile
    fresh = reference(second, RecordingCache())
    assert other.c_source == fresh.c_source and other.c_units == fresh.c_units
    assert other.c_header_names == fresh.c_header_names and other.c_headers == fresh.c_headers


def test_package_sibling_unit_rebinding_verifies_original_bundle(
    tmp_path: Path,
    module_record_driver: Path,  # noqa: F811
) -> None:
    """A changed default shifts the full unit key only. Reuse requires a complete old bundle."""
    root = tmp_path.resolve()
    entry, package = _export_project(root, '["GUI", "Peer"]')
    private = package / "src/Internal.btrc"
    peer = package / "src/Peer.btrc"
    first = "int hiddenValue(int count = 42) { return count; }\nint stableValue() { return 1; }\n"
    private.write_text(first)
    peer.write_text("import ./Internal.btrc;\nint peerValue() { return stableValue(); }\n")
    entry.write_text("import widgets.GUI;\nimport widgets.Peer;\nint main() { return publicValue() + peerValue(); }\n")
    prefix = str(root / "out")
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=prefix, profile=True)

    def reference(path, cache):
        result = Compiler(cache=cache).compile(path.read_text(), str(path), options)
        assert result.successful, result.failure
        return result

    def selfhost(records):
        probe = root / "rebind.json"
        probe.write_text(json.dumps({"prefix": prefix, "use_cache": True, "records": records}))
        proc = _driver(module_record_driver, "pipeline", probe, str(entry))
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    def peers(records):
        return {key: row for key, row in records.items() if len(row) == 4 and f"group\t{peer}\n" in row[0]}

    seed = RecordingCache()
    reference(entry, seed)
    [(old_key, bundle)] = peers(seed.records).items()
    private.write_text(first.replace("42", "43"))
    current = RecordingCache(seed.records)
    edited = reference(entry, current)
    assert "m2-package-units=1" in edited.profile
    [(new_key, copied)] = [(key, row) for key, row in peers(current.records).items() if key != old_key]
    assert copied == bundle
    native = selfhost(seed.records)
    assert peers(native["records"]) == peers(current.records)
    other = entry.with_name("Other.btrc")
    other.write_text(entry.read_text())
    restored = reference(other, RecordingCache(native["records"]))
    assert "prebuilt-package=3" in restored.profile
    clean = reference(other, RecordingCache())
    assert restored.c_source == clean.c_source and restored.c_units == clean.c_units
    assert restored.c_header_names == clean.c_header_names and restored.c_headers == clean.c_headers

    # A text-only replay may finish the current entry. Neither frontend may
    # promote a damaged interface or link fragment into the new unit slot.
    for part in (2, 3):
        damaged = dict(seed.records)
        damaged[old_key] = list(bundle)
        damaged[old_key][part] = "damaged"
        rejected = RecordingCache(damaged)
        result = reference(entry, rejected)
        assert result.c_units == edited.c_units and new_key not in rejected.records
        replay = selfhost(damaged)
        assert tuple(replay["units"]) == edited.c_units and new_key not in replay["records"]


@pytest.mark.parametrize("methods", [False, True])
def test_entry_hashes_transfer_across_compilers(
    tmp_path: Path,
    module_record_driver: Path,  # noqa: F811
    methods: bool,
) -> None:
    """Both directions reuse a transitive importer after a real caller changes."""
    root = tmp_path.resolve()
    src = root / "src"
    _write_dag(src)
    main = src / "Main.btrc"
    leaf = src / "Leaf.btrc"
    if methods:
        (src / "Mid.btrc").write_text('import "./Leaf.btrc";\nint midValue() { return Pitch.selected() + 5; }\n')
        (src / "Peer.btrc").write_text('import "./Leaf.btrc";\nint peerValue() { return Pitch.neutral(); }\n')

    def write(value: int) -> None:
        if methods:
            leaf.write_text(
                f"class Pitch {{ class int selected(int n = {value}) {{ return n; }} "
                "class int neutral() { return 20; } }\n"
            )
        else:
            leaf.write_text(f"int leafValue(int n = {value}) {{ return n; }}\n")

    def build(cache: RecordingCache, label: str):
        options = CompilerOptions(
            include_stdlib=False, module_units=True, units_prefix=str(root / label), use_cache=True, profile=True
        )
        result = Compiler(cache=cache).compile(main.read_text(), str(main), options)
        assert result.successful, result.failure
        return result

    records = RecordingCache()
    write(10)
    build(records, "cold")
    write(20)
    request = root / "edit.json"
    request.write_text(json.dumps({"prefix": str(root / "edit"), "use_cache": True, "records": records.records}))
    proc = _driver(module_record_driver, "pipeline", request, str(main))
    assert proc.returncode == 0, proc.stderr
    edited = json.loads(proc.stdout)
    assert (edited["lowered"], edited["reused"]) == (2, 2)
    fresh = build(RecordingCache(), "clean")
    assert edited["output"] == fresh.c_source and tuple(edited["units"]) == fresh.c_units
    assert edited["headers"] == dict(zip(fresh.c_header_names, fresh.c_headers, strict=True))

    write(30)
    again = build(RecordingCache(edited["records"]), "again")
    cutoffs = 2 if methods else 1
    assert again.profile[f"m2-analyze(modular-analysis=analyzed:2,reused:2,early-cutoff:{cutoffs})"] > 0
    assert (len(again.module_units_lowered), len(again.module_units_reused)) == (2, 2)
    final = build(RecordingCache(), "final")
    assert again.c_source == final.c_source and again.c_units == final.c_units
    assert again.c_header_names == final.c_header_names and again.c_headers == final.c_headers


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_callback_shard_facts_match_clean_after_signature_edit(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """An implicit callback class contributes to the same keys as an explicit class."""
    src = tmp_path / "src"
    src.mkdir()
    cache = tmp_path / "cache"
    (src / "Callback.btrc").write_text(
        "interface Callback { int apply(int value); }\nint invoke(Callback callback) { return callback.apply(7); }\n"
    )
    (src / "Main.btrc").write_text('import "./Provider.btrc";\nint main() { return Provider.run(); }\n')
    provider = src / "Provider.btrc"
    base = 'import "./Callback.btrc";\nclass Provider {\n\tclass int run() { return invoke((x) => x + 2); }\n'
    provider.write_text(base + "}\n")

    def generations(store: Path) -> set[Path]:
        return {
            entry.with_name("unit.c")
            for entry in store.glob("modules-v1/*/record.txt")
            if entry.read_text().split("\n", 3)[-1] == ModularGenerationRecord.RECORD_KIND
        }

    def compile_group(label: str, store: Path):
        before = generations(store)
        result, units, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, store, ["--no-stdlib"]
        )
        assert result.returncode == 0, result.stderr
        (path,) = generations(store) - before
        gen = ModularGenerationRecord.from_text(path.read_text())
        assert gen is not None
        keys = {
            row.state_name: (row.shard_program_digest, row.scoped_program_identity, row.unit_key)
            for row in gen.unit_rows
        }
        assert any(name.startswith("BtrcSam_") for rows in gen.cycle_rows.values() for name in rows)
        return result.stderr, (gen.cycle_rows, keys, units, primary)

    compile_group("cold", cache)
    provider.write_text(base + "\tclass int spare() { return 4; }\n}\n")
    log, incremental = compile_group("edited", cache)
    assert _parse_modular(log) is not None, log
    _, clean = compile_group("clean", tmp_path / "clean_cache")
    assert incremental == clean


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_signature_batch_keeps_per_group_keys_and_visibility(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """All three actual callers share analysis while keeping their own imports and cache keys."""
    src = tmp_path / "src"
    src.mkdir()
    cache = tmp_path / "cache"

    def write(name: str, text: str) -> None:
        (src / f"{name}.btrc").write_text(text + "\n", encoding="utf-8")

    def emit(label: str, store: Path = cache) -> tuple[subprocess.CompletedProcess[str], dict[str, str], str]:
        return _run_compile(frontend, request, src, "Main.btrc", tmp_path / label, store, ["--no-stdlib"])

    def check(label: str, counts: tuple[int, int, int]) -> str:
        incremental, units, primary = emit(label)
        assert incremental.returncode == 0, incremental.stderr
        assert _parse_modular(incremental.stderr) == counts, incremental.stderr
        clean_label = f"clean_{label}"
        clean, fresh_units, fresh_primary = emit(clean_label, tmp_path / f"cache_{label}")
        assert clean.returncode == 0, clean.stderr
        assert (units, primary) == (fresh_units, fresh_primary)
        assert {p.name: p.read_bytes() for p in (tmp_path / label).glob("*.h")} == {
            p.name: p.read_bytes() for p in (tmp_path / clean_label).glob("*.h")
        }
        return incremental.stderr

    write("Provider", "int scale(int x, int n = 2) { return x * n; }")
    write("Private", "int privateValue() { return 7; }")
    write("Side", "int sideValue() { return 3; }")
    write(
        "Left", 'import "./Provider.btrc";\nimport "./Private.btrc";\nint leftValue() { return scale(privateValue()); }'
    )
    write("Right", 'import "./Provider.btrc";\nint rightValue() { return scale(4); }')
    write(
        "Main",
        'import "./Left.btrc";\nimport "./Right.btrc";\nimport "./Side.btrc";\nimport "./Provider.btrc";\n'
        "int main() { return leftValue() + rightValue() + scale(sideValue()); }",
    )
    cold, _, _ = emit("cold")
    assert cold.returncode == 0, cold.stderr

    # An independent dirty dependency of Main must be ready before its batch.
    write("Provider", "int scale(int x, int n = 3) { return x * n; }")
    write("Side", "int sideValue() { return 5; }")
    stderr = check("signature", (5, 1, 0))
    if frontend == "btrcc":
        assert re.findall(r"m2-batch=(\d+)", stderr) == ["3"], stderr

    # A later body edit must read the individual records produced by the batch.
    write("Right", 'import "./Provider.btrc";\nint rightValue() { return scale(6); }')
    check("body", (1, 5, 1))

    # Right still has no access to Left's import, even in a shared analysis.
    write("Provider", "int scale(int x, int n = 4) { return x * n; }")
    write("Right", 'import "./Provider.btrc";\nint rightValue() { return scale(privateValue()); }')
    invalid, _, _ = emit("invalid")
    assert invalid.returncode != 0, invalid.stderr
    assert "does not import" in invalid.stderr and "Private.btrc" in invalid.stderr, invalid.stderr


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_parallel_signature_frontier_preserves_unaffected_imports(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Independent edits separated by callers share a wave, including above the broad-edit threshold."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "Shared.btrc").write_text("int sharedValue() { return 5; }\n")
    providers = ("Alpha", "Beta", "Gamma")

    def edit(default: int, offset: int) -> None:
        for name in providers:
            (src / f"{name}.btrc").write_text(
                'import "./Shared.btrc";\n'
                f"int value{name}(int n = {default}) {{ return n + sharedValue() + {offset}; }}\n"
                f"int unchanged{name}() {{ return 3; }}\n"
            )

    for name in providers:
        (src / f"Use{name}.btrc").write_text(
            f'import "./{name}.btrc";\nint use{name}() {{ return value{name}(); }}\n'
        )
    (src / "Other.btrc").write_text('import "./Alpha.btrc";\nint other() { return unchangedAlpha(); }\n')
    (src / "Main.btrc").write_text(
        'import "./UseAlpha.btrc";\nimport "./Other.btrc";\nimport "./UseBeta.btrc";\nimport "./UseGamma.btrc";\n'
        "int main() { return useAlpha() + other() + useBeta() + useGamma(); }\n"
    )

    def build(label: str, cache: str, jobs: int) -> tuple[dict[str, bytes], str]:
        out = tmp_path / label
        result, _, _ = _run_compile(
            frontend, request, src, "Main.btrc", out, tmp_path / cache, ["--no-stdlib"], jobs=jobs
        )
        assert result.returncode == 0, result.stderr
        return {p.name: p.read_bytes() for p in out.iterdir() if p.suffix in {".c", ".h"}}, result.stderr

    edit(2, 0)
    cold, _ = build("cold", "pool", 2)
    assert cold == build("cold_one", "one", 1)[0]
    edit(7, 0)
    updated, log = build("signature", "pool", 2)
    serial, single = build("signature_one", "one", 1)
    assert updated != cold and updated == serial == build("signature_clean", "clean", 1)[0]
    for report in (log, single):
        assert "m2-siblings=3" in report and "m2-batch=3" in report, report
        assert "m2-scoped-lower" in report and _parse_modular(report) == (6, 3, 2), report
    if hasattr(os, "fork"):
        assert set(re.findall(r"m2-parse-workers=(\d+)", log)) == {"2"}, log
        assert set(re.findall(r"m2-record-workers=(\d+)", log)) == {"2"}, log
    assert "m2-parse-workers=" not in single and "m2-record-workers=" not in single, single

    # Rebind none of the callers after a private edit. Returning to the
    # signature state must use each sibling's own stored key.
    edit(7, 1)
    private, log = build("private", "pool", 2)
    assert private != updated and private == build("private_clean", "clean_private", 1)[0]
    assert _parse_modular(log) == (3, 6, 5), log
    edit(7, 0)
    reverted, log = build("revert", "pool", 2)
    assert reverted == updated
    assert _parse_modular(log) == (0, 9, 5), log
    assert "m2-parse-workers=" not in log and "m2-record-workers=" not in log, log


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_new_body_reader_splits_independent_wave_without_reparsing_the_application(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "Shared.btrc").write_text("int sharedValue() { return 7; }\n")
    (src / "Main.btrc").write_text(
        'import "./Left.btrc";\nimport "./Right.btrc";\nint main() { return readLeft() + readRight(); }\n'
    )

    def edit(left: str, right: str) -> None:
        for name, body in (("Left", left), ("Right", right)):
            (src / f"{name}.btrc").write_text(f'import "./Shared.btrc";\n{body}\n')

    def build(label: str, cache: str, jobs: int):
        return _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, tmp_path / cache, ["--no-stdlib"], jobs=jobs
        )

    edit("int readLeft() { return sharedValue(); }", "int readRight() { return sharedValue(); }")
    cold, _, _ = build("cold", "reuse", 2)
    assert cold.returncode == 0, cold.stderr
    edit("@nothrow int readLeft() { return sharedValue(); }", "int readRight() { return sharedValue() + 1; }")
    edited, units, primary = build("edit", "reuse", 2)
    assert edited.returncode == 0, edited.stderr
    assert "m2-split=2" in edited.stderr and "m2-scoped-lower" in edited.stderr, edited.stderr
    fresh, clean_units, clean_primary = build("fresh", "all_new", 1)
    assert fresh.returncode == 0, fresh.stderr
    assert (units, primary) == (clean_units, clean_primary)


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_parallel_group_parse_keeps_whole_source_error_order(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """A syntax error in one file competes with a lexer error in another."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "Main.btrc").write_text(
        'import "./Left.btrc";\nimport "./Right.btrc";\nint main() { return leftValue() + rightValue(); }\n'
    )

    def edit(left: str, right: str) -> None:
        (src / "Left.btrc").write_text(f"/// Left value.\nint leftValue() {{\n    return {left};\n}}\n")
        (src / "Right.btrc").write_text(f"int rightValue() {{ return {right}; }}\n")

    def build(label: str, cache: str, jobs: int):
        return _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, tmp_path / cache,
            ["--no-stdlib"], jobs=jobs, timing=False,
        )

    edit("1", "2")
    seeded, _, _ = build("initial", "reuse", 1)
    assert seeded.returncode == 0, seeded.stderr
    edit("(1 + )", '"unterminated')
    expected, _, _ = build("reference", "cold", 1)
    assert expected.returncode != 0 and expected.stderr
    for jobs in (1, 4):
        observed, _, _ = build(f"failed_{jobs}", "reuse", jobs)
        assert (observed.returncode, observed.stderr) == (expected.returncode, expected.stderr)
        assert not list((tmp_path / f"failed_{jobs}").glob("program*.c"))
    edit("3", "4")
    fixed, units, primary = build("fixed", "reuse", 2)
    fresh, fresh_units, fresh_primary = build("fresh", "fixed_clean", 1)
    assert fixed.returncode == fresh.returncode == 0, (fixed.stderr, fresh.stderr)
    assert (units, primary) == (fresh_units, fresh_primary)


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_parallel_summary_edit_reports_the_same_first_caller(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """No diagnostic or partial generation from a speculative wave survives the first failure."""
    src = tmp_path / "src"
    src.mkdir()
    leaf = src / "Leaf.btrc"
    original = "@blocking(io) void doIo() {}\nvoid helper() {}\n"
    leaf.write_text(original)
    for owner in ("East", "West"):
        (src / f"{owner}.btrc").write_text(
            f'import "./Leaf.btrc";\n@ui void draw{owner}() {{ helper(); }}\n'
        )
    (src / "Main.btrc").write_text(
        'import "./East.btrc";\nimport "./West.btrc";\nint main() { drawEast(); drawWest(); return 0; }\n'
    )

    def build(label: str, cache: str, jobs: int):
        return _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, tmp_path / cache,
            ["--no-stdlib"], jobs=jobs, timing=False,
        )

    cold, units, primary = build("cold", "reuse", 1)
    assert cold.returncode == 0, cold.stderr
    leaf.write_text("@blocking(io) void doIo() {}\nvoid helper() { doIo(); }\n")
    clean, _, _ = build("clean", "all_new", 1)
    assert clean.returncode != 0 and "blocking" in clean.stderr.lower(), clean.stderr
    for jobs in (1, 4):
        edited, failed_units, failed_primary = build(f"fail_{jobs}", "reuse", jobs)
        assert edited.returncode == clean.returncode and edited.stderr == clean.stderr
        assert not failed_units and not failed_primary
    leaf.write_text(original)
    repaired, restored_units, restored_primary = build("repair", "reuse", 2)
    assert repaired.returncode == 0, repaired.stderr
    assert (restored_units, restored_primary) == (units, primary)


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_signature_edit_and_summary_propagation_catch_errors(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Signature edits and summary-only edits (blocking, realtime, diverges, borrow-only) invalidate importers accurately."""
    # 1. Signature edit breaks caller in Mid.btrc.
    src_sig = tmp_path / "sig"
    cache_sig = tmp_path / "cache_sig"
    _write_dag(src_sig)
    r0, _, _ = _run_compile(
        frontend,
        request,
        src_sig,
        "Main.btrc",
        tmp_path / "sig_0",
        cache_sig,
        ["--no-stdlib"],
    )
    assert r0.returncode == 0, r0.stderr

    (src_sig / "Leaf.btrc").write_text("int leafValue(int extra) {\n\treturn 10 + extra;\n}\n", encoding="utf-8")
    r_bad, _, _ = _run_compile(
        frontend,
        request,
        src_sig,
        "Main.btrc",
        tmp_path / "sig_bad",
        cache_sig,
        ["--no-stdlib"],
    )
    assert r_bad.returncode != 0

    (src_sig / "Mid.btrc").write_text(
        'import "./Leaf.btrc";\nint midValue() {\n\treturn leafValue(1) + 5;\n}\n',
        encoding="utf-8",
    )
    r_ok, ok_units, ok_primary = _run_compile(
        frontend,
        request,
        src_sig,
        "Main.btrc",
        tmp_path / "sig_ok",
        cache_sig,
        ["--no-stdlib"],
    )
    assert r_ok.returncode == 0, r_ok.stderr
    r_clean, clean_units, clean_primary = _run_compile(
        frontend,
        request,
        src_sig,
        "Main.btrc",
        tmp_path / "sig_clean",
        tmp_path / "cache_sig_clean",
        ["--no-stdlib"],
    )
    assert r_clean.returncode == 0, r_clean.stderr
    assert ok_units == clean_units and ok_primary == clean_primary

    # 2. Blocking summary propagation: Leaf helper becomes blocking -> @ui caller in Mid fails!
    src_blk = tmp_path / "blk"
    cache_blk = tmp_path / "cache_blk"
    src_blk.mkdir()
    (src_blk / "Leaf.btrc").write_text(
        "@blocking(io) void doIo() {}\nvoid helper() {}\n",
        encoding="utf-8",
    )
    (src_blk / "Mid.btrc").write_text(
        'import "./Leaf.btrc";\n@ui void render() {\n\thelper();\n}\n',
        encoding="utf-8",
    )
    (src_blk / "Main.btrc").write_text(
        'import "./Mid.btrc";\nint main() {\n\trender();\n\treturn 0;\n}\n',
        encoding="utf-8",
    )
    b0, _, _ = _run_compile(
        frontend,
        request,
        src_blk,
        "Main.btrc",
        tmp_path / "blk_0",
        cache_blk,
        ["--no-stdlib"],
    )
    assert b0.returncode == 0, b0.stderr
    (src_blk / "Leaf.btrc").write_text(
        "@blocking(io) void doIo() {}\nvoid helper() {\n\tdoIo();\n}\n",
        encoding="utf-8",
    )
    b1, _, _ = _run_compile(
        frontend,
        request,
        src_blk,
        "Main.btrc",
        tmp_path / "blk_1",
        cache_blk,
        ["--no-stdlib"],
    )
    assert b1.returncode != 0 and "blocking" in b1.stderr.lower(), b1.stderr

    # 3. Realtime summary propagation: Leaf helper starts allocating -> @realtime caller in Mid fails!
    src_rt = tmp_path / "rt"
    cache_rt = tmp_path / "cache_rt"
    src_rt.mkdir()
    (src_rt / "Leaf.btrc").write_text(
        "class Node { public int x = 1; }\nint step(int a) {\n\treturn a + 1;\n}\n",
        encoding="utf-8",
    )
    (src_rt / "Mid.btrc").write_text(
        'import "./Leaf.btrc";\n@realtime int audioTick(int a) {\n\treturn step(a);\n}\n',
        encoding="utf-8",
    )
    (src_rt / "Main.btrc").write_text(
        'import "./Mid.btrc";\nint main() {\n\treturn audioTick(0) - 1;\n}\n',
        encoding="utf-8",
    )
    rt0, _, _ = _run_compile(
        frontend,
        request,
        src_rt,
        "Main.btrc",
        tmp_path / "rt_0",
        cache_rt,
        ["--no-stdlib"],
    )
    assert rt0.returncode == 0, rt0.stderr
    (src_rt / "Leaf.btrc").write_text(
        "class Node { public int x = 1; }\nint step(int a) {\n\tNode n = Node();\n\treturn a + n.x;\n}\n",
        encoding="utf-8",
    )
    rt1, _, _ = _run_compile(
        frontend,
        request,
        src_rt,
        "Main.btrc",
        tmp_path / "rt_1",
        cache_rt,
        ["--no-stdlib"],
    )
    assert rt1.returncode != 0 and "realtime" in rt1.stderr.lower(), rt1.stderr

    # 4. Divergence summary propagation: Leaf.halt() stops diverging -> Mid loses non-null narrowing under --warn-nullable!
    src_div = tmp_path / "div"
    cache_div = tmp_path / "cache_div"
    src_div.mkdir()
    (src_div / "Leaf.btrc").write_text('void halt() {\n\tthrow "halt";\n}\n', encoding="utf-8")
    (src_div / "Mid.btrc").write_text(
        'import "./Leaf.btrc";\nclass Box { public int v = 1; }\n'
        "int requireBox(Box? b) {\n\tif (b == null) { halt(); }\n\treturn b.v;\n}\n",
        encoding="utf-8",
    )
    (src_div / "Main.btrc").write_text(
        'import "./Mid.btrc";\nint main() {\n\tBox b = Box();\n\treturn requireBox(b) - 1;\n}\n',
        encoding="utf-8",
    )
    d0, _, _ = _run_compile(
        frontend,
        request,
        src_div,
        "Main.btrc",
        tmp_path / "div_0",
        cache_div,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert d0.returncode == 0 and "warning:" not in d0.stderr, d0.stderr
    (src_div / "Leaf.btrc").write_text("void halt() {\n\treturn;\n}\n", encoding="utf-8")
    d1, _, _ = _run_compile(
        frontend,
        request,
        src_div,
        "Main.btrc",
        tmp_path / "div_1",
        cache_div,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert d1.returncode == 0 and "warning:" in d1.stderr and "Mid.btrc" in d1.stderr, d1.stderr


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_modular_warnings_visibility_generics_and_corrupt_cache_recovery(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Cached warnings survive unchanged groups; unparsed-group visibility errors fire; new generics & corrupt cache recover."""
    src = tmp_path / "src"
    cache = tmp_path / "cache"
    src.mkdir()
    (src / "Box.btrc").write_text(
        "class Box<T> {\n\tpublic T value;\n\tpublic Box(T v) { self.value = v; }\n\tpublic T get() { return self.value; }\n}\n",
        encoding="utf-8",
    )
    (src / "Peer.btrc").write_text(
        "struct PeerLayout { int width; };\n"
        "class Item { public int v = 1; }\n"
        "int peerWarn(Item? it) {\n\tif (it != null) { return it.v; }\n\treturn 0;\n}\n"
        "int peerSecret() { return 7; }\n",
        encoding="utf-8",
    )
    (src / "Leaf.btrc").write_text(
        'import "./Box.btrc";\nint useBox() {\n\tBox<int> b = new Box<int>(3);\n\treturn b.get();\n}\n',
        encoding="utf-8",
    )
    (src / "Main.btrc").write_text(
        'import "./Leaf.btrc";\nimport "./Peer.btrc";\nint main() {\n\treturn useBox() + peerWarn(null) - 3;\n}\n',
        encoding="utf-8",
    )

    cold, _, _ = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "cold",
        cache,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert cold.returncode == 0, cold.stderr

    # 1. Missing-import visibility error against unparsed Peer.btrc.
    (src / "Leaf.btrc").write_text(
        'import "./Box.btrc";\nint useBox() {\n\treturn peerSecret();\n}\n',
        encoding="utf-8",
    )
    vis, _, _ = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "vis",
        cache,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert vis.returncode != 0 and "Peer.btrc" in vis.stderr and "does not import" in vis.stderr, vis.stderr

    # The tag namespace must also consult owners outside the current batch.
    (src / "Leaf.btrc").write_text(
        'import "./Box.btrc";\nint useBox() { struct PeerLayout item; return 3; }\n', encoding="utf-8"
    )
    hidden, _, _ = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "tag",
        cache,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert hidden.returncode != 0
    assert "'PeerLayout' is defined in Peer.btrc" in hidden.stderr and "does not import" in hidden.stderr, hidden.stderr

    # 2. New generic instance demanded by Leaf.btrc falls back cleanly and matches fresh build.
    (src / "Leaf.btrc").write_text(
        'import "./Box.btrc";\nint useBox() {\n\tBox<int> b = new Box<int>(3);\n\tBox<double> d = new Box<double>(2.0);\n\treturn b.get() + (int)d.get();\n}\n',
        encoding="utf-8",
    )
    gen, gen_units, gen_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "gen",
        cache,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert gen.returncode == 0, gen.stderr
    gen_clean, gen_clean_units, gen_clean_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "gen_clean",
        tmp_path / "cache_gen_clean",
        ["--no-stdlib", "--warn-nullable"],
    )
    assert gen_clean.returncode == 0, gen_clean.stderr
    assert gen_units == gen_clean_units and gen_primary == gen_clean_primary

    # 3. Corrupt modular cache entries recover cleanly and match fresh build.
    for path in list(cache.rglob("*")):
        if path.is_file() and path.name in ("record.txt", "unit.c"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "modular-generation-v2" in text or "group-analysis-v3" in text:
                path.write_text("CORRUPTED_MODULAR_RECORD\n", encoding="utf-8")
    (src / "Leaf.btrc").write_text(
        'import "./Box.btrc";\nint useBox() {\n\tBox<int> b = new Box<int>(4);\n\tBox<double> d = new Box<double>(2.0);\n\treturn b.get() + (int)d.get();\n}\n',
        encoding="utf-8",
    )
    rec, rec_units, rec_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "rec",
        cache,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert rec.returncode == 0, rec.stderr
    rec_clean, rec_clean_units, rec_clean_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "rec_clean",
        tmp_path / "cache_rec_clean",
        ["--no-stdlib", "--warn-nullable"],
    )
    assert rec_clean.returncode == 0, rec_clean.stderr
    assert rec_units == rec_clean_units and rec_primary == rec_clean_primary


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_modular_preserves_cached_warnings_and_forced_always_mode(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Editing Leaf reuses unchanged warning-emitting Peer and preserves exact warning output."""
    src = tmp_path / "src"
    cache = tmp_path / "cache"
    src.mkdir()
    (src / "Leaf.btrc").write_text("int leafVal() { return 1; }\n", encoding="utf-8")
    (src / "Peer.btrc").write_text(
        "class Box { public int x = 1; }\nint deref(Box? b) {\n\treturn b.x;\n}\n",
        encoding="utf-8",
    )
    (src / "Main.btrc").write_text(
        'import "./Leaf.btrc";\nimport "./Peer.btrc";\n'
        "int main() {\n\tBox b = Box();\n\treturn leafVal() + deref(b) - 2;\n}\n",
        encoding="utf-8",
    )

    cold, _, _ = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "cold",
        cache,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert cold.returncode == 0, cold.stderr
    assert "warning:" in cold.stderr and "Peer.btrc" in cold.stderr, cold.stderr

    (src / "Leaf.btrc").write_text("int leafVal() { return 2; }\n", encoding="utf-8")
    inc, inc_units, inc_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "inc",
        cache,
        ["--no-stdlib", "--warn-nullable"],
    )
    assert inc.returncode == 0, inc.stderr
    assert _parse_modular(inc.stderr) == (1, 2, 1), inc.stderr
    assert "warning:" in inc.stderr and "Peer.btrc" in inc.stderr, inc.stderr

    # BTRC_MODULAR_ANALYSIS_ALWAYS=1 on fresh cache runs full modular DAG analysis and matches clean build.
    always_cache = tmp_path / "always_cache"
    shutil.rmtree(always_cache, ignore_errors=True)
    always, always_units, always_primary = _run_compile(
        frontend,
        request,
        src,
        "Main.btrc",
        tmp_path / "always",
        always_cache,
        ["--no-stdlib", "--warn-nullable"],
        {"BTRC_MODULAR_ANALYSIS_ALWAYS": "1"},
    )
    assert always.returncode == 0, always.stderr
    assert _parse_modular(always.stderr) == (3, 0, 0), always.stderr
    assert always_units == inc_units and always_primary == inc_primary


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_modular_borrow_only_aspect_and_inherited_del(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Borrow-only summaries propagate across elided bodies; @aspect and inherited __del__ stay exact."""
    # 1. Borrow-only summary invalidation: passing a temporary managed projection to a callee that starts escaping it.
    src_b = tmp_path / "borrow"
    cache_b = tmp_path / "cache_borrow"
    src_b.mkdir()
    (src_b / "Leaf.btrc").write_text(
        "int* saved = null;\nint peek(int* p) {\n\treturn p[0];\n}\n",
        encoding="utf-8",
    )
    (src_b / "Mid.btrc").write_text(
        'import "./Leaf.btrc";\nclass Holder { public int n = 7; }\n'
        "int readHolder() {\n\tHolder h = Holder();\n\treturn peek(&h.n);\n}\n",
        encoding="utf-8",
    )
    (src_b / "Main.btrc").write_text(
        'import "./Mid.btrc";\nint main() {\n\treturn readHolder() - 7;\n}\n',
        encoding="utf-8",
    )
    b0, _, _ = _run_compile(frontend, request, src_b, "Main.btrc", tmp_path / "b0", cache_b, ["--no-stdlib"])
    assert b0.returncode == 0, b0.stderr
    (src_b / "Leaf.btrc").write_text(
        "int* saved = null;\nint peek(int* p) {\n\tsaved = p;\n\treturn p[0];\n}\n",
        encoding="utf-8",
    )
    b1, _, _ = _run_compile(frontend, request, src_b, "Main.btrc", tmp_path / "b1", cache_b, ["--no-stdlib"])
    assert b1.returncode != 0, b1.stderr

    # 2. Inherited __del__ + @aspect in foreign group survives leaf body edit and matches clean build byte-for-byte.
    src_a = tmp_path / "aspect"
    cache_a = tmp_path / "cache_aspect"
    src_a.mkdir()
    (src_a / "Base.btrc").write_text(
        "@aspect\nclass Trace {\n\tpublic void enter(CallSite site) {}\n}\n"
        "class Base {\n\tpublic int x = 1;\n\tpublic void __del__() {\n\t\tself.x = 0;\n\t}\n}\n",
        encoding="utf-8",
    )
    (src_a / "Child.btrc").write_text(
        'import "./Base.btrc";\n@Trace\nclass Child extends Base {\n\tpublic int value() {\n\t\treturn self.x + 1;\n\t}\n}\n',
        encoding="utf-8",
    )
    (src_a / "Main.btrc").write_text(
        'import "./Child.btrc";\nint main() {\n\tChild c = Child();\n\treturn c.value() - 2;\n}\n',
        encoding="utf-8",
    )
    a0, _, _ = _run_compile(frontend, request, src_a, "Main.btrc", tmp_path / "a0", cache_a)
    assert a0.returncode == 0, a0.stderr
    (src_a / "Main.btrc").write_text(
        'import "./Child.btrc";\nint main() {\n\tChild c = Child();\n\treturn c.value() - 1 - 1;\n}\n',
        encoding="utf-8",
    )
    a1, a1_units, a1_primary = _run_compile(frontend, request, src_a, "Main.btrc", tmp_path / "a1", cache_a)
    assert a1.returncode == 0, a1.stderr
    mod = _parse_modular(a1.stderr)
    assert mod is not None and mod[0] == 1 and mod[1] >= 2, a1.stderr
    a_clean, ac_units, ac_primary = _run_compile(
        frontend, request, src_a, "Main.btrc", tmp_path / "ac", tmp_path / "cache_ac"
    )
    assert a_clean.returncode == 0, a_clean.stderr
    assert a1_units == ac_units and a1_primary == ac_primary
