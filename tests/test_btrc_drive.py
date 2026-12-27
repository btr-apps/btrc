"""`UIMonkey`, `UIDriver`, `AutoQAHarness` and the panels for developers of `Library.Testing.UI`, and `tools/btrc-drive` with a running app.

From the repository root:
    BTRC_GUI_BACKGROUND=1 nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest -v tests/test_btrc_drive.py
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from tests import real_headers  # noqa: E402
from manifests import manifest  # noqa: E402

BTRC_DRIVE_PKG = ROOT / "tools" / "btrc-drive"

DEFAULT_UI_TEST_DEPS = (
    "Library.Core",
    "Library.Commands",
    "Library.System",
    "Library.Net",
    "Library.Image",
    "Library.Crypto",
    "Library.Geometry",
    "Library.UI",
    "Library.Testing",
    "Library.Testing.UI",
)


def _socket_dir():
    # Both the driver and its mock peers need room for a socket name within sun_path, and TMPDIR can already be longer than that. A program on
    # another device gets only what is in TMPDIR, which is short then.
    folder = Path(tempfile.gettempdir())
    if len(str(folder)) > 40:
        folder = Path.home() / ".cache" / "btrc"
        folder.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix="bd_", dir=folder)


def _frame_mcp(payload: dict) -> bytes:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _parse_framed_mcp(raw: bytes) -> list[dict]:
    msgs: list[dict] = []
    pos = 0
    while pos < len(raw):
        sep = raw.find(b"\r\n\r\n", pos)
        if sep < 0:
            break
        hdr = raw[pos:sep].decode("ascii")
        length = 0
        for line in hdr.splitlines():
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        body_start = sep + 4
        body_end = body_start + length
        msgs.append(json.loads(raw[body_start:body_end].decode("utf-8")))
        pos = body_end
    return msgs


MONKEY = """import Library.Core.Data.JSON;
import Library.Core.Collections.Handle;
import Library.Core.Reactive.State;
import Library.Image.{Color, Image};
import Library.Image.PNGCodec;
import Library.System.File;
import Library.System.Path;
import Library.System.ProcessMetrics;
import Library.Testing.Expect;
import Library.Testing.Goals;
import Library.Testing.Measure;
import Library.Testing.QASuite;
import Library.Testing.TestRunner;
import Library.Testing.UITelemetry;
import Library.Testing.UIWatchdog;
import Library.Testing.UI.AutoQAHarness;
import Library.Testing.UI.DriverTools;
import Library.Testing.UI.GoalsView;
import Library.Testing.UI.TelemetryView;
import Library.Testing.UI.UIDriver;
import Library.Testing.UI.UIMonkey;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.NodeStorage;
import Library.UI.Layout.LayoutAlign;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.UI;
import Library.UI.View.View;

UISession buildSampleSession(f64 refreshHz) {
	UISession ses = UISession.headless(640, 400, refreshHz, ThemeMode.Dark);
	try {
		Handle<View> win = ses.host.createNode(ControlKind.Window, "win");
		ses.tree.setPaddingUniform(win, 8.0);
		ses.tree.setGap(win, 8.0);
		Handle<View> bar = ses.host.createNode(ControlKind.Toolbar, "bar");
		ses.tree.setHorizontal(bar, true);
		ses.tree.setPreferredSize(bar, 0.0, 44.0);
		ses.tree.setPaddingUniform(bar, 6.0);
		ses.tree.setGap(bar, 8.0);
		Handle<View> btn = ses.host.createNode(ControlKind.Button, "go");
		ses.tree.setTitle(btn, "Start");
		ses.tree.setPreferredSize(btn, 96.0, 30.0);
		Handle<View> tf = ses.host.createNode(ControlKind.TextField, "box");
		ses.tree.setPreferredSize(tf, 160.0, 28.0); ses.tree.setPlaceholder(tf, "Search");
		Handle<View> stage = ses.host.createNode(ControlKind.Surface, "stage");
		ses.tree.setFlexGrow(stage, 1.0);
		ses.tree.setBackground(stage, Color.hex(0x203040FF));
		ses.host.appendChild(bar, btn);
		ses.host.appendChild(bar, tf);
		ses.host.appendChild(win, bar);
		ses.host.appendChild(win, stage);
		ses.sync();
		return ses;
	} catch (IError err) {
		ses.close();
		throw err;
	}
}

string said(UISession session, string tag) {
	session.sync();
	return session.tree.textOf(session.tree.findByTag(tag));
}

Color? inked(UISession session, string tag) {
	session.sync();
	return Expect.notNull(session.inspectNode(session.tree.findByTag(tag))).foreground;
}

i64 goalLinesWith(UISession session, string text) {
	session.sync();
	UIInspectNode list = Expect.notNull(session.inspectNode(session.tree.findByTag("goals.lines")));
	Expect.isTrue(list.frame.height >= session.tree.viewportContentHeightOf(list.handle));
	i64 found = 0;
	for each in session.inspectTree() {
		found += each.kind == ControlKind.Label && each.text.contains(text) && session.tree.isVisible(each.handle) ? 1 : 0;
	}
	return found;
}

public void monkey() {
	// 1. ResizeSweep + Playback at live 144Hz, then UIMonkey determinism on identical fresh sessions
	UISession bench = buildSampleSession(144.0);
	try {
		UITelemetry tb = UITelemetry(144.0);
		ResizeSweepReport sw = UIMonkey.benchmarkResizeSweep(bench, 320.0, 240.0, 800.0, 600.0, 7, tb);
		Expect.isTrue(sw.passed && sw.viewRebuildDelta == 0 && Measure.text(sw.stats.maxAllocDelta) == Measure.text(Measure.between(Measure.allocations(), Measure.allocations())));
		PlaybackReport pb = UIMonkey.benchmarkPlayback(bench, 4, tb);
		Expect.isTrue(pb.passed && pb.frames == 4);
	} finally {
		bench.close();
	}
	UISession m1 = buildSampleSession(144.0);
	try {
		UISession m2 = buildSampleSession(144.0);
		try {
			UISession m3 = buildSampleSession(144.0);
			try {
				MonkeyRunReport r1 = UIMonkey.runSeededMonkey(m1, 4242, 18, UITelemetry(144.0));
				MonkeyRunReport r2 = UIMonkey.runSeededMonkey(m2, 4242, 18, UITelemetry(144.0));
				MonkeyRunReport r3 = UIMonkey.runSeededMonkey(m3, 9999, 18, UITelemetry(144.0));
				Expect.isTrue(r1.passed && r2.passed && r3.passed && r1.actions.length == 18);
				bool diffSeed = false;
				for (i64 i = 0; i < 18; i += 1) {
					Expect.equal(r1.actions[i], r2.actions[i]);
					if (r1.actions[i] != r3.actions[i]) {
						diffSeed = true;
					}
				}
				Expect.isTrue(diffSeed);
				Console.print(true);
			} finally {
				m3.close();
			}
		} finally {
			m2.close();
		}
	} finally {
		m1.close();
	}

	// 2. AutoQAHarness live target.displayRefreshHz + fractional content_ratio goal + filmstrip + DevOverlays
	UISession ses = buildSampleSession(144.0);
	try {
		UIWatchdog wd = UIWatchdog(500, 10);
		try {
			TestDir td = TestDir.create("aqa_");
			try {
				ViewTree tree = ses.tree;
				Handle<View> btn = tree.findByTag("go");
				Handle<View> stage = tree.findByTag("stage");
				Expect.isTrue(!btn.isNone && !stage.isNone);

				QASuite qa = QASuite("AppFSM", "idle", () => { tree.setTitle(btn, "Start"); }, () => tree.titleOf(btn) == "Stop" ? "running" : "idle")
					.addEdge("idle", "start", "running", () => { tree.setTitle(btn, "Stop"); })
					.addEdge("running", "stop", "idle", () => { tree.setTitle(btn, "Start"); });
				GoalRegistry goals = GoalRegistry()
					.addMilestone(MilestoneSpec("m1", "Core UI", 1))
					.addGoal(GoalSpec("no_rebuilds", "Zero Rebuilds", "perf", "view_rebuilds", GoalComparator.Equal, 0.0, "count", "test", "m1", 2))
					.addGoal(GoalSpec("canvas_ratio", "Canvas Ratio", "design", "content_ratio", GoalComparator.GreaterOrEqual, 0.65, "ratio", "audit", "m1", 1))
					.addGoal(GoalSpec("full_cov", "Full Coverage", "qa", "edge_coverage_pct", GoalComparator.Equal, 100.0, "%", "test", "m1", 1));

				// Omit displayRefreshHz -> queries live ses.displayRefreshHz (144.0Hz)
				AutoQAReport rep = AutoQAHarness.runHeadlessSuite(ses, 320.0, 240.0, 640.0, 400.0, 5, 777, 10, null, null, qa, goals, wd);
				wd.pause();
				Expect.isTrue(rep.passed);
				Expect.near(rep.telemetryStats.displayRefreshHz, 144.0, 1e-6);
				Expect.equal(rep.viewRebuildCount, 0);
				Expect.isTrue(Expect.notNull(rep.goalReport).allPassed);
				Expect.isTrue(JSON.asObject(rep.toJSONValue()) != null);

				// Filmstrip capture + PNG round-trip
				Vector<FilmstripStep> steps = [
					FilmstripStep("init", () => { tree.setBackground(stage, Color.hex(0x203040FF)); }),
					FilmstripStep("hot", () => { tree.setBackground(stage, Color.hex(0x20A060FF)); }),
					FilmstripStep("back", () => { tree.setBackground(stage, Color.hex(0x203040FF)); })
				];
				FilmstripJourneyResult film = AutoQAHarness.captureFilmstripJourney(ses, steps, 3, 120, 80);
				Expect.equal(film.frameCount, 3);
				Expect.notEqual(film.frameSha256s[0], film.frameSha256s[1]);
				Expect.equal(film.frameSha256s[0], film.frameSha256s[2]);
				string stripPath = td.path("journey.png");
				Expect.greaterThan(film.writePNG(stripPath), 100);
				Image dec = PNGCodec.decode(File.readBytes(stripPath));
				Expect.equal(dec.width, film.sheet.width);

				// Give the panels room for the milestone and all three goals after the monkey's last resize.
				Expect.isTrue(ses.dispatchEvent(UISyntheticEvent.Resize(640.0, 600.0)));
				State<TelemetryStats?> stats = State<TelemetryStats?>(null);
				State<ProcessSnapshot?> memory = State<ProcessSnapshot?>(null);
				State<GoalReport?> report = State<GoalReport?>(null);
				State<Vector<MilestoneSpec>> milestones = State<Vector<MilestoneSpec>>(goals.milestones);
				State<bool> isOpen = State(true);
				View drawer = goalsView(report.value, milestones.value).visible(isOpen.value).grow();
				View layers = UI.layers([UI.column([]), UI.column([telemetryView(stats.value, memory.value), drawer]).size(360, 480).align(LayoutAlign.End)]).grow();
				layers.mount(ses.host, stage);
				ses.sync();
				Expect.equal(said(ses, "telemetry.mean"), "Mean --");
				UITelemetry liveTel = UITelemetry(144.0);
				liveTel.recordFrame(100000, 100000, 100000, 200000, 100000, 100000, 0);
				stats.value = liveTel.summarize();
				memory.value = ProcessMetrics.sample();
				Expect.contains(said(ses, "telemetry.mean"), "144.0Hz");
				ses.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Light));
				Expect.isTrue(inked(ses, "telemetry.hitches") == themeColor(ThemeMode.Light, Ink.Success));
				Expect.isTrue(inked(ses, "telemetry.allocations") == themeColor(ThemeMode.Light, Ink.Success));
				stats.value = TelemetryStats(144.0, 6944444, sampleCount = 1, totalFrames = 1, hitchCount = 2, p50Ns = 100000, p95Ns = 100000, p99Ns = 100000, maxNs = 100000, meanNs = 100000, maxAllocDelta = 3, totalAllocDelta = 3);
				ses.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Dark));
				Expect.isTrue(inked(ses, "telemetry.hitches") == themeColor(ThemeMode.Dark, Ink.Danger));
				Expect.isTrue(inked(ses, "telemetry.allocations") == themeColor(ThemeMode.Dark, Ink.Warning));

				GoalReport gr = Expect.notNull(rep.goalReport);
				report.value = gr;
				Expect.equal(goalLinesWith(ses, "[passed]"), 3);
				i64 nodesBeforeRefresh = tree.nodeCount;
				report.value = gr;
				Expect.equal(goalLinesWith(ses, "[passed]"), 3);
				Expect.equal(tree.nodeCount, nodesBeforeRefresh);
				milestones.value = [MilestoneSpec("m1", "Renamed Core", 1)];
				Expect.equal(goalLinesWith(ses, "Renamed Core"), 1);
				ses.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.HighContrast));
				Expect.isTrue(inked(ses, "goals.summary") == themeColor(ThemeMode.HighContrast, Ink.TextSecondary));
				isOpen.value = false;
				ses.sync();
				Expect.isFalse(tree.isVisible(drawer.handle));
				ses.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Dark));
				layers.unmount(ses.host);
				Console.print(true);

				// Security: validateDriverOutputPath rejects "/tmp/.", ".", "/", "..", trailing sep, NUL, DEL, symlink
				Expect.throws(() => { validateDriverOutputPath(""); });
				Expect.throws(() => { validateDriverOutputPath("/tmp/."); });
				Expect.throws(() => { validateDriverOutputPath("/tmp/dir/"); });
				Expect.throws(() => { validateDriverOutputPath("."); });
				Expect.throws(() => { validateDriverOutputPath("/"); });
				Expect.throws(() => { validateDriverOutputPath("../escape.png"); });
				Expect.throws(() => { validateDriverOutputPath("/tmp/../escape.png"); });
				MemoryRange<u8> nulPath = MemoryRange.allocate<u8>(4);
				nulPath[0] = 'a'; nulPath[1] = 0; nulPath[2] = 'b'; nulPath[3] = 'c';
				Expect.throws(() => { validateDriverOutputPath(string.fromBytes(nulPath, 4)); });
				string symPath = Path.join(td.root, "sym.png");
				File.symlink("/tmp", symPath);
				Expect.throws(() => { validateDriverOutputPath(symPath); });
				Expect.isNull(AutoQAHarness.serveIfDriverSockSet(ses));
				Console.print(true);
			} finally {
				td.close();
			}
		} finally {
			wd.close();
		}
	} finally {
		ses.close();
	}
}
"""

STALLS = """import Library.Core.Concurrency.MainQueue;
import Library.System.Symbols;
import Library.Testing.UI.UIDriver;
import Library.Testing.UIWatchdog;
import Library.UI.Tree.Session;

/// `socket` is the driver's file, and `request` what it's asked.
public void stalls(string socket, string request) {
	UISession session = UISession.headless(64, 64, 120.0);
	try {
		UIWatchdog dog = UIWatchdog(10, 100000);
		try {
			UIDriver driver = UIDriver.bind(socket, session, watchdog = dog);
			try {
				dog.beatAt(1000000, 7, instructionAddress = 0x5000);
				dog.beatAt(21000000, 8);
				dog.symbolResolver = SymbolResolver.fromSymbols([SymbolEntry("paint", 0x5000, 64, true)]);
				string answer = "";
				driver.answer(request, (reply) => { answer = reply; });
				while (answer == "") { MainThread.waitForValues(1000000000); }
				Console.print(answer);
			} finally { driver.close(); }
			Console.print(dog.isClosed);
		} finally { dog.close(); }
	} finally { session.close(); }
}
"""

ANSWERS = """import Library.Geometry.Rect;
import Library.Commands.{Command, Commands, MCPServer};
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Data.{JSON, JSONRPC};
import Library.Net.UnixSocket;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.Testing.UI.UIDriver;
import Library.UI.{ControlCatalog, FrameBuffer, Inspection, Question, ThemeCatalog};
import Library.UI.View.View;

class RPC2DriverTarget implements IUIDriverTarget {
	private Commands appCommands = Commands();
	public Handle<View> lastTargetHandle = Handle();
	public ThemeMode activeTheme = ThemeMode.Dark;
	public f64 activeScale = 2.0;
	public f64 lastSliderVal = 0.0;
	public i64 toggleCount = 0;
	public bool rejectToggle = false;
	public RPC2DriverTarget() {
		self.appCommands.register(Command("core.echo", "Echo"), (args) => JSONValue.Object({"val": JSONValue.Int(42)}));
		self.appCommands.register(Command("core.nullop", "Null result"), (args) => JSONValue.Null);
		self.appCommands.register(Command("core.fails", "Fails"), (args) => {
			throw StateError("it broke");
			return JSONValue.Null;
		});
	}
	public Vector<UIInspectNode> inspectTree() {
		return [
			UIInspectNode(Handle(1), Handle(), "focused_btn", ControlKind.Button, "button", "OK", "", 0.0, false, true, true, true, Rect(0.0, 0.0, 80.0, 30.0), 0),
			UIInspectNode(Handle(2), Handle(), "editor_tf", ControlKind.TextField, "textfield", "", "", 0.0, false, true, true, false, Rect(0.0, 40.0, 160.0, 30.0), 0),
			UIInspectNode(Handle(3), Handle(), "main_vp", ControlKind.Viewport, "viewport", "", "", 0.0, false, true, true, false, Rect(0.0, 80.0, 200.0, 120.0), 0),
			UIInspectNode(Handle(4), Handle(), "vol_sl", ControlKind.Slider, "slider", "", "", 0.5, false, true, true, false, Rect(0.0, 210.0, 120.0, 24.0), 0),
			UIInspectNode(Handle(5), Handle(), "mute_sw", ControlKind.Switch, "switch", "", "", 0.0, false, true, true, false, Rect(0.0, 240.0, 44.0, 24.0), 0)
		];
	}
	public UIInspectNode? inspectNode(Handle<View> handle) { return null; }
	public Question? question { get => null; }
	public bool dispatchEvent(UISyntheticEvent evt) {
		switch (evt) {
			case UISyntheticEvent.TextInput(t, _): self.lastTargetHandle = t; return true;
			case UISyntheticEvent.Scroll(t, _, _): self.lastTargetHandle = t; return true;
			case UISyntheticEvent.SetTheme(m): self.activeTheme = m; return true;
			case UISyntheticEvent.SetScale(sc): self.activeScale = sc; return true;
			case UISyntheticEvent.SetSlider(t, v, _): self.lastTargetHandle = t; self.lastSliderVal = v; return true;
			case UISyntheticEvent.ToggleSwitch(t):
				if (!self.rejectToggle) { self.lastTargetHandle = t; self.toggleCount += 1; } return !self.rejectToggle;
			default: return false;
		}
	}
	public Commands commands { get => self.appCommands; }
	public void captureFrame(FrameBuffer into) { into.resize(1, 1); }
	public i64 viewRebuildCount { get => 0; }
	public Handle<View> pressedNode { get => Handle(); }
	public f64 displayRefreshHz { get => 120.0; }
	public f64 backingScale { get => self.activeScale; }
	public ThemeMode themeMode { get => self.activeTheme; }
}

Map<string, JSONValue> parseObj(string text) { return Expect.notNull(JSON.asObject(JSON.parse(text))); }

/// The driver's answer to a message.
string replyTo(UIDriver drv, string message) {
	string said = "";
	Expect.isTrue(drv.answer(message, (reply) => { said = reply; }));
	while (said == "") { MainThread.waitForValues(1000000000); }
	return said;
}

/// The driver's answer to a call of `tool`.
Map<string, JSONValue> answerOf(UIDriver drv, string tool, string arguments = "{}") {
	JSONValue parameters = JSONValue.Object({"name": JSONValue.Text(tool), "arguments": JSON.parse(arguments)});
	return parseObj(replyTo(drv, JSON.stringify(JSONValue.Object({"jsonrpc": JSONValue.Text("2.0"), "id": JSONValue.Int(1), "method": JSONValue.Text("tools/call"), "params": parameters}))));
}

/// What a tool answers, which its result has as text.
JSONValue called(UIDriver drv, string tool, string arguments = "{}") {
	Map<string, JSONValue> result = Expect.notNull(JSON.asObject(answerOf(drv, tool, arguments)["result"]));
	Expect.isTrue(JSON.asBool(result["isError"]) == false);
	return JSON.parse(Expect.notNull(JSON.asString(Expect.notNull(JSON.asObject(Expect.notNull(JSON.asArray(result["content"]))[0]))["text"])));
}

/// The number of the error that an answer has.
i64 refusalOf(Map<string, JSONValue> answer) {
	Expect.isFalse(answer.has("result"));
	return Expect.notNull(JSON.asInt(Expect.notNull(JSON.asObject(answer["error"]))["code"]));
}

string? ask(string path, string line) {
	UnixStream cli = UnixStream.connect(path);
	try {
		cli.sendLine(line);
		return cli.recvLine(1024, 5000);
	} finally { cli.close(); }
}

bool testRoundTrip(string path) {
	Task<string?> client = spawn(() => ask(path, "{\\"jsonrpc\\":\\"2.0\\",\\"id\\":15,\\"method\\":\\"tools/call\\",\\"params\\":{\\"name\\":\\"ping\\"}}"));
	i64 taken = 0;
	string? reply = null;
	try {
		for (i64 tries = 0; tries < 50 && taken == 0; tries += 1) { taken = MainThread.waitForValues(100000000); }
	} finally { reply = client.join(); }
	if (taken != 1 || reply == null) { return false; }
	Map<string, JSONValue>? res = JSON.asObject(Expect.notNull(parseObj(reply)["result"]));
	return res != null && JSON.asBool(Expect.notNull(JSON.asObject(res["structuredContent"]))["pong"]) == true;
}

public void answers() {
	RPC2DriverTarget target = RPC2DriverTarget();
	TestDir td = TestDir.create("rpc_");
	try {
		string sockPath = td.path("u.sock");
		UIDriver drv = UIDriver.bind(sockPath, target, null, null, null, 512);
		try {
			// The app's commands, one that fails, and one that isn't there
			Expect.equal(Expect.notNull(JSON.asInt(Expect.notNull(JSON.asObject(called(drv, "core.echo")))["val"])), 42);
			Expect.isTrue(JSON.isNull(called(drv, "core.nullop")));
			Map<string, JSONValue> broke = Expect.notNull(JSON.asObject(answerOf(drv, "core.fails")["result"]));
			Expect.isTrue(JSON.asBool(broke["isError"]) == true && JSON.stringify(Expect.notNull(broke["content"])).contains("it broke"));
			Expect.equal(refusalOf(answerOf(drv, "core.missing")), i64(RPCError.InvalidArguments));
			string tools = replyTo(drv, "{\\"jsonrpc\\":\\"2.0\\",\\"id\\":4,\\"method\\":\\"tools/list\\"}");
			Expect.isTrue(tools.contains("core.echo") && tools.contains("toggleSwitch") && tools.contains("undo"));
			// A focused Button must not steal the default node of an input
			called(drv, "textInput", "{\\"text\\":\\"hi\\"}");
			Expect.equal(target.lastTargetHandle, Handle<View>(2));
			called(drv, "scroll", "{\\"deltaY\\":12}");
			Expect.equal(target.lastTargetHandle, Handle<View>(3));
			called(drv, "setTheme", "{\\"mode\\":\\"high_contrast\\"}");
			Expect.equal(target.activeTheme, ThemeMode.HighContrast);
			called(drv, "setScale", "{\\"scale\\":1.5}");
			Expect.near(target.activeScale, 1.5, 1e-6);
			called(drv, "setSlider", "{\\"value\\":0.75}");
			Expect.isTrue(target.lastTargetHandle == Handle<View>(4) && Math.abs(target.lastSliderVal - 0.75) < 1e-6);
			Map<string, JSONValue> togOk = Expect.notNull(JSON.asObject(called(drv, "toggleSwitch", "{\\"checked\\":true}")));
			Expect.isTrue(target.lastTargetHandle == Handle<View>(5) && target.toggleCount == 1 && JSON.asBool(togOk["checked"]) == true);
			target.rejectToggle = true;
			Map<string, JSONValue> togFail = Expect.notNull(JSON.asObject(called(drv, "toggleSwitch", "{\\"checked\\":true}")));
			Expect.isTrue(JSON.asBool(togFail["dispatched"]) == false && !togFail.has("checked"));
			target.rejectToggle = false;
			// Several inputs in one call
			Map<string, JSONValue> both = Expect.notNull(JSON.asObject(called(drv, "events", "{\\"events\\":[{\\"type\\":\\"setTheme\\",\\"mode\\":\\"dark\\"},{\\"type\\":\\"setScale\\",\\"scale\\":2}]}")));
			Expect.isTrue(JSON.asInt(both["dispatched"]) == 2 && target.activeTheme == ThemeMode.Dark && target.activeScale == 2.0);
			Expect.equal(refusalOf(answerOf(drv, "events", "{\\"events\\":[{\\"type\\":\\"inspect\\"}]}")), i64(RPCError.InvalidArguments));
			Expect.equal(refusalOf(answerOf(drv, "setTheme", "{\\"mode\\":\\"sepia\\"}")), i64(RPCError.InvalidArguments));
			// Malformed RPC requests and bounds checks
			Expect.equal(refusalOf(parseObj(replyTo(drv, "{broken"))), i64(RPCError.Parse));
			Expect.equal(refusalOf(answerOf(drv, "resize", "{\\"width\\":9000,\\"height\\":200}")), i64(RPCError.InvalidArguments));
			Expect.equal(refusalOf(answerOf(drv, "textInput", "{\\"text\\":\\"" + "x".repeat(600) + "\\"}")), i64(RPCError.InvalidRequest));
			Expect.equal(MainThread.takeAll(), 0);
			Expect.isTrue(testRoundTrip(sockPath));
			Console.print(true);
		} finally { drv.close(); }
	} finally { td.close(); }
}
"""

SAMPLE = """import Library.Testing.Expect;
import Library.Core.Collections.Handle;
import Library.Testing.UI.AutoQAHarness;
import Library.Testing.UI.UIDriver;
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.View;

public void sample() {
	UISession ses = UISession.headless(160, 120, 120.0, ThemeMode.Light);
	try {
		Handle<View> w = ses.host.createNode(ControlKind.Window, "w");
		Handle<View> b = ses.host.createNode(ControlKind.Button, "b");
		ses.tree.setTitle(b, "OK");
		ses.tree.setPreferredSize(b, 64.0, 28.0);
		ses.host.appendChild(w, b); ses.host.onClick(b, (Handle<View> clicked) => {});
		ses.sync();
		AutoQAReport r = AutoQAHarness.runHeadlessSuite(ses, 120.0, 90.0, 240.0, 180.0, 3, 11, 20);
		Expect.isTrue(r.passed && r.viewRebuildCount == 0);
		Console.print(UIDriver.isBackgroundMode());
		Console.print("testing-ui-cross-ok");
	} finally {
		ses.close();
	}
}
"""

APP = """import Library.Commands.{Command, Commands, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Image.Color;
import Library.Testing.Goals;
import Library.Testing.UITelemetry;
import Library.Testing.UI.AutoQAHarness;
import Library.UI.ControlCatalog;
import Library.UI.View.View;
import Library.UI.Virtual.ViewportMode;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;

class AppState {
	public bool accentOn = false;
	public i64 clicks = 0;
	public AppState() {}
}

/// An app that shows a few controls and does what its driver says until that quits.
public void app() {
	UISession ses = UISession.headless(480, 320, 120.0, ThemeMode.Dark);
	try {
		AppState st = AppState();
		ViewTree tree = ses.tree;
		ControlHost host = ses.host;
		Handle<View> win = host.createNode(ControlKind.Window, "root_win");
		tree.setPaddingUniform(win, 10.0);
		tree.setGap(win, 10.0);
		Handle<View> bar = host.createNode(ControlKind.Toolbar, "top_toolbar");
		tree.setHorizontal(bar, true);
		tree.setPreferredSize(bar, 0.0, 44.0);
		tree.setPaddingUniform(bar, 6.0);
		tree.setGap(bar, 8.0);
		Handle<View> btn = host.createNode(ControlKind.Button, "accent_btn");
		tree.setTitle(btn, "Accent Off");
		tree.setPreferredSize(btn, 120.0, 30.0);
		Handle<View> tf = host.createNode(ControlKind.TextField, "note_field");
		tree.setText(tf, "ready");
		tree.setPreferredSize(tf, 140.0, 28.0); tree.setARIALabel(tf, "Note");
		Handle<View> sl = host.createNode(ControlKind.Slider, "gain_slider");
		tree.setPreferredSize(sl, 90.0, 26.0); tree.setARIALabel(sl, "Gain");
		Handle<View> sw = host.createNode(ControlKind.Switch, "mute_switch");
		tree.setPreferredSize(sw, 44.0, 26.0); tree.setARIALabel(sw, "Mute");
		Handle<View> vp = host.createNode(ControlKind.Viewport, "main_viewport");
		tree.setViewportMode(vp, ViewportMode.ScrollY);
		tree.setFlexGrow(vp, 1.0);
		Handle<View> stage = host.createNode(ControlKind.Surface, "stage_panel");
		tree.setFlexGrow(stage, 1.0);
		tree.setBackground(stage, Color.hex(0x1E2430FF));
		host.appendChild(bar, btn);
		host.appendChild(bar, tf);
		host.appendChild(bar, sl);
		host.appendChild(bar, sw);
		host.appendChild(vp, stage);
		host.appendChild(win, bar);
		host.appendChild(win, vp);

		@ui Function<void(bool)> applyAccent = (bool on) => {
			st.accentOn = on;
			tree.setBackground(stage, on ? Color.hex(0xD84830FF) : Color.hex(0x1E2430FF));
			tree.setTitle(btn, on ? "Accent On" : "Accent Off");
			host.syncFrame(host.viewportWidth > 0.0 ? host.viewportWidth : 480.0, host.viewportHeight > 0.0 ? host.viewportHeight : 320.0);
		};
		host.onClick(btn, (Handle<View> h) => {
			st.clicks += 1;
			applyAccent(!st.accentOn);
		});

		Command accent = Command("app.set_accent", "Set Accent", "Toggle stage accent fill", "Primary+T", "View/Accent", [
			CommandParameter("active", ParameterKind.Flag, false, "Enable accent")
		]);
		ses.commands.register(accent, (args) => {
			bool prev = st.accentOn;
			bool next = args.flag("active", !prev);
			applyAccent(next);
			args.commands.record(() => { applyAccent(prev); }, () => { applyAccent(next); });
			return JSONValue.Object({"active": JSONValue.Bool(next), "clicks": JSONValue.Int(st.clicks)});
		});

		ses.sync();
		UITelemetry tel = UITelemetry(120.0);
		tel.recordFrame(100000, 100000, 100000, 100000, 100000, 100000, 0);
		GoalRegistry goals = GoalRegistry()
			.addMilestone(MilestoneSpec("e2e", "E2E Quality", 1))
			.addGoal(GoalSpec("zero_rebuilds", "Zero Rebuilds", "perf", "view_rebuilds", GoalComparator.Equal, 0.0, "count", "audit", "e2e", 1));

		AutoQAHarness.serveIfDriverSockSet(ses, tel, null, goals);
	} finally {
		ses.close();
	}
}
"""

# All of them are one program, because each program with the whole UI takes minutes to build. Without an argument it's the app.
MAIN = """import DriveCases.{Answers, App, Monkey, Sample, Stalls};

void main(Vector<string> args) {
	switch (args.length > 1 ? args[1] : "app") {
		case "monkey": monkey();
		case "stalls": stalls(args[2], args[3]);
		case "answers": answers();
		case "sample": sample();
		default: app();
	}
}
"""
WEB_MAIN = """import DriveCases.Sample;

void main() {
	sample();
}
"""


class TestBtrcDriveAndTestingUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        cls.store = cls.folder / "store"
        cls.app = cls._built(cls._pkg(MAIN, Answers=ANSWERS, App=APP, Monkey=MONKEY, Sample=SAMPLE, Stalls=STALLS))
        # A copy, so that no build is left behind in the repo.
        cls.drive = cls._built(shutil.copytree(BTRC_DRIVE_PKG, cls.folder / "drive", ignore=shutil.ignore_patterns("build")))

    @classmethod
    def _built(cls, package: Path) -> str:
        """The program of a package."""
        made = build(package, cls.store, jobs=4)
        if made.diagnostics:
            raise AssertionError("\n".join(made.diagnostics))
        return made.executable

    @classmethod
    def _pkg(cls, main: str, deps: tuple[str, ...] = DEFAULT_UI_TEST_DEPS, **modules: str) -> Path:
        package = Path(tempfile.mkdtemp(dir=cls.folder))
        (package / "btrc.toml").write_text(manifest("DriveCases", *deps))
        for name, code in {"Main": main, **modules}.items():
            (package / f"{name}.btrc").write_text(code)
        return package

    def _run(self, case: str, *args: str, env: dict[str, str] | None = None) -> list[str]:
        """The lines that a case prints, which has to end well."""
        done = subprocess.run([self.app, case, *args], capture_output=True, text=True, timeout=30,
                              env={**os.environ, "BTRC_GUI_BACKGROUND": "1", **(env or {})})
        self.assertEqual(done.returncode, 0, f"stdout={done.stdout}\nstderr={done.stderr}")
        return done.stdout.splitlines()

    def _expect_diag(self, code_id: str, code: str, deps: tuple[str, ...] = DEFAULT_UI_TEST_DEPS) -> None:
        pkg = self._pkg(code, deps=deps)
        res = build(pkg, self.store, jobs=2, check_only=True)
        self.assertTrue(
            any(f"error {code_id}:" in d for d in res.diagnostics),
            f"expected error {code_id}, got: {res.diagnostics}",
        )

    def test_ui_monkey_auto_qa_harness_dev_overlays_and_security(self):
        lines = self._run("monkey")
        self.assertEqual(lines, ["true"] * 3)

        # Static @closes E0141 leak verification on UIDriver
        self._expect_diag("E0141", """import Library.Testing.UI.UIDriver;
import Library.UI.Tree.Session;
void main() {
	UISession s = UISession.headless(64, 64, 120.0);
	try {
		UIDriver d = UIDriver.bind("/tmp/b_lk.sock", s);
		Console.print(d.isClosed);
	} finally {
		s.close();
	}
}
""")

    def test_driver_commands_can_report_stalls_without_owning_the_watchdog(self):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "telemetry"}}
        with _socket_dir() as folder:
            lines = self._run("stalls", str(Path(folder) / "w.sock"), json.dumps(request))
        report = json.loads(lines[0])["result"]["structuredContent"]["watchdog"]
        self.assertEqual(report["stall_count"], 1)
        self.assertEqual(report["events"][0]["frame"], 7)
        self.assertEqual(report["events"][0]["symbol"], "paint")
        self.assertEqual(lines[1], "false")

    def test_driver_answers_mcp_and_cross_target_web_c11(self):
        with _socket_dir() as folder:
            lines = self._run("answers", env={"TMPDIR": folder})
        self.assertEqual(lines, ["true"])

        self.assertEqual(self._run("sample"), ["true", "testing-ui-cross-ok"])
        cross_pkg = self._pkg(WEB_MAIN, Sample=SAMPLE)
        with self.subTest(target="web"), real_headers.system("web", self) as web:
            res_web = build(cross_pkg, self.folder / "store_web_ui", target="web", jobs=2)
            self.assertEqual(res_web.diagnostics, [], f"target=web failed: {res_web.diagnostics}")
            program = web.link(res_web.outputs, self.folder, "testing-ui.wasm")
            with self.subTest(run="WASI"):
                result = real_headers.run_wasi(program, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["false", "testing-ui-cross-ok"])  # only this computer has the background flag in its environment

    def test_live_e2e_btrc_drive_binary_cli_roi_filmstrip_run_and_mcp(self):
        drive_bin = self.drive

        # Library.Commands.CommandLine help, subcommand help, and strict rejections before socket connect
        help_res = subprocess.run([drive_bin, "--help"], capture_output=True, text=True, timeout=15)
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("btrc-drive", help_res.stdout)
        self.assertIn("filmstrip", help_res.stdout)
        self.assertIn("events", help_res.stdout)
        self.assertIn("run", help_res.stdout)
        subcommand = subprocess.run([drive_bin, "diff", "--help"], capture_output=True, text=True, timeout=15)
        self.assertEqual(subcommand.returncode, 0, subcommand.stderr)
        self.assertIn("--min-changed", subcommand.stdout)
        for bad_args in (
            ["--sock", "/nonexistent/unused.sock", "no_such_cmd"],
            ["diff", "a.png", "b.png", "--min-changed"],
            ["diff", "a.png", "b.png", "--min-changed", "-1"],
            ["diff", "a.png", "b.png", "--roi", "1,2,3"],
            ["filmstrip", "out.png", "a.png", "--cols"],
            ["filmstrip", "out.png", "--bogus", "a.png"],
        ):
            r = subprocess.run([drive_bin, *bad_args], capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 2, f"expected rc=2 for {bad_args}: {r.stdout}")

        # Launch sample UI app with BTRC_GUI_BACKGROUND=1 over AF_UNIX and exercise every CLI/CUJ/MCP surface
        with _socket_dir() as td_raw:
            td = Path(td_raw)
            sock, before_png, after_png, undone_png = td / "ui.sock", td / "before.png", td / "after.png", td / "undone.png"
            crop_png, strip_png, cuj_strip_png, cuj_json = td / "crop.png", td / "strip.png", td / "cuj_strip.png", td / "journey.json"
            bg_env = {**os.environ, "BTRC_GUI_BACKGROUND": "1", "TMPDIR": td_raw}
            proc = subprocess.Popen([self.app], env={**bg_env, "BTRC_DRIVER_SOCK": str(sock)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            def drive(*cli_args: str, expect_rc: int = 0) -> subprocess.CompletedProcess[str]:
                res = subprocess.run([drive_bin, "--sock", str(sock), "--timeout", "5000", *cli_args], capture_output=True, text=True, timeout=20, env=bg_env)
                self.assertEqual(res.returncode, expect_rc, f"btrc-drive {cli_args} rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}")
                return res

            try:
                deadline = time.monotonic() + 5.0
                while not sock.exists():
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=5)
                        raise AssertionError(f"app exited early ({proc.returncode}): {out}\n{err}")
                    if time.monotonic() > deadline:
                        raise AssertionError(f"timed out waiting for driver socket {sock}")
                    time.sleep(0.02)

                pong = json.loads(drive("ping").stdout)
                self.assertTrue(pong["pong"] and pong["background"] and pong["display_refresh_hz"] == 120.0)
                # A message that comes in two parts, and one whose client has stopped sending before the answer is there
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw_cli:
                    raw_cli.settimeout(5.0); raw_cli.connect(str(sock))
                    raw_cli.sendall(b'{"jsonrpc":"2.0","id":99,'); time.sleep(0.04); raw_cli.sendall(b'"method":"tools/call","params":{"name":"ping"}}\n')
                    self.assertTrue(json.loads(raw_cli.recv(4096).decode("utf-8"))["result"]["structuredContent"]["pong"])
                    raw_cli.sendall(b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"telemetry"}}\n'); raw_cli.shutdown(socket.SHUT_WR)
                    self.assertEqual(json.loads(raw_cli.makefile().read())["id"], 7)
                self.assertIn("stage_panel", {n["tag"] for n in json.loads(drive("inspect").stdout)["nodes"]})
                # screenshot before -> command -> screenshot after -> diff full + diff --roi -> undo
                s_before = json.loads(drive("screenshot", str(before_png)).stdout)
                self.assertEqual((s_before["width"], s_before["height"]), (480, 320))
                self.assertTrue(json.loads(drive("command", "app.set_accent", '{"active":true}').stdout)["active"])
                s_after = json.loads(drive("screenshot", str(after_png)).stdout)
                self.assertNotEqual(s_before["sha256"], s_after["sha256"])
                self.assertGreater(json.loads(drive("diff", str(before_png), str(after_png), "--min-changed", "1").stdout)["changed_pixels"], 0)
                diff_roi_quiet = json.loads(drive("diff", str(before_png), str(after_png), "--roi", "0,0,8,8", "--max-changed", "0").stdout)
                self.assertEqual((diff_roi_quiet["changed_pixels"], diff_roi_quiet["total_pixels"]), (0, 64))
                self.assertGreater(json.loads(drive("diff", str(before_png), str(after_png), "--roi", "100,120,40,40", "--min-changed", "100").stdout)["changed_pixels"], 100)
                drive("diff", str(before_png), str(after_png), "--max-changed", "0", expect_rc=1)
                self.assertTrue(json.loads(drive("undo").stdout))
                self.assertEqual(s_before["sha256"], json.loads(drive("screenshot", str(undone_png)).stdout)["sha256"])
                # events, click, text (`-- --help`), drag, scroll (+/-), set-theme/scale/slider/toggle-switch, resize, key, crop2x, filmstrip
                self.assertEqual(json.loads(drive("events", '[{"type":"click","tag":"accent_btn"},{"type":"textInput","tag":"note_field","text":"via-events"}]').stdout)["dispatched"], 2)
                self.assertTrue(json.loads(drive("text", "--tag", "note_field", "--", "--help").stdout)["dispatched"])
                self.assertEqual(json.loads(drive("inspect", "--tag", "note_field").stdout)["node"]["text"], "--help")
                self.assertTrue(json.loads(drive("drag", "300", "32", "340", "32", "4").stdout)["dispatched"])
                self.assertTrue(json.loads(drive("scroll", "--tag", "main_viewport", "40").stdout)["dispatched"])
                self.assertTrue(json.loads(drive("scroll", "--tag", "main_viewport", "-120").stdout)["dispatched"])
                self.assertEqual(json.loads(drive("set-theme", "light").stdout)["mode"], "light")
                self.assertEqual(json.loads(drive("set-theme", "dark").stdout)["mode"], "dark")
                self.assertEqual(json.loads(drive("set-scale", "2").stdout)["backing_scale"], 2.0)
                self.assertEqual(json.loads(drive("set-scale", "1").stdout)["backing_scale"], 1.0)
                self.assertTrue(json.loads(drive("set-slider", "--tag", "gain_slider", "0.75").stdout)["dispatched"])
                self.assertAlmostEqual(json.loads(drive("inspect", "--tag", "gain_slider").stdout)["node"]["value"], 0.75)
                sw1 = json.loads(drive("toggle-switch", "--tag", "mute_switch", "--checked").stdout)
                sw2 = json.loads(drive("toggle-switch", "--tag", "mute_switch", "--checked=true").stdout)
                self.assertTrue(sw1["checked"] and sw1["toggled"] and sw2["checked"] and not sw2["toggled"])
                resz = json.loads(drive("resize", "640", "400").stdout)
                self.assertTrue(resz["dispatched"] and resz["view_rebuilds"] == 0)
                self.assertTrue(json.loads(drive("redo").stdout) and json.loads(drive("key", "Primary+Z").stdout)["dispatched"])
                crop_out = json.loads(drive("crop2x", str(after_png), "0", "0", "40", "30", str(crop_png)).stdout)
                self.assertEqual((crop_out["width"], crop_out["height"]), (80, 60))
                eq_dir = td / "k=v"
                eq_dir.mkdir()
                eq_png = eq_dir / "shot.png"
                shutil.copyfile(before_png, eq_png)
                self.assertEqual(json.loads(drive("filmstrip", str(strip_png), f"before={before_png}", str(eq_png), "--cols", "2", "--thumb-w", "120", "--thumb-h", "80").stdout)["frames"], 2)
                self.assertTrue((seen := json.loads(drive("telemetry").stdout))["attached"] and seen["thread_allocs"] > 0 and "heap_allocs" not in seen["process"] and json.loads(drive("audit").stdout)["passed"] and json.loads(drive("goals").stdout)["report"]["all_passed"])

                # CUJ script: diff ROI + filmstrip + audit/goals assertions (assertPassed & maxViolations)
                cuj_json.write_text(json.dumps({"name": "roi_and_filmstrip_cuj", "steps": [
                    {"op": "ping"},
                    {"op": "diff", "before": str(before_png), "after": str(after_png), "roi": {"x": 100, "y": 120, "width": 40, "height": 40}, "minChanged": 100},
                    {"op": "filmstrip", "out": str(cuj_strip_png), "frames": [{"label": "a", "path": str(before_png)}, {"label": "b", "path": str(after_png)}], "cols": 2, "thumbW": 100, "thumbH": 70},
                ]}))
                cuj_out = json.loads(drive("cuj", str(cuj_json)).stdout)
                self.assertTrue(cuj_out["passed"] and cuj_out["steps"] == 3 and cuj_strip_png.exists())
                bad_cuj = td / "fail_audit.json"
                bad_cuj.write_text(json.dumps({"name": "fail_audit", "steps": [{"op": "resize", "width": 140, "height": 120}, {"op": "audit", "assertPassed": True}, {"op": "resize", "width": 640, "height": 400}]}))
                bad_out = json.loads(drive("cuj", str(bad_cuj), expect_rc=1).stdout)
                self.assertTrue((not bad_out["passed"]) and bad_out["failed_steps"] == 1)
                soft_cuj = td / "soft_audit.json"
                soft_cuj.write_text(json.dumps({"name": "soft_audit", "steps": [{"op": "resize", "width": 140, "height": 120}, {"op": "audit", "assertPassed": False}, {"op": "resize", "width": 640, "height": 400}, {"op": "goals", "assertPassed": True}]}))
                self.assertTrue(json.loads(drive("cuj", str(soft_cuj)).stdout)["passed"])
                fail_diff_cuj = td / "fail_diff.json"
                fail_diff_cuj.write_text(json.dumps({"name": "fail_diff", "steps": [
                    {"op": "diff", "before": str(before_png), "after": str(after_png), "maxChanged": 0},
                    {"op": "diff", "before": str(before_png), "after": str(after_png), "minChanged": 999999},
                ]}))
                fail_diff_out = json.loads(drive("cuj", str(fail_diff_cuj), expect_rc=1).stdout)
                self.assertFalse(fail_diff_out["passed"])
                self.assertEqual(fail_diff_out["failed_steps"], 2)
                self.assertFalse(fail_diff_out["results"][0]["step_passed"])
                self.assertIn("maxChanged", fail_diff_out["results"][0]["assertion_error"])
                self.assertFalse(fail_diff_out["results"][1]["step_passed"])
                self.assertIn("minChanged", fail_diff_out["results"][1]["assertion_error"])

                # stdio MCP bridge (Content-Length + NDJSON) + full UIDriver tool catalog
                mcp_in = b"".join([
                    _frame_mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                    _frame_mcp({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "app.set_accent", "arguments": {"active": True}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "setTheme", "arguments": {"mode": "light"}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "setScale", "arguments": {"scale": 1.0}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "inspect", "arguments": {"tag": "stage_panel"}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "telemetry", "arguments": {}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "layoutAudit", "arguments": {}}}),
                    b"Content-Length: 2\r\n\r\n\xff\xfe",  # no UTF-8: an error, and the next message is read
                    _frame_mcp({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "undo", "arguments": {}}}),
                ])
                # This can hang on a Mac with so many open pipes that new ones hold 512 bytes: the server answers while it still
                # gets messages, and the time limit doesn't end a write that waits.
                mcp_cl = subprocess.run([drive_bin, "--sock", str(sock), "mcp"], input=mcp_in, capture_output=True, timeout=20, env=bg_env)
                self.assertEqual(mcp_cl.returncode, 0, mcp_cl.stderr)
                cl_msgs = _parse_framed_mcp(mcp_cl.stdout)
                self.assertEqual([m["id"] for m in cl_msgs], [1, 2, 3, 4, 5, 6, 7, 8, None, 9])
                self.assertEqual(cl_msgs.pop(8)["error"]["code"], -32700)
                expected_tools = {
                    "app.set_accent",
                    "inspect", "screenshot", "click", "drag", "textInput", "keyPress", "resize", "scroll",
                    "layoutAudit", "telemetry", "goals", "undo", "redo",
                    "setTheme", "setScale", "setSlider", "toggleSwitch",
                }
                self.assertTrue(expected_tools <= {t["name"] for t in cl_msgs[1]["result"]["tools"]})
                found = [m["result"].get("structuredContent") for m in cl_msgs]
                self.assertTrue(found[2]["active"] and found[3]["mode"] == "light" and found[4]["backing_scale"] == 1.0)
                self.assertEqual(found[5]["node"]["tag"], "stage_panel")
                self.assertTrue(found[6]["attached"])
                self.assertTrue(found[7]["passed"])
                self.assertTrue(found[8]["result"])
                for bad_conn in (("ping", "extra"), ("inspect", "--handle", "9223372036854775808"), ("drag", "0", "0", "10", "10", "999")):
                    drive(*bad_conn, expect_rc=2)

                # Mock driver: (a) response missing 'result' fails MCPBridge (-32603); (b) failing goals fails CUJ (passed=False, rc=1)
                for mname, reply, run_fn in (
                    ("mock_no_res.sock", b'{"jsonrpc":"2.0","id":1}\n', lambda ms: self.assertEqual(json.loads(subprocess.run([drive_bin, "--sock", str(ms), "mcp"], input='{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"x","arguments":{}}}\n', capture_output=True, text=True, timeout=15).stdout.strip())["error"]["code"], -32603)),
                    ("mock_fail_g.sock", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"isError": False, "content": [{"type": "text", "text": json.dumps({"attached": True, "report": {"all_passed": False, "failed_goals": 1, "pending_goals": 0}})}]}}).encode() + b"\n", lambda ms: self.assertFalse(json.loads(subprocess.run([drive_bin, "--sock", str(ms), "cuj", str(td / "fail_goals.json")], capture_output=True, text=True, timeout=15).stdout)["passed"])),
                ):
                    if mname == "mock_fail_g.sock":
                        (td / "fail_goals.json").write_text(json.dumps({"name": "fg", "steps": [{"op": "goals", "assertPassed": True}]}))
                    msock = td / mname
                    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    srv.bind(str(msock)); srv.listen(1); srv.settimeout(5.0)
                    def _serve(s=srv, rep=reply):
                        try:
                            conn, _ = s.accept()
                            with conn:
                                conn.recv(4096); conn.sendall(rep)
                        finally:
                            s.close()
                    th = threading.Thread(target=_serve, daemon=True); th.start()
                    try:
                        run_fn(msock)
                    finally:
                        th.join(timeout=5)

                # Clean quit
                self.assertTrue(json.loads(drive("quit").stdout)["quitting"])
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, f"app exit={proc.returncode}\n{out}\n{err}")
                self.assertFalse(sock.exists())
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try: proc.wait(timeout=5)
                    except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=5)

            # Managed `btrc-drive run --cuj <script.json> <appBin>` launch, stale --sock rejection & clean teardown
            stale_sock = td / "stale.sock"
            stale_sock.write_text("stale")
            too_long = subprocess.run([drive_bin, "--sock", "/tmp/" + "s" * 200, "run", self.app], capture_output=True, text=True, timeout=15, env=bg_env)
            self.assertNotEqual(too_long.returncode, 0)
            self.assertIn("a Unix socket has at most 103 bytes, and this one has 205: /tmp/sss", too_long.stdout + too_long.stderr)
            stale_res = subprocess.run([drive_bin, "--sock", str(stale_sock), "run", self.app], capture_output=True, text=True, timeout=15, env=bg_env)
            self.assertEqual(stale_res.returncode, 1)
            self.assertIn("already exists", stale_res.stderr)
            run_cuj = td / "managed_run.json"
            run_cuj.write_text(json.dumps({"name": "managed", "steps": [{"op": "ping"}, {"op": "audit"}]}))
            run_out = subprocess.run([drive_bin, "--timeout", "5000", "run", "--cuj", str(run_cuj), self.app], capture_output=True, text=True, timeout=25, env=bg_env)
            self.assertEqual(run_out.returncode, 0, f"run failed:\nstdout={run_out.stdout}\nstderr={run_out.stderr}")
            run_json = json.loads(run_out.stdout)
            self.assertTrue(run_json["passed"] and run_json["steps"] == 2)

        self.assertFalse((BTRC_DRIVE_PKG / "build").exists(), "tools/btrc-drive left build/ behind")
        self.assertFalse((ROOT / "stdlib" / "Testing" / "UI" / "build").exists(), "stdlib/Testing/UI left build/ behind")


if __name__ == "__main__":
    unittest.main()
