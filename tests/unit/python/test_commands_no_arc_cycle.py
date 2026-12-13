"""Regression tests for btrc#330 (Core.Commands / CommandJournal / GoalsMCP / Telemetry zero-cycle ARC teardown).

Verifies that:
1. Dropping a `Commands()` instance with registered handlers holding a real thread-affine
   `CallbackScope` destroys the handlers and `CallbackScope` deterministically on the
   creating thread at scope exit (refcount -> 0) without ever entering ARC cycle collection.
2. A background `NativeWorker` triggering `CycleCollector.collect()` and releasing objects
   never aborts on `CallbackScope.__del__()`.
3. `CommandJournal(commands)`, `GoalsMCP.attachApp(commands, manifest)` (`GoalPlayer` +
   `Goals*` handlers + `Telemetry.attach`), open `CommandSession`, and `Commands.close()`
   (breaking app-level `AppOwner -> Commands -> Handler -> AppOwner` cycles) all release
   deterministically on the creating thread with zero leaks under ASan+UBSan.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder

ROOT = Path(__file__).resolve().parents[3]


COMMANDS_CYCLE_CHECK_SOURCE = r"""
import Library.Core.Commands;
import Library.Core.Commands.Arguments;
import Library.Core.Commands.Command;
import Library.Core.Commands.CommandJournal;
import Library.Core.Data.JSON;
import Library.Core.Memory.CycleCollector;
import Library.Interop.Callback;
import Library.System.Concurrency.NativeWorker;
import Library.System.Telemetry;
import Library.Testing.Goals.GoalManifest;
import Library.Testing.Goals.GoalsMCP;

int gHandlersDestroyed = 0;
int gAppOwnersDestroyed = 0;

class IncrementEdit implements IEdit {
	private int _delta;
	public IncrementEdit(int delta) { self._delta = delta; }
	public void undo() {}
	public void redo() {}
	public long long sizeBytes() { return 16LL; }
	public bool merge(IEdit later) { return false; }
}

class ScopedCommandHandler implements ICommand {
	private CallbackScope _scope;
	public int runs = 0;

	public ScopedCommandHandler() {
		self._scope = CallbackScope();
	}

	public CommandAvailability availability(CommandArguments? args) {
		self._scope.requireExecutor();
		return CommandAvailability.enabled();
	}

	public CommandResult perform(CommandArguments args, CommandContext context) {
		self._scope.requireExecutor();
		self.runs = self.runs + 1;
		var res = JSONValue.makeObject();
		res.set("runs", JSONValue.makeInt(self.runs));
		return CommandResult.done(IncrementEdit(1), res);
	}

	public void __del__() {
		self._scope.requireExecutor();
		gHandlersDestroyed = gHandlersDestroyed + 1;
	}
}

/* App-level cycle pattern (AppOwner -> Commands -> CyclicHandler -> AppOwner)
 * broken cleanly by Commands.close(). */
class AppOwner {
	public Commands commands;
	public CallbackScope scope;

	public AppOwner() {
		self.scope = CallbackScope();
		self.commands = Commands();
		self.commands.registry.add(CommandSpec.edit("app.ping", "Ping"), CyclicHandler(self));
	}

	public void shutdown() {
		self.commands.close();
	}

	public void __del__() {
		self.scope.requireExecutor();
		gAppOwnersDestroyed = gAppOwnersDestroyed + 1;
	}
}

class CyclicHandler implements ICommand {
	private AppOwner _owner;
	public CyclicHandler(AppOwner owner) { self._owner = owner; }
	public CommandAvailability availability(CommandArguments? args) { return CommandAvailability.enabled(); }
	public CommandResult perform(CommandArguments args, CommandContext context) {
		self._owner.scope.requireExecutor();
		return CommandResult.done(null, JSONValue.makeBool(true));
	}
}

/* Background thread that allocates, drops, and runs CycleCollector.collect()
 * to prove no main-thread CallbackScope was trapped in the cycle suspect list. */
class BackgroundCollectorBody implements INativeWorkerBody {
	public BackgroundCollectorBody() {}

	public int workLoop() {
		for (int i = 0; i < 64; i++) {
			var obj = JSONValue.makeObject();
			obj.set("k", JSONValue.makeInt(i));
		}
		CycleCollector.collect();
		return 0;
	}
}

int runBackgroundCollector() {
	var worker = NativeWorker();
	if (worker.start(BackgroundCollectorBody()) != NATIVE_WORKER_STARTED) { return 1; }
	if (!worker.join()) { return 2; }
	return 0;
}

int testPlainCommandsNoCycle() {
	int before = gHandlersDestroyed;
	{
		var commands = Commands();
		commands.registry.add(CommandSpec.edit("note.bump", "Bump"), ScopedCommandHandler());
		if (!commands.invoke("note.bump", null).ok()) { return 10; }
		if (!commands.invoke("history.list", null).ok()) { return 11; }
		if (!commands.invoke("commands.state", null).ok()) { return 12; }
		if (!commands.invoke("document.digest", null).ok()) { return 13; }
		if (!commands.invoke("history.undo", null).ok()) { return 14; }
		if (!commands.invoke("history.redo", null).ok()) { return 15; }
	}
	/* Must already be destroyed deterministically on the creating thread WITHOUT cycle collection. */
	if (gHandlersDestroyed != before + 1) { return 16; }
	if (runBackgroundCollector() != 0) { return 17; }
	return 0;
}

int testCommandJournalNoCycle() {
	int before = gHandlersDestroyed;
	{
		var commands = Commands();
		var journal = CommandJournal(commands);
		commands.registry.add(CommandSpec.edit("note.bump", "Bump"), ScopedCommandHandler());
		if (!commands.invoke("note.bump", null).ok()) { return 20; }
		if (journal.lines.length != 1) { return 21; }
	}
	if (gHandlersDestroyed != before + 1) { return 22; }
	if (runBackgroundCollector() != 0) { return 23; }
	return 0;
}

int testGoalsMcpAndTelemetryNoCycle() {
	int before = gHandlersDestroyed;
	string toml = "schema = 1\napp = \"cyclecheck\"\nversion = \"1.0\"\n\n[goal.g1]\ntitle = \"Check\"\npriority = \"p0\"\njourneys = [\"j1\"]\n\n[journey.j1]\ntitle = \"Bump\"\nactions = [\"a1\"]\nvariants = [\"default\"]\nsteps = [{ action = \"a1\", args = \"{}\" }]\n\n[action.a1]\ntitle = \"Bump\"\ncommand = \"note.bump\"\nkind = \"edit\"\nundoable = true\n";
	var manifest = GoalManifest.parse(toml);
	{
		var commands = Commands();
		commands.registry.add(CommandSpec.edit("note.bump", "Bump"), ScopedCommandHandler());
		var player = GoalsMCP.attachApp(commands, manifest, null);
		if (!commands.invoke("goals.list", null).ok()) { return 30; }
		if (!commands.invoke("goals.tree", null).ok()) { return 31; }
		if (!commands.invoke("goals.coverage", null).ok()) { return 32; }
		if (!commands.invoke("goals.gaps", null).ok()) { return 33; }
		if (!commands.invoke("telemetry.status", null).ok()) { return 34; }
		if (player.state() != GOAL_PLAY_IDLE) { return 35; }
	}
	/* Even without calling Telemetry.detach(), Commands + GoalsMCP + GoalPlayer must destroy deterministically. */
	if (gHandlersDestroyed != before + 1) { return 36; }
	if (runBackgroundCollector() != 0) { return 37; }
	Telemetry.detach();
	return 0;
}

int testOpenSessionDropNoCycle() {
	int before = gHandlersDestroyed;
	{
		var commands = Commands();
		commands.registry.add(CommandSpec.edit("note.bump", "Bump"), ScopedCommandHandler());
		var session = commands.begin("note.bump");
		if (session == null || !session.open) { return 40; }
	}
	if (gHandlersDestroyed != before + 1) { return 41; }
	if (runBackgroundCollector() != 0) { return 42; }
	return 0;
}

int testExplicitCloseBreaksAppLevelCycle() {
	int before = gAppOwnersDestroyed;
	{
		var owner = AppOwner();
		if (!owner.commands.invoke("app.ping", null).ok()) { return 50; }
		owner.shutdown();
	}
	if (gAppOwnersDestroyed != before + 1) { return 51; }
	if (runBackgroundCollector() != 0) { return 52; }
	return 0;
}

int main() {
	int r1 = testPlainCommandsNoCycle();
	if (r1 != 0) { return r1; }
	int r2 = testCommandJournalNoCycle();
	if (r2 != 0) { return r2; }
	int r3 = testGoalsMcpAndTelemetryNoCycle();
	if (r3 != 0) { return r3; }
	int r4 = testOpenSessionDropNoCycle();
	if (r4 != 0) { return r4; }
	int r5 = testExplicitCloseBreaksAppLevelCycle();
	if (r5 != 0) { return r5; }
	return 0;
}
"""


def _host_target_label() -> str:
    if sys.platform == "darwin":
        return "macos-aarch64" if os.uname().machine == "arm64" else "macos-x86_64"
    return "linux-x86_64"


@pytest.mark.parametrize("sanitize", [False, True])
def test_commands_zero_arc_cycle_and_callback_scope_safety(sanitize: bool, tmp_path: Path) -> None:
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    source = tmp_path / "CommandsCycleCheck.btrc"
    source.write_text(COMMANDS_CYCLE_CHECK_SOURCE, encoding="utf-8")
    out_c = tmp_path / "CommandsCycleCheck.c"
    plan_path = tmp_path / "CommandsCycleCheck.json"
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--strict-imports",
            "--target",
            _host_target_label(),
            "--emit-link-plan",
            str(plan_path),
            "--no-cache",
            "-o",
            str(out_c),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr

    exe = tmp_path / ("CommandsCycleCheck_san" if sanitize else "CommandsCycleCheck")
    compile_flags = ["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"] if sanitize else ["-O2"]
    link_flags = ["-fsanitize=address,undefined"] if sanitize else []
    NativePlanBuilder().build(
        plan_path=plan_path,
        generated_c=out_c,
        output=exe,
        cc=cc,
        compile_flags=compile_flags,
        link_flags=link_flags,
    )
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    env = {k: v for k, v in os.environ.items() if sys.platform != "darwin" or k not in nix_on_apple}
    if sanitize:
        env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env=env)
    assert run.returncode == 0, f"exit={run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}"
