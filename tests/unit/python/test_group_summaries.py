"""Both compilers write the same summary file for every group (modular compilation, stage M1).

``--emit-summaries DIR`` writes one file per compilation group: per callable
with an analyzed body, what a caller in another group may know without
reading that body. Nothing reads the files yet; this checks the facts and that
the two writers agree byte for byte.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.syntax.ast.summary_file import CallableSummary, SummaryFile
from tests.harness.toolchains import TOOL_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]

SOURCES = {
    "Disk.btrc": """
import Library.Core.Time.Timer;
import Library.System.FileSystem;

class Disk {
    class string load(string path) { return FileSystem.readText(path); }
    class int next(int value) { return value + 1; }
}

void nap() { Timer.sleepMillis(1); }

void fail() { throw "stopped"; }

class Item {
    public int value;
    public string name { get; set; }
    public int amount {
        get { nap(); return self.value; }
        set { Disk.load("count"); self.value = value; }
    }
    public int ticks {
        get { return self.value; }
        set { nap(); self.value = value; }
    }
}

void discard(int count, Item first, Item second) {
    release second;
    delete first;
}

int checked(int* values, int index) {
    if (index < 0) { throw f"bad index {index}"; }
    return values[0];
}

class Holder<T> {
    public Item? item;

    public bool has() {
        Item? current = self.item;
        return current != null;
    }
}

int peek(int* values, int* kept, int count) {
    int* alias = kept;
    return values[0] + alias[0] + count;
}
""",
    "Uses.btrc": """
import ./Disk.btrc;

string loadTwice(string path) { return Disk.load(path) + Disk.load(path); }

int twice(int value) { return Disk.next(Disk.next(value)); }

int readAmount(Item item) { return item.amount; }

void writeAmount(Item item) { item.amount = 1; }

void increaseAmount(Item item) { item.amount += 1; }

void incrementTicks(Item item) { item.ticks++; }

void decrementTicks(Item item) { --item.ticks; }

class Napper {
    public Napper() {}
    public void rest() { nap(); }
    public void stop() { fail(); }
}
""",
    "Main.btrc": """
import ./Uses.btrc;

int main() {
    Napper n = Napper();
    List<int> values = new List<int>();
    values.pushBack(twice(1));
    return values.popBack() == 3 ? 0 : 1;
}
""",
}


def _command(compiler: str, request) -> list[str]:
    if compiler == "python":
        return [sys.executable, "-m", "src.compiler.python.main"]
    return [str(request.getfixturevalue("immutable_btrcc"))]


def _run(compiler: str, request, tmp_path: Path, *flags: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    # One source tree for both compilers: a unit's name hashes its group's path.
    source = tmp_path / "src"
    source.mkdir(parents=True, exist_ok=True)
    for name, text in SOURCES.items():
        (source / name).write_text(text)
    output = tmp_path / compiler / "out"
    output.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [*_command(compiler, request), "Main.btrc", "-o", str(output / "p.c"), *flags],
        cwd=source,
        env={
            **os.environ,
            "BTRC_HOME": str(ROOT / "src"),
            "PYTHONPATH": str(ROOT),
            "BTRC_CACHE_DIR": str(tmp_path / compiler / "cache"),
            **({"BTRC_CHECK_SUMMARIES": "1"} if check else {}),
        },
        capture_output=True,
        text=True,
        timeout=max(TOOL_TIMEOUT, 300.0),
    )


def _summaries(compiler: str, request, tmp_path: Path) -> dict[str, bytes]:
    summaries = tmp_path / compiler / "summaries"
    output = tmp_path / compiler / "out"
    completed = _run(
        compiler,
        request,
        tmp_path,
        "--emit-units",
        str(output / "p"),
        "--module-units",
        "--jobs",
        "1",
        "--emit-summaries",
        str(summaries),
    )
    assert completed.returncode == 0, completed.stderr
    return {path.name: path.read_bytes() for path in sorted(summaries.iterdir())}


def _callables(files: dict[str, bytes]) -> dict[str, CallableSummary]:
    found: dict[str, CallableSummary] = {}
    for data in files.values():
        for summary in SummaryFile.read(data):
            assert summary.label not in found, summary.label
            found[summary.label] = summary
    return found


def test_reference_summaries_hold_each_callables_facts(tmp_path, request):
    files = _summaries("python", request, tmp_path)
    # One file per group, the imported stdlib modules' groups and the program group included.
    assert "program.bts" in files
    callables = _callables(files)
    assert callables["Disk.load"].blocking == "blocking_io"
    assert callables["loadTwice"].blocking == "blocking_io"
    assert callables["nap"].blocking == "thread_wait"
    assert callables["Napper.rest"].blocking == "thread_wait"
    assert callables["Disk.next"].blocking == ""
    assert callables["twice"].blocking == ""
    assert callables["main"].blocking == ""
    # Realtime witnesses: every callable is proven, root or not.
    assert callables["Disk.next"].realtime_category == ""
    assert callables["twice"].realtime_category == ""
    assert callables["Disk.load"].realtime_category == "ARC"
    assert callables["Napper.rest"].realtime_path == ("nap", "Timer.sleepMillis")
    assert callables["Napper.rest"].realtime_operation == callables["nap"].realtime_operation
    # Operations are named in prose, as both compilers' diagnostics print them.
    assert (callables["fail"].realtime_category, callables["fail"].realtime_operation) == (
        "exceptions",
        "exception operation",
    )
    # Divergence: a throw on every path, or a call to a callable that diverges.
    assert callables["fail"].diverges
    assert callables["Napper.stop"].diverges
    assert not callables["nap"].diverges
    assert not callables["main"].diverges
    # Consumed parameters: the leading release and delete statements.
    assert callables["discard"].consumed == (1, 2)
    assert callables["nap"].consumed == ()
    # Borrow-only: raw-carrier parameters only read where they arrive. `kept`
    # is copied into a local and `count`, a raw integer, into the result.
    assert callables["peek"].borrow_only == (0,)
    # A parameter named only inside a thrown f-string escapes too.
    assert callables["checked"].borrow_only == (0,)
    # `self` in a generic class has the class's type, so its managed field is seen first.
    assert callables["Holder.has"].realtime_operation == "managed field 'item'"
    assert callables["List.popBack"].realtime_operation == "managed field 'head'"
    # A property exports each accessor's own effects, including implicit ARC in auto accessors.
    assert callables["Item.name.get"].realtime_operation == "managed property getter"
    assert callables["Item.name.set"].realtime_operation == "managed property setter"
    assert callables["Item.amount.get"].realtime_path == ("nap", "Timer.sleepMillis")
    assert callables["Item.amount.get"].blocking == callables["readAmount"].blocking == "thread_wait"
    assert callables["Item.amount.set"].blocking == callables["writeAmount"].blocking == "blocking_io"
    assert callables["increaseAmount"].blocking == "thread_wait"  # The getter runs before the setter.
    assert callables["Item.ticks.get"].blocking == ""
    assert callables["Item.ticks.set"].blocking == "thread_wait"
    assert callables["incrementTicks"].blocking == callables["decrementTicks"].blocking == "thread_wait"
    by_file = {name: {summary.label for summary in SummaryFile.read(data)} for name, data in files.items()}
    disk = next(name for name, labels in by_file.items() if "Disk.load" in labels)
    assert by_file[disk] == {
        "Disk.load",
        "Disk.next",
        "nap",
        "fail",
        "discard",
        "checked",
        "Holder.has",
        "peek",
        "Item.name.get",
        "Item.name.set",
        "Item.amount.get",
        "Item.amount.set",
        "Item.ticks.get",
        "Item.ticks.set",
    }
    uses = next(name for name, labels in by_file.items() if "loadTwice" in labels)
    assert by_file[uses] == {
        "loadTwice",
        "twice",
        "readAmount",
        "writeAmount",
        "increaseAmount",
        "incrementTicks",
        "decrementTicks",
        "Napper.Napper",
        "Napper.rest",
        "Napper.stop",
    }


@pytest.mark.usefixtures("immutable_btrcc")
def test_both_compilers_write_the_same_summary_files(tmp_path, request):
    reference = _summaries("python", request, tmp_path)
    selfhost = _summaries("btrcc", request, tmp_path)
    assert sorted(selfhost) == sorted(reference)
    for name, data in reference.items():
        if selfhost[name] != data:
            ours, theirs = _callables({name: data}), _callables({name: selfhost[name]})
            differing = sorted(label for label in set(ours) | set(theirs) if ours.get(label) != theirs.get(label))
            pytest.fail(
                f"{name} differs at {[(label, ours.get(label), theirs.get(label)) for label in differing[:20]]}"
            )


@pytest.mark.parametrize("compiler", ["python", "btrcc"])
def test_summaries_need_module_units(tmp_path, request, compiler):
    completed = _run(compiler, request, tmp_path, "--emit-summaries", str(tmp_path / "summaries"))
    assert completed.returncode != 0
    assert "--emit-summaries requires --module-units" in completed.stderr


@pytest.mark.parametrize("method,accessor", [("increaseAmount", "amount.get"), ("incrementTicks", "ticks.set")])
def test_ui_rejects_blocking_property_updates(tmp_path, request, monkeypatch, method, accessor):
    # Exercise the ordinary worklist too. The --emit-summaries mode checks every callable.
    source = SOURCES["Uses.btrc"].replace(f"void {method}(", f"@ui void {method}(")
    monkeypatch.setitem(SOURCES, "Uses.btrc", source)
    for compiler in ("python", "btrcc"):
        result = _run(compiler, request, tmp_path)
        assert result.returncode != 0
        assert f"@ui callable '{method}' reaches forbidden thread_wait" in result.stderr, result.stderr
        assert f"via {method} -> Item.{accessor} -> nap -> Timer.sleepMillis" in result.stderr, result.stderr


def test_reference_summaries_compose_to_whole_program_answers(tmp_path, request):
    """Each group's facts, recomputed from its own bodies and the other groups' summaries, match."""
    output = tmp_path / "python" / "out"
    completed = _run(
        "python",
        request,
        tmp_path,
        "--emit-units",
        str(output / "p"),
        "--module-units",
        "--jobs",
        "1",
        "--emit-summaries",
        str(tmp_path / "summaries"),
        check=True,
    )
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in completed.stderr.splitlines() if line.startswith("summary-check: ")]
    assert lines == [
        "summary-check: gaps: calls missing exported effects: realtime 0, blocking 0; "
        "borrow proofs into other groups' bodies 0"
    ]
