"""Module-unit dispatch can run ahead of the owner without changing output order."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections import Counter
from string import ascii_uppercase
from types import SimpleNamespace

import pytest

from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.modular import ModularCompiler, ModularGenerationRecord, ModularGroupRecord
from src.compiler.python.application.modules import (
    ForkedModuleUnitWorkers,
    ForkedVerificationChecks,
    ModuleShardWork,
    ModuleSourceInputs,
    ModuleUnitCompiler,
    ProgramInterface,
    _GroupState,
)
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.frontend.sources import CompilationGroups
from src.compiler.python.ir.lowering.classes import ClassLowerer
from src.compiler.python.ir.lowering.session import ProgramSourceIndex
from src.compiler.python.ir.lowering.translation_unit import TranslationUnitLowerer
from src.compiler.python.ir.lowering.types import CodegenError
from src.compiler.python.ir.nodes import (
    CType,
    IRBlock,
    IRCall,
    IRExprStmt,
    IRFunctionRef,
    IRGlobalDecl,
    IRModule,
    IRObjectiveCAutoreleasePool,
)
from src.compiler.python.ir.optimization.exceptions.effects import ErrorEffectSolution
from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.parser.parser import Parser
from src.compiler.python.syntax.ast.codec import AstCanonicalRenderer
from src.compiler.python.syntax.ast.generated import Block, ClassDecl, MethodDecl, ReturnStmt, TypeExpr
from tests.harness.module_records import RecordingCache
from tests.unit.python.test_generic_instance_store import ROOT, _run_cli
from tests.unit.python.test_interface_files import _interface_files
from tests.unit.python.test_modular_headers import _write_heavy_multishard_file
from tests.unit.python.test_module_unit_staleness import _command


class _ScriptedPool:
    """Complete the faster worker first, then leave a buffered reply ready for the owner."""

    size = 2

    def __init__(self):
        self.busy = {}
        self.order = iter((1, 0, 1, 0, 0, 1))
        self.sent = []

    def send(self, worker, request):
        assert worker not in self.busy
        self.busy[worker] = request
        self.sent.append((worker, request["group"]))

    def await_reply(self):
        worker = next(self.order)
        return worker, self.busy.pop(worker)

    def poll_reply(self):
        return None


def test_dispatch_refills_before_ordered_retirement():
    pool = _ScriptedPool()

    def requests():
        yield 0, {"group": "first"}
        assert pool.sent == [(0, "first")]
        yield 1, {"group": "second"}
        yield 0, {"group": "pinned"}
        yield -1, {"group": "free"}
        yield 1, {"group": "later"}
        yield -1, {"group": "last"}

    replies = ModuleUnitCompiler._exchange(pool, requests())
    assert next(replies) == (0, {"group": "first"})
    # Worker one finished first and took free work ahead of its later pinned
    # request. Worker zero was refilled before the owner received its result.
    assert pool.sent == [(0, "first"), (1, "second"), (1, "free"), (0, "pinned")]
    assert next(replies) == (1, {"group": "second"})
    assert set(pool.busy) == {0, 1}
    assert [(worker, reply["group"]) for worker, reply in replies] == [
        (0, "pinned"),
        (1, "free"),
        (1, "later"),
        (0, "last"),
    ]
    assert not pool.busy


@pytest.mark.parametrize("order", [(0, 1, 0, 1, 1, 0, 1, 0), (1, 1, 1, 0, 0, 1, 0, 1)])
def test_interface_window_rolls_across_slow_or_buffered_replies(order):
    pool = _ScriptedPool()
    pool.order = iter(order)
    groups = tuple("abcdefgh")
    submitted = []

    def requests():
        for group in groups:
            submitted.append(group)
            yield -1, {"group": group}

    window = 2 * pool.size
    replies = ModuleUnitCompiler._exchange(pool, requests(), window=window)
    for retired, (_, reply) in enumerate(replies, 1):
        assert reply["group"] == groups[retired - 1]
        assert len(submitted) == min(len(groups), retired + window)
        if retired == 3 and order[0] == 0:
            # A new file is already rendering while the last of the
            # original window is still in flight on the other worker.
            assert {request["group"] for request in pool.busy.values()} == {"d", "e"}
    assert not pool.busy and len(pool.sent) == len(groups)


@pytest.mark.parametrize("failed_close", [False, True])
def test_semantic_window_bounds_buffered_replies_until_first_check_retires(monkeypatch, failed_close):
    """A faster worker exhausts the window before the first check completes."""

    class Checks(_ScriptedPool):
        def __init__(self, count, handle):
            super().__init__()
            assert count == self.size
            self.handle = handle

        def send(self, worker, request):
            super().send(worker, dict(request, group=request["index"]))

        def await_reply(self):
            worker = 1 if 1 in self.busy else 0
            request = self.busy.pop(worker)
            if request["index"] == 0:
                assert len(self.sent) == 2 * self.size
            return worker, self.handle(request)

        def close(self):
            assert not self.busy
            if failed_close:
                raise CodegenError("late verification worker failure")

        def terminate(self):
            self.busy.clear()

    monkeypatch.setattr(ForkedModuleUnitWorkers, "start", staticmethod(Checks))
    checks = [lambda i=i: str(i) for i in range(4 * Checks.size)]
    results = ["prior"]
    session = SimpleNamespace(errors=[], diagnostics=[])
    completed = ForkedVerificationChecks(Checks.size, None).run(checks, session, results=results)
    assert completed is (not failed_close)
    assert results == (["prior"] if failed_close else ["prior", *(str(i) for i in range(len(checks)))])


def test_interface_window_stops_submission_after_buffered_failure():
    class FailingPool(_ScriptedPool):
        def await_reply(self):
            worker, request = super().await_reply()
            if request["group"] == "second":
                return worker, {"ordered_failure": CodegenError("second")}
            return worker, request

    pool = FailingPool()
    requests = ((-1, {"group": name}) for name in ("first", "second", "unsent"))
    replies = ModuleUnitCompiler._exchange(pool, requests, window=pool.size)
    assert next(replies) == (0, {"group": "first"})
    with pytest.raises(CodegenError, match="^second$"):
        next(replies)
    assert pool.sent == [(0, "first"), (1, "second")]


def test_modular_snapshots_skip_only_restored_semantic_owners(monkeypatch):
    groups = ("restored", "syntax", "live")
    scan = SimpleNamespace(topo_order=groups, group_of_file={name: name for name in groups}, line_numbers=None)
    source = SimpleNamespace(stdlib_source="", map_line=lambda line, _: (groups[line], 1))
    prebuilt = SimpleNamespace(scan=scan, records={"restored": object()}, interfaces={"syntax": object()})
    declarations = [SimpleNamespace(line=index) for index in range(len(groups))]
    rendered = []

    def render(items, _):
        rendered.append(groups[items[0].line])
        return items[0]

    monkeypatch.setattr(ModularCompiler, "prepare_group_interface", staticmethod(render))
    snapshots = ModularCompiler.prepare_whole_program_interfaces(source, declarations, prebuilt=prebuilt)
    assert rendered == ["syntax", "live"]
    assert snapshots == {"syntax": declarations[1], "live": declarations[2]}


def test_missing_shards_and_instances_start_in_body_work_order():
    # Reachable free functions alternate between shards.
    work = ModuleShardWork()
    work.functions = [2, 7, 2]
    light, heavy = work.place(2, {})
    assert (light, heavy) == (4, 7)
    method = MethodDecl(return_type=TypeExpr(base="int"), body=Block(statements=[ReturnStmt()]))
    template = ClassDecl(name="Box", generic_params=["T"], members=[method])
    states = [
        _GroupState("padded", "", lines=50, work=1),
        _GroupState("first", "", work=light),
        _GroupState("instance-a", "", template=template),
        _GroupState("second", "", work=heavy),
        _GroupState("instance-b", "", template=template),
    ]
    order = ModuleUnitCompiler._lowering_order(states)
    assert [state.name for state in order] == ["second", "first", "instance-a", "instance-b", "padded"]
    assert states[0].name == "padded"


def test_class_method_shards_preserve_ties_and_accumulated_loads():
    def method(name):
        return MethodDecl(name=name, return_type=TypeExpr(base="int"), body=Block(statements=[ReturnStmt()]))

    first = ClassDecl(name="A", members=[method("a"), method("unused"), method("b"), method("c")])
    second = ClassDecl(name="B", members=[method("d")])
    reach = SimpleNamespace(reaches=lambda _: True, reaches_method=lambda _, member: member.name != "unused")
    work = ModuleShardWork()
    work.add(first, reach)
    work.add(second, reach)
    plans = {}
    costs = work.place(3, plans)
    a, b = plans[id(first)], plans[id(second)]
    assert [m.name for m in a.methods] == ["a", "b", "c"]
    assert a.assigned == [1, 2, 1]
    assert b.assigned == [2]
    assert b.before == a.after and b.after == costs
    assert b.matches(second.members, a.after)
    assert not b.matches([method("d")], a.after)
    assert not b.matches(second.members, a.before)
    assert not a.matches(first.members, a.before)


def test_shared_method_placement_survives_a_body_edit(tmp_path, monkeypatch, immutable_btrcc):
    root = tmp_path.resolve()
    entry = root / "Main.btrc"
    entry.write_text('import "./Heavy.btrc";\nint main() { return (new HeavyController()).runAll(2) + Extra.value(); }\n')
    heavy = root / "Heavy.btrc"
    _write_heavy_multishard_file(heavy, "", "x")
    original = heavy.read_text() + "class Extra { class int value() { return 3; } }\n"
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(root / "program"), module_jobs=1)
    cache = RecordingCache()
    weigh = ClassLowerer.method_shard_weight
    seen = {}

    def once(body):
        assert id(body) not in seen
        seen[id(body)] = body
        return weigh(body)

    monkeypatch.setattr(ClassLowerer, "method_shard_weight", staticmethod(once))
    for label, body in (("cold", original), ("edited", original.replace("return 3;", "return 5;"))):
        heavy.write_text(body)
        seen.clear()
        result = Compiler(cache=cache).compile(entry.read_text(), str(entry), options)
        assert result.successful and seen, (result.failure, result.diagnostics)
        assert len([name for name in result.c_unit_names if name.startswith("unit-Heavy-")]) > 1
        expected = {"program.c": result.c_source.encode()}
        for name, text in zip(result.c_unit_names, result.c_units, strict=True):
            expected[f"program.{name}.c"] = text.encode()
        for name, text in zip(result.c_header_names, result.c_headers, strict=True):
            expected[name] = text.encode()
        parallel, _ = _run_cli(
            [str(immutable_btrcc)], entry, root / label, root / "parallel", jobs=2, extra_args=("--no-stdlib",)
        )
        assert parallel == expected
    clean, _ = _run_cli(
        [str(immutable_btrcc)], entry, root / "fresh", root / "fresh-cache", jobs=1, extra_args=("--no-stdlib",)
    )
    assert clean == expected


@pytest.mark.parametrize("owner", ["", "consumer"])
def test_dispatch_discovery_keeps_deferred_and_address_taken_targets_in_registration_order(owner):
    index = ProgramSourceIndex(
        native_interfaces={"Native"},
        active_interfaces=dict.fromkeys(("First", "Native", "Second", "Unused")),
        dispatcher_owners={"Second_read": ["Second"], "First_read": ["First"]},
    )
    module = IRModule()
    module.global_decls.append(
        IRGlobalDecl(c_type=CType(text="Reader"), name="callback", init=IRFunctionRef(name="Second_read"))
    )
    handler = IRBlock(
        stmts=[
            IRObjectiveCAutoreleasePool(
                body=IRBlock(stmts=[IRExprStmt(expr=IRCall(callee="First_read"))])
            )
        ]
    )
    emitted = []
    lowerer = SimpleNamespace(
        _source_index=lambda: index,
        _session=SimpleNamespace(module=module, owned_group=owner, shard_index=0, modular_headers=True),
        _exceptions=SimpleNamespace(pending_native_handler_bodies=lambda: [handler]),
        _classes=SimpleNamespace(emit_interface_dispatchers=emitted.append),
    )
    TranslationUnitLowerer._emit_referenced_interfaces(lowerer)
    assert emitted == (["First", "Native", "Second"] if not owner else ["First", "Second"])


def test_module_headers_and_tuple_shapes_share_the_program_index(tmp_path, monkeypatch, immutable_btrcc):
    root = tmp_path.resolve()
    (root / "Reading.btrc").write_text(
        "#pragma pack(push, 1)\nstruct Reading { char code; int value; };\n#pragma pack(pop)\n"
        "interface ISource { int read(); }\n"
        "interface IChannel extends ISource { int write(int value); }\n"
        "interface Unused { int read(); }\n"
        "int offset = 3;\n"
    )
    (root / "Packet.btrc").write_text(
        'import "./Reading.btrc";\n'
        "struct Packet { struct Body body; };\n"
        "struct Body { struct Reading reading; };\n"
        "class Channel implements IChannel {\n"
        "    public int read() { return offset; }\n"
        "    public int write(int value) { return value; }\n"
        "}\n"
        "int transfer(ISource input, IChannel output) { return output.write(input.read()); }\n"
        "int sample(struct Packet* packet) {\n"
        "    (int, int) pair = (packet->body.reading.value, offset);\n"
        "    return pair._0 + pair._1;\n}\n"
    )
    entry = root / "Main.btrc"
    entry.write_text(
        'import "./Reading.btrc";\n'
        'import "./Packet.btrc";\n'
        "int main() {\n"
        "    Channel channel = new Channel();\n"
        "    struct Packet packet; packet.body.reading.value = transfer(channel, channel);\n"
        "    return sample(&packet);\n"
        "}\n"
    )
    layouts = TranslationUnitLowerer.declaration_pack_alignments
    declarations = TranslationUnitLowerer._declarations_for_unit
    indices = {}
    plans = []

    def plan(program):
        plans.append(program)
        return layouts(program)

    def select(lowerer, grouped, *, directives=False):
        if grouped and lowerer._session.owned_group is not None:
            indices[lowerer._session.owned_group] = lowerer._source_index()
        yield from declarations(lowerer, grouped, directives=directives)

    monkeypatch.setattr(TranslationUnitLowerer, "declaration_pack_alignments", staticmethod(plan))
    monkeypatch.setattr(TranslationUnitLowerer, "_declarations_for_unit", select)
    options = CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(root / "program"), module_jobs=1)
    result = Compiler(cache=RecordingCache()).compile(entry.read_text(), str(entry), options)
    assert result.successful, (result.failure, result.diagnostics)
    assert len(plans) == 1
    assert {str(root / name) for name in ("Reading.btrc", "Packet.btrc", "Main.btrc")} <= indices.keys()
    assert len({id(index) for index in indices.values()}) == 1
    expected = {"program.c": result.c_source.encode()}
    for name, text in zip(result.c_unit_names, result.c_units, strict=True):
        expected[f"program.{name}.c"] = text.encode()
    for name, text in zip(result.c_header_names, result.c_headers, strict=True):
        expected[name] = text.encode()
    parallel, _ = _run_cli(
        [str(immutable_btrcc)], entry, root / "parallel", root / "cache", jobs=2, extra_args=("--no-stdlib",)
    )
    assert parallel == expected


def test_realtime_snapshot_division_keeps_pointer_cycles_and_lock_free_proofs(tmp_path, immutable_btrcc):
    root = tmp_path.resolve()
    entry = root / "Main.btrc"
    (root / "Frames.btrc").write_text("""
struct Reader { struct Pages* pages; };
struct Pages { struct Layout layout; Atomic<long long>* position; struct Reader* reader; };
struct Layout { int width; };

@realtime long long readPage(struct Reader* reader, long long frame, Span<float> dst, Span<const float> src) {
    int width = reader->pages->layout.width;
    if (width <= 0) { dst.fill(0.0f); return -1LL; }
    long long page = frame / width;
    if (!dst.copyFrom(src)) { return -1LL; }
    reader->pages->position[0].fetchAdd(frame % width, MemoryOrder.RELEASE);
    return page;
}
""")
    entry.write_text("""
import "./Frames.btrc";
int main() {
    Atomic<long long> cursor = Atomic(0LL);
    struct Pages pages = {{4}, &cursor, null};
    struct Reader reader = {&pages};
    pages.reader = &reader;
    float output[2] = {0.0f, 0.0f};
    const float input[2] = {1.0f, 2.0f};
    long long page = readPage(pages.reader, 9LL, Span(output), Span(input));
    return page == 2LL && cursor.load(MemoryOrder.ACQUIRE) == 1LL ? 0 : 1;
}
""")
    expected = None
    for compiler, command in (
        ("python", [sys.executable, "-m", "src.compiler.python.main"]),
        ("btrcc", [str(immutable_btrcc)]),
    ):
        for jobs in (1, 2):
            path = root / f"{compiler}-{jobs}"
            output, _ = _run_cli(command, entry, path, path / "cache", jobs=jobs, extra_args=("--no-stdlib",))
            text = b"\n".join(output.values())
            assert b"ATOMIC_LLONG_LOCK_FREE == 2" in text
            assert b"__btrc_div(" not in text and b"__btrc_mod(" not in text
            if expected is None:
                expected = output
            assert output == expected


def test_all_ready_workers_refill_before_lowering_reply_is_decoded():
    class SimultaneousPool(_ScriptedPool):
        def poll_reply(self):
            return self.await_reply()

    pool = SimultaneousPool()
    pool.order = iter((0, 1, 1, 0))
    requests = ((-1, {"group": name}) for name in ("a", "b", "c", "d"))
    replies = ModuleUnitCompiler._exchange(pool, requests)
    assert next(replies) == (0, {"group": "a"})
    assert pool.sent == [(0, "a"), (1, "b"), (0, "c"), (1, "d")]
    assert [reply["group"] for _, reply in replies] == ["b", "c", "d"]
    assert not pool.busy


def test_parallel_failures_keep_serial_diagnostic_priority():
    class FailingPool(_ScriptedPool):
        def await_reply(self):
            worker, request = super().await_reply()
            return worker, {"diagnostic": CodegenError(request["group"])}

    states = [
        _GroupState("first", "", lines=6, work=1),
        _GroupState("tied", "", lines=6, work=2),
        _GroupState("dense", "", lines=1, work=3),
    ]
    pool = FailingPool()
    with pytest.raises(CodegenError, match="^first$"):
        ModuleUnitCompiler._lower_groups(pool, states)
    assert pool.sent == [(0, "dense"), (1, "tied"), (1, "first")]
    assert not pool.busy


def test_pinned_failures_follow_request_order():
    class FailingPool(_ScriptedPool):
        def await_reply(self):
            worker, request = super().await_reply()
            return worker, {"ordered_failure": CodegenError(request["group"])}

    pool = FailingPool()
    requests = [(0, {"group": "first"}), (1, {"group": "second"}), (1, {"group": "unsent"})]
    with pytest.raises(CodegenError, match="^first$"):
        list(ModuleUnitCompiler._exchange(pool, requests))
    assert pool.sent == [(0, "first"), (1, "second")]
    assert not pool.busy


@pytest.mark.parametrize("miss", [True, False])
@pytest.mark.parametrize("phase", ["lower", "finish"])
def test_scoped_workers_cancel_at_the_first_serial_failure(monkeypatch, miss, phase):
    class Pool(_ScriptedPool):
        terminated = False

        def send(self, worker, request):
            assert worker not in self.busy
            if "atoms" in request:
                assert self.sent[request["index"]] == worker
            else:
                self.sent.append(worker)
            self.busy[worker] = request

        def await_reply(self):
            worker, request = super().await_reply()
            return worker, self.handle(request)

        def terminate(self):
            self.terminated = True

    pool = Pool()

    def start(count, handle):
        assert count == pool.size
        pool.handle = handle
        return pool

    monkeypatch.setattr(ForkedModuleUnitWorkers, "start", staticmethod(start))
    completed = []

    def fail(name):
        completed.append(name)
        if name == "first" and miss:
            return None
        raise CodegenError(name)

    def lower(shard):
        if phase == "lower":
            return fail(shard.name)
        return SimpleNamespace(mentions=frozenset({f"T:{shard.name}"}))

    def solve():
        return ErrorEffectSolution(frozenset({"T:first", "T:second"})), []

    def finish(shard, atoms):
        assert atoms == {f"T:{shard.name}"}
        return fail(shard.name)

    def run():
        staged = [SimpleNamespace(name=name) for name in ("first", "second")]
        return ModularCompiler._run_scoped_units(staged, pool.size + 1, lower, solve, finish, pytest.fail, None)

    if miss:
        assert run() is None
    else:
        with pytest.raises(CodegenError, match="^first$"):
            run()
    assert completed == ["second", "first"]
    assert pool.terminated


def _refused(command, main, work, cache, jobs):
    work.mkdir()
    env = {**os.environ, "BTRC_CACHE_DIR": str(cache), "PYTHONPATH": str(ROOT)}
    env.pop("BTRC_TIMING", None)
    result = subprocess.run(
        [
            *command,
            "--strict-imports",
            "--no-stdlib",
            "--module-units",
            "--jobs",
            str(jobs),
            "--emit-units",
            str(work / "program"),
            str(main),
            "-o",
            str(work / "program.c"),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert not result.stdout and not list(work.glob("program*.c"))
    return result.stderr


def test_two_rejected_units_report_only_the_serial_error_after_edits(compiler, request, tmp_path):
    """The shorter body can fail first. Only the longer file's diagnostic belongs to the CLI."""
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    main.write_text('import "./East.btrc";\nimport "./West.btrc";\nint main() { return east() + west(); }\n')

    def edit(key):
        for name, padding in (("East", "/*\n  padding\n*/\n"), ("West", "")):
            (root / f"{name}.btrc").write_text(
                f"#include <termios.h>\n{padding}int {name.lower()}() {{\n"
                f"\tint values[32];\n\tvalues[{key}] = 1;\n\treturn 0;\n}}\n"
            )

    edit("(int)VMIN")
    cache = root / "cache"
    before, _ = _run_cli(command, main, root / "before", cache, jobs=2, extra_args=("--no-stdlib",))
    edit("VMIN")
    expected = "error: opaque C operand at 7:9 precedes an ordered sibling in assignment target; cast it explicitly\n"
    # Include more jobs than independent owners. No aborted generation can
    # expose a provisional worker index to a later edit.
    for jobs in (1, 2, 4):
        failed = root / f"failed{jobs}"
        assert _refused(command, main, root / f"reject{jobs}", failed, jobs) == expected
        for marker in failed.glob("modules-v1/*/record.txt"):
            assert marker.read_text().split("\n", 3)[-1] != ModularGenerationRecord.LATEST_KIND
    assert _refused(command, main, root / "edited", cache, 2) == expected
    edit("(int)VMIN")
    repaired, _ = _run_cli(command, main, root / "after", cache, jobs=2, extra_args=("--no-stdlib",))
    assert repaired == before


def test_reached_generic_operator_reports_its_imported_source(compiler, request, tmp_path):
    """A deferred failure must retain its definition site through specialization and worker replies."""
    command = _command(compiler, request)
    root = tmp_path.resolve()
    dependency = root / "Ordered.btrc"
    dependency.write_text(
        "class Item { public Item() {} }\n"
        "class Ordered<T> {\n"
        "    public Ordered() {}\n"
        "    public bool less(T left, T right) { return left < right; }\n"
        "}\n"
    )
    main = root / "Main.btrc"
    main.write_text(
        'import "./Ordered.btrc";\n'
        "int main() {\n"
        "    Ordered<Item> order = new Ordered<Item>();\n"
        "    return order.less(new Item(), new Item()) ? 1 : 0;\n"
        "}\n"
    )
    expected = (
        f"error: operator '<' is not defined for reference operands; only == and != are portable at {dependency}:4\n"
    )
    for jobs in (1, 2):
        assert _refused(command, main, root / f"out{jobs}", root / f"cache{jobs}", jobs) == expected


def _layout_records(cycle=False):
    names = [f"Packet{letter}" for letter in ascii_uppercase]
    rows = []
    for index, name in enumerate(names):
        if index + 1 < len(names):
            target = f"struct {names[index + 1]}"
        else:
            target = f"struct {names[0]}" if cycle else "int"
        rows.append(
            f"struct {name} {{ {target} nested; int north; int south; int west; int east; "
            "int start; int end; };\n"
        )
    return "".join(rows)


def _signature_sources(root):
    (root / "Reading.btrc").write_text(
        "typedef void Empty;\ntypedef Empty NoInputs;\ntypedef int ReadingCount;\ninterface Reading { int read(); }\n"
        "struct ReadingValue { int value; };\ntypedef struct ReadingValue ReadingValue;\n"
        + _layout_records()
    )
    for side in ("East", "West"):
        rows = ['import "./Reading.btrc";\n']
        for letter in ascii_uppercase:
            name = side + letter
            rows.append(
                f"class {name} implements Reading {{\n"
                f"    public {name}() {{}}\n"
                f"    public int read() {{ return {ord(letter)}; }}\n"
                "    public int next(int step) { return self.read() + step; }\n"
                f"    public void checkState(bool ok) {{ if (!ok) {{ missing{side}(); }} }}\n"
                "}\n"
            )
            # Both imports depend on static methods declared below. Once
            # those methods settle, the waiting callers form a second wave.
            for suffix in "ABC":
                rows.append(f"void wait{side}{letter}{suffix}() {{ {side}Failure.fail(); }}\n")
        # The wrapper precedes its unannotated callee, which only becomes
        # known to diverge once the static method's body has been visited.
        rows.append(
            f"@noreturn void require{side}() {{ missing{side}(); }}\n"
            f"void missing{side}() {{ {side}Failure.fail(); }}\n"
            f'class {side}Failure {{ class void fail() {{ throw "missing"; }} }}\n'
        )
        rows.append(f"ReadingCount sample{side}(Empty) {{ {side}A item = {side}A(); return item.next(1); }}\n")
        rows.append(
            f"int read{side}(NoInputs) {{\n"
            "    ReadingCount (*sample)(NoInputs);\n"
            f"    sample = sample{side};\n"
            "    struct ReadingValue result = {sample()};\n"
            "    return result.value;\n"
            "}\n"
        )
        (root / f"{side}.btrc").write_text("".join(rows))
    main = root / "Main.btrc"
    main.write_text(
        'import "./East.btrc";\nimport "./West.btrc";\nint main() { return readEast() - readWest(); }\n'
    )
    return main


def test_signature_normalization_distinguishes_lexical_parameters_from_tags_and_aliases():
    source = """\
struct Reading { int value; };
typedef struct Reading Reading;
typedef void NoInputs;
typedef NoInputs Empty;
class Picker<Reading, Empty> {
    public CFunction<Reading, Empty> local;
    public CFunction<struct Reading, NoInputs> concrete;
}
struct Slot { CFunction<Reading, NoInputs> read; };
"""
    program = Parser(Lexer(source, "<signatures>").tokenize()).parse()
    analyzer = SemanticAnalyzer()
    analyzer.session.begin(program)
    analyzer.declarations.register(program)
    assert not analyzer.session.errors
    _, identity, _, _, picker, slot = program.declarations
    assert identity.original.base == "struct Reading"
    local, concrete = picker.members
    assert [arg.base for arg in local.type.generic_args] == ["Reading", "Empty"]
    assert [arg.base for arg in concrete.type.generic_args] == ["struct Reading"]
    assert [arg.base for arg in slot.fields[0].type.generic_args] == ["struct Reading"]


def test_identity_typedefs_do_not_require_a_void_parameter_rewrite():
    source = (
        "typedef struct Point Point; typedef union Number Number; typedef enum Color Color;\n"
        "struct Point { int x; }; union Number { int code; }; enum Color { Red, Blue };\n"
        "typedef int Count;\n"
    )
    program = Parser(Lexer(source, "<identities>").tokenize()).parse()
    analyzer = SemanticAnalyzer()
    analyzer.session.begin(program)
    analyzer.declarations.register(program)
    assert not analyzer.session.errors
    assert set(analyzer.index.typedef_table).isdisjoint({"Point", "Number", "Color"})
    assert analyzer.index.typedef_table["Count"].base == "int"


@pytest.mark.parametrize("damage", ["none", "missing", "truncated", "reordered", "unknown"])
def test_layout_plans_publish_only_complete_ordered_ranges(damage):
    program = Parser(Lexer(_layout_records(), "<layouts>").tokenize()).parse()
    analyzer = SemanticAnalyzer()
    analyzer.session.begin(program)
    analyzer.declarations.register(program)
    assert not analyzer.session.errors

    class Runner:
        jobs = 2
        called = False

        def run(self, checks, session, *, phase, results):
            assert phase == "aggregate-layouts"
            assert 2 <= len(checks) <= 2 * self.jobs
            self.called = True
            results.extend(reversed([check() for check in reversed(checks)]))
            if damage == "missing":
                results.pop()
            elif damage == "truncated":
                results[-1] = results[-1][:-1]
            elif damage == "reordered":
                results.reverse()
            elif damage == "unknown":
                results[0] = results[0].replace("\tPacketB", "\tUnknown")
            return True

    runner = Runner()
    plan = analyzer._layout_plan(program, runner)
    assert runner.called
    if damage == "none":
        assert list(plan) == [f"Packet{letter}" for letter in ascii_uppercase]
        assert plan["PacketA"] == {"PacketB"} and not plan["PacketZ"]
    else:
        assert plan is None
    analyzer.aggregates.validate_declarations(program, layouts=plan)
    assert not analyzer.session.errors


def test_layout_cycle_crossing_worker_ranges_keeps_the_serial_diagnostic(compiler, request, tmp_path):
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    main.write_text(_layout_records(cycle=True) + "int main() { return 0; }\n")
    serial = _refused(command, main, root / "serial", root / "one", 1)
    assert "dependency cycle" in serial
    for jobs in (2, 4):
        assert _refused(command, main, root / f"workers-{jobs}", root / f"cache-{jobs}", jobs) == serial


@pytest.mark.parametrize("reply", ["serial", "valid", "failed", "missing", "truncated", "invalid"])
def test_declaration_workers_select_without_mutating_and_replay_incomplete_ranges(reply, monkeypatch):
    source = "typedef void Empty;\nstruct ReadingValue { int value; };\nint sample(Empty) { return 1; }\n"
    source += "typedef int Count;\nvoid pointer(Empty) { Count (*read)(Empty); }\n"
    source += "".join(f"void keep{left}{right}() {{ return; }}\n" for left in ascii_uppercase for right in "ABCDE")
    source += "struct ReadTable { CFunction<struct ReadingValue, Empty> read; };\n"
    program = Parser(Lexer(source, "<declaration-types>").tokenize()).parse()
    sample = program.declarations[2]
    pointer = program.declarations[4]
    callback = program.declarations[-1].fields[0].type

    class Runner:
        jobs = 2
        called = False

        def run(self, checks, session, *, phase="semantic-check", results=None):
            assert phase == "declaration-types"
            self.called = True
            # Finish the later declarations first, then retire in source order.
            results.extend(reversed([check() for check in reversed(checks)]))
            assert sample.params[0].type.base == "Empty"
            assert pointer.body.statements[0].expr is not None
            assert [arg.base for arg in callback.generic_args] == ["struct ReadingValue", "Empty"]
            if reply != "valid":
                # Discard even a well-formed first reply if a later one fails.
                results[0] = "-" * len(results[0])
                if reply == "failed":
                    return False
                if reply == "missing":
                    results.pop()
                else:
                    results[-1] = results[-1][:-1] + ("!" if reply == "invalid" else "")
            return True

    runner = Runner()
    analyzer = SemanticAnalyzer()
    analyzer.session.begin(program)
    walk = analyzer.declarations._type_sites
    owner = []

    def trace(declarations, unshadowed, shadowed, candidates):
        if candidates is not None:
            owner.extend(declarations)
        return walk(declarations, unshadowed, shadowed, candidates)

    monkeypatch.setattr(analyzer.declarations, "_type_sites", trace)
    analyzer.declarations.register(program, None if reply == "serial" else runner)
    assert runner.called == (reply != "serial") and not analyzer.session.errors
    assert owner == [sample, pointer, program.declarations[-1]]
    assert not sample.params
    assert [arg.base for arg in pointer.body.statements[0].type.generic_args] == ["Count"]
    assert [arg.base for arg in callback.generic_args] == ["ReadingValue"]


def _ordinary_methods():
    return "".join(
        f"    public int slot{left}{right}(int value) {{ return value; }}\n"
        for left in ascii_uppercase
        for right in "ABCDE"
    )


@pytest.mark.parametrize("incomplete", [False, True])
def test_member_ranges_keep_the_enclosing_generic_scope_and_one_lexical_owner(monkeypatch, incomplete):
    source = (
        "typedef void Empty;\ntypedef int Count;\nstruct T { int value; };\n"
        "class Table<T> {\n"
        "    public T first(T value) { Count (*read)(Empty); return value; }\n"
        + _ordinary_methods()
        + "    public T last(T value) { Count (*load)(Empty); return value; }\n"
        "}\n"
    )
    program = Parser(Lexer(source, "<class-ranges>").tokenize()).parse()
    table = program.declarations[-1]
    first, last = table.members[0], table.members[-1]

    class Runner:
        jobs = 2
        called = False

        def run(self, checks, session, *, phase="semantic-check", results=None):
            assert phase == "declaration-types" and 1 < len(checks) <= self.jobs * 2
            self.called = True
            results.extend(reversed([check() for check in reversed(checks)]))
            assert first.body.statements[0].expr and last.body.statements[0].expr
            if incomplete:
                results.pop()
            return True

    runner = Runner()
    analyzer = SemanticAnalyzer()
    analyzer.session.begin(program)
    walk = analyzer.declarations._type_sites
    resolve = analyzer.declarations._disambiguate_function_pointer_statements
    rewritten = []
    owners = []

    def trace(declarations, unshadowed, shadowed, candidates):
        if candidates is not None:
            for declaration in declarations:
                if isinstance(declaration, ClassDecl):
                    rewritten.extend(member.name for member in declaration.members)
        return walk(declarations, unshadowed, shadowed, candidates)

    def lexical(whole, selected):
        owners.extend(selected)
        return resolve(whole, selected)

    monkeypatch.setattr(analyzer.declarations, "_type_sites", trace)
    monkeypatch.setattr(analyzer.declarations, "_disambiguate_function_pointer_statements", lexical)
    analyzer.declarations.register(program, runner)
    assert runner.called and not analyzer.session.errors
    assert len(owners) == 1 and owners[0] is table
    assert rewritten[0] == "first" and rewritten[-1] == "last"
    assert (rewritten == [member.name for member in table.members]) == incomplete
    for method in (first, last):
        assert method.return_type.base == method.params[0].type.base == "T"
        assert [arg.base for arg in method.body.statements[0].type.generic_args] == ["Count"]


def test_pointer_disambiguation_visits_only_possible_declarators_and_keeps_shadowing(monkeypatch):
    source = """\
typedef int Count;
typedef void Empty;
struct Record { int value; };
typedef CFunction<int, int> Transform;
void ordinary(Empty) { struct Record value = {1}; }
void nested() { if (true) { Count (*read)(Count); } }
void loop() { for (Count (*step)(Count); false; ) {} }
void indirect() { Count* (*address)(Count); }
void shadow(Transform* cb) { Count Count = 2; Count * (*cb)(Count); }
void invoke(int* key, int arg) { pick (*key)(arg); }
int doubleValue(int value) { return value + value; }
Transform pick(int value) { return doubleValue; }
"""
    program = Parser(Lexer(source, "<ambiguous>").tokenize()).parse()
    analyzer = SemanticAnalyzer()
    analyzer.session.begin(program)
    visit = analyzer.declarations._disambiguate_function_pointer_statements
    owners = []

    def trace(whole, selected):
        owners.extend(item.name for item in selected)
        return visit(whole, selected)

    monkeypatch.setattr(analyzer.declarations, "_disambiguate_function_pointer_statements", trace)
    analyzer.declarations.register(program)
    assert owners == ["nested", "loop", "indirect", "shadow", "invoke"]
    ordinary, nested, loop, indirect, shadow, invoke = program.declarations[4:10]
    assert not ordinary.params and ordinary.body.statements[0].type.base == "Record"
    assert nested.body.statements[0].then_block.statements[0].name == "read"
    assert loop.body.statements[0].init.declarations[0].name == "step"
    assert indirect.body.statements[0].type.generic_args[0].pointer_depth == 1
    assert shadow.body.statements[1].expr is not None
    assert invoke.body.statements[0].expr is not None


def test_parameter_and_contract_ranges_share_the_compiler_budget(immutable_btrcc, tmp_path):
    root = tmp_path.resolve()
    main = _signature_sources(root)
    expected = None
    for compiler, command in (
        ("python", [sys.executable, "-m", "src.compiler.python.main"]),
        ("btrcc", [str(immutable_btrcc)]),
    ):
        for jobs in (1, 2):
            work = root / f"{compiler}-{jobs}"
            output, timing = _run_cli(
                command, main, work, work / "cache", jobs=jobs, extra_args=("--no-stdlib",), timing=True
            )
            for phase in (
                "declaration-types",
                "signature-parameters",
                "signature-contracts",
                "aggregate-layouts",
                "divergence",
                "divergence-ready",
                "realtime-effects",
                "blocking-effects",
            ):
                if jobs == 1:
                    assert f"{phase}-workers=" not in timing
                elif hasattr(os, "fork"):
                    assert f"{phase}-workers={jobs}" in timing
            if expected is None:
                expected = output
            assert output == expected


def test_one_large_class_shares_parameter_workers_and_keeps_first_error(immutable_btrcc, tmp_path):
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    main.write_text(
        'import "./Table.btrc";\nint main() { Table table = Table(); return table.first() - table.last(); }\n'
    )
    source = root / "Table.btrc"
    valid = (
        "typedef void Empty;\nclass Table {\n"
        "    public Table() {}\n"
        "    public int first(Empty) { return 1; }\n"
        + _ordinary_methods()
        + "    public int last(Empty) { return 1; }\n}\n"
    )
    expected = None
    for compiler, command in (
        ("python", [sys.executable, "-m", "src.compiler.python.main"]),
        ("btrcc", [str(immutable_btrcc)]),
    ):
        source.write_text(valid)
        for jobs in (1, 2):
            work = root / f"{compiler}-{jobs}"
            output, timing = _run_cli(
                command, main, work, work / "cache", jobs=jobs, extra_args=("--no-stdlib",), timing=True
            )
            if jobs > 1 and hasattr(os, "fork"):
                for phase in ("declaration-types", "signature-parameters"):
                    assert f"{phase}-workers={jobs}" in timing
            if expected is None:
                expected = output
            assert output == expected
        source.write_text(valid.replace("(Empty)", "(Empty invalid)"))
        serial = _refused(command, main, root / f"{compiler}-serial", root / f"{compiler}-one", 1)
        assert "Table.btrc" in serial and "A 'void' parameter must be the only one" in serial
        for jobs in (2, 4):
            prefix = f"{compiler}-bad-{jobs}"
            assert _refused(command, main, root / prefix, root / f"{prefix}-cache", jobs) == serial


@pytest.mark.parametrize("annotation", ["ui", "realtime"])
def test_cross_group_effect_witness_keeps_first_callee_and_source_location(compiler, request, tmp_path, annotation):
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = _signature_sources(root)
    for side in ("East", "West"):
        path = root / f"{side}.btrc"
        path.write_text(
            path.read_text()
            + f"@blocking(io) void load{side}() {{}}\n"
            + f"void inspect{side}() {{ load{side}(); }}\n"
        )
    main.write_text(
        'import "./East.btrc";\nimport "./West.btrc";\n'
        f"@{annotation} void render() {{ inspectWest(); inspectEast(); }}\n"
        "int main() { render(); return readEast() - readWest(); }\n"
    )
    serial = _refused(command, main, root / "serial", root / "one", 1)
    assert "render -> inspectWest -> loadWest" in serial
    assert "West.btrc" in serial and "loadEast" not in serial
    for jobs in (2, 4):
        assert _refused(command, main, root / f"workers-{jobs}", root / f"cache-{jobs}", jobs) == serial


@pytest.mark.parametrize("effect", ["blocking", "realtime"])
@pytest.mark.parametrize("damage", ["none", "failed", "missing", "truncated", "reordered", "unknown", "location"])
def test_effect_ranges_publish_only_complete_graphs(damage, effect):
    class Runner:
        jobs = 2
        called = False

        def run(self, checks, session, *, phase="semantic-check", results=None):
            if phase != f"{effect}-effects":
                return False
            self.called = True
            # Exercise a different completion order without sharing worker state.
            results.extend(reversed([check() for check in reversed(checks)]))
            if damage == "failed":
                return False
            if damage == "missing":
                results.pop()
            elif damage == "truncated":
                results[-1] = results[-1][:-1]
            elif damage == "reordered":
                results.reverse()
            elif damage == "unknown":
                results[-1] = results[-1].replace("\tfunction:load", "\tfunction:unknown")
            elif damage == "location":
                rows = results[-1].split("\n")
                pos = next(i for i, row in enumerate(rows) if row.endswith("\tfunction:load"))
                fields = rows[pos].split("\t")
                fields[1] = "-1"
                rows[pos] = "\t".join(fields)
                results[-1] = "\n".join(rows)
            return True

    source = "@blocking(io) void load() {}\nvoid entry() { forward(); }\n"
    source += "interface Gate { @blocking(io) void invoke(); }\nvoid direct(Gate gate) { gate.invoke(); }\n"
    source += "".join(f"void keep{a}{b}() {{ return; }}\n" for a in ascii_uppercase for b in "ABCDE")
    source += (
        "void forward() { load(); }\n"
        "void shadow(CFunction<void> load) { load(); }\n"
        "void left() { right(); }\nvoid right() { left(); load(); }\n"
    )
    if effect == "realtime":
        source += (
            "int fold() { int sum = 0; for (int i = 0; i < 4; i++) { sum += i; } return sum; }\n"
            "@realtime int scale(int count) { int width = count; if (width <= 0) { return 0; } return fold() / width; }\n"
        )

    def analyze(runner):
        program = Parser(Lexer(source, "<effects>").tokenize()).parse()
        analyzer = SemanticAnalyzer()
        result = analyzer.analyze(
            program,
            collect_blocking_effects=True,
            summarize=effect == "realtime",
            verification_runner=runner,
        )
        assert not result.errors
        if effect == "realtime":
            # Neither a fork address nor a failed worker's marks can be
            # used to select the lowering of the owner's original AST.
            fold, scale = program.declarations[-2:]
            assert result.realtime_bounded_loop_ids == {id(fold.body.statements[1])}
            assert result.positive_divisor_ids == {id(scale.body.statements[-1].value)}
            events = {key: item.events for key, item in analyzer.realtime.callables.items()}
            return result.realtime_witnesses, events
        events = {key: item.events for key, item in analyzer.ui_effects.callables.items()}
        return result.inferred_blocking_effects, events

    runner = Runner()
    expected = analyze(None)
    if effect == "realtime":
        assert expected[0]["entry"][2] == ("forward", "load")
        assert "left" in expected[0] and "right" in expected[0] and "scale" not in expected[0]
    else:
        assert set(expected[0]) == {"entry", "forward", "load", "left", "right", "direct"}
        assert expected[0]["direct"] == "blocking_io"
    assert analyze(runner) == expected
    assert runner.called


def test_nonreturning_checks_keep_unseeded_cycles_and_first_diagnostic(compiler, request, tmp_path):
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = _signature_sources(root)
    for side in ("East", "West"):
        path = root / f"{side}.btrc"
        path.write_text(path.read_text().replace('throw "missing";', f"missing{side}();"))
    serial = _refused(command, main, root / "serial", root / "one", 1)
    assert "@noreturn callable 'requireEast' can return" in serial
    for jobs in (2, 4):
        assert _refused(command, main, root / f"workers-{jobs}", root / f"cache-{jobs}", jobs) == serial


def test_nonreturning_convergence_visits_only_callers_of_new_facts(monkeypatch):
    steps = [f"step{letter}" for letter in ascii_uppercase]
    source = "void stuckA() { stuckB(); }\nvoid stuckB() { stuckA(); }\n"
    # Only the first arm is read until stop becomes known. The second
    # arm must then subscribe to the still unresolved head of the chain.
    source += "void either(bool pick) { if (pick) { stop(); } else { stepA(); } }\n"
    source += "void multiple() { stuckB(); stop(); }\n"
    source += "".join(f"void {name}() {{ {callee}(); }}\n" for name, callee in zip(steps, [*steps[1:], "stop"]))
    source += 'void stop() { throw "end"; }\n'
    program = Parser(Lexer(source, "<callers>").tokenize()).parse()
    analyzer = SemanticAnalyzer()
    visits = Counter()
    classify = analyzer.flow._divergence_status

    def observe(decl, owner, *, remember):
        visits[decl.name] += 1
        return classify(decl, owner, remember=remember)

    monkeypatch.setattr(analyzer.flow, "_divergence_status", observe)
    analyzed = analyzer.analyze(program)
    assert not analyzed.errors
    divergent = {decl.name for decl in program.declarations if id(decl) in analyzed.nonreturning_callable_ids}
    assert divergent == {*steps, "stop", "either", "multiple"}
    assert visits["stuckA"] == visits["stuckB"] == 1
    assert analyzer.flow.summary_check(lambda _: "group") == []


@pytest.mark.parametrize("reply", ["valid", "failed", "truncated", "invalid", "out-of-range", "empty-edge"])
def test_nonreturning_facts_are_published_only_after_complete_replies(reply, monkeypatch):
    class Runner:
        jobs = 2
        called = False

        def run(self, checks, session, *, phase="semantic-check", results=None):
            if phase != "divergence":
                return False
            self.called = True
            results.extend(check() for check in checks)
            if reply != "valid":
                # A complete but incorrect early row must be discarded if
                # the final worker exits or supplies a malformed row.
                results[0] = "+" * len(results[0])
                if reply == "failed":
                    return False
                if reply in ("out-of-range", "empty-edge"):
                    prefix, _, _ = results[-1].rpartition("?")
                    results[-1] = prefix + ("?9999999999;" if reply == "out-of-range" else "?;")
                else:
                    results[-1] = results[-1][:-1] + ("!" if reply == "invalid" else "")
            return True

    source = "".join(f"void keep{left}{right}() {{ return; }}\n" for left in ascii_uppercase for right in "ABCDE")
    source += 'void first() { later(); }\nvoid later() { throw "end"; }\n'
    source += "void shadow(CFunction<void> later) { later(); }\n"
    source += "void mutual() { other(); }\nvoid other() { mutual(); }\n"
    program = Parser(Lexer(source, "<divergence>").tokenize()).parse()
    runner = Runner()
    analyzer = SemanticAnalyzer()
    local_names = analyzer.flow._callable_local_names

    def collect_names(decl):
        assert not decl.name.startswith("keep"), "walked a returning body for irrelevant shadowing facts"
        return local_names(decl)

    monkeypatch.setattr(analyzer.flow, "_callable_local_names", collect_names)
    analyzed = analyzer.analyze(program, verification_runner=runner)
    assert runner.called and not analyzed.errors
    divergent = {decl.name for decl in program.declarations if id(decl) in analyzed.nonreturning_callable_ids}
    assert divergent == {"first", "later"}
    assert analyzer.flow.summary_check(lambda _: "group") == []


def test_signature_diagnostics_preserve_pass_and_import_order(compiler, request, tmp_path):
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = _signature_sources(root)
    east = root / "East.btrc"
    west = root / "West.btrc"
    # Broken contracts in both imports. A later import also violates the
    # earlier parameter rule, which must win regardless of worker order.
    clean = {path: path.read_text() for path in (east, west)}
    contracts = {
        path: contents.replace("public int read()", "private int read()", 1) for path, contents in clean.items()
    }
    invalid = "int invalidWest(Empty argument) { return 0; }\n"
    layout = "struct Packet { int length; int items[]; };\nvoid acceptPacket(struct Packet);\n"
    for phase, path, sources in (
        ("parameters", west, {**contracts, west: contracts[west] + invalid}),
        ("contracts", east, contracts),
        ("layout", east, {**clean, east: clean[east] + layout}),
    ):
        for source, contents in sources.items():
            source.write_text(contents)
        serial = _refused(command, main, root / f"{phase}-1", root / f"cache-{phase}-1", 1)
        assert path.name in serial.splitlines()[0]
        if phase == "parameters":
            assert "A 'void' parameter must be the only one" in serial
        elif phase == "layout":
            assert "with a flexible array member by value" in serial
        else:
            assert "EastA.read" in serial
        for jobs in (2, 4):
            case = f"{phase}-{jobs}"
            assert _refused(command, main, root / case, root / f"cache-{case}", jobs) == serial


def test_scoped_semantic_checks_use_only_active_roots(compiler, request, tmp_path):
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    main.write_text('import "./Leaf.btrc";\nint main() { return checked(1) + bounded(2); }\n')
    leaf = root / "Leaf.btrc"

    def build(name, cache, jobs):
        return _run_cli(command, main, root / name, root / cache, jobs=jobs, extra_args=("--no-stdlib",), timing=True)

    # Exercise body journal replay as well as the effect checks. Each body
    # depends on its predecessor. Every signature stays visible to the owner.
    stages = ["int step0(int x) { return x; }\n"]
    for index in range(1, 24):
        stages.append(f"int step{index}(int x) {{ return step{index - 1}(x) + 1; }}\n")
    source = "".join(stages) + f"@noThrow int checked(int x) {{ return step{len(stages) - 1}(x); }}\n"
    leaf.write_text(source + "int bounded(int x) { return x; }\n")
    _, timing = build("before", "reuse", 2)
    assert "semantic-check-workers=" not in timing
    leaf.write_text(source + "@alloc(none) int bounded(int x) { return x; }\n")
    build("annotated", "reuse", 2)
    leaf.write_text(leaf.read_text().replace("return x;", "return x + 1;"))
    edited, timing = build("both", "reuse", 2)
    assert "m2-scoped-lower" in timing
    if hasattr(os, "fork"):
        assert "semantic-check-workers=2" in timing
        if compiler == "btrc":
            assert "semantic-body-workers=2" in timing
            assert "parallel-fallback=" not in timing
    clean, serial = build("serial", "cold", 1)
    assert "semantic-check-workers=" not in serial and "semantic-body-workers=" not in serial
    assert edited == clean


def test_body_workers_replay_weighted_failures_in_source_order(immutable_btrcc, tmp_path):
    """A larger later body runs first. Its diagnostic must wait for the earlier body."""
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    functions = [f"int f{i}() {{ return {i}; }}" for i in range(32)]
    calls = " + ".join(f"f{i}()" for i in range(len(functions)))
    padding = "value += 1; " * 128
    main.write_text(
        "int first() { return earlierMissing; }\n"
        + "\n".join(functions)
        + f"\nint last() {{ int value = 0; {padding} return laterMissing; }}\n"
        + f"int main() {{ return first() + {calls} + last(); }}\n"
    )
    command = [str(immutable_btrcc)]
    serial = _refused(command, main, root / "serial", root / "one", 1)
    assert "earlierMissing" in serial
    assert _refused(command, main, root / "parallel", root / "three", 3) == serial


def test_resource_checks_keep_the_first_leak_in_source_order(compiler, request, tmp_path):
    """Striding through the callables would check the second leak before the first."""
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    main.write_text(
        "@resource(close) class Resource {\n"
        "    public Resource() {}\n"
        "    public void close() {}\n"
        "}\n"
        "int harmless() { return 0; }\n"
        "int firstLeak() { Resource earlier = Resource(); return 1; }\n"
        "int secondLeak() { Resource later = Resource(); return 2; }\n"
        "int main() { return harmless() + firstLeak() + secondLeak(); }\n"
    )
    serial = _refused(command, main, root / "serial", root / "one", 1)
    assert "resource 'earlier' of type 'Resource' may leak on exit" in serial.splitlines()[0]
    assert _refused(command, main, root / "parallel", root / "two", 2) == serial


def test_dense_units_and_template_fragments_match_serial_bytes(immutable_btrcc, tmp_path):
    root = tmp_path.resolve()
    (root / "Padded.btrc").write_text("/*\n  sparse\n  source\n*/\nint small() { return 1; }\n")
    (root / "Dense.btrc").write_text("int dense() { int v = 0; for (int i = 0; i < 2; i++) { v += i; } return v; }\n")
    (root / "Box.btrc").write_text(
        "class Box<T> { public T item; public Box(T value) { self.item = value; } "
        "public T read() { return self.item; } }\n"
    )
    main = root / "Main.btrc"
    main.write_text(
        'import "./Padded.btrc";\nimport "./Dense.btrc";\nimport "./Box.btrc";\n'
        "int main() { Box<int> box = new Box<int>(dense()); return box.read() - small(); }\n"
    )
    expected = None
    for compiler, command in (
        ("python", [sys.executable, "-m", "src.compiler.python.main"]),
        ("btrcc", [str(immutable_btrcc)]),
    ):
        for jobs in (1, 2):
            work = root / f"{compiler}-{jobs}"
            emitted, _ = _run_cli(command, main, work, work / "cache", jobs=jobs, extra_args=("--no-stdlib",))
            if expected is None:
                expected = emitted
            assert emitted == expected


def _modular_records(store):
    kinds = {ModularGroupRecord.BTRI_KIND, ModularGroupRecord.BTRS_KIND, ModularGroupRecord.RECORD_KIND}
    files = {}
    for marker in store.glob("modules-v1/*/record.txt"):
        kind = marker.read_text().split("\n", 3)[-1]
        if kind in kinds:
            files[(kind, marker.parent.name)] = (marker.parent / "unit.c").read_bytes()
    assert {kind for kind, _ in files} == kinds
    return files


def test_group_inputs_preserve_native_shape_and_repair_corrupt_headers(monkeypatch):
    owner, reader = "Api.btrc", "Reader.btrc"
    groups = CompilationGroups(((owner,), (reader,)))
    inputs = ModuleSourceInputs(groups, {owner: "api", reader: "reader"}, {}, {})
    store = RecordingCache()
    renders = Counter()
    original = AstCanonicalRenderer.render

    def render(self, node):
        if isinstance(node, ClassDecl):
            renders[node.name] += 1
        return original(self, node)

    monkeypatch.setattr(AstCanonicalRenderer, "render", render)

    def capture(jobs, result="int"):
        text = (
            "class Head { public int read() { return 0; } }\n"
            "int api() { return 1; }\n"
            "int adjust(int x) { return x; }\n"
            "int reader() { return api(); }\n"
            f"class Tail {{ public {result} next() {{ return 1; }} }}\n"
        )
        declarations = Parser(Lexer(text, owner).tokenize()).parse().declarations
        for item in declarations:
            item.source_file = reader if item.name == "reader" else owner
        natives = declarations[::2]
        source = SimpleNamespace(
            native_declarations=natives,
            native_cache_identity="bindings",
            native_plan=SimpleNamespace(target=SimpleNamespace(label="target")),
            stdlib_source="",
        )
        interface = ProgramInterface()
        options = CompilerOptions(module_jobs=jobs, include_stdlib=False)
        digest = interface.capture(iter(declarations), source, options, inputs=inputs, store=store)
        return digest, interface, natives, interface.context(options, "target")

    cold, interface, natives, context = capture(1)
    assert renders == {"Head": 1, "Tail": 1}
    shape = ""
    for declaration in natives:
        shape += f"{type(declaration).__name__}:{declaration.name}\n"
        if isinstance(declaration, ClassDecl):
            shape += interface.header_digest(interface.header([declaration])) + "\n"
    key = interface.native_group_key(context, owner, "bindings", hashlib.sha256(shape.encode()).hexdigest())
    expected = interface.header_digest(interface.header(natives))
    assert store.records[key] == ["validation-native-group-v1", expected]

    # A byte count that splits a UTF-8 scalar invalidates just that record.
    header_key = interface.cache_key(context, "group:" + reader, "reader")
    store.records[header_key][1] = interface.HEADER + "1:é"
    replay, repaired, _, _ = capture(4)
    assert replay == cold
    assert repaired.group_headers == interface.group_headers
    assert store.records[header_key][1] == interface.group_header(reader)
    # A sibling binding adds a changed method without changing the identity
    # of the original owner or the surrounding non-class declarations.
    changed, updated, _, _ = capture(4, "double")
    assert changed != cold
    assert updated.group_natives[owner] != expected
    assert updated.group_headers == interface.group_headers
    assert capture(1)[0] == cold


def test_group_interfaces_schedule_only_missing_groups(compiler, request, tmp_path):
    """Skip unchanged inputs when a new import graph needs whole-program analysis."""
    command = _command(compiler, request)
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    original = ("West", "North", "South", "East")
    added = ("Center", "Edge")
    for name in original + added:
        (root / f"{name}.btrc").write_text(f"int read{name}() {{ return 1; }}\n")

    def build(names, output, cache, jobs):
        imports = "".join(f'import "./{name}.btrc";\n' for name in names)
        calls = " + ".join(f"read{name}()" for name in names)
        main.write_text(imports + f"int main() {{ return {calls}; }}\n")
        return _run_cli(command, main, root / output, root / cache, jobs=jobs, extra_args=("--no-stdlib",), timing=True)

    parallel, timing = build(original, "parallel", "reuse", 2)
    serial, single = build(original, "serial", "one", 1)
    assert parallel == serial
    snapshots = _interface_files(root / "one")
    assert snapshots and snapshots == _interface_files(root / "reuse")

    assert _modular_records(root / "one") == _modular_records(root / "reuse")
    assert "group-interface-workers=" not in single
    assert "group-input-workers=" not in single
    assert "modular-interface-workers=" not in single
    assert "modular-record-workers=" not in single
    # Only the root has imports. Hashing one inventory needs no extra pool.
    assert "modular-key-workers=" not in timing
    if hasattr(os, "fork"):
        assert "group-interface-workers=2" in timing
        assert "modular-interface-workers=2" in timing
        assert "modular-record-workers=2" in timing

    extended, timing = build(original + added, "extended", "reuse", 4)
    clean, _ = build(original + added, "fresh", "clean", 1)
    assert extended == clean
    if hasattr(os, "fork"):
        assert f"group-input-workers={len(original)}" in timing
        assert f"group-interface-workers={len(added) + 1}" in timing
    # Removing an import now changes only the root. Validation still has
    # independent work, but rendering a single missing group stays inline.
    _, timing = build(original + added[:1], "reduced", "reuse", 4)
    if hasattr(os, "fork"):
        assert "group-input-workers=4" in timing
    assert "group-interface-workers=" not in timing


@pytest.mark.parametrize("indexed", [True, False])
def test_parallel_semantic_records_bind_imported_layout_in_order(compiler, request, tmp_path, indexed):
    """Every worker can prepare an index. Only the owner can approve a by-value dependency."""
    command = _command(compiler, request)
    root = tmp_path.resolve()
    # Pair itself is unchanged. A pointer in the same owner prevents it from
    # publishing an entry index, so Box must lose its provisional methods too.
    extra = "" if indexed else "struct RawCoordinates { int* data; };\n"
    (root / "Coordinates.btrc").write_text("struct Pair { int left; int right; };\n" + extra)
    (root / "Shapes.btrc").write_text(
        'import "./Coordinates.btrc";\nstruct Box { Pair item; };\n'
        "class BoxMath { class int takeLeft(Box box) { return box.item.left; } "
        "class int takeRight(Box box) { return box.item.right; } }\n"
    )
    (root / "Reader.btrc").write_text(
        'import "./Shapes.btrc";\n'
        "class Values { class int left(Box box) { return BoxMath.takeLeft(box); } "
        "class int scalar(int value) { return value; } "
        "class int right(Box box) { return BoxMath.takeRight(box); } }\n"
    )
    main = root / "Main.btrc"
    main.write_text(
        'import "./Shapes.btrc";\nimport "./Reader.btrc";\n'
        "int main() { Box box = {{3, 7}}; return Values.left(box) + Values.right(box) + Values.scalar(0); }\n"
    )

    def build(name, jobs):
        work = root / name
        return _run_cli(command, main, work, work / "cache", jobs=jobs, extra_args=("--no-stdlib",), timing=True)

    def compare(label):
        serial, _ = build(label + "one", 1)
        parallel, timing = build(label + "many", 4)
        assert parallel == serial
        records = _modular_records(root / (label + "many") / "cache")
        assert records == _modular_records(root / (label + "one") / "cache")
        owners = {}
        for (kind, _), payload in records.items():
            if kind == ModularGroupRecord.RECORD_KIND:
                rec = ModularGroupRecord.from_text(payload.decode())
                assert rec is not None
                owners.update((name, rec) for name in rec.symbol_names)
        return owners, timing

    owners, timing = compare("initial-")
    assert bool(owners["Pair"].entry_shape) is indexed
    box, values = owners["Box"], owners["Values"]
    assert bool(box.entry_shape) is indexed
    assert values.method_names == ["Values.left", "Values.scalar", "Values.right"]
    assert set(values.method_names) <= set(owners["main"].used_entries)
    assert "Values" not in owners["main"].used_entries
    if indexed:
        assert "Pair" in box.used_entries
        assert box.method_names == ["BoxMath.takeLeft", "BoxMath.takeRight"]
        assert {"Box", *box.method_names} <= set(values.used_entries)
        assert "BoxMath" not in values.used_entries
        # Two signatures read the same transitive layout. The method in
        # between has no layout reads and keeps its original digest.
        (root / "Coordinates.btrc").write_text("struct Pair { int right; int left; };\n")
        reordered, _ = compare("reordered-")
        changed = reordered["Values"]
        assert changed.entry_hashes != values.entry_hashes
        assert changed.method_names == values.method_names
        assert [a != b for a, b in zip(values.method_hashes, changed.method_hashes, strict=True)] == [True, False, True]
    else:
        assert not box.entry_hashes and not box.method_names and not box.method_hashes
        assert not {"Box", "BoxMath.takeLeft", "BoxMath.takeRight"}.intersection(values.used_entries)
    if hasattr(os, "fork"):
        # Shapes participates even though it needs a checked layout from Coordinates.
        assert "modular-interface-workers=4" in timing
        assert "modular-record-workers=4" in timing
        # The owner bound three importers in dependency order. Their
        # remaining key computations no longer depend on one another.
        assert "modular-key-workers=3" in timing


def test_diamond_schedule_matches_serial_headers_and_leaf_edit(compiler, request, tmp_path):
    """Compare one leaf edit and two independent consumer edits against the serial build."""
    root = tmp_path.resolve()
    leaf = root / "Leaf.btrc"
    leaf.write_text("int readLeaf() { return 7; }\n")
    for name in ("East", "West"):
        (root / f"{name}.btrc").write_text(f'import "./Leaf.btrc";\nint read{name}() {{ return readLeaf(); }}\n')
    main = root / "Main.btrc"
    main.write_text('import "./East.btrc";\nimport "./West.btrc";\nint main() { return readEast() + readWest(); }\n')
    command = _command(compiler, request)

    def build(output, cache, jobs):
        return _run_cli(command, main, root / output, root / cache, jobs=jobs, extra_args=("--no-stdlib",), timing=True)

    cold, timing = build("parallel", "reuse", 2)
    if hasattr(os, "fork"):
        assert " worker timing: " in timing
        assert "modular-key-workers=2" in timing
    assert any(name.endswith(".h") for name in cold)
    serial, single_timing = build("serial", "single", 1)
    assert cold == serial
    assert "modular-key-workers=" not in single_timing
    assert _modular_records(root / "reuse") == _modular_records(root / "single")

    leaf.write_text("int readLeaf() { return 9; }\n")
    edited, timing = build("edited", "reuse", 2)
    assert " worker timing: " not in timing
    assert "modular-key-workers=" not in timing
    assert "m2-lower-workers=" not in timing and "m2-finish-workers=" not in timing
    fresh, _ = build("fresh", "clean", 1)
    assert edited != cold
    assert edited == fresh

    # Both caches now hold the same graph. Two independent body edits must
    # finish in the scoped pass without rebuilding the shared leaf or main.
    for name, delta in (("East", 1), ("West", 2)):
        path = root / f"{name}.btrc"
        path.write_text(path.read_text().replace("return readLeaf();", f"return readLeaf() + {delta};"))
    parallel, timing = build("siblings", "reuse", 2)
    sequential, single_timing = build("single-siblings", "clean", 1)
    assert "m2-scoped-lower" in timing and "m2-scoped-lower" in single_timing
    if hasattr(os, "fork"):
        assert "m2-lower-workers=2" in timing and "m2-finish-workers=2" in timing
    assert "m2-lower-workers=" not in single_timing and "m2-finish-workers=" not in single_timing
    baseline, _ = build("clean-siblings", "all-new", 1)
    assert parallel != fresh
    assert parallel == sequential == baseline
