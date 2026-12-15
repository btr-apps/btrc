"""A signature change follows reads of the changed entry, including summary and negative dependencies."""

from __future__ import annotations

from dataclasses import replace

from src.compiler.python.application.modular import ModularCompiler, ModularGenerationRecord, ModularGroupRecord
from src.compiler.python.syntax.ast import generated as ast
from tests.unit.python.test_modular_headers import UNITS_RE, _compile_and_run, _parse_modular, _run_compile


def test_prior_or_incomplete_entry_indexes_miss():
    record = ModularGroupRecord(
        group="Group", symbol_names=["run"], symbol_files=["Group.btrc"], entry_shape="a" * 64, entry_hashes=["b" * 64]
    )
    generation = ModularGenerationRecord(group_records=[record])
    assert (
        ModularGenerationRecord.from_text(generation.to_text().replace("btrc-modgen-v9", "btrc-modgen-v8", 1)) is None
    )
    assert ModularGroupRecord.from_text(record.to_text().replace("btrc-modgrp-v4", "btrc-modgrp-v3", 1)) is None
    assert ModularGroupRecord.from_text(record.to_text()) == record
    record.entry_hashes = []
    assert ModularGroupRecord.from_text(record.to_text()) is None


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
    provider.write_text(old.replace("create()", "other()"))
    rejected, *_ = _build(compiler, request, tmp_path, "missing")
    assert rejected.returncode != 0 and "create" in rejected.stderr, rejected.stderr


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


def test_scalar_record_keeps_function_reads_precise_and_layout_changes_broad(compiler, tmp_path, request):
    src = _source(tmp_path, "chosenValue()")
    provider = src / "Provider.btrc"
    old = (
        "struct Pair { int left; int right; };\n"
        "int chosenValue(int level = 2) { return level; }\n"
        "int stableValue() { return 3; }\n"
    )
    peer = src / "Peer.btrc"
    peer.write_text(
        'import "./Provider.btrc";\nint peer() { Pair point = {3, 7}; return stableValue() + point.left; }\n'
    )
    provider.write_text(old)
    cold, *_ = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    new = old.replace("level = 2", "level = 5")
    reordered = new.replace("int left; int right;", "int right; int left;")
    for edit, text, counts, result in (("default", new, (2, 2, 2), 11), ("layout", reordered, (4, 0, 0), 15)):
        provider.write_text(text)
        edited, *actual = _build(compiler, request, tmp_path, edit)
        assert edited.returncode == 0 and _parse_modular(edited.stderr) == counts, edited.stderr
        if compiler == "btrc":
            assert tuple(map(int, UNITS_RE.search(edited.stderr).groups())) == counts[:2], edited.stderr
        clean, *expected = _build("python", request, tmp_path, edit + "-clean", edit + "-fresh")
        assert clean.returncode == 0 and actual == expected, clean.stderr
        assert _compile_and_run(tmp_path / edit) == result
    provider.write_text(reordered.replace("int left;", "int other;"))
    invalid, *_ = _build(compiler, request, tmp_path, "missing-field")
    assert invalid.returncode != 0 and "left" in invalid.stderr, invalid.stderr
    provider.write_text(reordered)
    peer.write_text("int peer() { Pair point = {3, 7}; return point.left; }\n")
    hidden, *_ = _build(compiler, request, tmp_path, "missing-import")
    assert hidden.returncode != 0 and "Pair" in hidden.stderr, hidden.stderr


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
    assert not ModularCompiler._scalar_record(replace(record, is_union=True))
    assert not ModularCompiler._scalar_record(replace(record, is_forward=True))
    assert not ModularCompiler._scalar_record(replace(record, decorators=[ast.Decorator(name="layout")]))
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
    old = "class Tone { class int create(int level = 1) { return level; } }\nint stableValue() { return 3; }\n"
    provider.write_text(old)
    cold, *_ = _build(compiler, request, tmp_path, "cold")
    assert cold.returncode == 0, cold.stderr
    provider.write_text(old.replace("level = 1", "level = 2"))
    edited, *actual = _build(compiler, request, tmp_path, "edit")
    assert edited.returncode == 0, edited.stderr
    assert _parse_modular(edited.stderr) == (3, 1, 1), edited.stderr
    clean, *expected = _build("python", request, tmp_path, "clean", "fresh")
    assert clean.returncode == 0 and actual == expected, clean.stderr
