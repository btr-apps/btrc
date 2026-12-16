"""Per-instance generic caching, fragment assembly, and cross-compiler parity (M3-B)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.application.modular import ModularGenerationRecord
from src.compiler.python.application.modules import ModuleUnitCompiler, ProgramInterface
from src.compiler.python.backend.c_emitter import FragmentPayload
from src.compiler.python.syntax.ast.codec import AstCanonicalRenderer
from src.compiler.python.syntax.ast.generated import FieldDef, StructDecl, TypeExpr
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


def test_checked_queries_import_one_descriptor_per_closed_class(tmp_path, immutable_btrcc):
    """Typed<string> is only queried. No constructor call can keep its descriptor alive."""
    root = tmp_path.resolve()
    package = root / "entries"
    (package / "src").mkdir(parents=True)
    (package / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "entries"\nexports = ["Provider"]\n'
    )
    (package / "src/Provider.btrc").write_text("""interface IEntry { int code(); }
class Plain implements IEntry {
    public Plain() {}
    public int code() { return 3; }
}
class Typed<T> implements IEntry {
    public T value;
    public Typed(T value) { self.value = value; }
    public int code() { return 7; }
}
IEntry plainEntry() { return new Plain(); }
IEntry typedEntry() { return new Typed<int>(8); }
""")
    (root / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "consumer"\n[dependencies]\nentries = { path = "entries" }\n'
    )
    source = root / "src"
    source.mkdir()
    (source / "Query.btrc").write_text("""import entries.Provider;
class Query {
    public IEntry entry;
    public Query(IEntry entry) { self.entry = entry; }
    public Typed<T>? find<T>() { return (Typed<T>?)self.entry; }
    public int result() {
        Plain? plain = (Plain?)self.entry;
        Typed<int>? typed = self.find<int>();
        if (self.find<string>() != null) { return -1; }
        if (plain != null && typed == null) { return plain.code(); }
        if (typed != null && plain == null) { return typed.value; }
        return -2;
    }
}
""")
    main = source / "Main.btrc"
    main.write_text("""import entries.Provider;
import "./Query.btrc";
int main() {
    Query first = new Query(plainEntry());
    Query second = new Query(typedEntry());
    return first.result() == 3 && second.result() == 8 ? 0 : 1;
}
""")
    reference, _ = _run_cli(
        [sys.executable, "-m", "src.compiler.python.main"],
        main,
        root / "reference",
        root / "py-cache",
        jobs=1,
        extra_args=("--no-stdlib",),
    )
    units, _ = _run_cli(
        [str(immutable_btrcc)], main, root / "selfhost", root / "cc-cache", extra_args=("--no-stdlib",)
    )
    assert units == reference
    (consumer,) = [body for name, body in units.items() if name.endswith(".c") and "Query" in name]
    for target in ("Plain", "btrc_Typed_int", "btrc_Typed_string"):
        symbol = f"__btrc_{target}_arc_type".encode()
        declaration = b"const __btrc_arc_type " + symbol
        (header,) = [
            name for name, body in units.items() if name.endswith(".h") and b"extern " + declaration + b";" in body
        ]
        assert f'#include "{header}"'.encode() in consumer
        assert b"&" + symbol in consumer
        (owner,) = [name for name, body in units.items() if name.endswith(".c") and declaration + b" =" in body]
        assert "Provider" in owner
    _compile_and_run_c(units, root / "run")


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


def test_generic_layout_closure_is_shared_only_for_the_same_declared_roots():
    outer = StructDecl(name="Outer", fields=[FieldDef(name="part", type=TypeExpr(base="struct Inner"))])
    declarations = {d.name: [d] for d in (outer, StructDecl(name="Inner"), StructDecl(name="Other"))}
    layouts = {}
    digests = {}
    renderer = AstCanonicalRenderer.interface_renderer(ProgramInterface.callable_body)

    def rows(*names, owners=()):
        return ModuleUnitCompiler._type_arg_rows(
            [TypeExpr(base=name) for name in names],
            owners,
            {},
            declarations,
            frozenset(),
            ProgramInterface(),
            {},
            renderer,
            digests,
            layouts,
        )

    both = rows("Other", "Outer", "int")
    assert [row.split(":")[0] for row in both] == ["Inner", "Other", "Outer"]
    # A method adds its owner to the same root set as a class specialization.
    assert rows("struct Outer", "long", "Outer", owners=("Other",)) is both
    assert [row.split(":")[0] for row in rows("Outer")] == ["Inner", "Outer"]
    assert rows("int") == []


@pytest.mark.parametrize("owner", ["struct", "class"])
def test_nested_record_layout_edit_invalidates_only_the_enclosing_argument(tmp_path, immutable_btrcc, owner):
    root = tmp_path.resolve()
    (root / "Box.btrc").write_text("""class Box<T> {
    public T item;
    public Box(T item) { self.item = item; }
    public T unwrap() { return self.item; }
}
class Snapshot<T> {
    public T value;
    public Snapshot(T value) { self.value = value; }
    public T read() { return self.value; }
}
""")
    inner = root / "Coordinates.btrc"
    inner.write_text("struct Pair { int left; int right; };\n")
    if owner == "struct":
        envelope = "struct Envelope { Pair point; };"
        value = "{{3, 7}}"
    else:
        envelope = "class Envelope { public Pair point; public Envelope() { Pair p = {3, 7}; self.point = p; } }"
        value = "Envelope()"
    (root / "Envelope.btrc").write_text(f'import "./Coordinates.btrc";\n{envelope}\n')
    main = root / "Main.btrc"
    main.write_text(f"""import "./Box.btrc";
import "./Envelope.btrc";
int main() {{
    Envelope value = {value};
    Box<Envelope> holder = Box(value);
    Snapshot<Envelope> snapshot = Snapshot(value);
    Box<int> peer = Box(4);
    return holder.unwrap().point.left + snapshot.read().point.left + peer.unwrap();
}}
""")
    compiler = [str(immutable_btrcc)]
    cache = root / "cache"
    cold, _ = _run_cli(compiler, main, root / "cold", cache, jobs=2)
    _compile_and_run_c(cold, root / "run-cold", expected_exit=10)
    inner.write_text("struct Pair { int right; int left; };\n")
    edited, log = _run_cli(compiler, main, root / "edited", cache, jobs=2, timing=True)
    # Both templates share the Envelope layout closure. Each specialization
    # must still bind the nested Pair, while Box<int> remains independent.
    assert _parse_instance_store(log) == (2, 1), log
    python = [sys.executable, "-m", "src.compiler.python.main"]
    clean, _ = _run_cli(python, main, root / "clean", root / "fresh", jobs=2)
    assert edited == clean
    _compile_and_run_c(edited, root / "run-edited", expected_exit=18)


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
        arguments = generation.type_argument_groups[str(base)]
        assert set(arguments) == {"BaseModel"} and len(arguments["BaseModel"]) == 64
        replayed = ModularGenerationRecord.from_text(generation.to_text())
        assert replayed is not None and replayed.type_argument_groups == generation.type_argument_groups
        broken = generation.to_text().replace(arguments["BaseModel"], "truncated", 1)
        assert ModularGenerationRecord.from_text(broken) is None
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


def _specializations(records):
    return {key: row for key, row in records.items() if row[0].startswith("btrc-fragment-record\t")}


def test_instance_headers_follow_the_argument_owner_across_apps(tmp_path, module_record_driver):
    root = tmp_path.resolve()
    (root / "Shared.btrc").write_text("""class Box<T> {
    public T item;
    public Box(T value) { self.item = value; }
    public T get() { return self.item; }
    public U echo<U>(U value) { return value; }
}
""")
    declaration = """class Payload {
    public int value;
    public Payload() { self.value = 3; }
    public int read() { return self.value + 1; }
}
"""
    for name in ("First", "Second"):
        app = root / name
        app.mkdir()
        (app / "Model.btrc").write_text(declaration)
        (app / "Main.btrc").write_text("""import "../Shared.btrc";
import "./Model.btrc";
int main() {
    Box<int> common = Box(2);
    Box<Payload> local = Box(Payload());
    Payload echo = common.echo(local.get());
    return echo.read() + common.get() - 6;
}
""")

    first = root / "First" / "Main.btrc"
    second = root / "Second" / "Main.btrc"
    producer = _selfhost(module_record_driver, first, root / "producer")["records"]
    fresh = _selfhost(module_record_driver, second, root / "fresh")
    reference, combined = _reference(second, root / "reference", producer)
    first_rows = _specializations(producer)
    second_rows = _specializations(fresh["records"])
    # Only Box<int> is independent of the app's model. Both Box<Payload>
    # and the generic echo method need the second app's Model header.
    (common,) = first_rows.keys() & second_rows.keys()
    moved = second_rows.keys() - first_rows.keys()
    assert any("#inst:class:" in second_rows[key][0] for key in moved)
    assert any("#inst:method:" in second_rows[key][0] for key in moved)
    assert combined[common] is producer[common]
    assert _specializations(combined) == {**first_rows, **second_rows}
    assert list(reference.c_units) == fresh["units"]
    assert dict(zip(reference.c_header_names, reference.c_headers, strict=True)) == fresh["headers"]
    assert reference.c_source == fresh["output"]

    model = second.parent / "Model.btrc"
    model.write_text(declaration.replace("+ 1", "+ 2"))
    private, after = _reference(second, root / "private", combined)
    assert all(after[key] is combined[key] for key in second_rows)
    assert list(private.c_units) == _selfhost(module_record_driver, second, root / "private-fresh")["units"]
    model.write_text(declaration.replace("public int value;", "public int stamp; public int value;"))
    changed = _selfhost(module_record_driver, second, root / "changed", after)
    clean, clean_store = _reference(second, root / "changed-fresh")
    assert _specializations(clean_store).keys() & second_rows.keys() == {common}
    assert list(clean.c_units) == changed["units"]
    assert dict(zip(clean.c_header_names, clean.c_headers, strict=True)) == changed["headers"]
    model.write_text(declaration)
    reverted, final = _reference(second, root / "reverted", changed["records"])
    assert all(final[key] is changed["records"][key] for key in second_rows)
    assert list(reverted.c_units) == fresh["units"]
    assert dict(zip(reverted.c_header_names, reverted.c_headers, strict=True)) == fresh["headers"]


def test_mixed_specializations_retain_each_program_prologue(tmp_path, module_record_driver):
    root = tmp_path.resolve()
    (root / "Shared.btrc").write_text("""int offset() { return 2; }
class Cell<T> {
    public T value;
    public Cell(T value) { self.value = value; }
}
""")
    for name, limit in (("One", 1), ("Two", 2), ("Again", 1)):
        (root / f"{name}.btrc").write_text(
            f'#define LOCAL_LIMIT {limit}\nimport "./Shared.btrc";\n'
            "int main() { Cell<int> c = Cell(3); return c.value - offset() - LOCAL_LIMIT; }\n"
        )
    one = _selfhost(module_record_driver, root / "One.btrc", root / "one")["records"]
    _, both = _reference(root / "Two.btrc", root / "two", one)
    first = _specializations(one)
    assert len(first) == 2
    assert len(_specializations(both)) == 2 * len(first)
    assert all(both[key] is one[key] for key in first)
    # Force fragment lookup instead of a whole-shard hit.
    fragments = {key: row for key, row in both.items() if row[0] == "unit-header-v1"}
    fragments.update(_specializations(both))
    again, replayed = _reference(root / "Again.btrc", root / "again", fragments)
    assert all(replayed[key] is one[key] for key in first)
    clean = _selfhost(module_record_driver, root / "Again.btrc", root / "fresh")
    assert list(again.c_units) == clean["units"]
    assert dict(zip(again.c_header_names, again.c_headers, strict=True)) == clean["headers"]

    # A valid lookup key cannot substitute for the final set of headers
    # after empty owners are removed from the graph.
    (instance,) = (key for key in first if "#inst:class:" in first[key][0])
    bad = list(first[instance])
    bad[0], count = re.subn(r"declaration-digest\t[0-9a-f]{64}", "declaration-digest\t" + "0" * 64, bad[0])
    assert count == 1
    stale = {**fragments, instance: bad}
    _, repaired = _reference(root / "Again.btrc", root / "repaired", stale)
    assert repaired[instance] == first[instance]
    repaired_cc = _selfhost(module_record_driver, root / "Again.btrc", root / "repaired-cc", stale)
    assert repaired_cc["records"][instance] == first[instance]


def test_shared_owner_reuses_only_unchanged_template_bodies(tmp_path, module_record_driver):
    root = tmp_path.resolve()
    library = root / "Library.btrc"
    original = """int offset(int n = 2) { return n + 1; }
class Cell<T> {
    public T value;
    public Cell(T value) { self.value = value; }
    public int cost() { return offset() + 1; }
    public U echo<U>(U value, U alternate) { return value; }
}
class Peer<T> {
    public T item;
    public Peer(T item) { self.item = item; }
    public int code() { return 7; }
}
"""
    library.write_text(original)
    for name in ("First", "Second"):
        (root / f"{name}.btrc").write_text("""import "./Library.btrc";
int main() {
    Cell<int> cell = Cell(1);
    Peer<long> peer = Peer(2L);
    try {
        if (peer.code() < 0) { throw "negative"; }
        return cell.cost() + peer.code() - cell.echo(11, 12);
    }
    catch (string err) { return 1; }
    return 2;
}
""")
    first, second = root / "First.btrc", root / "Second.btrc"
    producer = _selfhost(module_record_driver, first, root / "producer")["records"]
    before = _specializations(producer)
    (base,) = (k for k, row in before.items() if "#inst:base\n" in row[0])
    (cell,) = (k for k, row in before.items() if "#inst:class:btrc_Cell_" in row[0])
    (peer,) = (k for k, row in before.items() if "#inst:class:btrc_Peer_" in row[0])
    (echo,) = (k for k, row in before.items() if "#inst:method:" in row[0])

    def edit(label, text, prior):
        library.write_text(text)
        warm, stored = _reference(second, root / label, prior)
        clean = _selfhost(module_record_driver, second, root / f"{label}-clean")
        assert warm.c_source == clean["output"]
        assert list(warm.c_units) == clean["units"]
        assert dict(zip(warm.c_header_names, warm.c_headers, strict=True)) == clean["headers"]
        fresh = _specializations(clean["records"])
        assert {key: stored[key] for key in fresh} == fresh
        return stored, fresh

    # A change to the body of a callable used by the template changes its
    # base unit, but neither its signature nor its inferred effect.
    private_text = original.replace("n + 1", "n + 2")
    private, fresh = edit("private", private_text, producer)
    assert base not in fresh
    assert all(private[key] is before[key] for key in (cell, peer, echo))

    sibling, fresh = edit("sibling", private_text.replace("return 7", "return 9"), private)
    assert peer not in fresh
    assert all(sibling[key] is before[key] for key in (cell, echo))
    changed, fresh = edit("method", original.replace("return value;", "return alternate;"), sibling)
    assert echo not in fresh
    assert all(changed[key] is before[key] for key in (cell, peer))
    ordinary, fresh = edit("ordinary", original.replace("offset() + 1", "offset() + 2"), changed)
    assert cell not in fresh
    assert all(ordinary[key] is before[key] for key in (echo, peer))

    # Whole-owner hits must not mask the fragment lookup on revert.
    fragments = {key: row for key, row in ordinary.items() if row[0] == "unit-header-v1"}
    fragments.update(_specializations(ordinary))
    reverted, fresh = edit("revert", original, fragments)
    assert all(reverted[key] is before[key] for key in before)
    assert fresh == before

    _, fresh = edit("layout", original.replace("public T value;", "public int stamp; public T value;"), reverted)
    assert cell not in fresh and echo not in fresh
    _, fresh = edit("default", original.replace("n = 2", "n = 5"), reverted)
    assert cell not in fresh
    # Same declared signature, different inferred error propagation. The
    # existing effect solver must reject the old fragment even on a key hit.
    throwing = original.replace("return n + 1;", 'if (n == 2) { throw "failed"; } return n + 1;')
    effected, fresh = edit("throwing", throwing, reverted)
    assert effected[cell] is not before[cell]
    assert effected[peer] is before[peer]
    restored = _selfhost(module_record_driver, second, root / "replay", reverted)
    assert {key: restored["records"][key] for key in fresh} == fresh


def test_imported_template_projection_requires_complete_unambiguous_evidence():
    from src.compiler.python.syntax.ast.generated import Block, ClassDecl, IntLiteral, MethodDecl, ReturnStmt

    value = IntLiteral(value=7)
    method = MethodDecl(
        access="public",
        name="code",
        return_type=TypeExpr(base="int"),
        body=Block(statements=[ReturnStmt(value=value)]),
    )
    peer = ClassDecl(name="Peer", generic_params=["T"], members=[method])
    interfaces = ProgramInterface()
    facts = {"templates": {"Utility": [peer]}, "active_templates": set()}

    def capture(*declarations):
        header = interfaces.header(declarations)
        interfaces.group_headers = {"group:Utility": header}
        interfaces.group_digests = {"group:Utility": interfaces.header_digest(header)}

    def projection():
        return ModuleUnitCompiler._template_projection("Utility", facts, interfaces, imported=True).interface

    capture(peer)
    initial = projection()
    assert initial
    value.value = 8
    assert not projection()  # The analyzed declaration no longer matches the captured body.
    capture(peer)
    assert projection() == initial
    interfaces.group_headers["group:Utility"] += "20:truncated"
    assert not projection()
    capture(peer, peer)
    assert not projection()
    capture(peer)
    facts["active_templates"].add("Peer")
    assert not projection()
    facts["active_templates"].clear()
    method.is_noalloc = True
    capture(peer)
    assert not projection()


def test_instance_keys_project_inactive_templates_through_imports(tmp_path, module_record_driver):
    root = tmp_path.resolve()
    supplier = root / "Supplier.btrc"
    original = """int offset(int n = 2) { return n + 1; }
class Peer<T> {
    public T value;
    public Peer(T value) { self.value = value; }
    public int code() { return 7; }
}
"""
    supplier.write_text(original)
    (root / "Bridge.btrc").write_text('import "./Supplier.btrc";\nint readOffset() { return offset(); }\n')
    (root / "Library.btrc").write_text("""import "./Bridge.btrc";
class Cell<T> {
    public T value;
    public Cell(T value) { self.value = value; }
    public int cost() { return readOffset(); }
    public U echo<U>(U value) { return value; }
}
""")
    first, second = root / "First.btrc", root / "Second.btrc"
    main = """import "./Library.btrc";
int main() {
    Cell<int> cell = Cell(1);
    return cell.echo(cell.cost()) - 3;
}
"""
    first.write_text(main)
    second.write_text(main)
    rows = _selfhost(module_record_driver, first, root / "first")["records"]

    def cell_keys(records):
        instances = _specializations(records)
        (cell,) = (key for key, row in instances.items() if "#inst:class:btrc_Cell_" in row[0])
        (echo,) = (key for key, row in instances.items() if "#inst:method:" in row[0])
        return {cell, echo}

    keys = cell_keys(rows)
    # An assembled unit hit would hide the instance lookup.
    fragments = {key: row for key, row in rows.items() if row[0] == "unit-header-v1" or key in keys}

    def compare(label, text, prior, entry=second):
        supplier.write_text(text)
        warm, stored = _reference(entry, root / label, prior)
        fresh = _selfhost(module_record_driver, entry, root / f"{label}-clean")
        assert warm.c_source == fresh["output"]
        assert list(warm.c_units) == fresh["units"]
        assert dict(zip(warm.c_header_names, warm.c_headers, strict=True)) == fresh["headers"]
        expected = _specializations(fresh["records"])
        assert {key: stored[key] for key in expected} == expected
        return stored, cell_keys(expected)

    edited = original.replace("return 7", "return 8")
    restored, hits = compare("private", edited, fragments)
    assert hits == keys and all(restored[key] is rows[key] for key in keys)
    _, hits = compare("layout", edited.replace("public T value;", "public int stamp; public T value;"), fragments)
    assert keys.isdisjoint(hits)
    _, hits = compare("default", edited.replace("n = 2", "n = 5"), fragments)
    assert keys.isdisjoint(hits)
    _, hits = compare("reverted", original, fragments)
    assert hits == keys

    # A third entry point creates a specialization of the imported template.
    # Its implementation is now a required input, even behind the bridge.
    third = root / "Third.btrc"
    third.write_text(
        'import "./Supplier.btrc";\n'
        + main.replace("return cell.", "Peer<int> p = Peer(1); return p.code() + cell.")
    )
    active, live = compare("active", original, fragments, third)
    assert keys.isdisjoint(live)
    _, changed = compare("active-edit", edited, active, third)
    assert live.isdisjoint(changed)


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
