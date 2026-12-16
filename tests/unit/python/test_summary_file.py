"""Group summaries exchanged by the two frontends must be readable without trusting the cache."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.compiler.python.application.modular import (
    ModularGroupRecord,
    ModularInterfaceReads,
    ModularSyntaxSnapshots,
    PrebuiltStdlib,
)
from src.compiler.python.application.modules import GroupLineNumbers, ProgramInterface
from src.compiler.python.frontend.sources import CompilationGroups, ResolvedSource
from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.parser.parser import Parser
from src.compiler.python.syntax.ast.binary import AstBinaryWriter
from src.compiler.python.syntax.ast.binary_schema import CONSTRUCTORS
from src.compiler.python.syntax.ast.interface_file import VERSION as INTERFACE_VERSION
from src.compiler.python.syntax.ast.interface_file import InterfaceFile, InterfaceIndex
from src.compiler.python.syntax.ast.summary_file import MAGIC, VERSION, CallableSummary, SummaryFile
from tests.harness.module_records import RecordingCache

ROOT = Path(__file__).resolve().parents[3]
ROWS = (
    CallableSummary("Disk.name.get", "blocking_io", "ARC", "managed property getter"),
    CallableSummary(
        "Écran.changed",
        realtime_category="exceptions",
        realtime_operation="exception operation",
        realtime_path=("Worker.fail", "fail"),
        diverges=True,
        consumed=(0, 130),
        borrow_only=(1, 3),
    ),
)


def _invalid() -> dict[str, bytes]:
    # Recompute the digests for malformed payloads. A digest check on its own would accept them.
    valid = SummaryFile.write([CallableSummary("f")])
    version, (table, body) = InterfaceFile.sections(valid, MAGIC)
    assert body == bytes([1, 0, 1, 1, 1, 0, 0, 0, 0])

    def pack(records=body, strings=table):
        return InterfaceFile.container(MAGIC, version, (strings, records))

    return {
        "magic": b"BTRI" + valid[4:],
        "version": InterfaceFile.container(MAGIC, VERSION + 1, (table, body)),
        "sections": InterfaceFile.container(MAGIC, VERSION, (table,)),
        "header": valid[:45],
        "offset": valid[:7] + b"\x01" + valid[8:],
        "length": valid[:-1],
        "trailing": valid + b"\x00",
        "digest": valid[:-1] + b"\x01",
        "truncated-table": pack(strings=table[:-1]),
        "trailing-table": pack(strings=table + b"\x00"),
        "invalid-text": pack(strings=table.replace(b"f", b"\xff")),
        "embedded-nul": pack(strings=table.replace(b"f", b"\x00")),
        "truncated-record": pack(body[:-1]),
        "trailing-record": pack(body + b"\x00"),
        "bad-string-index": pack(b"\x01\x02" + body[2:]),
        "empty-label": pack(b"\x01\x01" + body[2:]),
        "duplicate-label": pack(b"\x02" + body[1:] * 2),
        "out-of-order": pack(b"\x02" + body[1:] + b"\x02" + body[2:], b"\x03\x01f\x00\x01a"),
        "bad-flag": pack(body[:6] + b"\x02\x00\x00"),
        "duplicate-parameter": pack(body[:7] + b"\x02\x01\x01\x00"),
        "unordered-parameter": pack(body[:8] + b"\x02\x01\x00"),
        "oversized-parameter": pack(body[:8] + b"\x01\x80\x80\x80\x80\x08"),
        "truncated-varint": pack(b"\x80"),
        "overflow-varint": pack(b"\x80" * 9 + b"\x02"),
        "overlong-varint": pack(b"\x81\x00" + body[1:]),
    }


def test_summary_round_trip_and_rejection():
    data = SummaryFile.write(reversed(ROWS))
    assert SummaryFile.read(data) == ROWS
    assert SummaryFile.read(SummaryFile.write(())) == ()
    for name, malformed in _invalid().items():
        try:
            SummaryFile.read(malformed)
        except ValueError:
            continue
        pytest.fail(f"accepted malformed summary: {name}")


def test_selfhost_summary_reader_matches_reference(selfhost_driver, tmp_path):
    driver = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/SummaryFileDriver.btrc")
    valid = {"empty": SummaryFile.write(()), "multiple": SummaryFile.write(ROWS)}
    cases = {**valid, **_invalid()}
    paths = []
    for name, data in cases.items():
        path = tmp_path / f"{name}.bts"
        path.write_bytes(data)
        paths.append(path)
    result = subprocess.run([driver, *paths], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert dict(zip(cases, result.stdout.splitlines(), strict=True)) == {
        name: hashlib.sha256(data).hexdigest() if name in valid else "invalid" for name, data in cases.items()
    }


TAGS = {name: kind for name, kind, _ in CONSTRUCTORS}
BOX = TAGS["ClassDecl"], "Box", 0
FIRST = TAGS["FunctionDecl"], "total", 0
SECOND = TAGS["FunctionDecl"], "total", 1
ABSENT = TAGS["FunctionDecl"], "total", 2


def _interface():
    source = (
        "int total(int value);\n"
        "class Box<T> { public T value; public T get() { return self.value; } }\n"
        "int total(int value) { return value + 2; }\n"
    )
    program = Parser(Lexer(source, "Box.btrc").tokenize()).parse()
    return InterfaceFile.write(program.declarations, lambda _: "defined")


def _bad_entry(*, position=False):
    # The declaration index stays intact, so unrelated entries should decode.
    version, (table, names, nodes, positions) = InterfaceFile.sections(_interface(), b"BTRI")
    if position:
        # Only the last function's final position exceeds a signed 32-bit value.
        assert positions[-1] < 128
        positions = positions[:-1] + b"\x80\x80\x80\x80\x10"
    else:
        nodes = b"\0" + nodes[1:]
    return InterfaceFile.container(b"BTRI", version, (table, names, nodes, positions))


def _bad_indices():
    # Index errors must fail before the reader visits any node.
    def row(kind=FIRST[0], ordinal=0, offset=0, length=1, position=0):
        return bytes([kind, 0, ordinal, offset, length, position])

    def pack(*rows, trailing=b""):
        names = bytes([len(rows)]) + b"".join(rows) + trailing
        return InterfaceFile.container(
            b"BTRI", INTERFACE_VERSION, (b"\x01\x01f", names, bytes(len(rows)), bytes(len(rows)))
        )

    return {
        "prior-ast-version": b"BTRI\x02" + _interface()[5:],
        "truncated": _interface()[:-1],
        "null-kind": pack(row(kind=0)),
        "ordinal-gap": pack(row(ordinal=1)),
        "duplicate": pack(row(), row(offset=1, position=1)),
        "overlap": pack(row(length=2), row(ordinal=1, offset=1, position=1)),
        "unindexed": pack(row(offset=1, length=0)),
        "positions": pack(row(position=2)),
        "trailing-index": pack(row(), trailing=b"\0"),
    }


def test_complete_body_readers_reuse_verified_tables_and_reject_elided_snapshots():
    program = Parser(Lexer("int answer() { return 42; }", "Answers.btrc").tokenize()).parse()
    snapshots = ModularSyntaxSnapshots(
        pending={"full": InterfaceFile.write(program.declarations, None), "short": _interface()}
    )
    scan = SimpleNamespace(line_numbers=SimpleNamespace(merged=lambda group: lambda line: line + 5))

    def read(key):
        return PrebuiltStdlib.read_interface(None, scan, "Answers", key, PrebuiltStdlib.INTERFACE_KIND, None, snapshots)

    assert read("short") is None
    assert not snapshots.verified
    first = read("full")
    table = snapshots.verified["full"]
    assert first[0].line == 6 and first[0].body.statements
    first[0].body.statements.clear()
    second = read("full")
    assert snapshots.verified["full"] is table
    assert second[0].line == 6 and second[0].body.statements
    assert read("short") is None


def test_semantic_and_complete_lookups_share_only_the_verified_group_file():
    class Store(RecordingCache):
        def load_module_unit(self, identity, input_path=None):
            reads.append(identity)
            return super().load_module_unit(identity, input_path)

    def resolve(offset):
        lines = SimpleNamespace(merged=lambda group: lambda line: line + offset)
        return SimpleNamespace(line_numbers=lines, interface_reads=ModularInterfaceReads(lines))

    reads = []
    store = Store()
    program = Parser(Lexer("int answer() { return 42; }", "Answers.btrc").tokenize()).parse()
    data = InterfaceFile.write(program.declarations, None)
    kind = PrebuiltStdlib.PACKAGE_KIND
    key = "package-input"
    PrebuiltStdlib.publish_interface(store, "Answers", data, key, kind, None)
    digest = hashlib.sha256(data).hexdigest()
    blob = ProgramInterface.cache_key(ModularGroupRecord.BTRI_KIND, "group:Answers", digest)
    scan = resolve(5)

    def fallback():
        return PrebuiltStdlib.read_interface(store, scan, "Answers", key, kind, None)

    reads.clear()
    semantic = scan.interface_reads.read(store, "Answers", digest, None, remember=True)
    semantic.decode_all()[0].body.statements.clear()
    full = fallback()
    assert full[0].line == 6 and full[0].body.statements
    assert reads == [blob, key]

    # The same digest cannot authorize a different group or a substituted
    # receipt. A new resolution also needs a new position map.
    with pytest.raises(ValueError, match="missing"):
        scan.interface_reads.read(store, "Other", digest, None)
    store.store_module_unit(key, kind, ProgramInterface.input_receipt("other", digest), None)
    assert fallback() is None
    store.store_module_unit(key, kind, ProgramInterface.input_receipt(key, digest), None)
    scan = resolve(11)
    second = scan.interface_reads.read(store, "Answers", digest, None, remember=True)
    assert second is not semantic and fallback()[0].line == 12
    assert reads.count(blob) == 2

    # Even a previously accepted semantic index cannot supply elided bodies.
    short = _interface()
    PrebuiltStdlib.publish_interface(store, "Answers", short, key, kind, None)
    scan.interface_reads.read(store, "Answers", hashlib.sha256(short).hexdigest(), None, remember=True)
    reads.clear()
    assert fallback() is None and reads == [key]


def test_interface_handoff_budget_never_rejects_an_individually_valid_file(monkeypatch):
    store = RecordingCache()
    lines = SimpleNamespace(merged=lambda group: lambda line: line)
    data = _interface()
    monkeypatch.setattr(ProgramInterface, "MAX_SNAPSHOT_BYTES", len(data))
    indexes = ModularInterfaceReads(lines)

    def read(group):
        return indexes.read(store, group, hashlib.sha256(data).hexdigest(), None, remember=True)

    for group in ("First", "Second"):
        ProgramInterface.store_binary(store, ModularGroupRecord.BTRI_KIND, "group:" + group, data, None)
    first = read("First")
    assert read("First") is first
    second = read("Second")
    assert read("Second") is not second
    indexes.clear()
    assert read("First") is not first


def test_reused_interface_index_keeps_fresh_nodes_markers_and_source_order():
    index = InterfaceIndex(_interface(), line_map=lambda line: line + 3)
    original_markers = {}
    first = index.decode_all(original_markers)
    first[1].members.clear()
    first[2].name = "renamed"
    assert index.lookup(*SECOND).name == "total"
    next_markers = {}
    second = index.decode_all(next_markers)
    assert [(d.name, d.line) for d in second] == [("total", 4), ("Box", 5), ("total", 6)]
    assert len(second[1].members) == 2
    assert original_markers == {id(first[2].body): "defined"}
    assert next_markers == {id(second[2].body): "defined"}
    assert original_markers.keys().isdisjoint(next_markers)


def test_interface_lookup_preserves_spans_templates_and_ordinals():
    index = InterfaceIndex(_interface())
    assert index.lookup(*ABSENT) is None
    assert index.lookup(*FIRST).body is None
    assert index.lookup(*SECOND).body.statements == []  # A defined body, elided outside templates.
    assert index.lookup(*SECOND).line == 3
    box = index.lookup(*BOX)
    assert box.members[-1].body.statements
    box.members.clear()
    assert len(index.lookup(*BOX).members) == 2
    for position, corrupt, intact in ((False, FIRST, SECOND), (True, SECOND, FIRST)):
        broken = InterfaceIndex(_bad_entry(position=position))
        assert broken.lookup(*intact).name == "total"
        with pytest.raises(ValueError):
            broken.lookup(*corrupt)
        assert broken.lookup(*BOX).line == 2
    for malformed in _bad_indices().values():
        with pytest.raises(ValueError):
            InterfaceIndex(malformed)


def _node_digest(index, key):
    try:
        node = index.lookup(*key)
    except ValueError:
        return "invalid"
    if node is None:
        return "absent"
    writer = AstBinaryWriter()
    writer.encode(node)
    parts = writer.string_table(), writer.nodes, writer.positions
    return " ".join(hashlib.sha256(data).hexdigest() for data in parts)


def test_line_runs_resume_across_groups_and_unowned_input(tmp_path):
    a, b, c = (str(tmp_path.resolve() / f"{name}.btrc") for name in "ABC")
    groups = CompilationGroups(((a, b), (c,)))
    paths = ("<prelude>", a, a, c, c, b, "<generated>", c, a, a, b)
    rows = tuple((path, line) for line, path in enumerate(paths, 1))
    numbers = GroupLineNumbers(ResolvedSource("", "", source_positions=rows), groups)
    for owner in (a, c, ""):
        inverse = numbers.merged(owner)
        merged = [i for i, path in enumerate(paths, 1) if groups.group_of(path) == owner]
        for ordinal, line in reversed(list(enumerate(merged, 1))):
            assert numbers.relative(line) == ordinal
            assert inverse(ordinal) == line
        for invalid in (0, len(merged) + 1):
            with pytest.raises(ValueError, match="outside group"):
                inverse(invalid)
    for invalid in (0, len(rows) + 1):
        with pytest.raises(ValueError, match="outside resolved source"):
            numbers.relative(invalid)


def test_group_positions_distinguish_members_of_an_import_cycle(tmp_path):
    a, b, c = (str(tmp_path.resolve() / f"{name}.btrc") for name in "ABC")
    groups = CompilationGroups(((a, b), (c,)))
    original = ((c, 1), (a, 1), (b, 1), (a, 2))
    shifted = ((c, 1), (c, 2), (a, 1), (b, 1), (a, 2))
    before = GroupLineNumbers(ResolvedSource("", "", source_positions=original), groups)
    after = GroupLineNumbers(ResolvedSource("", "", source_positions=shifted), groups)
    assert [before.relative(i) for i in range(1, 5)] == [1, 1, 2, 3]
    source = "\nint first() { return 1; }\nint second() { return 2; }\nint third() { return 3; }\n"
    program = Parser(Lexer(source, a).tokenize()).parse()
    encoded = InterfaceFile.write(program.declarations, lambda _: "defined", line_map=before.relative)
    index = InterfaceIndex(encoded, line_map=after.merged(a))
    for i, name in enumerate(("first", "second", "third"), 3):
        node = index.lookup(TAGS["FunctionDecl"], name)
        assert (node.line, node.col) == (i, program.declarations[i - 3].col)
    with pytest.raises(ValueError):
        InterfaceIndex(encoded, line_map=after.merged(c)).lookup(TAGS["FunctionDecl"], "third")


def test_selfhost_interface_lookups_match_reference(selfhost_driver, tmp_path):
    driver = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/SummaryFileDriver.btrc")
    path = tmp_path / "group.bti"
    queries = [SECOND, BOX, ABSENT, FIRST, BOX]
    for data in (_interface(), _bad_entry(), _bad_entry(position=True), *_bad_indices().values()):
        path.write_bytes(data)
        try:
            index = InterfaceIndex(data, line_map=lambda line: line + 20)
        except ValueError:
            expected = ["invalid index"]
        else:
            expected = [_node_digest(index, key) for key in queries]
        result = subprocess.run(
            [driver, "--interface", path, json.dumps(queries)], capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == expected
