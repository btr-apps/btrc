"""Count allocator calls in the command dispatcher and a fixed two-channel preview."""

import shutil
import subprocess
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

PROBE = Path(__file__).resolve().parents[2] / "native" / "realtime_pool"
SOURCE = r"""import Library.Core.Commands;
import Library.Core.Commands.Arguments;
import Library.Core.Commands.Command;
import Library.Core.Data.JSON;
import ./AllocationProbe.btrc;

class PairPreview implements INumberPreviewCommand, IHistoryAuthority {
    public int turns = 0;
    public int commits = 0;
    public double live = 0.5;
    public double peer = 0.75;

    public bool canUndo() { return self.commits > 0; }
    public bool canRedo() { return false; }
    public bool undo() { return false; }
    public bool redo() { return false; }
    public bool dirty() { return self.commits != 0; }
    public long long position() { return (long long)self.commits; }
    public CommandAvailability availability(CommandArguments? args) { return CommandAvailability.enabled(); }
    public void preview(CommandArguments args, CommandContext context) { throw "unexpected JSON preview"; }
    public void cancelPreview(CommandContext context) { self.live = 0.5; self.peer = 0.75; }
    public bool prepareNumber(CommandArguments seed, string field, CommandContext context) {
        return context.grouped && field == "gain" && seed.text("track") == "main";
    }
    public bool previewNumber(double value) {
        self.live = value;
        self.peer = value > 0.75 ? 1.0 : value + 0.25;
        self.turns++;
        return true;
    }
    public CommandResult perform(CommandArguments args, CommandContext context) {
        if (self.live != args.number("gain")) { return CommandResult.refuse("the preview was reset"); }
        self.commits++;
        return CommandResult.done();
    }
}

@ui bool pointerTurn(CommandSession session, double value) {
    return session.updateNumber(value);
}

int main() {
    if (!AllocationProbe.available()) { return 77; }
    var pair = PairPreview();
    var commands = Commands(null, pair);
    var spec = CommandSpec.edit("mix.gain", "Set Gain");
    spec.argument(ArgumentSpec.text("track")).argument(ArgumentSpec.number("gain").atLeast(0.0).atMost(1.0));
    commands.registry.addNumberPreview(spec, pair);
    var drag = commands.begin("mix.gain");
    if (drag == null) { return 1; }
    AllocationProbe.arm();
    var seed = JSONValue.makeObject();
    seed.set("track", JSONValue.makeString("main"));
    seed.set("gain", JSONValue.makeFloat(0.5));
    long control = AllocationProbe.disarm();
    if (control <= 0L || !drag.prepareNumber(seed, "gain")) { return 2; }
    bool correct = true;
    AllocationProbe.arm();
    for (int turn = 0; turn < 100000; turn++) {
        bool clipped = turn % 2 == 0;
        double value = clipped ? 1.0 : 0.375;
        if (!pointerTurn(drag, value) || pair.live != value || pair.peer != (clipped ? 1.0 : 0.625)) {
            correct = false;
            break;
        }
    }
    long calls = AllocationProbe.disarm();
    print(f"turns={pair.turns} calls={calls}");
    if (!correct || calls != 0L || pair.turns != 100000 || commands.revision != 0LL || pair.commits != 0) { return 3; }
    seed.set("gain", JSONValue.makeFloat(0.375));
    if (!drag.commit(seed, true).ok() || pair.commits != 1 || commands.revision != 1LL) { return 4; }
    return 0;
}
"""


def test_prepared_number_preview_allocations(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    # Use the existing glibc probe package and emitted native link plan. The
    # counter observes the real runtime, including reallocations and frees.
    for name in ("btrc.toml", "btrc.lock", "AllocationProbe.btrc", "AllocationProbe.c", "AllocationProbe.h"):
        shutil.copyfile(PROBE / name, tmp_path / name)
    source = tmp_path / "CommandNumberPreview.btrc"
    source.write_text(SOURCE)
    generated = tmp_path / "preview.c"
    executable = tmp_path / "preview"
    plan = _transpile(compiler, source, generated, request)
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc="clang")
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=60)
    if ran.returncode == 77:
        pytest.skip("the allocation counter requires glibc")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "turns=100000 calls=0\n"
    assert ran.stderr == ""
