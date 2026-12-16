"""Adopting worker results from an application callback must stay UI-safe."""

from __future__ import annotations

from pathlib import Path

from tests.unit.btrc.test_ui_effects_parity import _reference, _selfhost


def _reject_blocking_adoption(semantic_btrcc: Path, tmp_path: Path, code: str, expected: str) -> None:
    source = tmp_path / "BlockingAdoption.btrc"
    source.write_text(code)
    for result in (
        _reference(source, tmp_path / "Ref.c", tmp_path / "cache"),
        _selfhost(semantic_btrcc, source, tmp_path / "Self.c"),
    ):
        assert result.returncode != 0
        assert expected in result.stderr, result.stderr


def test_prepared_history_cannot_block_during_adoption(semantic_btrcc: Path, tmp_path: Path) -> None:
    _reject_blocking_adoption(
        semantic_btrcc,
        tmp_path,
        """import Library.Core.Commands;
import Library.Core.Time.Timer;

class BadProject implements IHistoryAuthority, IHistoryPreparation {
    public bool canUndo() { return true; }
    public bool canRedo() { return false; }
    public bool dirty() { return false; }
    public long long position() { return 1LL; }
    public bool undo() { return true; }
    public bool redo() { return false; }
    public long long historyVersion() { return 1LL; }
    public HistoryPreparationKind prepareHistory(string job, bool redo) { return HISTORY_PREPARATION_PENDING; }
    public bool adoptHistory(string job, bool redo) { Timer.sleepMillis(1); return true; }
    public void discardHistory(string job) {}
}

@ui void deliverPreparedResult(Commands commands, string job) {
    commands.finishHistory(job, HISTORY_PREPARATION_READY);
}

int main() {
    var project = BadProject();
    var commands = Commands(null, project, project);
    deliverPreparedResult(commands, commands.undo().job);
    return 0;
}
""",
        "declare `@blocking(threadWait)` on `IHistoryPreparation.adoptHistory`, which `BadProject.adoptHistory` requires",
    )


def test_deferred_edit_cannot_block_during_adoption(semantic_btrcc: Path, tmp_path: Path) -> None:
    _reject_blocking_adoption(
        semantic_btrcc,
        tmp_path,
        """import Library.Core.Commands;
import Library.Core.Commands.Arguments;
import Library.Core.Commands.Command;
import Library.Core.Time.Timer;

class BadEdit implements ICommand, IDeferredEdit {
    public CommandAvailability availability(CommandArguments? args) { return CommandAvailability.enabled(); }
    public CommandResult perform(CommandArguments args, CommandContext context) { return CommandResult.deferred(self); }
    public void prepare(string job) {}
    public CommandResult adopt() { Timer.sleepMillis(1); return CommandResult.refuse("late"); }
    public void discard() {}
}

@ui void deliverPreparedResult(Commands commands, string job) {
    commands.finishEdit(job, HISTORY_PREPARATION_READY);
}

int main() {
    var commands = Commands();
    commands.registry.add(CommandSpec.edit("bad.edit", "Bad Edit"), BadEdit());
    deliverPreparedResult(commands, commands.invoke("bad.edit").job);
    return 0;
}
""",
        "declare `@blocking(threadWait)` on `IDeferredEdit.adopt`, which `BadEdit.adopt` requires",
    )
