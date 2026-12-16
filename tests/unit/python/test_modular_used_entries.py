"""A signature change follows reads of the changed entry, including summary and negative dependencies."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.compiler.python.analyzer.reachability import StdlibReachability
from src.compiler.python.application.modular import (
    ModularAnalysisInputs,
    ModularCompiler,
    ModularEntryIndex,
    ModularGenerationRecord,
    ModularGroupReads,
    ModularGroupRecord,
)
from src.compiler.python.syntax.ast import generated as ast
from src.compiler.python.syntax.ast.summary_file import CallableSummary
from tests.unit.python.test_modular_headers import UNITS_RE, _compile_and_run, _parse_modular, _run_compile


def test_prior_or_incomplete_entry_indexes_miss():
    record = ModularGroupRecord(
        group="Group", symbol_names=["run"], symbol_files=["Group.btrc"], entry_shape="a" * 64, entry_hashes=["b" * 64]
    )
    generation = ModularGenerationRecord(group_records=[record])
    assert (
        ModularGenerationRecord.from_text(generation.to_text().replace("btrc-modgen-v13", "btrc-modgen-v12", 1)) is None
    )
    assert ModularGroupRecord.from_text(record.to_text().replace("btrc-modgrp-v5", "btrc-modgrp-v4", 1)) is None
    assert ModularGroupRecord.from_text(record.to_text()) == record
    methods = replace(record, method_names=["run.first", "run.second"], method_hashes=["c" * 64, "d" * 64])
    assert ModularGroupRecord.from_text(methods.to_text()) == methods
    for broken in (
        replace(methods, method_names=["run.first", "run.first"]),
        replace(methods, method_names=["run.first", "other.second"]),
        replace(methods, method_hashes=["c" * 64]),
        replace(methods, method_hashes=["c" * 64, "truncated"]),
    ):
        assert ModularGroupRecord.from_text(broken.to_text()) is None
    record.entry_hashes = []
    assert ModularGroupRecord.from_text(record.to_text()) is None


def test_only_direct_static_reads_can_omit_the_class_digest():
    direct = ast.FieldAccessExpr(obj=ast.Identifier(name="Pitch"), field="selected")
    methods = {"Pitch.selected", "Pitch.neutral"}
    names = set()
    StdlibReachability.mentioned_names(direct, names, methods)
    assert names == {"Pitch.selected", "selected"}
    for other in (
        replace(direct, optional=True),
        replace(direct, arrow=True),
        replace(direct, field="unknown"),
        ast.TypeExpr(base="Pitch"),
        ast.ClassDecl(name="Inherited", parent="Pitch"),
        direct.obj,
    ):
        names = set()
        StdlibReachability.mentioned_names([direct, other], names, methods)
        assert {"Pitch", "Pitch.selected"} <= names


@pytest.mark.parametrize("directives", [False, True])
@pytest.mark.parametrize("ambiguous", [False, True])
def test_indexed_names_match_scoped_lookup_across_sibling_owners(directives, ambiguous):
    source = ModularGroupRecord(
        group="Base",
        entry_shape="a" * 64,
        type_names=["Point", "Pitch"],
        qualifiable_names=["Pitch"],
        symbol_names=["Point", "Pitch", "overload", "other"],
        entry_hashes=["b" * 64, "c" * 64, "d" * 64, "e" * 64],
        method_names=["Pitch.selected"],
        method_hashes=["f" * 64],
    )
    sibling = replace(
        source,
        group="Sibling",
        symbol_names=["Point", "Pitch", "hidden", "extra"],
        method_names=["Pitch.missing"],
    )
    records = {item.group: item for item in (source, sibling)}
    entries = ModularEntryIndex()
    for item in records.values():
        entries.add(item)
    visible = {"Base", "Consumer"}
    if ambiguous:
        visible.add("Sibling")
    scan = SimpleNamespace(reached={"Consumer": frozenset(visible)})
    reads = ModularGroupReads(names={"Point", "hidden"}, receivers={"Pitch.selected", "Pitch.missing"})

    def bind(index):
        rec = ModularGroupRecord(
            group="Consumer",
            symbol_names=["overload"],
            entry_shape="a" * 64,
            entry_hashes=["b" * 64],
            preproc_texts=["#define SELECT 1"] if directives else [],
        )
        ModularCompiler._record_uses(rec, [], "", scan, records, reads, index)
        return rec

    projected = bind(entries)
    assert projected == bind(None)
    scoped = ModularEntryIndex()
    assert scoped.scope("Consumer", scan, records) is scoped
    assert bind(scoped) == projected
    assert {"Point", "Pitch.selected", "overload"} <= set(projected.used_entries)
    assert ("Pitch.missing" in projected.used_entries) is ambiguous
    assert ("Pitch" in projected.used_entries) is (directives or not ambiguous)
    assert ("hidden" in projected.used_entries) is ambiguous
    assert ("Point" in projected.exposed_entries) is (directives or ambiguous)
    assert ("other" in projected.used_entries) is directives


@pytest.mark.parametrize("bodies", [False, True])
def test_shared_key_rows_preserve_exact_group_and_entry_order(bodies):
    base = ModularGroupRecord(
        group="Base",
        source_digest="a" * 64,
        native_digest="b" * 64,
        entry_shape="c" * 64,
        symbol_names=["Point", "Tone", "other"],
        entry_hashes=["1" * 64, "2" * 64, "3" * 64],
        method_names=["Tone.select"],
        method_hashes=["4" * 64],
        interface_content_hash="d" * 64,
        btrs_digest="e" * 64,
    )
    sibling = replace(base, group="Sibling", method_hashes=["5" * 64])
    unread = replace(
        base,
        group="Café",
        symbol_names=["Note", "Rest", "extra"],
        method_names=["Note.select"],
    )
    via = ModularGroupRecord(
        group="Indirect",
        source_digest="f" * 64,
        interface_content_hash="6" * 64,
        btrs_digest="7" * 64,
        exposed_entries=["Point"],
    )
    consumer = ModularGroupRecord(group="Consumer", used_entries=["Tone.select"])
    records = {rec.group: rec for rec in (consumer, via, unread, sibling, base)}
    scan = SimpleNamespace(
        reached={"Consumer": frozenset(records)},
        source_digests={"Consumer": "8" * 64},
        native_digests={},
        import_edge_digests={},
    )

    def key(index=None):
        return ModularCompiler.group_analysis_key("ctx", "Consumer", scan, records, bodies, "", entries=index)

    entries = ModularEntryIndex()
    for rec in records.values():
        entries.add(rec)
    entries.prepare_keys()
    expected = key()
    assert expected and key(entries) == expected
    changed = replace(base, entry_hashes=["9" * 64, *base.entry_hashes[1:]], source_digest="0" * 64)
    records["Base"] = changed
    assert key(entries) == key() != expected
    records["Base"] = base
    if bodies:
        records["Indirect"] = replace(via, source_digest="0" * 64)
        assert key(entries) == key() != expected
        return
    records["Sibling"] = replace(sibling, method_hashes=["6" * 64])
    assert key(entries) == key() != expected
    records["Sibling"] = sibling
    # A replacement with the same name must never inherit a frozen row.
    records["Café"] = replace(unread, entry_shape="f" * 64)
    assert key(entries) == key() != expected
    records["Café"] = unread

    # After binding, the key of an untouched owner only needs its
    # shape and the count of its empty slots, even for a UTF-8 path.
    class Unread(list):
        def __iter__(self):
            raise AssertionError("rescanned an unread provider")

    unread.symbol_names = Unread(unread.symbol_names)
    unread.method_names = Unread(unread.method_names)
    assert key(entries) == expected
    del records["Indirect"]
    assert key(entries) == ""


@pytest.mark.parametrize("prepare", [False, True])
def test_partial_key_reads_only_consumed_ordinals_including_overloads(prepare):
    class Sparse(list):
        def __init__(self, values, selected=()):
            super().__init__(values)
            self.selected = selected

        def __iter__(self):
            raise AssertionError("walked the entire inventory")

        def __getitem__(self, slot):
            assert slot in self.selected, f"read unused slot {slot}"
            return super().__getitem__(slot)

    provider = ModularGroupRecord(
        group="Library",
        entry_shape="b" * 64,
        symbol_names=["unused", "run", "unused2", "run", "Policy"],
        entry_hashes=[char * 64 for char in "12345"],
        method_names=["Policy.left", "Policy.read", "Policy.right"],
        method_hashes=[char * 64 for char in "678"],
    )
    outside = replace(provider, group="Outside")
    forwarded = ModularGroupRecord(group="Bridge", exposed_entries=["run"])
    consumer = ModularGroupRecord(group="App", used_entries=["Policy.read", "run"])
    records = {rec.group: rec for rec in (outside, provider, forwarded, consumer)}
    reached = frozenset({"Library", "Bridge", "App"})
    scan = SimpleNamespace(
        reached={"App": reached},
        source_digests={"App": "f" * 64},
        native_digests={},
        import_edge_digests={},
    )

    def key(index=None):
        return ModularCompiler.group_analysis_key("ctx", "App", scan, records, False, "", entries=index)

    expected = key()
    entries = ModularEntryIndex()
    assert entries.scope("App", scan, records) is entries
    if prepare:
        entries.prepare_keys()
    slots = entries.read_slots(set(consumer.used_entries), reached)
    assert {group: sorted(values) for group, values in slots.items()} == {"Library": [1, 3, 6]}
    provider.symbol_names = Sparse(provider.symbol_names)
    provider.method_names = Sparse(provider.method_names)
    provider.entry_hashes = Sparse(provider.entry_hashes, {1, 3})
    provider.method_hashes = Sparse(provider.method_hashes, {1})
    assert entries.scope("App", scan, records) is entries
    assert key(entries) == expected
    assert entries.scope("App", scan, {**records, "Library": replace(provider)}) is None
    assert entries.scope("App", scan, {}) is None


def _source(tmp_path, call):
    src = tmp_path / "src"
    src.mkdir()
    (src / "Caller.btrc").write_text(f'import "./Provider.btrc";\nint caller() {{ return {call}; }}\n')
    (src / "Peer.btrc").write_text('import "./Provider.btrc";\nint peer() { return stableValue(); }\n')
    (src / "Main.btrc").write_text(
        'import "./Caller.btrc";\nimport "./Peer.btrc";\nint main() { return caller() + peer(); }\n'
    )
    return src


def _build(compiler, request, tmp_path, label, cache="cache"):
    return _run_compile(
        compiler,
        request,
        tmp_path / "src",
        "Main.btrc",
        tmp_path / label,
        tmp_path / cache,
        ["--strict-imports", "--no-stdlib"],
    )


def test_static_signature_tracks_only_callers_across_edit_and_revert(compiler, tmp_path, request):
    """The class acquires a default parameter. Only its caller emits that argument."""
    src = _source(tmp_path, "Tone.create()")
    provider = src / "Provider.btrc"
    old = "class Tone { class int create() { return 2; } }\nint stableValue() { return 3; }\n"
    new = old.replace("create() { return 2;", "create(int level = 5) { return level;")
    provider.write_text(old)
    cold, *original = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    provider.write_text(new)
    edited, *actual = _build(compiler, request, tmp_path, "edit")
    assert edited.returncode == 0, edited.stderr
    assert _parse_modular(edited.stderr) == (2, 2, 2), edited.stderr
    # Peer and Main read no changed entries and need no transitive key walk.
    assert "m2-retained-keys=2" in edited.stderr and "m2-closures=2" in edited.stderr, edited.stderr
    if compiler == "btrc":
        assert UNITS_RE.search(edited.stderr).groups() == ("2", "2"), edited.stderr
    clean, *expected = _build("python", request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and actual == expected, clean.stderr
    changed = {name for name, text in actual[0].items() if original[0][name] != text}
    assert any("Caller" in name for name in changed)
    assert all("Caller" in name or "Provider" in name for name in changed)
    provider.write_text(old)
    reverted, *restored = _build(compiler, request, tmp_path, "revert")
    assert reverted.returncode == 0 and restored == original, reverted.stderr
    assert _parse_modular(reverted.stderr) == (2, 2, 2), reverted.stderr
    assert "m2-retained-keys=2" in reverted.stderr and "m2-closures=2" in reverted.stderr, reverted.stderr
    provider.write_text(old.replace("create()", "other()"))
    rejected, *_ = _build(compiler, request, tmp_path, "missing")
    assert rejected.returncode != 0 and "create" in rejected.stderr, rejected.stderr


def test_mixed_instance_and_constant_edits_follow_separate_readers(compiler, tmp_path, request):
    """Constructors and local constant reads do not expose a type or value to every importer."""
    src = _source(tmp_path, "Level(2).readGain()")
    (src / "Peer.btrc").write_text('import "./Provider.btrc";\nint peer() { return BASE_GAIN; }\n')
    provider = src / "Provider.btrc"
    original = """const int BASE_GAIN = 3;
int localDefault() { return BASE_GAIN; }
class Level {
    public int gain;
    public Level(int value) { self.gain = value; }
    public int readGain() { return self.gain; }
}
"""
    provider.write_text(original)
    cold, *baseline = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    field = original.replace("public int gain;", "public int pad; public int gain;")
    method = field.replace("public int readGain()", "public int extra() { return 1; } public int readGain()")
    constant = method.replace("BASE_GAIN = 3", "BASE_GAIN = 5")
    for label, source, result in (
        ("field", field, 5),
        ("method", method, 5),
        ("constant", constant, 7),
        ("undo-constant", method, 5),
        ("undo-members", original, 5),
    ):
        provider.write_text(source)
        edited, *actual = _build(compiler, request, tmp_path, label)
        assert edited.returncode == 0 and _parse_modular(edited.stderr) == (2, 2, 2), edited.stderr
        assert "m2-retained-keys=2" in edited.stderr, edited.stderr
        if label == "undo-members":
            assert actual == baseline
        else:
            clean, *expected = _build("python", request, tmp_path, label + "-clean", label + "-fresh")
            assert clean.returncode == 0 and actual == expected, clean.stderr
        assert _compile_and_run(tmp_path / label) == result


def test_inferred_instance_and_default_keep_their_hidden_reads(compiler, tmp_path, request):
    src = _source(tmp_path, "0")
    (src / "Caller.btrc").write_text(
        'import "./Provider.btrc";\nint caller() { var level = makeLevel(); return level.readGain(); }\n'
    )
    provider = src / "Provider.btrc"
    original = """const int BASE_GAIN = 3;
class Level {
    public int gain;
    public Level(int value) { self.gain = value; }
    public int readGain() { return self.gain; }
}
Level makeLevel(int value = BASE_GAIN) { return Level(value); }
int stableValue() { return 1; }
"""
    provider.write_text(original)
    cold, *_ = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    changed = original.replace("BASE_GAIN = 3", "BASE_GAIN = 6")
    provider.write_text(changed)
    edited, *actual = _build(compiler, request, tmp_path, "default")
    assert edited.returncode == 0, edited.stderr
    clean, *expected = _build("python", request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and actual == expected, clean.stderr
    assert _compile_and_run(tmp_path / "default") == 7
    provider.write_text(changed.replace("readGain()", "renamed()"))
    rejected, *_ = _build(compiler, request, tmp_path, "missing")
    assert rejected.returncode != 0 and "readGain" in rejected.stderr, rejected.stderr


def test_generic_argument_sharing_a_file_with_an_edited_policy(compiler, tmp_path, request):
    """A default argument changes the caller without changing Box<Edge>."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "Box.btrc").write_text("""class Box<T> {
        public T item;
        public Box(T item) { self.item = item; }
        public T unwrap() { return self.item; }
    }
    """)
    provider = src / "Model.btrc"
    original = """class Edge {
        public int gain;
        public Edge() { self.gain = 2; }
    }
    @blocking(io) int readCost() { return 7; }
    class Policy {
        class int cost(int offset = 3) { return offset + 1; }
    }
    class Revision {
        public int code;
        public Revision() { self.code = 4; }
    }
    """
    (src / "Main.btrc").write_text("""import "./Box.btrc";
    import "./Model.btrc";
    int main() {
        Box<Edge> box = Box(Edge());
        return box.unwrap().gain + Policy.cost();
    }
    """)
    provider.write_text(original)
    cold, *baseline = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    for label, source, counts in (
        ("body", original.replace("offset + 1", "offset + 2"), (1, 2, 1)),
        # A sibling's new field and method do not change the Box<Edge> argument.
        ("sibling", original.replace("public int code;", "public int extra; public int code;"), (1, 2, 1)),
        (
            "sibling-method",
            original.replace("public int code;", "public int code; public int readCode() { return self.code; }"),
            (1, 2, 1),
        ),
        ("default", original.replace("offset = 3", "offset = 5"), (2, 1, 0)),
        ("revert", original, (2, 1, 0)),
        # The constructor signature is unchanged, but its inferred effect
        # changed. Check the restore path through the cached prior record too.
        ("inferred", original.replace("self.gain = 2", "self.gain = readCost()"), None),
        ("undo-effects", original, None),
        # Moving the actual argument field must still consult the instance store.
        ("layout", original.replace("public int gain;", "public int pad = 1; public int gain;"), None),
    ):
        provider.write_text(source)
        edited, *actual = _build(compiler, request, tmp_path, label)
        assert edited.returncode == 0, edited.stderr
        assert _parse_modular(edited.stderr) == counts, edited.stderr
        if label in {"revert", "undo-effects"}:
            assert actual == baseline
        else:
            clean, *expected = _build("python", request, tmp_path, f"clean-{label}", f"fresh-{label}")
            assert clean.returncode == 0 and actual == expected, clean.stderr
    unchanged, *warm = _build(compiler, request, tmp_path, "unchanged")
    assert unchanged.returncode == 0 and warm == actual, unchanged.stderr


def test_instance_entry_includes_all_effects_and_refuses_unchecked_storage():
    scalar = ast.TypeExpr(base="int")
    field = ast.FieldDecl(name="gain", type=scalar, access="public")
    method = ast.MethodDecl(name="gainValue", access="public", return_type=scalar, body=ast.Block())
    ctor = replace(method, name="Edge", is_constructor=True, return_type=ast.TypeExpr(base="Edge"))
    edge = ast.ClassDecl(name="Edge", members=[field, ctor, method])
    sibling = ast.FunctionDecl(name="unused", return_type=scalar, body=ast.Block())
    rows = [CallableSummary(label) for label in ("Edge.Edge", "Edge.gainValue", "unused")]

    def indexed(owner=edge, effects=rows, other=sibling):
        record = ModularGroupRecord(
            group="Model", symbol_names=["Edge", "unused"], type_names=["Edge"], qualifiable_names=["Edge"]
        )
        prepared = SimpleNamespace(declaration_hashes=["a" * 64, "b" * 64])
        ModularCompiler._index_entries(record, [owner, other], prepared, SimpleNamespace(rows=effects))
        scan = SimpleNamespace(outgoing={"Model": set()}, reached={"Model": {"Model"}})
        ModularCompiler._record_uses(record, [owner, other], '"Edge"', scan, {})
        return record

    before = indexed()
    assert before.entry_shape and not before.method_names
    assert before.used_entries == ["Edge"] and not before.exposed_entries
    factory = replace(sibling, return_type=ast.TypeExpr(base="Edge"))
    assert indexed(other=factory).exposed_entries == ["Edge"]
    extended = replace(edge, members=[field, replace(field, name="pad"), ctor, method])
    assert indexed(extended).entry_shape == before.entry_shape
    for row in rows:
        changed = indexed(effects=[replace(item, blocking="io") if item == row else item for item in rows])
        assert ModularAnalysisInputs.changed_entries(before, changed) == {row.label.split(".")[0]}
    assert not indexed(effects=rows[1:]).entry_shape
    for member in (
        replace(field, initializer=ast.IntLiteral(value=1, raw="1")),
        replace(field, is_state=True),
        replace(field, is_weak=True),
        replace(field, type=ast.TypeExpr(base="Other")),
        replace(field, type=replace(scalar, pointer_depth=1)),
        replace(field, type=replace(scalar, is_array=True)),
        replace(field, access="class"),
    ):
        assert not indexed(replace(edge, members=[member, ctor, method])).entry_shape
    for owner in (
        replace(edge, parent="Base"),
        replace(edge, generic_params=["T"]),
        replace(edge, interfaces=["HasGain"]),
        replace(edge, members=[field, ctor, replace(method, generic_params=["T"])]),
    ):
        assert not indexed(owner).entry_shape


@pytest.mark.parametrize("spelling", ["Pair", "struct Pair"])
def test_class_storage_requires_one_direct_layout_in_both_lookup_paths(spelling):
    point = ModularGroupRecord(
        group="Values",
        symbol_names=["Pair", "Unused"],
        type_names=["Pair", "Unused"],
        entry_shape="a" * 64,
        entry_hashes=["b" * 64, "c" * 64],
    )
    field = ast.FieldDecl(name="value", type=ast.TypeExpr(base=spelling), access="public")
    edge = ast.ClassDecl(name="Edge", members=[field])
    sibling = ast.FunctionDecl(name="stable", return_type=ast.TypeExpr(base="int"), body=ast.Block())
    declarations = [edge, sibling]
    prepared = SimpleNamespace(declaration_hashes=["d" * 64, "e" * 64])
    effects = SimpleNamespace(rows=[CallableSummary("stable")])

    def bind(*providers, direct=("Values",)):
        records = {provider.group: provider for provider in providers}
        entries = ModularEntryIndex()
        for provider in providers:
            entries.add(provider)
        scan = SimpleNamespace(
            outgoing={"Model": set(direct)}, reached={"Model": frozenset({"Model", *records})}
        )
        provisional = ModularGroupRecord(
            group="Model",
            symbol_names=["Edge", "stable"],
            symbol_files=["Model.btrc", "Model.btrc"],
            type_names=["Edge"],
            type_files=["Model.btrc"],
            qualifiable_names=["Edge"],
            qualifiable_files=["Model.btrc"],
        )
        ModularCompiler._index_entries(provisional, declarations, prepared, effects)
        reads = ModularGroupReads.collect(provisional, declarations, scan, {"Pair", "Unused"})
        indexed = ModularGroupRecord.from_text(provisional.to_text())
        assert indexed is not None
        ModularCompiler._record_uses(indexed, declarations, "", scan, records, reads, entries)
        ModularCompiler._record_uses(provisional, declarations, "", scan, records)
        assert indexed == provisional
        return indexed

    before = bind(point)
    assert before.entry_shape and before.used_entries == ["Pair"]
    assert before == bind(replace(point, entry_hashes=["b" * 64, "f" * 64]))
    after = bind(replace(point, entry_hashes=["f" * 64, "c" * 64]))
    assert ModularAnalysisInputs.changed_entries(before, after) == {"Edge"}
    for uncertain in (
        bind(point, direct=("Wrapper",)),
        bind(point, replace(point, group="Other")),
        bind(replace(point, entry_shape="", entry_hashes=[])),
        bind(replace(point, qualifiable_names=["Pair"])),
        bind(),
    ):
        assert not uncertain.entry_shape and not uncertain.entry_hashes


@pytest.mark.parametrize("model_kind", ["record", "class", "imported"])
def test_effect_only_edits_keep_record_specializations_and_transitive_keys(compiler, tmp_path, request, model_kind):
    src = tmp_path / "src"
    src.mkdir()
    (src / "Effects.btrc").write_text("@blocking(io) int readCost() { return 9; }\n")
    (src / "Box.btrc").write_text(
        "class Box<T> { public T item; public Box(T item) { self.item = item; } "
        "public T unwrap() { return self.item; } }\n"
    )
    model = src / "Model.btrc"
    values = src / "Values.btrc"
    coordinates = "struct Pair { int left; int right; };\nstruct Position { Pair point; };\n"
    if model_kind == "imported":
        values.write_text(coordinates)
        declaration = (
            'import "./Values.btrc";\n'
            "class Edge { public Position position; "
            "public Edge(int a, int b) { Position p = {{a, b}}; self.position = p; } "
            "public int gainValue() { return self.position.point.left; } }\n"
        )
        expression = "Edge(3, 7)"
        read = "gainValue()"
    elif model_kind == "class":
        declaration = (
            "class Edge { public int left; public int right; "
            "public Edge(int a, int b) { self.left = a; self.right = b; } "
            "public int gainValue() { return self.left; } }\n"
        )
        expression = "Edge(3, 7)"
        read = "gainValue()"
    else:
        declaration = "struct Edge { int left; int right; };\n"
        expression = "{3, 7}"
        read = "left"
    original = (
        'import "./Effects.btrc";\n' + declaration + "int sample() { return 1; }\nint stable() { return 3; }\n"
    )
    model.write_text(original)
    (src / "Reader.btrc").write_text('import "./Model.btrc";\nint readStable() { return stable(); }\n')
    (src / "Main.btrc").write_text(
        'import "./Reader.btrc";\nimport "./Model.btrc";\nimport "./Box.btrc";\n'
        f"int main() {{ Edge value = {expression}; Box<Edge> box = Box(value); "
        f"return box.unwrap().{read} + readStable(); }}\n"
    )
    cold, *baseline = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr

    # Neither Reader nor its caller reads sample. The argument to Box
    # retains its complete layout and any constructor and method summaries.
    other_groups = len(list(src.glob("*.btrc"))) - 1
    model.write_text(original.replace("sample()", "sample(int amount = 1)").replace("return 1;", "return amount;"))
    result, *edited = _build(compiler, request, tmp_path, "default")
    assert result.returncode == 0 and _parse_modular(result.stderr) == (1, other_groups, 2), result.stderr
    assert f"m2-retained-keys={other_groups}" in result.stderr, result.stderr
    clean, *expected = _build("python", request, tmp_path, "default-clean", "default-fresh")
    assert clean.returncode == 0 and edited == expected, clean.stderr
    model.write_text(original)
    undo, *restored = _build(compiler, request, tmp_path, "undo-default")
    assert undo.returncode == 0 and restored == baseline, undo.stderr

    blocked = original.replace("return 1;", "return readCost();")
    model.write_text(blocked)
    result, *edited = _build(compiler, request, tmp_path, "effect")
    assert result.returncode == 0 and _parse_modular(result.stderr) == (1, other_groups, 2), result.stderr
    assert f"m2-retained-keys={other_groups}" in result.stderr, result.stderr
    clean, *expected = _build("python", request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and edited == expected, clean.stderr

    model.write_text(original)
    undo, *restored = _build(compiler, request, tmp_path, "undo")
    assert undo.returncode == 0 and restored == baseline, undo.stderr
    assert f"m2-retained-keys={other_groups}" in undo.stderr, undo.stderr

    if model_kind == "class":
        for label, changed in (
            ("constructor", original.replace("self.left = a;", "self.left = a + readCost();")),
            ("method", original.replace("return self.left;", "return self.left + readCost();")),
        ):
            model.write_text(changed)
            result, *edited = _build(compiler, request, tmp_path, label)
            assert result.returncode == 0 and _parse_modular(result.stderr) is None, result.stderr
            clean, *expected = _build("python", request, tmp_path, f"{label}-clean", f"{label}-fresh")
            assert clean.returncode == 0 and edited == expected, clean.stderr
            model.write_text(original)
            restored_build, *restored = _build(compiler, request, tmp_path, f"undo-{label}")
            assert restored_build.returncode == 0 and restored == baseline, restored_build.stderr

    if model_kind == "imported":
        # The class text, signatures and effects stay unchanged. The
        # nested field order is part of the concrete argument to Box.
        values.write_text(coordinates.replace("int left; int right;", "int right; int left;"))
    else:
        # An effect change must never obscure a simultaneous layout change.
        access = "public " if model_kind == "class" else ""
        model.write_text(blocked.replace(f"int left; {access}int right;", f"int right; {access}int left;"))
    result, *edited = _build(compiler, request, tmp_path, "layout")
    assert result.returncode == 0 and _parse_modular(result.stderr) is None, result.stderr
    clean, *expected = _build("python", request, tmp_path, "layout-clean", "layout-fresh")
    assert clean.returncode == 0 and edited == expected, clean.stderr
    if model_kind == "imported":
        values.write_text(coordinates)
        undo, *restored = _build(compiler, request, tmp_path, "undo-layout")
        assert undo.returncode == 0 and restored == baseline, undo.stderr
        values.write_text(coordinates.replace("int left;", "int renamed;"))
        missing, *_ = _build(compiler, request, tmp_path, "missing-inner")
        assert missing.returncode != 0 and "left" in missing.stderr, missing.stderr


def test_only_complete_indexed_layouts_can_exclude_a_sibling_effect():
    before = ModularGroupRecord(
        entry_shape="a" * 64,
        symbol_names=["Point", "Readings"],
        symbol_files=["Data.btrc", "Data.btrc"],
        type_names=["Point", "Readings"],
        qualifiable_names=["Readings"],
        qualifiable_files=["Data.btrc"],
        type_files=["Data.btrc", "Data.btrc"],
        entry_hashes=["b" * 64, "c" * 64],
        method_names=["Readings.fetch"],
        method_hashes=["d" * 64],
        btrs_digest="e" * 64,
    )
    after = replace(before, btrs_digest="f" * 64, entry_hashes=["b" * 64, "1" * 64], method_hashes=["2" * 64])
    arguments = {"Point": "3" * 64}
    stable = ModularAnalysisInputs.stable_record_arguments
    assert stable(before, after, arguments)
    assert not stable(before, after, {**arguments, "Readings": "4" * 64})
    class_argument = {"Readings": "4" * 64}
    sibling = replace(before, btrs_digest="f" * 64, entry_hashes=["5" * 64, "c" * 64])
    assert stable(before, sibling, class_argument)
    assert not stable(replace(before, exposed_entries=["Point"]), sibling, class_argument)
    assert not stable(before, replace(sibling, exposed_entries=["Point"]), class_argument)
    assert not stable(before, replace(sibling, method_hashes=["1" * 64]), class_argument)
    assert not stable(before, replace(sibling, qualifiable_files=["Moved.btrc"]), class_argument)
    assert not stable(before, replace(sibling, qualifiable_names=[]), class_argument)
    for uncertain in (
        replace(after, entry_shape=""),
        replace(after, method_hashes=[]),
        replace(after, entry_hashes=["5" * 64, "1" * 64]),
        replace(after, native_digest="6" * 64),
        replace(after, type_files=["Moved.btrc", "Data.btrc"]),
        replace(after, symbol_names=list(reversed(after.symbol_names))),
    ):
        assert not stable(before, uncertain, arguments)


def test_only_independent_scalar_constants_get_their_own_entry():
    scalar = ast.TypeExpr(base="int", is_const=True)
    literal = ast.IntLiteral(value=3, raw="3")
    constant = ast.VarDeclStmt(type=scalar, name="READINGS", initializer=literal)
    assert ModularCompiler._literal_constant(constant)
    for invalid in (
        replace(constant, type=None),
        replace(constant, type=replace(scalar, is_const=False)),
        replace(constant, type=replace(scalar, is_volatile=True)),
        replace(constant, type=replace(scalar, is_extern=True)),
        replace(constant, type=replace(scalar, pointer_depth=1)),
        replace(constant, type=replace(scalar, is_array=True)),
        replace(constant, type=replace(scalar, base="Pair")),
        replace(constant, initializer=None),
        replace(constant, initializer=ast.Identifier(name="OTHER")),
    ):
        assert not ModularCompiler._literal_constant(invalid)


def test_imported_integral_constants_survive_separate_c_units(compiler, tmp_path, request):
    """Static expressions need the value. An address and a shadowed parameter still need their own objects."""
    src = tmp_path / "src"
    src.mkdir()
    provider = src / "Settings.btrc"
    original = """const int CHANNELS = 13;
const int CONTROLS = CHANNELS * 2;
const unsigned int FLAGS = 1U;
const long long DEPTH = -7LL;
"""
    (src / "Fields.btrc").write_text("""import "./Settings.btrc";
const int WIDTH = CONTROLS;
const int LENGTH = WIDTH + 1;
const int TABLE[2] = {CONTROLS, -CHANNELS};
const unsigned int MASK = FLAGS << 2;
const long long LOW = DEPTH;
const int* SAVED = &CONTROLS;

int readFields(int value) {
    static const int local = CONTROLS;
    switch (value) {
        case CONTROLS: return local + *SAVED + TABLE[0] + TABLE[1];
        default: return -1;
    }
}
int shadow(int CONTROLS) { return CONTROLS; }
""")
    (src / "Main.btrc").write_text("""import "./Fields.btrc";
int main() {
    return (LENGTH == WIDTH + 1 && readFields(WIDTH) == WIDTH * 3 - WIDTH / 2 &&
            MASK == 4U && LOW == -7LL && shadow(5) == 5) ? 0 : 1;
}
""")
    provider.write_text(original)
    cold, *baseline = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    assert any("const int WIDTH = 26;" in unit for unit in baseline[0].values())
    provider.write_text(original.replace("13;", "8;"))
    edited, *actual = _build(compiler, request, tmp_path, "edit")
    assert edited.returncode == 0, edited.stderr
    assert _parse_modular(edited.stderr) is not None, edited.stderr
    assert any("const int WIDTH = 16;" in unit for unit in actual[0].values())
    clean, *expected = _build("python", request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and actual == expected, clean.stderr
    assert _compile_and_run(tmp_path / "edit", "-pedantic-errors") == 0
    provider.write_text(original)
    reverted, *restored = _build(compiler, request, tmp_path, "revert")
    assert reverted.returncode == 0 and restored == baseline, reverted.stderr
    provider.write_text(original.replace("const int CHANNELS", "int CHANNELS"))
    rejected, *_ = _build(compiler, request, tmp_path, "mutable")
    assert rejected.returncode != 0 and "requires a C constant/address initializer" in rejected.stderr


def test_inventory_change_invalidates_negative_lookups(compiler, tmp_path, request):
    """Conflicting declarations fail. A removed default must not survive in the caller."""
    src = _source(tmp_path, "chosenValue()")
    provider = src / "Provider.btrc"
    stable = "int stableValue() { return 3; }\n"
    original = "int chosenValue(int count = 1) { return count; }\n" + stable
    provider.write_text(original)
    cold, *_ = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    provider.write_text(original.replace("count = 1", "count = 4"))
    edited, *actual = _build(compiler, request, tmp_path, "edit")
    assert edited.returncode == 0, edited.stderr
    assert _parse_modular(edited.stderr) == (2, 2, 2), edited.stderr
    clean, *expected = _build(compiler, request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and actual == expected, clean.stderr
    provider.write_text(original + "void peer() {}\n")
    rejected, *_ = _build(compiler, request, tmp_path, "conflict")
    assert rejected.returncode != 0 and "peer" in rejected.stderr, rejected.stderr
    provider.write_text(stable)
    removed, *without_default = _build(compiler, request, tmp_path, "removed")
    assert removed.returncode == 0, removed.stderr
    assert _parse_modular(removed.stderr) == (4, 0, 0), removed.stderr
    fresh, *without_default_clean = _build(compiler, request, tmp_path, "removed-clean", "removed-fresh")
    assert fresh.returncode == 0 and without_default == without_default_clean, fresh.stderr
    assert any("chosenValue()" in text for name, text in without_default[0].items() if "Caller" in name)


@pytest.mark.parametrize("layout", ["flat", "nested", "imported"])
def test_record_layout_and_default_edits_follow_disjoint_readers(compiler, tmp_path, request, layout):
    src = _source(tmp_path, "chosenValue()")
    provider = src / "Provider.btrc"
    pair = "struct Pair { int left; int right; };\n"
    fields = provider
    old = pair
    groups = 4
    if layout == "imported":
        fields = src / "Coordinates.btrc"
        fields.write_text(pair)
        old = 'import "./Coordinates.btrc";\n'
        groups += 1
    read = "Pair point = {3, 7}; return stableValue() + point.left;"
    if layout != "flat":
        old += "struct Box { Pair item; };\n"
        read = "Box box = {{3, 7}}; return stableValue() + box.item.left;"
    old += "int chosenValue(int level = 2) { return level; }\nint stableValue() { return 3; }\n"
    peer = src / "Peer.btrc"
    peer.write_text(f'import "./Provider.btrc";\nint peer() {{ {read} }}\n')
    provider.write_text(old)
    cold, *_ = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    new = old.replace("level = 2", "level = 5")
    reordered = (pair if fields != provider else new).replace("int left; int right;", "int right; int left;")
    for edit, path, text, counts, result in (
        ("default", provider, new, (2, groups - 2, 2), 11),
        ("layout", fields, reordered, (groups - 2, 2, 2), 15),
    ):
        path.write_text(text)
        edited, *actual = _build(compiler, request, tmp_path, edit)
        assert edited.returncode == 0 and _parse_modular(edited.stderr) == counts, edited.stderr
        if compiler == "btrc":
            assert tuple(map(int, UNITS_RE.search(edited.stderr).groups())) == counts[:2], edited.stderr
        clean, *expected = _build("python", request, tmp_path, edit + "-clean", edit + "-fresh")
        assert clean.returncode == 0 and actual == expected, clean.stderr
        assert _compile_and_run(tmp_path / edit) == result
    fields.write_text(reordered.replace("int left;", "int other;"))
    invalid, *_ = _build(compiler, request, tmp_path, "missing-field")
    assert invalid.returncode != 0 and "left" in invalid.stderr, invalid.stderr
    fields.write_text(reordered)
    # Access through Box.item does not make Pair a directly visible type.
    imports = 'import "./Provider.btrc";\n' if layout == "imported" else ""
    peer.write_text(imports + "int peer() { Pair point = {3, 7}; return point.left; }\n")
    hidden, *_ = _build(compiler, request, tmp_path, "missing-import")
    assert hidden.returncode != 0 and "Pair" in hidden.stderr, hidden.stderr


@pytest.mark.parametrize("static", [False, True])
def test_inferred_record_result_tracks_only_the_factory_that_returns_it(compiler, tmp_path, request, static):
    factory = "Factory.make()" if static else "make()"
    src = _source(tmp_path, "0")
    (src / "Caller.btrc").write_text(
        'import "./Provider.btrc";\n'
        f"int caller() {{ var result = {factory}; return result.left; }}\n"
    )
    prefix = "class " if static else ""
    methods = (
        f"{prefix}Pair make() {{ Pair value = {{3, 7}}; return value; }}\n"
        f"{prefix}int stableValue() {{ return 4; }}\n"
    )
    if static:
        methods = "class Factory {\n" + methods + "}\n"
        (src / "Peer.btrc").write_text(
            'import "./Provider.btrc";\nint peer() { return Factory.stableValue(); }\n'
        )
    original = "struct Pair { int left; int right; };\nstruct Other { int x; int y; };\n" + methods
    provider = src / "Provider.btrc"
    provider.write_text(original)
    cold, *_ = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    unrelated = original.replace("int x; int y;", "int y; int x;")
    reordered = unrelated.replace("int left; int right;", "int right; int left;")
    for label, text, counts, result in (
        ("unrelated", unrelated, (1, 3, 3), 7),
        ("pair", reordered, (2, 2, 2), 11),
        ("undo", unrelated, (2, 2, 2), 7),
    ):
        provider.write_text(text)
        edited, *actual = _build(compiler, request, tmp_path, label)
        assert edited.returncode == 0 and _parse_modular(edited.stderr) == counts, edited.stderr
        if compiler == "btrc" and label != "undo":
            assert tuple(map(int, UNITS_RE.search(edited.stderr).groups())) == counts[:2], edited.stderr
        clean, *expected = _build("python", request, tmp_path, label + "-clean", label + "-fresh")
        assert clean.returncode == 0 and actual == expected, clean.stderr
        assert _compile_and_run(tmp_path / label) == result
    provider.write_text(unrelated.replace("int left;", "int gone;"))
    invalid, *_ = _build(compiler, request, tmp_path, "missing")
    assert invalid.returncode != 0 and "left" in invalid.stderr, invalid.stderr


def test_scalar_record_does_not_spread_a_body_effect_to_unrelated_callers(compiler, tmp_path, request):
    src = _source(tmp_path, "chosenValue()")
    (src / "Effects.btrc").write_text("@blocking(io) int inputValue() { return 9; }\n")
    provider = src / "Provider.btrc"
    old = (
        'import "./Effects.btrc";\nstruct Pair { int left; int right; };\n'
        "int chosenValue() { return 2; }\nint stableValue() { return 3; }\n"
    )
    provider.write_text(old)
    cold, *original = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    provider.write_text(old.replace("return 2;", "return inputValue();"))
    edited, *actual = _build(compiler, request, tmp_path, "effect")
    assert edited.returncode == 0 and _parse_modular(edited.stderr) == (3, 2, 1), edited.stderr
    if compiler == "btrc":
        assert UNITS_RE.search(edited.stderr).groups() == ("1", "4"), edited.stderr
    clean, *expected = _build("python", request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and actual == expected, clean.stderr
    provider.write_text(old)
    reverted, *restored = _build(compiler, request, tmp_path, "revert")
    assert reverted.returncode == 0 and restored == original, reverted.stderr


def test_record_projection_excludes_non_scalar_fields_and_attributes():
    scalar = ast.FieldDef(name="sample", type=ast.TypeExpr(base="double"))
    record = ast.StructDecl(name="Pair", fields=[scalar])
    assert ModularCompiler._scalar_record(record)
    assert not ModularCompiler._scalar_record(replace(record, fields=[scalar, scalar]))
    assert not ModularCompiler._scalar_record(replace(record, is_union=True))
    assert not ModularCompiler._scalar_record(replace(record, is_forward=True))
    assert not ModularCompiler._scalar_record(replace(record, decorators=[ast.Decorator(name="layout")]))
    inner = ast.TypeExpr(base="Inner")
    nested = replace(record, fields=[replace(scalar, type=inner)])
    assert ModularCompiler._scalar_record(nested, {"Inner"})
    assert not ModularCompiler._scalar_record(nested, {"Other"})
    for qualified in (
        replace(inner, pointer_depth=1),
        replace(inner, is_array=True),
        replace(inner, is_nullable=True),
        replace(inner, generic_args=[ast.TypeExpr(base="int")]),
        replace(inner, array_size=ast.Identifier(name="size")),
    ):
        assert not ModularCompiler._scalar_record(replace(record, fields=[replace(scalar, type=qualified)]), {"Inner"})
    for field in (
        ast.AnonymousMember(fields=[scalar]),
        replace(scalar, value=ast.IntLiteral(value=1)),
        replace(scalar, is_position=True),
        replace(scalar, is_flat=True),
        replace(scalar, type=ast.TypeExpr(base="Inner")),
        replace(scalar, type=ast.TypeExpr(base="int", is_array=True)),
        replace(scalar, type=ast.TypeExpr(base="int", pointer_depth=1)),
    ):
        assert not ModularCompiler._scalar_record(replace(record, fields=[field]))


def test_contract_references_are_exposed_to_importers(compiler, tmp_path, request):
    """Contracts are part of the interface even when the body never calls the named entry."""
    src = _source(tmp_path, "3")
    (src / "Caller.btrc").write_text(
        'import "./Provider.btrc";\n@requires(Tone.create() >= 0)\nint caller() { return 3; }\n'
    )
    provider = src / "Provider.btrc"
    old = (
        "class Tone { class int create(int level = 1) { return level; } class int spare() { return 4; } }\n"
        "int stableValue() { return 3; }\n"
    )
    provider.write_text(old)
    cold, *_ = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    provider.write_text(old.replace("level = 1", "level = 2"))
    edited, *actual = _build(compiler, request, tmp_path, "edit")
    assert edited.returncode == 0, edited.stderr
    assert _parse_modular(edited.stderr) == (3, 1, 1), edited.stderr
    clean, *expected = _build("python", request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and actual == expected, clean.stderr
