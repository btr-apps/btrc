"""Input that nobody takes, runs that do nothing, and apps with faults: each check is shown failing on them.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_testing_checks.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from test_testing_journeys import Player
from test_testing_tools import UI, WINDOW, Programs

NODES = WINDOW + """import Library.Core.Data.JSON;
import Library.Geometry.{Point, Rect};
import Library.Testing.UI.UIDriver;
import Library.UI.Input.Pointer;
import Library.UI.Inspection;
import Library.UI.Question;

Handle<View> node(UISession session, Handle<View> parent, ControlKind kind, string tag, f64 width, f64 height) {
	Handle<View> made = session.host.createNode(kind, tag);
	session.tree.setPreferredSize(made, width, height);
	session.host.appendChild(parent, made);
	return made;
}

/// Runs `work` with a session of its own, whose window is `root`.
void opened(Function<void(UISession, Handle<View>)> work) {
	UISession session = UISession.headless(640, 400, 120.0);
	try {
		work(session, window(session, 640.0, 400.0));
	} finally {
		session.close();
	}
}
"""


class Input(Programs):
    maxDiff = None

    def test_the_driver_says_when_nothing_took_the_input(self):
        self.assertEqual(self.lines(NODES + """import Library.System.Path;
import Library.Core.Collections.Handle;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.UI.View.View;

void ask(UIDriver driver, string method, Map<string, JSONValue> params) {
	JSONValue call = JSONValue.Object({"name": JSONValue.Text(method), "arguments": JSONValue.Object(params)});
	JSONValue request = JSONValue.Object({"id": JSONValue.Int(1), "method": JSONValue.Text("tools/call"), "params": call});
	string said = "{}";
	driver.answer(JSON.stringify(request), (reply) => { said = reply; });
	Map<string, JSONValue> answer = JSON.asObject(JSON.parse(said)) || Map<string, JSONValue>();
	Map<string, JSONValue> error = JSON.asObject(answer["error"]) || Map<string, JSONValue>();
	Map<string, JSONValue> told = JSON.asObject(answer["result"]) || Map<string, JSONValue>();
	Map<string, JSONValue> result = JSON.asObject(told["structuredContent"]) || Map<string, JSONValue>();
	Console.print(JSON.asString(error["message"]) || f"{method} {JSON.asBool(result["dispatched"]) == true}");
	if (result.has("reason")) {
		Console.print(JSON.asString(result["reason"]) || "no text");
	}
}

void main() {
	TestDir folder = TestDir.create();
	try {
		string socket = Path.join(folder.root, "s.sock");
		opened((UISession session, Handle<View> root) => {
			session.tree.setText(node(session, root, ControlKind.Label, "label", 80.0, 20.0), "Hello");
			button(session, root, "plain");
			session.sync();
			UIDriver driver = UIDriver.bind(socket, session);
			try {
				JSONValue out = JSONValue.Int(-50);
				JSONValue x = JSONValue.Int(600);
				JSONValue y = JSONValue.Int(390);
				ask(driver, "drag", {"x0": x, "y0": y, "x1": x, "y1": JSONValue.Int(300)});
				ask(driver, "drag", {"x0": out, "y0": out, "x1": out, "y1": x});
				ask(driver, "pointerUp", {"x": x, "y": y});
				ask(driver, "pointerMove", {"x": x, "y": y});
				ask(driver, "click", {"x": x, "y": y});
				ask(driver, "click", {"tag": JSONValue.Text("plain")});
				ask(driver, "click", {"tag": JSONValue.Text("label")});
				ask(driver, "toggleSwitch", {"tag": JSONValue.Text("label")});
				ask(driver, "toggleSwitch", {"tag": JSONValue.Text("label"), "checked": JSONValue.Bool(false)});
				ask(driver, "textInput", {"tag": JSONValue.Text("label"), "text": JSONValue.Text("hi")});
				ask(driver, "setSlider", {"tag": JSONValue.Text("label"), "value": y});
				ask(driver, "textInput", {"text": JSONValue.Text("hi")});
				ask(driver, "setSlider", {"value": y});
				ask(driver, "toggleSwitch", Map<string, JSONValue>());
				ask(driver, "scroll", {"deltaY": y});
				Handle<View> first = node(session, root, ControlKind.TextField, "first", 80.0, 24.0);
				session.sync();
				ask(driver, "textInput", {"text": JSONValue.Text("one field")});
				Handle<View> second = node(session, root, ControlKind.TextField, "second", 80.0, 24.0);
				session.sync();
				ask(driver, "textInput", {"text": JSONValue.Text("which one?")});
				session.host.setFocus(second);
				ask(driver, "textInput", {"text": JSONValue.Text("the one with the focus")});
				Console.print(f"{session.tree.textOf(root)}|{session.tree.textOf(first)}|{session.tree.textOf(second)}");
				Console.print(session.dispatchEvent(UISyntheticEvent.Blur(first)));
				Console.print(session.dispatchEvent(UISyntheticEvent.Blur(second)));
				Handle<View> slider = node(session, root, ControlKind.Slider, "slider", 200.0, 30.0);
				session.sync();
				Rect at = Expect.notNull(session.inspectNode(slider)).frame;
				Map<string, JSONValue> along = {"x0": JSONValue.Number(at.x + 20.0), "y0": JSONValue.Number(at.y + 15.0), "x1": JSONValue.Number(at.x + 120.0), "y1": JSONValue.Number(at.y + 15.0)};
				ask(driver, "drag", along);
				session.host.onSliderChanged(slider, (moved, _value, _phase) => { session.host.destroySubtree(moved); });
				ask(driver, "drag", along);
				Handle<View> play = button(session, root, "play");
				session.host.onClick(play, (Handle<View> clicked) => { Console.print("play"); });
				session.sync();
				Rect from = Expect.notNull(session.inspectNode(play)).frame;
				ask(driver, "drag", {"x0": JSONValue.Number(from.x + 3.0), "y0": JSONValue.Number(from.y + 3.0), "x1": x, "y1": y});
			} finally {
				driver.close();
			}
		});
	} finally {
		folder.close();
	}
}
""", UI), ["drag false", "drag false", "pointerUp false", "pointerMove false", "click false", "click false", "click false",
           "toggleSwitch false", "toggleSwitch false", "textInput false", "setSlider false",
           "the app shows no TextField or SearchField", "the app shows no Slider", "the app shows no Switch",
           "the app shows no Viewport", "textInput true",
           "the app shows 2 nodes that this could be for: name one with 'tag' or 'handle'", "textInput true",
           "|one field|the one with the focus", "false", "true", "drag true", "drag false",
           "the target went away before the release: it was removed, disabled or hidden", "drag false",
           "the release was over something else than the press"])

    def test_a_click_ends_where_it_began(self):
        self.assertEqual(self.lines(NODES + """
void press(UISession session, Vector<Handle<View>> path) {
	Vector<string> taken = Vector<string>();
	for (i64 i = 0; i < path.length; i += 1) {
		UIInspectNode? seen = session.inspectNode(path[i]);
		if (seen == null) {
			return;
		}
		f64 x = seen.frame.x + 3.0;
		f64 y = seen.frame.y + 3.0;
		if (i == 0) {
			taken.push(f"{session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(x, y), 1000000000)))}");
		}
		taken.push(f"{session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(x, y), 1000000001 + i)))}");
		if (i == path.length - 1) {
			Console.print("released");
			taken.push(f"{session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(x, y), 2000000000)))}");
		}
	}
	Console.print(string.join(taken, " "));
}

void main() {
	opened((UISession session, Handle<View> root) => {
		ControlHost host = session.host;
		Handle<View> play = button(session, root, "play");
		Handle<View> plain = button(session, root, "plain");
		Handle<View> loop = node(session, root, ControlKind.Switch, "loop", 60.0, 24.0);
		Handle<View> card = node(session, root, ControlKind.Surface, "card", 200.0, 100.0);
		Handle<View> grid = node(session, card, ControlKind.Grid, "grid", 200.0, 100.0);
		Handle<View> title = node(session, grid, ControlKind.Label, "title", 80.0, 20.0);
		Handle<View> cover = node(session, grid, ControlKind.Image, "cover", 80.0, 40.0);
		host.onClick(play, (Handle<View> clicked) => { Console.print("play"); });
		host.onToggled(loop, (Handle<View> clicked, bool on) => { Console.print(f"loop {on}"); });
		host.onClick(card, (Handle<View> clicked) => { Console.print("card"); });
		session.sync();
		press(session, [play]);
		press(session, [play, cover]);
		press(session, [play, cover, play]);
		press(session, [title, cover]);
		press(session, [plain]);
		press(session, [loop]);
		Console.print("keys");
		for chord in ["Space", "Return", "Enter", "Shift+Space"] {
			host.setFocus(play);
			Console.print(session.dispatchEvent(UISyntheticEvent.KeyPress(chord)));
		}
		host.setFocus(loop);
		Console.print(session.dispatchEvent(UISyntheticEvent.KeyPress("Space")));
		host.setFocus(plain);
		Console.print(session.dispatchEvent(UISyntheticEvent.KeyPress("Space")));
		host.setFocus(Handle());
		Console.print(session.dispatchEvent(UISyntheticEvent.KeyPress("Space")));
	});
}
""", UI), ["released", "play", "true true true", "released", "true true true false", "released", "play",
           "true true true true true", "released", "card", "true true true true", "released", "false false false",
           "released", "loop true", "true true true", "keys", "play", "true", "play", "true", "play", "true", "false",
           "loop false", "true", "false", "false"])

    def test_a_press_ends_with_its_node(self):
        self.assertEqual(self.lines(NODES + """
/// Presses a button, lets `between` happen, and shows whether the app takes a move and the release that follow.
void during(string what, Function<void(UISession, Handle<View>)> between) {
	opened((UISession session, Handle<View> root) => {
		Handle<View> cell = node(session, root, ControlKind.Grid, "cell", 640.0, 400.0);
		Handle<View> play = node(session, cell, ControlKind.Button, "play", 200.0, 100.0);
		session.tree.setGridPlacement(play, 0, 0);
		session.host.onClick(play, (Handle<View> clicked) => { Console.print("click"); });
		session.sync();
		bool down = session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(20.0, 20.0), 1000)));
		between(session, play);
		session.sync();
		bool moved = session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(21.0, 20.0), 2000)));
		bool up = session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(20.0, 20.0), 3000)));
		Console.print(f"{what}: {down} {moved} {up} {session.host.capturedHandle.isNone}");
	});
}

void main() {
	during("nothing", (UISession session, Handle<View> play) => {});
	during("removed", (UISession session, Handle<View> play) => { session.host.destroySubtree(play); });
	during("disabled", (UISession session, Handle<View> play) => { session.tree.setEnabled(play, false); });
	during("hidden", (UISession session, Handle<View> play) => { session.tree.setVisible(play, false); });
	during("disabled for a while", (UISession session, Handle<View> play) => {
		session.tree.setEnabled(play, false);
		session.sync();
		session.tree.setEnabled(play, true);
	});
	during("covered", (UISession session, Handle<View> play) => {
		Handle<View> cover = node(session, session.tree.parentOf(play), ControlKind.Popover, "cover", 640.0, 400.0);
		session.tree.setGridPlacement(cover, 0, 0);
		session.tree.setZIndex(cover, 9);
		session.sync();
		Console.print(session.host.hitTest(20.0, 20.0) == cover);
	});
	opened((UISession session, Handle<View> root) => { // a click that removes its own node, also as the first of two
		Handle<View> close = button(session, root, "close");
		session.host.onClick(close, (Handle<View> clicked) => { Console.print("closed"); session.host.destroySubtree(clicked); });
		session.host.onDoubleClick(close, (Handle<View> clicked) => { Console.print("twice"); });
		session.sync();
		for (i64 time = 1000; time < 3000; time += 1000) {
			bool down = session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(5.0, 5.0), time)));
			Console.print(f"{down} {session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(5.0, 5.0), time + 1)))}");
		}
	});
}
""", UI), ["click", "nothing: true true true true", "removed: true false false true", "disabled: true false false true",
           "hidden: true false false true", "disabled for a while: true false false true", "true",
           "covered: true true false true", "closed", "true true", "false false"])

    def test_a_shortcut_on_space_or_return(self):
        self.assertEqual(self.lines(NODES + """import Library.Commands.Commands;
import Library.Core.Collections.Handle;
import Library.UI.View.View;

void main() {
	opened((UISession session, Handle<View> root) => {
		Handle<View> mute = button(session, root, "mute");
		Handle<View> name = node(session, root, ControlKind.TextField, "name", 200.0, 28.0);
		session.host.onClick(mute, (Handle<View> clicked) => { Console.print("mute"); });
		session.commands.action("play", "Plays or pauses", () => { Console.print("play"); });
		session.sync();
		Vector<string> chords = ["Space", "Return", "p", "Shift+P", "Ctrl+P"];
		for chord in chords {
			session.keymap.bind(chord, "play");
			Vector<Handle<View>> places = [Handle(), mute, name];
			for place in places {
				session.host.setFocus(place);
				Console.print(f"{chord} {session.dispatchEvent(UISyntheticEvent.KeyPress(chord))}");
			}
		}
	});
}
""", UI), [line for chord, typed in (("Space", True), ("Return", False), ("p", True), ("Shift+P", True), ("Ctrl+P", False))
           for line in ("play", f"{chord} true") * 2 + ((f"{chord} false",) if typed else ("play", f"{chord} true"))])

    def test_the_monkey_fails_when_the_app_took_nothing(self):
        self.assertEqual(self.lines(NODES + """
void main() {
	i64 passed = 0;
	for (u64 seed = 0; seed < 20; seed += 1) {
		opened((UISession session, Handle<View> root) => {
			session.sync();
			passed += UIMonkey.runSeededMonkey(session, seed, 10, UITelemetry(120.0)).passed ? 1 : 0;
		});
	}
	Console.print(passed);
	opened((UISession session, Handle<View> root) => {
		node(session, root, ControlKind.Switch, "loop", 600.0, 380.0);
		session.sync();
		Vector<i64> lengths = [0, 40];
		for steps in lengths {
			MonkeyRunReport ran = UIMonkey.runSeededMonkey(session, 3, steps, UITelemetry(120.0));
			Console.print(f"{ran.passed} {ran.dispatchedCount > 0} {ran.violations.isEmpty ? "" : ran.violations[0].message}");
		}
	});
}
""", UI), ["0", "false false the app took the input of 0 of 0 steps", "true true "])


class Runs(Programs):
    maxDiff = None

    def test_the_harness_holds_every_part_to_the_budget(self):
        self.assertEqual(self.lines(NODES + """import Library.Testing.Measure;
import Library.Core.Collections.Handle;
import Library.UI.View.View;

void busy() {
	i64 start = Measure.nanos() || 0;
	while ((Measure.nanos() || 0) - start < 360000000) {}
}

QASuite suite(QABudget budget, bool slow) {
	return QASuite("App", "here", () => {}, () => "here", budget).addEdge("here", "stay", "here", () => {
		if (slow) {
			busy();
		}
	});
}

void main() {
	QABudget budget = QABudget(10.0, null, 0, 0);
	Vector<string> cases = ["fast", "slow suite", "slow click"];
	for what in cases {
		opened((UISession session, Handle<View> root) => {
			Handle<View> play = node(session, root, ControlKind.Button, "play", 600.0, 380.0);
			session.tree.setTitle(play, "Play");
			session.host.onClick(play, (Handle<View> clicked) => {
				if (what == "slow click") {
					busy();
				}
			});
			session.sync();
			QASuite? steps = what == "slow click" ? null : suite(budget, what == "slow suite");
			AutoQAReport report = AutoQAHarness.runHeadlessSuite(session, 320.0, 240.0, 640.0, 400.0, 3, 5, 12, null, budget, steps);
			Console.print(f"{what}: {report.passed} {codes(report.violations)} {report.telemetryStats.sampleCount}");
			Console.print(JSON.stringify(report.toJSONValue()).contains("\\"watchdog_stalls\\": \\"not measured\\""));
		});
	}
}
""", UI), ["fast: true passes 15", "true", "slow suite: false frame_budget hitch_count 15", "true",
           "slow click: false frame_budget hitch_count 15", "true"])

    def test_a_run_that_did_nothing_fails(self):
        self.assertEqual(self.lines(NODES + """import Library.Commands.Commands;
import Library.Image.Color;
import Library.Testing.Goals;
import Library.Core.Collections.Handle;
import Library.UI.FrameBuffer;
import Library.UI.ThemeCatalog;
import Library.UI.View.View;

/// An app whose picture is one color, except for its last pixel when it isn't blank.
class Picture implements IUIDriverTarget {
	bool blank;
	public Picture(bool blank) { self.blank = blank; }
	public Vector<UIInspectNode> inspectTree() { return Vector<UIInspectNode>(); }
	public UIInspectNode? inspectNode(Handle<View> handle) { return null; }
	public Question? question { get => null; }
	public Handle<View> pressedNode { get => Handle(); }
	public bool dispatchEvent(UISyntheticEvent ev) { return false; }
	private Commands none = Commands();
	public Commands commands { get => self.none; }
	public void captureFrame(FrameBuffer into) {
		into.resize(64, 64);
		into.surface.fill(Color(200, 200, 200, 200));
		if (!self.blank) { into.surface.setColorAt(63, 63, Color(0, 200, 200, 200)); }
	}
	public i64 viewRebuildCount { get => 0; }
	public f64 displayRefreshHz { get => 120.0; }
	public f64 backingScale { get => 1.0; }
	public ThemeMode themeMode { get => ThemeMode.Dark; }
}

void show(QACoverageReport report) {
	Console.print(f"{report.passed} {codes(report.violations)} {report.executedSteps} {JSON.stringify(report.toJSONValue()).contains("\\"edge_coverage_pct\\": \\"not measured\\"")}");
}

void main() {
	QASuite alone = QASuite("App", "here", () => {}, () => "here");
	show(alone.verifyFullCoverage());
	show(alone.runMonkey(1, 50));
	alone.addEdge("here", "stay", "here", () => {});
	show(alone.runMonkey(1, 0));
	show(alone.runMonkey(1, 50));
	GoalReport none = GoalRegistry().evaluate(Map<string, f64>());
	Console.print(f"{none.allPassed} {none.progressPercent}");
	Vector<bool> each = [true, false];
	for blank in each {
		Console.print(codes(UIMonkey.benchmarkPlayback(Picture(blank), 1, UITelemetry(120.0)).violations).contains("empty_framebuffer"));
	}
}
""", UI), ["false nothing_to_cover 0 true", "false walk_did_nothing 0 true", "false walk_did_nothing 0 false",
           "true passes 50 false", "false 0", "true", "false"])

    def test_a_walk_can_be_repeated_from_its_trace(self):
        self.assertEqual(self.lines("""import Library.Testing.QASuite;

void main() {
	i64 at = 0;
	QASuite suite = QASuite("App", "a", () => { at = 0; }, () => at == 0 ? "a" : at == 1 ? "b" : "c")
		.addEdge("a", "go", "b", () => { at = 1; })
		.addEdge("b", "back", "a", () => { at = 0; })
		.addEdge("b", "end", "c", () => { at = 2; });
	QACoverageReport walked = suite.runMonkey(3, 12);
	string last = "nowhere";
	for action in walked.trace {
		if (action == "<reset>") {
			last = "a";
		} else if (action == "go" && last == "a") {
			last = "b";
		} else if (action == "back" && last == "b") {
			last = "a";
		} else if (action == "end" && last == "b") {
			last = "c";
		} else {
			Console.print(f"{action} doesn't start in {last}");
		}
	}
	Console.print(f"{walked.executedSteps} {last == (at == 0 ? "a" : at == 1 ? "b" : "c")} {walked.trace.contains("end")}");
}
""")[-1:], ["12 true true"])

    def test_a_stall_says_when_nobody_gave_its_address(self):
        self.assertEqual(self.lines("""import Library.Core.Data.JSON;
import Library.Testing.QATables;
import Library.Testing.UIWatchdog;

void main() {
	Vector<u64> addresses = [0, 4096];
	for address in addresses {
		UIWatchdog dog = UIWatchdog(20, 5);
		try {
			dog.beatAt(1, 0, QAPhase.Present, address);
			dog.beatAt(60000001, 1);
			string shown = JSON.stringify(dog.toJSONValue(), sortKeys = true);
			Console.print(f"{dog.stallCount > 0} {shown.contains("\\"address\\": 0")} {shown.contains("\\"address\\": \\"not measured\\"")}");
		} finally {
			dog.close();
		}
	}
}
"""), ["true false true", "true false false"])


AUDIT = NODES + """import Library.Testing.UI.LayoutAudit;
import Library.Core.Collections.Handle;
import Library.Geometry.Rect;
import Library.UI.ThemeCatalog;
import Library.UI.View.View;

string faults(LayoutAuditReport report) {
	return report.passed ? "passes" : string.join(report.violations.map<string>((v) => v.code), " ");
}

void audit(string what, Function<void(UISession, Handle<View>)> build) {
	opened((UISession session, Handle<View> root) => {
		build(session, root);
		session.sync();
		Console.print(f"{what}: {faults(LayoutAudit.audit(session))}");
	});
}
"""


class Audit(Programs):
    maxDiff = None

    def test_an_app_that_shows_nothing_fails(self):
        self.assertEqual(self.lines(AUDIT + """
void main() {
	Console.print(faults(LayoutAudit.auditNodes(Vector<UIInspectNode>(), 640.0, 400.0)));
	audit("only a window", (UISession session, Handle<View> root) => {});
	audit("a button", (UISession session, Handle<View> root) => { button(session, root, "play"); });
}
""", UI), ["nothing_to_audit", "only a window: nothing_to_audit", "a button: passes"])

    def test_every_control_needs_a_name(self):
        self.assertEqual(self.lines(AUDIT + """import Library.Commands.Commands;
import Library.Core.Reactive.State;
import Library.Core.Collections.Handle;
import Library.UI.View.UI;
import Library.UI.View.View;

void main() {
	Vector<ControlKind> kinds = [ControlKind.Slider, ControlKind.Switch, ControlKind.TextField, ControlKind.SearchField, ControlKind.Picker];
	for kind in kinds {
		Vector<string> names = ["none", "value", "title", "placeholder", "label"];
		for how in names {
			audit(f"{controlKindName(kind)} {how}", (UISession session, Handle<View> root) => {
				Handle<View> made = node(session, root, kind, "made", 200.0, 28.0);
				if (how == "value") {
					session.tree.setText(made, "44100");
				} else if (how == "title") {
					session.tree.setTitle(made, "Rate");
				} else if (how == "placeholder") {
					session.tree.setPlaceholder(made, "Rate");
				} else if (how == "label") {
					session.tree.setARIALabel(made, "Rate");
				}
			});
		}
	}
	opened((UISession session, Handle<View> root) => { // what the prefabs make has names
		State<string> query = State("");
		UI.searchField(query, "Find in the log").mount(session.host, root);
		UI.commandPalette(session.commands, State(true)).mount(session.host, root);
		Commands commands = session.commands;
		UI.form([
			UI.slider(commands.number("gain", "Gain", 0.5)), UI.toggle(commands.flag("mute", "Mute")),
			UI.picker(commands.choice("input", "Input", ["Line 1", "Line 2"])), UI.textField(commands.text("name", "Name", "Drums"))
		]).mount(session.host, root);
		session.sync();
		for found in LayoutAudit.audit(session).violations {
			if (found.code == "unnamed_control") {
				Console.print(found.message);
			}
		}
	});
}
""", UI), [f"{kind} {how}: {'passes' if how in names else 'unnamed_control'}" for kind, names in (
            ("Slider", ("title", "label")), ("Switch", ("title", "label")), ("TextField", ("title", "placeholder", "label")),
            ("SearchField", ("title", "placeholder", "label")), ("Picker", ("label",)))  # a picker's title is its value
            for how in ("none", "value", "title", "placeholder", "label")])

    def test_what_is_in_a_popover_does_not_overlap(self):
        self.assertEqual(self.lines(AUDIT + """import Library.Image.Color;

UIInspectNode shown(Handle<View> handle, Handle<View> parent, ControlKind kind, Rect frame) {
	return UIInspectNode(handle, parent, f"n{handle}", kind, controlRole(kind), "", "Hi", 0.0, false, true, true, false, frame, 0, 13.0, Color.white, Color(32, 32, 32));
}

void overlap(string what, Vector<UIInspectNode> inside) {
	Vector<UIInspectNode> all = [shown(Handle(1), Handle(), ControlKind.Window, Rect(0.0, 0.0, 640.0, 400.0)), shown(Handle(2), Handle(1), ControlKind.Label, Rect(10.0, 10.0, 200.0, 40.0)),
		shown(Handle(3), Handle(1), ControlKind.Popover, Rect(0.0, 0.0, 300.0, 200.0)), shown(Handle(4), Handle(1), ControlKind.Dialog, Rect(20.0, 20.0, 300.0, 200.0))];
	for each in inside {
		all.push(each);
	}
	Console.print(f"{what}: {faults(LayoutAudit.auditNodes(all, 640.0, 400.0))}");
}

void main() {
	Rect first = Rect(30.0, 30.0, 100.0, 30.0);
	Rect second = Rect(60.0, 40.0, 100.0, 30.0);
	overlap("in one popover", [shown(Handle(5), Handle(3), ControlKind.Label, first), shown(Handle(6), Handle(3), ControlKind.Label, second)]);
	overlap("in one dialog", [shown(Handle(5), Handle(4), ControlKind.Label, first), shown(Handle(6), Handle(4), ControlKind.Label, second)]);
	overlap("in two", [shown(Handle(5), Handle(3), ControlKind.Label, first), shown(Handle(6), Handle(4), ControlKind.Label, second)]);
}
""", UI), ["in one popover: sibling_overlap", "in one dialog: sibling_overlap", "in two: passes"])

    def test_text_that_a_control_cuts_off_fails(self):
        self.assertEqual(self.lines(AUDIT + """import Library.UI.Layout.TextMeasurer;
import Library.Core.Collections.Handle;
import Library.UI.Tree.NodeStorage;
import Library.UI.Layout.LayoutAlign;
import Library.UI.View.View;

void main() {
	Vector<f64> widths = [40.0, 4.0, 60.0];
	Vector<ControlKind> kinds = [ControlKind.Picker, ControlKind.SegmentedControl, ControlKind.Button];
	for kind in kinds {
		for more in widths {
			audit(f"{controlKindName(kind)} {more}", (UISession session, Handle<View> root) => {
				session.tree.setAlign(root, LayoutAlign.Start);
				string text = "Built-in microphone";
				f64 wide = drawnTextExtent(text, 13.0).width;
				Handle<View> made = node(session, root, kind, "made", more == 40.0 ? more : wide + more, 28.0);
				session.tree.setARIALabel(made, "Input");
				session.tree.setTitle(made, text);
			});
		}
	}
}
""", UI), [f"{kind} {width}" for kind in ("Picker", "SegmentedControl", "Button")
           for width in ("40: text_overflow", "4: text_overflow", "60: passes")])

    def test_unknown_colors_are_not_measured(self):
        self.assertEqual(self.lines(AUDIT + """import Library.Image.Color;

void main() {
	audit("clear text", (UISession session, Handle<View> root) => {
		Handle<View> label = node(session, root, ControlKind.Label, "label", 200.0, 24.0);
		session.tree.setText(label, "Hello");
		session.tree.setForeground(label, Color.hex(0x00000000));
	});
	UIInspectNode unknown = UIInspectNode(Handle(1), Handle(), "label", ControlKind.Label, "text", "", "Hello", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 24.0), 0);
	Console.print(faults(LayoutAudit.auditNodes([unknown], 640.0, 400.0)));
	Console.print(JSON.stringify(unknown.toJSON()).contains("\\"fgRgba\\": null"));
}
""", UI), ["clear text: low_contrast", "contrast_not_measured", "true"])

    @unittest.skipUnless(sys.platform == "darwin", "reads the labels of AppKit's controls")
    def test_voiceover_hears_the_names(self):
        self.assertEqual(self.lines(NODES + """import Library.UI.Backends.AppKitBackend;
import Library.Core.Collections.Handle;
import Library.UI.ThemeCatalog;
import Library.UI.View.UI;
import Library.UI.View.View;

void main() {
	AppKitBackend native = AppKitBackend(ThemeMode.Dark);
	try {
		UISession session = UISession.withBackend(native, 640.0, 400.0, 120.0);
		try {
			native.attachSession(session);
			Handle<View> root = window(session, 640.0, 400.0);
			Handle<View> gain = UI.slider(session.commands.number("gain", "Gain", 0.5)).size(120.0, 24.0).mount(session.host, root);
			Handle<View> loop = node(session, root, ControlKind.Switch, "loop", 60.0, 24.0);
			Handle<View> search = node(session, root, ControlKind.SearchField, "search", 200.0, 28.0);
			Handle<View> open = button(session, root, "open");
			session.tree.setTitle(loop, "Loop");
			session.tree.setARIALabel(search, "Search tracks");
			session.tree.setARIALabel(open, "Open a song");
			session.sync();
			Vector<Handle<View>> shown = [gain, loop, search, open];
			for each in shown {
				Console.print(native.shown.accessibilityLabelOf(each) || "nothing");
			}
			session.tree.setARIALabel(search, "");
			session.sync();
			Console.print(native.shown.accessibilityLabelOf(search) != "Search tracks");
		} finally {
			session.close();
		}
	} finally {
		native.close();
	}
}
""", UI), ["Gain", "Loop", "Search tracks", "Open a song", "true"])


class Drive(Player):
    maxDiff = None

    def test_the_exit_code_says_what_happened(self):
        self.assertEqual(self.tool.diagnostics + self.app.diagnostics, [])
        folder = Path(self.folder.name)
        socket, unread, empty = folder / "s.sock", folder / "unread.json", folder / "empty.json"
        unread.write_text("{")
        empty.write_text('{"steps": []}')

        def drive(*words: str, sock: Path = socket) -> subprocess.CompletedProcess[str]:
            return subprocess.run([self.tool.executable, "--sock", str(sock), *words], capture_output=True, text=True,
                                  timeout=20)

        done = [("ping",), ("click", "--tag", "play"), ("command", "player.view"), ("audit",), ("resize", "300", "200")]
        refused = [("click", "--tag", "stop"), ("click", "--tag", "nobody"), ("click", "290", "190"), ("undo",), ("redo",),
                   ("drag", "290", "190", "280", "180"), ("key", "Ctrl+J"), ("goals",), ("command", "nobody"),
                   ("events", '[{"type": "click", "tag": "play"}, {"type": "click", "tag": "stop"}]')]
        wrong = [("click",), ("nobody",), ("set-scale", "big"), ("events", "{"), ("command", "player.view", "{"),
                 ("cuj", str(unread)), ("cuj", str(empty)), ("cuj", str(folder / "nobody.json")), ("ping", "extra"),
                 ("diff", str(folder / "nobody.png"), str(folder / "nobody.png"))]
        app = subprocess.Popen([self.app.executable],
                               env={**os.environ, "BTRC_DRIVER_SOCK": str(socket), "BTRC_GUI_BACKGROUND": "1"})
        try:
            ends = time.monotonic() + 20
            while not socket.exists() and time.monotonic() < ends:
                time.sleep(0.02)
            for code, commands in ((0, done), (1, refused), (2, wrong)):
                for words in commands:
                    with self.subTest(words):
                        ran = drive(*words)
                        self.assertEqual(ran.returncode, code, ran.stdout + ran.stderr)
            self.assertEqual(drive("resize", "40", "20").returncode, 0)
            self.assertEqual(drive("audit").returncode, 1)
            self.assertEqual(drive("quit").returncode, 0)
        finally:
            app.kill()
            app.wait()
        self.assertEqual(drive("ping", sock=folder / "nobody.sock").returncode, 1)
        self.assertIn("Exit codes:", drive("--help").stdout)

    def test_invalid_inputs_fail_before_the_driver_writes_a_picture(self):
        self.assertEqual(self.tool.diagnostics, [])
        folder = Path(self.folder.name)
        missing, bad, output = folder / "missing.png", folder / "bad.png", folder / "out.png"
        bad.write_bytes(b"wrong format")
        for command, detail in ((["crop2x", missing, "0", "0", "1", "1", output], str(missing)),
                                (["filmstrip", output, bad], "PNG")):
            with self.subTest(command=command[0]):
                ran = subprocess.run([self.tool.executable, *command], text=True, capture_output=True, timeout=15)
                self.assertEqual((ran.returncode, ran.stdout), (2, ""), ran.stderr)
                self.assertIn(detail, ran.stderr)
                self.assertFalse(output.exists())

    def test_a_difference_needs_a_limit(self):
        script, shot = Path(self.folder.name) / "diff.json", str(Path(self.folder.name) / "shot.png")
        for limit in ({}, {"minChanged": 0}):
            script.write_text(json.dumps([{"op": "screenshot", "path": shot}, {"op": "diff", "before": shot, "after": shot, **limit}]))
            ran = subprocess.run([self.tool.executable, "run", "--cuj", str(script), self.app.executable],
                                 capture_output=True, text=True, timeout=60, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
            self.assertEqual((ran.returncode, ran.stdout), (2, ""), ran.stderr)
            self.assertIn("step 1", ran.stderr)
            self.assertFalse(Path(shot).exists())  # no step ran
        self.assertEqual(self.lines("""import Library.Image.Image;
import Library.Testing.UI.ImageDiff;

void main() {
	Image image = Image.allocate(8, 8);
	try {
		ImageDiff.assertVisualChange(image, image, 0.0);
	} catch (InvalidArgumentError wrong) {
		Console.print("it can't fail");
	}
}
""", (*UI, "Library.Image")), ["it can't fail"])


class Overlay(Programs):
    def test_the_overlay_shows_what_was_measured(self):
        self.assertEqual(self.lines(NODES + """import Library.Image.Color;
import Library.Core.Reactive.State;
import Library.Testing.UI.TelemetryView;
import Library.Testing.UITelemetry;
import Library.Core.Collections.Handle;
import Library.UI.ThemeCatalog;
import Library.UI.View.View;

void main() {
	opened((UISession session, Handle<View> root) => {
		State<TelemetryStats?> stats = State<TelemetryStats?>(null);
		telemetryView(stats.value).mount(session.host, root);
		Color good = themeColor(ThemeMode.Dark, Ink.Success);
		Vector<i64> times = [-1, 0, 1000000];
		for nanos in times {
			UITelemetry telemetry = UITelemetry(120.0);
			if (nanos >= 0) {
				telemetry.recordFrame(0, 0, nanos, 0, 0, 0, 0);
			}
			stats.value = telemetry.summarize();
			session.sync();
			Handle<View> hitches = session.tree.findByTag("telemetry.hitches");
			Console.print(f"{session.tree.textOf(session.tree.findByTag("telemetry.mean"))}, {session.tree.textOf(session.tree.findByTag("telemetry.slowest"))}, "
				+ f"{session.tree.textOf(hitches)} {session.tree.foregroundOf(hitches) == good}");
		}
	});
}
""", UI), ["Mean --, P99 -- / 8.3ms, Hitches -- false", "Mean --, P99 -- / 8.3ms, Hitches -- false",
           "Mean 1.0ms / 120.0Hz, P99 1.0ms / 8.3ms, Hitches 0 true"])


if __name__ == "__main__":
    unittest.main()
