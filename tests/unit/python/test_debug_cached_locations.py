"""Rebuild the same debug program through both compilers after location-only edits."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from src.compiler.python.backend.c_emitter import CEmitter
from tests.unit.python.test_debug_source_mapping import _locations

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests/native/debug"


def _build(root, compiler, cache):
    output = root / "program.c"
    plan = root / "program.json"
    for previous in (output, plan, *root.glob("program.c.unit-*.c")):
        previous.unlink(missing_ok=True)
    result = subprocess.run(
        [
            *compiler,
            "--no-stdlib",
            "--debug",
            "--module-units",
            "--jobs",
            "1",
            "--emit-units",
            str(output),
            "--emit-link-plan",
            str(plan),
            str(root / "Main.btrc"),
            "-o",
            str(output),
        ],
        cwd=ROOT,
        env={**os.environ, "BTRC_HOME": str(ROOT / "src"), "BTRC_TIMING": "1", "BTRC_CACHE_DIR": str(cache)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    units = [output, *sorted(root.glob("program.c.unit-*.c"))]
    assert len(units) >= 2 and plan.is_file()
    return {path: path.read_bytes() for path in units}, result.stderr


def _assert_locations(root, units, main_column, method_line, method_column):
    main = CEmitter._c_line_filename(str(root / "Main.btrc"))
    leaf = CEmitter._c_line_filename(str(root / "TracePoint.btrc"))
    declarations, callers, callees = [], [], []
    for path, data in units.items():
        for code, file, line, column in _locations(data.decode(), str(path)):
            if "Trace_Point_read_value(" in code:
                if code.endswith(") {"):
                    declarations.append((file, line, column))
                elif file == main:
                    callers.append((file, line, column))
            if "captureTrace(" in code and file == leaf:
                callees.append((file, line, column))
    assert declarations == [(leaf, 4, 2)]
    assert callers == [(main, 4, main_column)]
    assert callees == [(leaf, method_line, method_column)]


def test_debug_cache_replays_locations_and_invalidates_whitespace_edits(tmp_path, immutable_btrcc):
    root = tmp_path.resolve()
    main, leaf = root / "Main.btrc", root / "TracePoint.btrc"
    for path in (main, leaf):
        shutil.copyfile(FIXTURES / path.name, path)
    compilers = ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)])

    def both(expected, *, fresh=False):
        builds = []
        for index, compiler in enumerate(compilers):
            cache = root / f"{'fresh' if fresh else 'cache'}-{index}"
            units, timing = _build(root, compiler, cache)
            _assert_locations(root, units, *expected)
            builds.append((units, timing))
        assert builds[0][0] == builds[1][0]
        return builds[0][0], [timing for _, timing in builds]

    initial = (2, 5, 3)
    cold, cold_logs = both(initial)
    replay, replay_logs = both(initial)
    assert cold == replay
    assert all("artifact-hit=" not in log for log in cold_logs)
    assert "artifact-hit=" in replay_logs[0], replay_logs[0]
    if os.name == "posix" and os.environ.get("BTRC_NATIVE_HEADER_READER"):
        assert "artifact-hit=" in replay_logs[1], replay_logs[1]

    # A caller-only edit must preserve the imported group's location and bytes.
    main.write_text(main.read_text().replace("\treturn", " " * 16 + "return"))
    changed, changed_logs = both((17, 5, 3))
    assert all("artifact-hit=" not in log for log in changed_logs)
    imported = next(path for path in cold if path.name.startswith("program.c.unit-TracePoint-"))
    assert cold[imported] == changed[imported]
    if os.name == "posix":
        counts = re.search(r"module-units=lowered:(\d+),reused:(\d+)", changed_logs[1])
        assert counts and int(counts[2]) >= 1, changed_logs[1]

    # A new line and indentation inside that group must invalidate its old mapping.
    leaf.write_text(leaf.read_text().replace("\t\treturn", "\n" + " " * 23 + "return"))
    edited, edited_logs = both((17, 6, 24))
    assert all("artifact-hit=" not in log for log in edited_logs)
    assert edited[imported] != changed[imported]
    fresh, _ = both((17, 6, 24), fresh=True)
    assert edited == fresh
