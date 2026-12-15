"""Module-unit dispatch can run ahead of the owner without changing output order."""

from __future__ import annotations

import os
import sys

from src.compiler.python.application.modules import ModuleUnitCompiler
from tests.unit.python.test_generic_instance_store import _run_cli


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


def test_diamond_schedule_matches_serial_headers_and_leaf_edit(compiler, request, tmp_path):
    """Two equal-weight consumers share an interface. Only the changed body needs a worker."""
    root = tmp_path.resolve()
    leaf = root / "Leaf.btrc"
    leaf.write_text("int readLeaf() { return 7; }\n")
    for name in ("East", "West"):
        (root / f"{name}.btrc").write_text(f'import "./Leaf.btrc";\nint read{name}() {{ return readLeaf(); }}\n')
    main = root / "Main.btrc"
    main.write_text('import "./East.btrc";\nimport "./West.btrc";\nint main() { return readEast() + readWest(); }\n')
    command = (
        [sys.executable, "-m", "src.compiler.python.main"]
        if compiler == "python"
        else [str(request.getfixturevalue("immutable_btrcc"))]
    )

    def build(output, cache, jobs):
        return _run_cli(command, main, root / output, root / cache, jobs=jobs, extra_args=("--no-stdlib",), timing=True)

    cold, timing = build("parallel", "reuse", 2)
    if hasattr(os, "fork"):
        assert " worker timing: " in timing
    assert any(name.endswith(".h") for name in cold)
    serial, _ = build("serial", "single", 1)
    assert cold == serial

    leaf.write_text("int readLeaf() { return 9; }\n")
    edited, timing = build("edited", "reuse", 2)
    assert " worker timing: " not in timing
    fresh, _ = build("fresh", "clean", 1)
    assert edited != cold
    assert edited == fresh
