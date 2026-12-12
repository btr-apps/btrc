"""A project cannot wait for a process while handling a UI shortcut."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.unit.btrc.test_ui_effects_parity import _reference, _selfhost


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="Unix PipeProcess.wait uses waitpid")
def test_project_redo_cannot_reap_a_worker_in_a_key_handler(semantic_btrcc: Path, tmp_path: Path) -> None:
    source = tmp_path / "BlockingProjectHistory.btrc"
    source.write_text(
        """import Library.Core.Commands;
import Library.System.Process.PipeProcess;
import Library.UI.Interaction.CommandBindings;
import Library.UI.Native.App;

class WorkerHistory implements IHistoryAuthority {
    public PipeProcess? child = null;

    public bool canUndo() { return false; }
    public bool canRedo() { return true; }
    public bool dirty() { return false; }
    public long long position() { return 0LL; }
    public bool undo() { return false; }

    public bool redo() {
        var worker = self.child;
        if (worker == null) { return false; }
        return worker.wait(0LL) == 0;
    }
}

int main() {
    var keys = CommandKeymap(Commands(null, WorkerHistory()));
    keys.key(AppKeyboardEvent(APP_KEY_PRESSED, APP_KEY_Z, AppKeyModifiers(true, true, false, false)));
    return 0;
}
"""
    )
    for result in (
        _reference(source, tmp_path / "Ref.c", tmp_path / "cache"),
        _selfhost(semantic_btrcc, source, tmp_path / "Self.c"),
    ):
        assert result.returncode != 0
        diagnostic = result.stderr
        assert "@ui callable 'KeyChordMap.key' reaches forbidden process_spawn" in diagnostic, diagnostic
        assert "KeyChordMap.key -> CommandKeymap.chord -> Commands.invoke" in diagnostic, diagnostic
        assert "WorkerHistory.redo -> PipeProcess.wait" in diagnostic, diagnostic
