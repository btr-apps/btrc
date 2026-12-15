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
from pathlib import Path

import pytest

from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.modular import ModularGenerationRecord
from src.compiler.python.application.results import CompilerOptions
from tests.harness.module_records import RecordingCache
from tests.unit.python.test_module_record_interchange import (
    _driver,
    module_record_driver,  # noqa: F401
)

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
        "1",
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
    if frontend == "python":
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
    assert zero_units == cold_units and zero_primary == cold_primary

    # Leaf body edit: analyzes only Leaf, cuts off both Mid and Main, reuses Peer.
    (src / "Leaf.btrc").write_text("int leafValue() {\n\treturn 12;\n}\n", encoding="utf-8")
    leaf, leaf_units, leaf_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "leaf", cache, ["--no-stdlib"]
    )
    assert leaf.returncode == 0, leaf.stderr
    assert _parse_modular(leaf.stderr) == (1, 3, 2), leaf.stderr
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
    if frontend == "btrcc":
        assert _parse_units(rev.stderr) == (0, 4), rev.stderr
    clean_rev, clean_rev_units, clean_rev_primary = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "clean_rev", tmp_path / "cache_clean_rev", ["--no-stdlib"]
    )
    assert clean_rev.returncode == 0, clean_rev.stderr
    assert rev_units == clean_rev_units
    assert rev_primary == clean_rev_primary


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
        "group-interface-v2",
        "group-summary-v2",
        "modular-generation-v2",
        "modular-latest-v2",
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


def test_entry_hashes_transfer_across_compilers(tmp_path: Path, module_record_driver: Path) -> None:  # noqa: F811
    """Both directions reuse a transitive importer after a real caller changes."""
    root = tmp_path.resolve()
    src = root / "src"
    _write_dag(src)
    main = src / "Main.btrc"
    leaf = src / "Leaf.btrc"

    def write(value: int) -> None:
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
    assert again.profile["m2-analyze(modular-analysis=analyzed:2,reused:2,early-cutoff:1)"] > 0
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
