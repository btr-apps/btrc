"""Per-instance generic caching, fragment assembly, and cross-compiler parity (M3-B)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.application.modular import ModularGenerationRecord
from src.compiler.python.backend.c_emitter import FragmentPayload
from tests.harness.toolchains import configured_c_compiler
from tests.unit.python.test_module_program_facts import _reference, _run_units, _selfhost
from tests.unit.python.test_module_record_interchange import module_record_driver as module_record_driver

ROOT = Path(__file__).resolve().parents[3]
_INSTANCE_STORE_RE = re.compile(r"\binstance-store=lowered:(\d+),reused:(\d+)\b")


def _run_cli(
    command: list[str],
    source: Path,
    out_dir: Path,
    cache_dir: Path,
    *,
    jobs: int = 2,
    extra_args: tuple[str, ...] = (),
    timing: bool = False,
) -> tuple[dict[str, bytes], str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "BTRC_CACHE_DIR": str(cache_dir), "PYTHONPATH": str(ROOT)}
    if timing:
        env["BTRC_TIMING"] = "1"
    else:
        env.pop("BTRC_TIMING", None)
    completed = subprocess.run(
        [
            *command,
            "--strict-imports",
            "--module-units",
            "--jobs",
            str(jobs),
            *extra_args,
            "--emit-units",
            str(out_dir / "program"),
            str(source),
            "-o",
            str(out_dir / "program.c"),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert completed.returncode == 0, completed.stderr
    units = {unit.name: unit.read_bytes() for unit in sorted(out_dir.glob("program*.c"))}
    for header in sorted(out_dir.glob("*.h")):
        units[header.name] = header.read_bytes()
    assert "program.c" in units
    return units, completed.stderr


def _parse_instance_store(stderr: str) -> tuple[int, int]:
    match = _INSTANCE_STORE_RE.search(stderr)
    assert match is not None, f"missing instance-store counter in timing output:\n{stderr}"
    return int(match.group(1)), int(match.group(2))


def _compile_and_run_c(units: dict[str, bytes], work_dir: Path, *, expected_exit: int = 0) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    sources = []
    for name, content in sorted(units.items()):
        path = work_dir / name
        path.write_bytes(content)
        if name.endswith(".c"):
            sources.append(str(path))
    binary = work_dir / "program"
    compiled = subprocess.run(
        [
            *configured_c_compiler(),
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            *sources,
            "-o",
            str(binary),
            "-lm",
            "-lpthread",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert compiled.returncode == 0, compiled.stderr
    ran = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
    assert (ran.returncode, ran.stderr) == (expected_exit, ""), (ran.returncode, ran.stdout, ran.stderr)


def test_fragment_payload_round_trip_and_corruption_rejection():
    payload = FragmentPayload(
        exported=("entry_sym", "other_sym"),
        extra_includes=("0:local.h", "1:stdint.h"),
        local_forwards={"S": "typedef struct S S;"},
        local_enums={"E": "enum { E = 1 };\n\n"},
        local_fnptrs={"F": "typedef void (*F)(void);\n\n"},
        local_decls={"fn": "static void fn(void);"},
        local_globals={"g": "static int g = 0;"},
        local_fn_defs={"fn": "static void fn(void) { /* é:数据 */ }\n\n"},
        own_types="struct S { int x; };\n\n",
        own_gpu="",
        own_globals="int pub = 7;\n\n",
        own_objc_iface="",
        own_objc_impl="",
        own_functions="int use_s(void) { return pub; }\n\n",
    )
    encoded = payload.encode()
    assert FragmentPayload.decode(encoded) == payload
    assert FragmentPayload.decode(encoded[:-1]) is None
    assert FragmentPayload.decode(encoded + "extra") is None
    assert FragmentPayload.decode("wrong-header\n" + encoded) is None
    assert FragmentPayload.decode(encoded.replace("own-functions\t", "own-functions\t999999")) is None


def test_adding_new_instance_lowers_only_new_instance_and_matches_clean(tmp_path, immutable_btrcc):
    root = tmp_path.resolve()
    declarations = "".join(f"class Leaf{i} {{ public int v = {i}; }}\n" for i in range(36))
    vectors = "".join(f"    Vector<Leaf{i}> v{i} = [];\n" for i in range(36))
    lengths = " + ".join(f"v{i}.length" for i in range(36))
    main = root / "Main.btrc"
    base_source = (
        "import Library.Core.Collections.Vector;\n"
        + declarations
        + "int main() {\n"
        + vectors
        + f"    return {lengths};\n}}\n"
    )
    main.write_text(base_source, encoding="utf-8")

    btrcc_cmd = [str(immutable_btrcc)]
    py_cmd = [sys.executable, "-m", "src.compiler.python.main"]
    cache_btrcc = root / "cache-btrcc"
    cache_py = root / "cache-py"

    cold_units, cold_err = _run_cli(btrcc_cmd, main, root / "cold", cache_btrcc, jobs=2, timing=True)
    cold_lowered, cold_reused = _parse_instance_store(cold_err)
    assert cold_lowered >= 36 and cold_reused == 0
    vector_shards_before = {k: v for k, v in cold_units.items() if ".unit-Vector-" in k}
    assert len(vector_shards_before) >= 2

    # Warm no-op hits whole shards without expanding any fragments.
    warm_units, warm_err = _run_cli(btrcc_cmd, main, root / "warm", cache_btrcc, jobs=2, timing=True)
    assert warm_units == cold_units
    assert _INSTANCE_STORE_RE.search(warm_err) is None

    # Adding one new Vector<ExtraLeaf> lowers only that single instance and
    # leaves sibling shards as whole-shard hits.
    edited_source = (
        "import Library.Core.Collections.Vector;\n"
        + declarations
        + "class ExtraLeaf { public int v = 99; }\n"
        + "int main() {\n"
        + vectors
        + "    Vector<ExtraLeaf> extra = [ExtraLeaf()];\n"
        + f"    return {lengths} + extra.length - 1;\n}}\n"
    )
    main.write_text(edited_source, encoding="utf-8")

    inc_units, inc_err = _run_cli(btrcc_cmd, main, root / "inc", cache_btrcc, jobs=2, timing=True)
    inc_lowered, inc_reused = _parse_instance_store(inc_err)
    assert inc_lowered == 1, inc_err
    assert inc_reused >= 1, inc_err

    # Untouched Vector shards are byte-identical to before the edit.
    vector_shards_after = {k: v for k, v in inc_units.items() if ".unit-Vector-" in k}
    changed_shards = [k for k in vector_shards_after if vector_shards_after[k] != vector_shards_before.get(k)]
    assert len(changed_shards) == 1

    # Incremental output is byte-identical to a clean build and to btrcpy.
    clean_units, _ = _run_cli(btrcc_cmd, main, root / "clean", root / "cache-clean", jobs=2)
    assert inc_units == clean_units

    py_units, _ = _run_cli(py_cmd, main, root / "py", cache_py, jobs=2)
    assert py_units == clean_units

    _compile_and_run_c(inc_units, root / "run")


def test_signature_edit_invalidates_only_matching_type_argument_instance(tmp_path, immutable_btrcc):
    root = tmp_path.resolve()
    box = root / "Box.btrc"
    box.write_text(
        """class Box<T> {
    public T item;
    public Box(T item) { self.item = item; }
    public T unwrap() { return self.item; }
}
""",
        encoding="utf-8",
    )
    models = root / "Models.btrc"
    original_models = """class Alpha {
    public int value;
    public Alpha(int value = 1) { self.value = value; }
}
class Child extends Alpha {
    public Child(int value = 2) { self.value = value; }
}
class Beta {
    public int tag;
    public Beta(int tag = 3) { self.tag = tag; }
}
"""
    models.write_text(original_models, encoding="utf-8")
    main = root / "Main.btrc"
    main.write_text(
        """import "./Box.btrc";
import "./Models.btrc";
int main() {
    Box<Alpha> a = Box(Alpha());
    Box<Child> c = Box(Child());
    Box<Beta> b = Box(Beta());
    return (a.unwrap().value + c.unwrap().value + b.unwrap().tag) - 6;
}
""",
        encoding="utf-8",
    )

    btrcc_cmd = [str(immutable_btrcc)]
    py_cmd = [sys.executable, "-m", "src.compiler.python.main"]
    cache = root / "cache"

    cold_units, _ = _run_cli(btrcc_cmd, main, root / "cold", cache, jobs=2, timing=True)
    _compile_and_run_c(cold_units, root / "run-cold")

    # Edit Alpha's signature (adding a field); Beta in the same file is untouched.
    models.write_text(
        original_models.replace("public int value;", "public int value;\n    public int extra = 0;"),
        encoding="utf-8",
    )
    edited_units, edited_err = _run_cli(btrcc_cmd, main, root / "edited", cache, jobs=2, timing=True)
    lowered, reused = _parse_instance_store(edited_err)
    # Box<Alpha> and Box<Child> relower; Box<Beta> is reused from Instance Store.
    assert (lowered, reused) == (2, 1), edited_err

    clean_units, _ = _run_cli(btrcc_cmd, main, root / "clean", root / "cache-clean", jobs=2)
    assert edited_units == clean_units

    py_units, _ = _run_cli(py_cmd, main, root / "py", root / "cache-py", jobs=2)
    assert py_units == clean_units
    _compile_and_run_c(edited_units, root / "run-edited")


def test_superclass_layout_edit_invalidates_only_the_derived_argument(tmp_path, monkeypatch, module_record_driver):
    root = tmp_path.resolve()
    monkeypatch.setenv("BTRC_CACHE_DIR", str(root / "cache"))
    (root / "Box.btrc").write_text("""class Box<T> {
    public T item;
    public Box(T item) { self.item = item; }
    public T unwrap() { return self.item; }
}
""")
    base = root / "BaseModel.btrc"
    base.write_text("class BaseModel { public int value; public BaseModel() {} }\n")
    (root / "Child.btrc").write_text(
        'import "./BaseModel.btrc";\nclass Child extends BaseModel { public Child() { self.value = 2; } }\n'
    )
    (root / "Peer.btrc").write_text("class Peer { public int value = 3; public Peer() {} }\n")
    main = root / "Main.btrc"
    main.write_text("""import "./Box.btrc";
import "./Child.btrc";
import "./Peer.btrc";
int main() {
    Box<Child> child = Box(Child());
    Box<Peer> peer = Box(Peer());
    return child.unwrap().value + peer.unwrap().value - 5;
}
""")

    def fragments(records):
        return {key: row for key, row in records.items() if row[0].startswith("btrc-fragment-record\t")}

    _, cold_py = _reference(main, root / "cold-py")
    cold_cc = _selfhost(module_record_driver, main, root / "cold-cc")["records"]
    for records in (cold_py, cold_cc):
        (generation_text,) = (row[1] for row in records.values() if row[0] == ModularGenerationRecord.RECORD_KIND)
        generation = ModularGenerationRecord.from_text(generation_text)
        assert generation is not None
        assert str(base) in generation.type_argument_groups
        assert any("Child" in demand for demand in generation.program_generic_instances)
        assert all("BaseModel" not in demand for demand in generation.program_generic_instances)

    # The constructor, child and template sources stay fixed. Only the inherited layout moves.
    base.write_text(base.read_text().replace("public int value", "public int prefix = 1; public int value"))
    edited_py, updated = _reference(main, root / "edited-py", cold_cc)
    edited_cc = _selfhost(module_record_driver, main, root / "edited-cc", cold_py)
    clean = _selfhost(module_record_driver, main, root / "clean")

    before, after = fragments(cold_cc), fragments(clean["records"])
    assert fragments(cold_py) == before
    assert len(before) == len(after) == 2
    (stable,) = before.keys() & after.keys()
    (changed,) = after.keys() - before.keys()
    assert "#inst:class:btrc_Box_Peer_p1\n" in before[stable][0]
    assert "#inst:class:btrc_Box_Child_p1\n" in after[changed][0]
    assert fragments(updated) == fragments(edited_cc["records"]) == {**before, **after}
    # RecordingCache replaces the row on each write. The peer came straight from btrcc.
    assert updated[stable] is cold_cc[stable]
    assert edited_py.c_source == edited_cc["output"] == clean["output"]
    assert list(edited_py.c_units) == edited_cc["units"] == clean["units"]
    headers = dict(zip(edited_py.c_header_names, edited_py.c_headers, strict=True))
    assert headers == edited_cc["headers"] == clean["headers"]
    _run_units(root / "run", edited_py.c_source, edited_py.c_units, headers=headers)


def test_mixed_template_and_nongeneric_file_caches_base_and_instances_independently(tmp_path, immutable_btrcc):
    root = tmp_path.resolve()
    mixed = root / "Mixed.btrc"
    mixed.write_text(
        """int baseOffset() { return 10; }
class Pair<T> {
    public T first;
    public Pair(T first) { self.first = first; }
    public T get() { return self.first; }
}
""",
        encoding="utf-8",
    )
    main = root / "Main.btrc"
    main.write_text(
        """import "./Mixed.btrc";
int main() {
    Pair<int> p1 = Pair(4);
    Pair<long> p2 = Pair(6L);
    return baseOffset() - (p1.get() + (int)p2.get());
}
""",
        encoding="utf-8",
    )

    btrcc_cmd = [str(immutable_btrcc)]
    cache = root / "cache"
    cold_units, cold_err = _run_cli(btrcc_cmd, main, root / "cold", cache, jobs=2, timing=True)
    # Cold lowers base + Pair<int> + Pair<long> = 3 fragments.
    assert _parse_instance_store(cold_err) == (3, 0), cold_err
    _compile_and_run_c(cold_units, root / "run-cold")

    # Adding Pair<double> reuses base + Pair<int> + Pair<long> (3 reused, 1 lowered).
    main.write_text(
        """import "./Mixed.btrc";
int main() {
    Pair<int> p1 = Pair(4);
    Pair<long> p2 = Pair(6L);
    Pair<double> p3 = Pair(1.0);
    return baseOffset() - (p1.get() + (int)p2.get()) + ((int)p3.get() - 1);
}
""",
        encoding="utf-8",
    )
    added_units, added_err = _run_cli(btrcc_cmd, main, root / "added", cache, jobs=2, timing=True)
    assert _parse_instance_store(added_err) == (1, 3), added_err

    clean_units, _ = _run_cli(btrcc_cmd, main, root / "clean", root / "cache-clean", jobs=2)
    assert added_units == clean_units
    _compile_and_run_c(added_units, root / "run-added")


def test_fragment_local_qualification_lambdas_generic_methods_throwing_and_weak(tmp_path, immutable_btrcc):
    root = tmp_path.resolve()
    lib = root / "Lib.btrc"
    lib.write_text(
        """class Mapper<T> {
    public T seed;
    public Mapper(T seed) { self.seed = seed; }
    public T applyTwice(T input) {
        var bump = (T x) => x;
        return bump(input);
    }
    public U combine<U>(U value, bool fail) {
        if (fail) { throw "boom"; }
        return value;
    }
}
""",
        encoding="utf-8",
    )
    main = root / "Main.btrc"
    main.write_text(
        """import "./Lib.btrc";
class BoxA { public int v; public BoxA(int v) { self.v = v; } }
class BoxB { public int v; public BoxB(int v) { self.v = v; } }
int main() {
    Mapper<int> mi = Mapper(1);
    Mapper<BoxA> ma = Mapper(BoxA(3));
    Mapper<BoxB> mb = Mapper(BoxB(4));
    int r = mi.applyTwice(1) + ma.applyTwice(BoxA(3)).v + mb.applyTwice(BoxB(4)).v;
    int c = mi.combine(2, false) + ma.combine(5, false);
    int caught = 0;
    try { (void)mb.combine(9, true); } catch (string err) { if (err == "boom") { caught = 1; } }
    return (r + c + caught) - 16;
}
""",
        encoding="utf-8",
    )

    btrcc_cmd = [str(immutable_btrcc)]
    py_cmd = [sys.executable, "-m", "src.compiler.python.main"]
    cache = root / "cache"

    # Both frontends agree byte-for-byte with --jobs 1 and --jobs 4 and --no-dce.
    btrcc_j1, _ = _run_cli(btrcc_cmd, main, root / "btrcc-j1", cache, jobs=1)
    btrcc_j4, _ = _run_cli(btrcc_cmd, main, root / "btrcc-j4", root / "cache-j4", jobs=4)
    py_j1, _ = _run_cli(py_cmd, main, root / "py-j1", root / "cache-py-j1", jobs=1)
    assert btrcc_j1 == btrcc_j4 == py_j1
    _compile_and_run_c(btrcc_j1, root / "run-default")

    btrcc_nodce, _ = _run_cli(
        btrcc_cmd,
        main,
        root / "btrcc-nodce",
        root / "cache-nodce",
        jobs=2,
        extra_args=("--no-stdlib", "--no-dce"),
    )
    py_nodce, _ = _run_cli(
        py_cmd,
        main,
        root / "py-nodce",
        root / "cache-py-nodce",
        jobs=2,
        extra_args=("--no-stdlib", "--no-dce"),
    )
    assert btrcc_nodce == py_nodce
    _compile_and_run_c(btrcc_nodce, root / "run-nodce")

    # Introducing weak Mapper<BoxA> invalidates the weak-detach fact and rebuilds cleanly.
    main.write_text(
        """import "./Lib.btrc";
class BoxA { public int v; public BoxA(int v) { self.v = v; } }
class BoxB { public int v; public BoxB(int v) { self.v = v; } }
int main() {
    Mapper<int> mi = Mapper(1);
    Mapper<BoxA> ma = Mapper(BoxA(3));
    weak Mapper<BoxA>? wm = ma;
    Mapper<BoxB> mb = Mapper(BoxB(4));
    int ok = wm != null ? 1 : 0;
    int r = mi.applyTwice(1) + ma.applyTwice(BoxA(3)).v + mb.applyTwice(BoxB(4)).v;
    int c = mi.combine(2, false) + ma.combine(5, false);
    return (r + c + ok) - 16;
}
""",
        encoding="utf-8",
    )
    weak_inc, _ = _run_cli(btrcc_cmd, main, root / "weak-inc", cache, jobs=2)
    weak_clean, _ = _run_cli(btrcc_cmd, main, root / "weak-clean", root / "cache-weak-clean", jobs=2)
    weak_py, _ = _run_cli(py_cmd, main, root / "weak-py", root / "cache-weak-py", jobs=2)
    assert weak_inc == weak_clean == weak_py
    _compile_and_run_c(weak_inc, root / "run-weak")


def test_debug_mode_resolves_fragment_line_resets_clean_and_incremental(tmp_path, immutable_btrcc):
    root = tmp_path.resolve()
    box = root / "Box.btrc"
    box.write_text(
        """class Box<T> {
    public T v;
    public Box(T v) { self.v = v; }
    public T get() { return self.v; }
}
""",
        encoding="utf-8",
    )
    main = root / "Main.btrc"
    main.write_text(
        """import "./Box.btrc";
int main() {
    Box<int> a = Box(3);
    return a.get() - 3;
}
""",
        encoding="utf-8",
    )

    btrcc_cmd = [str(immutable_btrcc)]
    py_cmd = [sys.executable, "-m", "src.compiler.python.main"]
    cache = root / "cache"
    # Same output prefix so --debug #line filenames match across cold, incremental, clean, and python.
    inc_dir = root / "out"
    _run_cli(btrcc_cmd, main, inc_dir, cache, jobs=2, extra_args=("--debug",))

    main.write_text(
        """import "./Box.btrc";
int main() {
    Box<int> a = Box(3);
    Box<long> b = Box(4L);
    return (a.get() + (int)b.get()) - 7;
}
""",
        encoding="utf-8",
    )
    for path in inc_dir.glob("program*.c"):
        path.unlink()
    inc_units, inc_err = _run_cli(btrcc_cmd, main, inc_dir, cache, jobs=2, extra_args=("--debug",), timing=True)
    assert _parse_instance_store(inc_err) == (1, 1), inc_err
    for text in inc_units.values():
        assert b"__BTRC_FRAG_CFILE__" not in text
        assert b"__btrc_frag_reset__" not in text

    for path in inc_dir.glob("program*.c"):
        path.unlink()
    clean_units, _ = _run_cli(btrcc_cmd, main, inc_dir, root / "cache-clean", jobs=2, extra_args=("--debug",))
    assert inc_units == clean_units

    for path in inc_dir.glob("program*.c"):
        path.unlink()
    py_units, _ = _run_cli(py_cmd, main, inc_dir, root / "cache-py", jobs=2, extra_args=("--debug",))
    assert py_units == clean_units
    _compile_and_run_c(inc_units, root / "run-debug")


@pytest.mark.parametrize("producer,consumer", [("python", "btrc"), ("btrc", "python")])
def test_cross_compiler_instance_store_interchange_and_corruption_recovery(
    tmp_path, monkeypatch, module_record_driver, producer, consumer
):
    monkeypatch.setenv("BTRC_CACHE_DIR", str(tmp_path / "cache"))
    shared = tmp_path / "Shared.btrc"
    shared.write_text(
        """class Box<T> {
    public T value;
    public Box(T value) { self.value = value; }
    public T get() { return self.value; }
}
""",
        encoding="utf-8",
    )
    main = tmp_path / "Main.btrc"
    main.write_text(
        """import "Shared.btrc";
int main() {
    Box<int> a = new Box<int>(3);
    Box<long> b = new Box<long>(4L);
    return (a.get() + (int)b.get()) - 7;
}
""",
        encoding="utf-8",
    )

    def run_frontend(frontend: str, name: str, records=None):
        if frontend == "btrc":
            return _selfhost(module_record_driver, main, tmp_path / name, records)
        result, stored = _reference(main, tmp_path / name, records)
        headers = {Path(name).name: t for name, t in zip(result.c_header_names, result.c_headers, strict=True)}
        return {"output": result.c_source, "units": result.c_units, "headers": headers, "records": stored}

    cold = run_frontend(producer, "cold")
    frag_keys = [k for k, v in cold["records"].items() if v[0].startswith("btrc-fragment-record\t")]
    assert len(frag_keys) == 2

    # Add a third specialization; the opposite compiler consumes the two cached
    # fragment records and produces output byte-identical to a fresh build.
    main.write_text(
        """import "Shared.btrc";
int main() {
    Box<int> a = new Box<int>(3);
    Box<long> b = new Box<long>(4L);
    Box<double> c = new Box<double>(2.0);
    return (a.get() + (int)b.get() + (int)c.get()) - 9;
}
""",
        encoding="utf-8",
    )
    interchanged = run_frontend(consumer, "interchanged", cold["records"])
    fresh = run_frontend(consumer, "fresh")
    assert (interchanged["output"], interchanged["units"], interchanged.get("headers")) == (
        fresh["output"],
        fresh["units"],
        fresh.get("headers"),
    )
    _run_units(
        tmp_path / "run-interchanged",
        interchanged["output"],
        interchanged["units"],
        headers=interchanged.get("headers"),
    )

    # Corrupting a cached fragment payload falls back cleanly and matches fresh output.
    corrupt_records = {k: list(v) for k, v in interchanged["records"].items()}
    for key in frag_keys:
        corrupt_records[key][1] = corrupt_records[key][1][:12] + "corrupt"
    recovered = run_frontend(consumer, "recovered", corrupt_records)
    assert (recovered["output"], recovered["units"], recovered.get("headers")) == (
        fresh["output"],
        fresh["units"],
        fresh.get("headers"),
    )
    _run_units(tmp_path / "run-recovered", recovered["output"], recovered["units"], headers=recovered.get("headers"))
