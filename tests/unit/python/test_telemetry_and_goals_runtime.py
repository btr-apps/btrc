"""End-to-end runtime and cross-target tests for Library.System.Telemetry and Library.Testing.Goals (#301)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.generated import TARGET_ROWS
from src.compiler.python.frontend.packages import PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder, TargetToolchain
from tests.harness.runner import TargetEnvironment

ROOT = Path(__file__).resolve().parents[3]
COMPILE_TIMEOUT = 240
RUN_TIMEOUT = 90

TELEMETRY_AND_GOALS_CHECK = """\
import Library.Core.Collections.Vector;
import Library.Core.Commands.Arguments;
import Library.Core.Commands.Command;
import Library.Core.Commands.UndoHistory;
import Library.Core.Commands;
import Library.Core.Data.JSON;
import Library.Core.Time.Timer;
import Library.Interop.MCP.JSONRPC;
import Library.Interop.MCP.MCPServer;
import Library.Interop.MCP.SessionTransport;
import Library.System.FileSystem;
import Library.System.Telemetry;
import Library.Testing.Goals;

class DocState {
    public int rating = 0;
    public string view = "grid";
    public DocState() {}
}

class RateEdit implements IEdit {
    private DocState _doc;
    private int _prev;
    private int _next;
    public RateEdit(DocState doc, int prev, int next) {
        self._doc = doc;
        self._prev = prev;
        self._next = next;
    }
    public void undo() { self._doc.rating = self._prev; }
    public void redo() { self._doc.rating = self._next; }
    public long long sizeBytes() { return 24LL; }
    public bool merge(IEdit later) { return false; }
}

class RateCommand implements ICommand {
    private DocState _doc;
    public RateCommand(DocState doc) { self._doc = doc; }
    public CommandAvailability availability(CommandArguments? args) { return CommandAvailability.enabled(); }
    public CommandResult perform(CommandArguments args, CommandContext context) {
        int next = (int)args.integer("stars");
        int prev = self._doc.rating;
        self._doc.rating = next;
        var out = JSONValue.makeObject();
        out.set("rating", JSONValue.makeInt(self._doc.rating));
        return CommandResult.done(RateEdit(self._doc, prev, next), out);
    }
}

class SwitchViewCommand implements ICommand {
    private DocState _doc;
    public SwitchViewCommand(DocState doc) { self._doc = doc; }
    public CommandAvailability availability(CommandArguments? args) { return CommandAvailability.enabled(); }
    public CommandResult perform(CommandArguments args, CommandContext context) {
        self._doc.view = args.text("view");
        var out = JSONValue.makeObject();
        out.set("view", JSONValue.makeString(self._doc.view));
        return CommandResult.done(null, out);
    }
}

class ReadStateQuery implements IQuery {
    private DocState _doc;
    public ReadStateQuery(DocState doc) { self._doc = doc; }
    public JSONValue read(CommandArguments args) {
        var out = JSONValue.makeObject();
        out.set("rating", JSONValue.makeInt(self._doc.rating));
        out.set("view", JSONValue.makeString(self._doc.view));
        return out;
    }
}

class StepCounterObserver implements IGoalPlayObserver {
    public int started = 0;
    public int finished = 0;
    public int completed = 0;
    public StepCounterObserver() {}
    public void onStepStarted(GoalStepEvent event) { self.started++; }
    public void onStepFinished(GoalStepEvent event) { self.finished++; }
    public void onPlaybackFinished(GoalPlayResult result) { self.completed++; }
}

class SandboxLifecycleHook implements IGoalPlayLifecycle {
    public int startCalls = 0;
    public int finishCalls = 0;
    public bool startedBeforeStepZero = false;
    public bool sawLiveSandboxOnStart = false;
    public string lastStartedVariant = "";
    private StepCounterObserver _stepObs;
    public SandboxLifecycleHook(StepCounterObserver stepObs) { self._stepObs = stepObs; }
    public void onPlaybackStarted(string journeyId, string variant, GoalSandbox? sandbox) {
        if (self.startCalls == 0 && self._stepObs.started == 0) { self.startedBeforeStepZero = true; }
        self.startCalls++;
        self.lastStartedVariant = variant;
        if (sandbox != null && FileSystem.isDir(sandbox.workspacePath())) { self.sawLiveSandboxOnStart = true; }
    }
    public void onPlaybackFinished(GoalPlayResult result) { self.finishCalls++; }
}

class CustomPlaybook implements IGoalPlaybook {
    public bool sawWorkspace = false;
    public CustomPlaybook() {}
    public string journeyId() { return "playbook-flow"; }
    @blocking(io)
    public bool play(GoalSandbox sandbox, Commands commands, SessionRecorder recorder, string variant) {
        string copied = PathTools.join(sandbox.workspacePath(), "seed.txt");
        if (!FileSystem.exists(copied)) { return false; }
        self.sawWorkspace = FileSystem.readText(copied) == "original-seed";
        FileSystem.writeText(copied, "mutated-in-sandbox");
        recorder.recordMetric("playbook.steps", 1.0, "count");
        recorder.recordCheck("playbook-flow", variant, CHECK_BUDGET, CHECK_STATUS_PASS, "under budget");
        return self.sawWorkspace;
    }
}

@ui
void emitFromUiThread(SessionRecorder recorder) {
    recorder.recordAction("ui.click", "BUTTON", 42LL, true);
    recorder.recordNav("view.loupe", "MENU", 10LL);
    recorder.recordMetric("frame.ms", 4.2, "ms");
}

@ui
bool uiSettingsAndDrawerSurface(Commands commands, GoalPlayer player, string dbPath) {
    Telemetry.attach("demo", commands, "1.2.3", 120, dbPath);
    var st0 = Telemetry.status();
    if (st0.enabled || st0.active) { return false; }
    bool nowOn = Telemetry.toggle();
    if (!nowOn || !Telemetry.isEnabled()) { return false; }
    Telemetry.recordAction("ui.toggle.on", "MENU", 5LL, true);
    Telemetry.recordNav("view.debug_drawer", "MENU", 3LL);
    Telemetry.recordError("ui.soft_warn", "sample");
    Telemetry.recordMetric("frame.p99_ms", 4.1, "ms");
    Telemetry.markGoal("cull-fast");
    Telemetry.recordCheck("cull-fast", "default", CHECK_CRAFT, CHECK_STATUS_PASS, "A grade");
    var stJson = Telemetry.statusJSON();
    if (!stJson.get("enabled").asBool() || !stJson.get("active").asBool()) { return false; }
    player.tick(MonotonicClock.milliseconds());
    player.pause();
    player.resume();
    player.stop();
    Telemetry.setEnabled(false);
    Telemetry.detachAsync();
    return !Telemetry.isEnabled();
}

int writeTrace(string path, string writer) {
    var options = SessionOptions("demo", SESSION_KIND_CI);
    options.useAsyncScheduler = false;
    var sink = LocalSessionSink.open(path);
    var recorder = SessionRecorder.open(options, sink);
    for i in range(40) { recorder.recordAction(f"{writer}.op.{i}", "CLI", 10LL, true); }
    recorder.close();
    sink.close();
    return 0;
}

int main() {
    string tempRoot = FileSystem.tempDir("btrc-goals-");
    if (tempRoot.isEmpty()) { return 1; }

    /* 1. Default-off telemetry: no event file and @ui-safe no-op recording. */
    Telemetry.setEnabled(false);
    if (Telemetry.isEnabled()) { return 2; }
    string unusedDb = PathTools.join(tempRoot, "should-not-exist.btrc-events");
    var offOpts = SessionOptions("demo", SESSION_KIND_USER);
    offOpts.databasePath = unusedDb;
    var offRec = Telemetry.startSession(offOpts);
    if (offRec.isEnabled()) { return 3; }
    for i in range(1000) {
        emitFromUiThread(offRec);
    }
    Telemetry.stopSession();
    if (FileSystem.exists(unusedDb)) { return 4; }

    /* 2. Active telemetry with async TaskScheduler.shared() flush + Commands observer. */
    string dbPath = PathTools.join(tempRoot, "telemetry.btrc-events");
    Telemetry.setEnabled(true);
    var doc = DocState();
    var commands = Commands();
    commands.registry.add(CommandSpec.edit("photo.rate", "Rate Photo").argument(ArgumentSpec.integer("stars")), RateCommand(doc));
    commands.registry.add(CommandSpec.view("view.switch", "Switch View").argument(ArgumentSpec.text("view")), SwitchViewCommand(doc));
    commands.registry.addQuery(CommandSpec.query("doc.state", "Read State"), ReadStateQuery(doc));

    var onOpts = SessionOptions("demo", SESSION_KIND_USER);
    onOpts.version = "1.2.3";
    onOpts.commitSha = "abc1234";
    onOpts.displayHz = 120;
    onOpts.databasePath = dbPath;
    onOpts.batchSize = 4;
    onOpts.useAsyncScheduler = true;
    var activeRec = Telemetry.startSession(onOpts);
    if (!activeRec.isEnabled()) { return 5; }
    activeRec.attachCommands(commands);
    activeRec.markGoal("rate-and-inspect");
    emitFromUiThread(activeRec);
    activeRec.recordError("disk.warn", "retrying write");
    commands.invoke("photo.rate", JSONValue.parse("{\\"stars\\": 5}"), COMMAND_SOURCE_SHORTCUT);
    commands.invoke("view.switch", JSONValue.parse("{\\"view\\": \\"loupe\\"}"), COMMAND_SOURCE_MENU);
    activeRec.recordCheck("photo.rate", "default", CHECK_CRAFT, CHECK_STATUS_PASS, "A grade");
    string userSessionId = activeRec.sessionId();
    activeRec.detachCommands(commands);
    Telemetry.stopSession();

    var store = SessionStore.open(dbPath);
    var q = store.query();
    var sessions = q.recentSessions("demo", "user", 10);
    if (sessions.length != 1 || sessions.get(0).id != userSessionId || sessions.get(0).displayHz != 120 || sessions.get(0).userGoal != "rate-and-inspect" || sessions.get(0).endedMs <= 0LL) { return 6; }
    var evs = q.sessionEvents(userSessionId, 100, 0);
    if (evs.length < 7) { return 7; }
    var chks = q.sessionChecks(userSessionId);
    if (chks.length != 1 || chks.get(0).checkKind != CHECK_CRAFT || chks.get(0).status != CHECK_STATUS_PASS) { return 8; }

    /* 3. Independent writers must preserve both ordered traces after reopening. */
    Thread<int> w1 = spawn(() => writeTrace(dbPath, "t1"));
    Thread<int> w2 = spawn(() => writeTrace(dbPath, "t2"));
    int result1 = w1.join();
    int result2 = w2.join();
    if (result1 != 0 || result2 != 0) { return 9; }
    var reader = SessionStore.openReadOnly(dbPath);
    var traces = reader.query();
    var ciSessions = traces.recentSessions("demo", "ci", 10);
    if (ciSessions.length != 2) { return 10; }
    bool sawFirst = false;
    bool sawSecond = false;
    for session in ciSessions {
        var events = traces.sessionEvents(session.id, 100, 0);
        if (events.length != 40 || session.endedMs <= 0LL) { return 11; }
        string writer = events.get(0).name == "t1.op.0" ? "t1" : "t2";
        for i in range(events.length) {
            if (events.get(i).name != f"{writer}.op.{i}") { return 11; }
        }
        if (writer == "t1") { sawFirst = true; } else { sawSecond = true; }
    }
    reader.close();
    if (!sawFirst || !sawSecond) { return 11; }

    /* 4. Ring pruning removes oldest sessions down to byte budget while keeping newest. */
    string pruneDb = PathTools.join(tempRoot, "prune.btrc-events");
    var pruneStore = SessionStore.open(pruneDb);
    string payload = "{\\"blob\\":\\"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\\"}";
    for sIdx in range(6) {
        string sid = f"prune-{sIdx}";
        pruneStore.insertSession(SessionRecord(sid, "demo", SESSION_KIND_USER, "1.0", "", "host", 60, (long long)(1000 + sIdx * 100), (long long)(1050 + sIdx * 100), ""));
        Vector<TelemetryEvent> batch = [];
        for eIdx in range(80) {
            batch.push(TelemetryEvent(sid, (long long)(eIdx + 1), (long long)(1000 + sIdx * 100 + eIdx), TELEMETRY_EVENT_ACTION, "bulk", "CLI", 1LL, true, payload));
        }
        pruneStore.appendEvents(batch);
    }
    int prunedCount = pruneStore.pruneToBytes(24576LL);
    pruneStore.close();
    var pruned = SessionStore.openReadOnly(pruneDb);
    var remaining = pruned.query().recentSessions("demo", "", 20);
    if (pruned.query().sessionEvents("prune-5", 100, 0).length != 80) { return 12; }
    if (!pruned.query().sessionEvents("prune-0", 100, 0).isEmpty()) { return 12; }
    pruned.close();
    if (prunedCount < 1 || remaining.length + prunedCount != 6 || remaining.isEmpty() || remaining.get(0).id != "prune-5") { return 12; }

    /* 5. goals.toml schema-1 parse + canonical toTOML round-trip. */
    string tomlText = "schema = 1\\n"
        + "app = \\"demo\\"\\n"
        + "version = \\"1.2.3\\"\\n\\n"
        + "[scale]\\n"
        + "target = \\"10000 items\\"\\n"
        + "items = 10000\\n\\n"
        + "[budget]\\n"
        + "frame_ms = 8.33\\n"
        + "first_frame_ms = 50.0\\n"
        + "memory_mb = 256.0\\n"
        + "zero_alloc_frame = true\\n\\n"
        + "[[goal]]\\n"
        + "id = \\"cull-fast\\"\\n"
        + "title = \\"Cull photos quickly\\"\\n"
        + "priority = \\"p0\\"\\n"
        + "journeys = [\\"rate-and-view\\", \\"playbook-flow\\"]\\n\\n"
        + "[[journey]]\\n"
        + "id = \\"rate-and-view\\"\\n"
        + "title = \\"Rate and switch to loupe\\"\\n"
        + "actions = [\\"photo.rate\\", \\"view.switch\\", \\"doc.state\\"]\\n"
        + "variants = [\\"default\\"]\\n\\n"
        + "[[journey.step]]\\n"
        + "action = \\"photo.rate\\"\\n"
        + "args = \\"{\\\\\\"stars\\\\\\": 4}\\"\\n"
        + "expect_key = \\"rating\\"\\n"
        + "expect_value = \\"4\\"\\n"
        + "label = \\"Rate 4 stars\\"\\n\\n"
        + "[[journey.step]]\\n"
        + "action = \\"view.switch\\"\\n"
        + "args = \\"{\\\\\\"view\\\\\\": \\\\\\"compare\\\\\\"}\\"\\n"
        + "expect_key = \\"view\\"\\n"
        + "expect_value = \\"compare\\"\\n\\n"
        + "[[journey.step]]\\n"
        + "action = \\"doc.state\\"\\n"
        + "args = \\"{}\\"\\n"
        + "expect_key = \\"rating\\"\\n"
        + "expect_value = \\"4\\"\\n\\n"
        + "[[journey]]\\n"
        + "id = \\"playbook-flow\\"\\n"
        + "title = \\"Seed fixture sandbox flow\\"\\n"
        + "fixture = \\"seed-fixture\\"\\n"
        + "actions = [\\"doc.state\\"]\\n"
        + "variants = [\\"default\\"]\\n\\n"
        + "[[action]]\\n"
        + "id = \\"photo.rate\\"\\n"
        + "title = \\"Rate photo\\"\\n"
        + "command = \\"photo.rate\\"\\n"
        + "kind = \\"edit\\"\\n"
        + "undoable = true\\n\\n"
        + "[[action]]\\n"
        + "id = \\"view.switch\\"\\n"
        + "title = \\"Switch view\\"\\n"
        + "command = \\"view.switch\\"\\n"
        + "kind = \\"view\\"\\n"
        + "undoable = false\\n\\n"
        + "[[action]]\\n"
        + "id = \\"doc.state\\"\\n"
        + "title = \\"Read doc state\\"\\n"
        + "command = \\"doc.state\\"\\n"
        + "kind = \\"query\\"\\n"
        + "undoable = false\\n";

    var manifest = GoalManifest.parse(tomlText, "goals.toml");
    string canonical1 = manifest.toTOML();
    var reparsed = GoalManifest.parse(canonical1, "canonical.toml");
    string canonical2 = reparsed.toTOML();
    if (canonical1 != canonical2) { return 13; }
    string savedPath = PathTools.join(tempRoot, "goals.toml");
    if (!manifest.save(savedPath)) { return 14; }
    var loaded = GoalManifest.load(savedPath);
    if (loaded.app != "demo" || loaded.goals.length != 1 || loaded.journeys.length != 2 || loaded.actions.length != 3) { return 15; }

    /* 6. GoalGraph validation catches unmapped command & unreferenced action, passes when complete. */
    var graph = GoalGraph(loaded);
    var okIssues = graph.validate(commands);
    if (!okIssues.isEmpty()) { return 16; }

    var badManifest = GoalManifest.parse(canonical1);
    badManifest.upsertAction(ActionSpec("orphan.act", "Orphan", "photo.rate", "edit", true));
    var badIssues = GoalGraph(badManifest).validateCommandNames(["photo.rate", "view.switch", "doc.state", "photo.unmapped"], true);
    bool sawUnref = false;
    bool sawUnmapped = false;
    for iss in badIssues {
        if (iss.code == "UNREFERENCED_ACTION") { sawUnref = true; }
        if (iss.code == "UNMAPPED_COMMAND") { sawUnmapped = true; }
    }
    if (!sawUnref || !sawUnmapped) { return 17; }

    /* 7. GoalSandbox isolation + GoalPlayer (declarative + undo check + IGoalPlaybook + watched step/pause/stop). */
    string seedDir = PathTools.join(tempRoot, "seed-fixture");
    FileSystem.mkdirp(seedDir, 0o700);
    string seedFile = PathTools.join(seedDir, "seed.txt");
    FileSystem.writeText(seedFile, "original-seed");

    var runner = GoalRunner(loaded, commands, store);
    var playbook = CustomPlaybook();
    runner.player().registerPlaybook(playbook);
    var obs = StepCounterObserver();
    runner.player().observe(obs);
    var lifeHook = SandboxLifecycleHook(obs);
    runner.player().observeLifecycle(lifeHook);

    string receiptPath = PathTools.join(PathTools.join(tempRoot, "nested"), "receipt.json");
    var evalReport = runner.runAll(tempRoot, receiptPath);
    if (!playbook.sawWorkspace) { return 18; }
    /* Original seed fixture MUST be untouched after sandbox mutation. */
    if (FileSystem.readText(seedFile) != "original-seed") { return 19; }
    if (!FileSystem.exists(receiptPath)) { return 20; }
    var parsedReceipt = JSONValue.parse(FileSystem.readText(receiptPath));
    if (parsedReceipt.isError() || !parsedReceipt.isObject() || !parsedReceipt.has("checks") || !parsedReceipt.get("checks").isArray()) { return 20; }
    var receiptChecks = parsedReceipt.get("checks");
    if (receiptChecks.length < 5 || !parsedReceipt.has("report") || parsedReceipt.get("app").asString() != "demo") { return 20; }
    var firstCheck = receiptChecks.at(0);
    if (!firstCheck.has("nodeId") || !firstCheck.has("checkKind") || !firstCheck.has("status") || !firstCheck.has("variant")) { return 20; }
    if (obs.started != 3 || obs.finished != 3 || obs.completed < 2) { return 21; }
    if (!lifeHook.startedBeforeStepZero || !lifeHook.sawLiveSandboxOnStart || lifeHook.startCalls < 2 || lifeHook.finishCalls < 2) { return 50; }
    if (!runner.player().forgetLifecycle(lifeHook)) { return 51; }
    if (evalReport.overall.failCount != 0 || evalReport.overall.passCount < 5 || evalReport.overall.gapCount <= 0) { return 22; }

    /* Watched live UI playback: startEmpty -> pause -> resume -> tick pacing -> stop. */
    var watchedOpts = GoalPlayOptions("default", 50, SESSION_KIND_PLAYBACK);
    if (!runner.player().startEmpty("rate-and-view", watchedOpts)) { return 23; }
    runner.player().pause();
    if (runner.player().state() != GOAL_PLAY_PAUSED) { return 24; }
    runner.player().resume();
    if (runner.player().state() != GOAL_PLAY_RUNNING) { return 25; }
    long long t0 = MonotonicClock.milliseconds();
    if (!runner.player().tick(t0)) { return 26; }
    if (runner.player().tick(t0 + 10LL)) { return 33; }
    var stopped = runner.player().stop();
    if (stopped.state != GOAL_PLAY_STOPPED || stopped.stepsRun != 1) { return 27; }

    /* Programmatic GoalSession API writes eval session + check results directly into SessionStore and receipt. */
    var gsess = GoalSession.open(loaded, store, SESSION_KIND_EVAL, "deadbeef");
    gsess.passBudget("cull-fast", "default", "p99 4.2ms <= 8.33ms", "{\\"p99_ms\\":4.2}");
    gsess.passParity("rate-and-view", "default", "live matches export");
    string sessReceipt = PathTools.join(tempRoot, "session-receipt.json");
    if (!gsess.writeReceipt(sessReceipt)) { return 34; }
    gsess.finish();
    var latestAfterSess = store.query().latestChecks("demo", "cull-fast");
    if (latestAfterSess.isEmpty() || !FileSystem.exists(sessReceipt)) { return 34; }

    /* 8. Compile-time & runtime @ui proof for Telemetry.attach + toggle + async recorder teardown. */
    Telemetry.setEnabled(false);
    string uiToggleDb = PathTools.join(tempRoot, "ui-toggle.btrc-events");
    if (!uiSettingsAndDrawerSurface(commands, runner.player(), uiToggleDb)) { return 37; }
    Telemetry.waitForPendingAsync();
    var uiStore = SessionStore.openReadOnly(uiToggleDb);
    var uiSessions = uiStore.query().recentSessions("demo", "user", 10);
    if (uiSessions.length != 1 || uiSessions.get(0).endedMs <= 0LL) { uiStore.close(); return 38; }
    var uiEvs = uiStore.query().sessionEvents(uiSessions.get(0).id, 50, 0);
    if (uiEvs.length < 5) { uiStore.close(); return 39; }
    uiStore.close();

    /* 9. Single-line GoalsMCP.attachApp + MCPServer + persistent MCPSessionServer over LocalSession (all 12 tools). */
    var appCommands = Commands();
    appCommands.registry.add(CommandSpec.edit("photo.rate", "Rate Photo").argument(ArgumentSpec.integer("stars")), RateCommand(doc));
    appCommands.registry.add(CommandSpec.view("view.switch", "Switch View").argument(ArgumentSpec.text("view")), SwitchViewCommand(doc));
    appCommands.registry.addQuery(CommandSpec.query("doc.state", "Read State"), ReadStateQuery(doc));
    var appPlayer = GoalsMCP.attachApp(appCommands, loaded, store, tempRoot, 120);
    if (appPlayer.state() != GOAL_PLAY_IDLE) { return 40; }
    var mcp = MCPServer(appCommands, "demo", "1.2.3");

    var listReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(10), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.list\\", \\"arguments\\": {}}")));
    if (listReply == null || !listReply.has("result") || listReply.get("result").get("structuredContent").get("result").get("journeys").length != 2) { return 41; }

    var treeReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(1), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.tree\\", \\"arguments\\": {}}")));
    if (treeReply == null || !treeReply.has("result") || treeReply.get("result").get("isError").asBool()) { return 28; }

    var covReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(11), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.coverage\\", \\"arguments\\": {}}")));
    if (covReply == null || !covReply.has("result") || covReply.get("result").get("structuredContent").get("result").get("goals").length != 1) { return 42; }

    var gapsReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(2), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.gaps\\", \\"arguments\\": {}}")));
    if (gapsReply == null || !gapsReply.has("result") || gapsReply.get("result").get("structuredContent").get("result").get("gaps").length <= 0) { return 29; }

    var playReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(3), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.play\\", \\"arguments\\": {\\"journey\\": \\"rate-and-view\\", \\"paceMs\\": 0}}")));
    if (playReply == null || !playReply.has("result") || !playReply.get("result").get("structuredContent").get("result").get("succeeded").asBool()) { return 30; }

    var runReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(12), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.run\\", \\"arguments\\": {}}")));
    if (runReply == null || !runReply.has("result") || runReply.get("result").get("structuredContent").get("result").get("journeysRun").asInt() != 2) { return 43; }

    var pacedPlayReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(6), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.play\\", \\"arguments\\": {\\"journey\\": \\"rate-and-view\\", \\"paceMs\\": 250}}")));
    if (pacedPlayReply == null || !pacedPlayReply.has("result") || pacedPlayReply.get("result").get("structuredContent").get("result").get("state").asString() != "running") { return 35; }
    var stopReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(7), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.stop\\", \\"arguments\\": {}}")));
    if (stopReply == null || !stopReply.has("result") || stopReply.get("result").get("structuredContent").get("result").get("state").asString() != "stopped") { return 36; }

    var statusReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(13), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.status\\", \\"arguments\\": {}}")));
    if (statusReply == null || !statusReply.has("result") || statusReply.get("result").get("structuredContent").get("result").get("enabled").asBool()) { return 44; }

    var toggleOnReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(14), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.toggle\\", \\"arguments\\": {\\"enabled\\": true}}")));
    if (toggleOnReply == null || !toggleOnReply.has("result") || !toggleOnReply.get("result").get("structuredContent").get("result").get("enabled").asBool()) { return 45; }
    var toggleOffReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(15), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.toggle\\", \\"arguments\\": {}}")));
    if (toggleOffReply == null || !toggleOffReply.has("result") || toggleOffReply.get("result").get("structuredContent").get("result").get("enabled").asBool()) { return 46; }
    Telemetry.waitForPendingAsync();

    var sessReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(4), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.sessions\\", \\"arguments\\": {\\"app\\": \\"demo\\", \\"limit\\": 10}}")));
    if (sessReply == null || !sessReply.has("result") || sessReply.get("result").get("structuredContent").get("result").get("sessions").length < 5) { return 31; }

    var inspParams = JSONValue.makeObject();
    inspParams.set("name", JSONValue.makeString("telemetry.inspect"));
    var inspArgObj = JSONValue.makeObject();
    inspArgObj.set("session", JSONValue.makeString(userSessionId));
    inspParams.set("arguments", inspArgObj);
    var inspReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(5), "tools/call", inspParams));
    if (inspReply == null || !inspReply.has("result") || !inspReply.get("result").get("structuredContent").get("result").get("found").asBool()) { return 32; }

    var expReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(16), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.export\\", \\"arguments\\": {\\"app\\": \\"demo\\", \\"limit\\": 3}}")));
    if (expReply == null || !expReply.has("result") || expReply.get("result").get("structuredContent").get("result").get("count").asInt() < 1) { return 47; }

    /* Live persistent duplex MCPSessionServer + MCPSessionClient round-trip over LocalSession. */
    string sockPath = PathTools.join(tempRoot, "goals-mcp.sock");
    var sessServer = MCPSessionServer.open(mcp, sockPath);
    if (sessServer == null) { return 48; }
    Thread<int> clientThread = spawn(() => {
        var client = MCPSessionClient.connect(sockPath, 5000);
        if (client == null) { return 3; }
        var reply = client.call(JSONRPC.request(JSONValue.makeInt(99), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.coverage\\", \\"arguments\\": {}}")), 5000);
        client.close();
        if (!reply.has("result")) { return 1; }
        return reply.get("result").get("structuredContent").get("result").get("goals").length == 1 ? 0 : 2;
    });
    bool handledSessionReq = false;
    for step in range(200) {
        if (sessServer.poll()) { handledSessionReq = true; break; }
        Timer.sleepMillis(5);
    }
    int clientCode = clientThread.join();
    sessServer.close();
    if (!handledSessionReq || clientCode != 0) { return 49; }

    /* 10. Lazy GoalsMCP.attachApp with store = null: no startup file access, defaultVariant(), lazy read-only query after opt-in (#316). */
    Telemetry.detach();
    Telemetry.setEnabled(false);
    string lazyDbPath = PathTools.join(tempRoot, "lazy-telemetry.btrc-events");
    var lazyManifest = GoalManifest.parse(canonical1);
    JourneySpec? customJ = lazyManifest.findJourney("rate-and-view");
    if (customJ == null) { return 52; }
    customJ.variants = ["smoke", "full"];
    if (customJ.defaultVariant() != "smoke") { return 53; }
    var lazyCommands = Commands();
    lazyCommands.registry.add(CommandSpec.edit("photo.rate", "Rate Photo").argument(ArgumentSpec.integer("stars")), RateCommand(doc));
    lazyCommands.registry.add(CommandSpec.view("view.switch", "Switch View").argument(ArgumentSpec.text("view")), SwitchViewCommand(doc));
    lazyCommands.registry.addQuery(CommandSpec.query("doc.state", "Read State"), ReadStateQuery(doc));
    var lazyPlayer = GoalsMCP.attachApp(lazyCommands, lazyManifest, null, tempRoot, 60, lazyDbPath);
    if (lazyPlayer.state() != GOAL_PLAY_IDLE || FileSystem.exists(lazyDbPath)) { return 54; }
    var lazyMcp = MCPServer(lazyCommands, "demo", "1.2.3");

    var emptySessions = lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(201), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.sessions\\", \\"arguments\\": {}}")));
    if (emptySessions == null || emptySessions.get("result").get("structuredContent").get("result").get("sessions").length != 0) { return 55; }
    var emptyExport = lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(202), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.export\\", \\"arguments\\": {}}")));
    if (emptyExport == null || emptyExport.get("result").get("structuredContent").get("result").get("count").asInt() != 0) { return 56; }
    if (FileSystem.exists(lazyDbPath)) { return 57; }

    var defaultVarPlay = lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(203), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.play\\", \\"arguments\\": {\\"journey\\": \\"rate-and-view\\"}}")));
    if (defaultVarPlay == null || defaultVarPlay.get("result").get("structuredContent").get("result").get("variant").asString() != "smoke") { return 58; }

    var lazyRun = lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(204), "tools/call", JSONValue.parse("{\\"name\\": \\"goals.run\\", \\"arguments\\": {\\"journey\\": \\"rate-and-view\\"}}")));
    if (lazyRun == null || lazyRun.get("result").get("structuredContent").get("result").get("overall").get("pass").asInt() < 2) { return 59; }

    /* Opt in via telemetry.toggle, record a command, toggle off, and verify lazy read-only queries see committed events. */
    lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(205), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.toggle\\", \\"arguments\\": {\\"enabled\\": true}}")));
    lazyCommands.invoke("photo.rate", JSONValue.parse("{\\"stars\\": 4}"), COMMAND_SOURCE_BUTTON);
    lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(206), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.toggle\\", \\"arguments\\": {\\"enabled\\": false}}")));
    Telemetry.waitForPendingAsync();
    if (!FileSystem.exists(lazyDbPath)) { return 60; }
    var lazySessions = lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(207), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.sessions\\", \\"arguments\\": {\\"app\\": \\"demo\\"}}")));
    if (lazySessions == null || lazySessions.get("result").get("structuredContent").get("result").get("sessions").length != 1) { return 61; }
    string lazySid = lazySessions.get("result").get("structuredContent").get("result").get("sessions").at(0).get("id").asString();
    var lazyInspParams = JSONValue.makeObject();
    lazyInspParams.set("name", JSONValue.makeString("telemetry.inspect"));
    var lazyInspArgs = JSONValue.makeObject();
    lazyInspArgs.set("session", JSONValue.makeString(lazySid));
    lazyInspParams.set("arguments", lazyInspArgs);
    var lazyInsp = lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(208), "tools/call", lazyInspParams));
    if (lazyInsp == null || !lazyInsp.get("result").get("structuredContent").get("result").get("found").asBool()) { return 62; }
    var lazyExp = lazyMcp.handle(JSONRPC.request(JSONValue.makeInt(209), "tools/call", JSONValue.parse("{\\"name\\": \\"telemetry.export\\", \\"arguments\\": {\\"app\\": \\"demo\\"}}")));
    if (lazyExp == null || lazyExp.get("result").get("structuredContent").get("result").get("count").asInt() != 1) { return 63; }

    Telemetry.detach();
    GoalSandbox.drainAsyncCleanups();
    store.close();
    FileSystem.removeRecursive(tempRoot);
    print("PASS: Library.System.Telemetry and Library.Testing.Goals");
    return 0;
}
"""


def _transpile(source: Path, output: Path, target_text: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    plan = output.with_suffix(".json")
    env = {
        **os.environ,
        "BTRC_CACHE_DIR": str(output.parent / f"cache-{target_text}"),
        "BTRC_HOME": str(ROOT / "src"),
    }
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--strict-imports",
            "--target",
            target_text,
            "--emit-link-plan",
            str(plan),
            "--no-cache",
            "-o",
            str(output),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT,
    )
    return res, plan


def _plain_macos_env() -> dict[str, str]:
    env = dict(os.environ)
    if sys.platform == "darwin":
        env.pop("DEVELOPER_DIR", None)
        env.pop("SDKROOT", None)
    return env


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_telemetry_and_goals_end_to_end(c_compiler: str, sanitized: bool, tmp_path: Path) -> None:
    source = tmp_path / "TelemetryGoalsCheck.btrc"
    source.write_text(TELEMETRY_AND_GOALS_CHECK, encoding="utf-8")
    target = PackageTarget.parse(None)
    target_text = f"{target.operating_system}-{target.architecture}"
    generated = tmp_path / "TelemetryGoalsCheck.c"
    res, plan_path = _transpile(source, generated, target_text)
    assert res.returncode == 0, res.stderr

    executable = tmp_path / "TelemetryGoalsCheck"
    cc = c_compiler
    compile_flags: tuple[str, ...] = ()
    link_flags: tuple[str, ...] = ()
    if sanitized:
        if sys.platform == "darwin":
            cc = "/usr/bin/clang"
        compile_flags = ("-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer")
        link_flags = compile_flags

    if sanitized and sys.platform == "darwin":
        saved_dev = os.environ.pop("DEVELOPER_DIR", None)
        saved_sdk = os.environ.pop("SDKROOT", None)
        try:
            NativePlanBuilder().build(
                plan_path=plan_path,
                generated_c=generated,
                output=executable,
                cc=cc,
                compile_flags=compile_flags,
                link_flags=link_flags,
            )
        finally:
            if saved_dev is not None:
                os.environ["DEVELOPER_DIR"] = saved_dev
            if saved_sdk is not None:
                os.environ["SDKROOT"] = saved_sdk
    else:
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=generated,
            output=executable,
            cc=cc,
            compile_flags=compile_flags,
            link_flags=link_flags,
        )

    ran = subprocess.run(
        [str(executable)],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
        env=_plain_macos_env(),
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS: Library.System.Telemetry and Library.Testing.Goals\n"
    assert ran.stderr == ""


def test_telemetry_and_goals_build_for_windows(tmp_path: Path) -> None:
    if not shutil.which("zig"):
        pytest.skip("zig unavailable for Windows build")
    source = tmp_path / "TelemetryGoalsWin.btrc"
    source.write_text(TELEMETRY_AND_GOALS_CHECK, encoding="utf-8")
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    with TargetEnvironment(windows_row, TargetToolchain(windows_row), tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, tmp_path / "TelemetryGoalsWin.c", "windows-x86_64")
        assert res.returncode == 0, res.stderr
        output = tmp_path / "TelemetryGoalsWin.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=tmp_path / "TelemetryGoalsWin.c",
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file()
