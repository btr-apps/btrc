"""Input that nobody takes, runs that do nothing, and apps with faults: each check is shown failing on them.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_testing_checks.py
"""

from __future__ import annotations

import unittest

from test_testing_tools import UI, WINDOW, Programs

NODES = WINDOW + """import Library.Core.Data.JSON;
import Library.Testing.UI.UiDriver;
import Library.UI.Geometry;
import Library.UI.Inspection;

u64 node(UiSession session, u64 parent, ControlKind kind, string tag, f64 width, f64 height) {
	u64 made = session.host.createNode(kind, tag);
	session.tree.setPreferredSize(made, width, height);
	session.host.appendChild(parent, made);
	return made;
}

/// Runs `work` with a session of its own, whose window is `root`.
void opened(Function<void(UiSession, u64)> work) {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		work(session, window(session, 640.0, 400.0));
	} finally {
		session.close();
	}
}
"""


class Input(Programs):
    maxDiff = None

    @unittest.expectedFailure  # a release always counts as taken, and input without a target goes to the window
    def test_the_driver_says_when_nothing_took_the_input(self):
        self.assertEqual(self.lines(NODES + """import Library.System.Path;
import Library.Testing.TestRunner;

void ask(UiDriver driver, string method, Map<string, JSONValue> params) {
	JSONValue request = JSONValue.Object({"method": JSONValue.Text(method), "params": JSONValue.Object(params)});
	Map<string, JSONValue> answer = JSON.asObject(JSON.parse(driver.handleJsonRpc(JSON.stringify(request)))) || Map<string, JSONValue>();
	Map<string, JSONValue> error = JSON.asObject(answer["error"]) || Map<string, JSONValue>();
	Map<string, JSONValue> result = JSON.asObject(answer["result"]) || Map<string, JSONValue>();
	Console.print(JSON.asString(error["message"]) || f"{method} {JSON.asBool(result["dispatched"]) == true}");
}

void main() {
	TestDir folder = TestDir.create();
	try {
		string socket = Path.join(folder.root, "s.sock");
		opened((UiSession session, u64 root) => {
			session.tree.setText(node(session, root, ControlKind.Label, "label", 80.0, 20.0), "Hello");
			button(session, root, "plain");
			session.sync();
			UiDriver driver = UiDriver.bind(socket, session);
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
				u64 first = node(session, root, ControlKind.TextField, "first", 80.0, 24.0);
				session.sync();
				ask(driver, "textInput", {"text": JSONValue.Text("one field")});
				u64 second = node(session, root, ControlKind.TextField, "second", 80.0, 24.0);
				session.sync();
				ask(driver, "textInput", {"text": JSONValue.Text("which one?")});
				session.host.setFocus(second);
				ask(driver, "textInput", {"text": JSONValue.Text("the one with the focus")});
				Console.print(f"{session.tree.textOf(root)}|{session.tree.textOf(first)}|{session.tree.textOf(second)}");
				Console.print(session.dispatchEvent(UiSyntheticEvent.Blur(first)));
				Console.print(session.dispatchEvent(UiSyntheticEvent.Blur(second)));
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
           "|one field|the one with the focus", "false", "true"])

    @unittest.expectedFailure  # the press clicks, wherever it is released, and no key does
    def test_a_click_ends_where_it_began(self):
        self.assertEqual(self.lines(NODES + """
void press(UiSession session, Vector<u64> path) {
	Vector<string> taken = Vector<string>();
	for (i64 i = 0; i < path.length; i += 1) {
		UiInspectNode? seen = session.inspectNode(path[i]);
		if (seen == null) {
			return;
		}
		f64 x = seen.frame.x + 3.0;
		f64 y = seen.frame.y + 3.0;
		if (i == 0) {
			taken.push(f"{session.dispatchEvent(UiSyntheticEvent.PointerDown(x, y, 1000000000))}");
		}
		taken.push(f"{session.dispatchEvent(UiSyntheticEvent.PointerMove(x, y, 1000000001 + i))}");
		if (i == path.length - 1) {
			Console.print("released");
			taken.push(f"{session.dispatchEvent(UiSyntheticEvent.PointerUp(x, y, 2000000000))}");
		}
	}
	Console.print(string.join(taken, " "));
}

void main() {
	opened((UiSession session, u64 root) => {
		ControlHost host = session.host;
		u64 play = button(session, root, "play");
		u64 plain = button(session, root, "plain");
		u64 loop = node(session, root, ControlKind.Switch, "loop", 60.0, 24.0);
		u64 card = node(session, root, ControlKind.Surface, "card", 200.0, 100.0);
		u64 grid = node(session, card, ControlKind.Grid, "grid", 200.0, 100.0);
		u64 title = node(session, grid, ControlKind.Label, "title", 80.0, 20.0);
		u64 cover = node(session, grid, ControlKind.Image, "cover", 80.0, 40.0);
		host.onClick(play, (u64 clicked) => { Console.print("play"); });
		host.onToggled(loop, (u64 clicked, bool on) => { Console.print(f"loop {on}"); });
		host.onClick(card, (u64 clicked) => { Console.print("card"); });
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
			Console.print(session.dispatchEvent(UiSyntheticEvent.KeyPress(chord)));
		}
		host.setFocus(loop);
		Console.print(session.dispatchEvent(UiSyntheticEvent.KeyPress("Space")));
		host.setFocus(plain);
		Console.print(session.dispatchEvent(UiSyntheticEvent.KeyPress("Space")));
		host.setFocus(null);
		Console.print(session.dispatchEvent(UiSyntheticEvent.KeyPress("Space")));
	});
}
""", UI), ["released", "play", "true true true", "released", "true true true false", "released", "play",
           "true true true true true", "released", "card", "true true true true", "released", "false false false",
           "released", "loop true", "true true true", "keys", "play", "true", "play", "true", "play", "true", "false",
           "loop false", "true", "false", "false"])

    @unittest.expectedFailure  # each drag and resize counts as something done
    def test_the_monkey_fails_when_the_app_took_nothing(self):
        self.assertEqual(self.lines(NODES + """
void main() {
	i64 passed = 0;
	for (u64 seed = 0; seed < 20; seed += 1) {
		opened((UiSession session, u64 root) => {
			session.sync();
			passed += UiMonkey.runSeededMonkey(session, seed, 10, UiTelemetry(120.0)).passed ? 1 : 0;
		});
	}
	Console.print(passed);
	opened((UiSession session, u64 root) => {
		node(session, root, ControlKind.Switch, "loop", 600.0, 380.0);
		session.sync();
		Vector<i64> lengths = [0, 40];
		for steps in lengths {
			MonkeyRunReport ran = UiMonkey.runSeededMonkey(session, 3, steps, UiTelemetry(120.0));
			Console.print(f"{ran.passed} {ran.dispatchedCount > 0} {ran.violations.isEmpty ? "" : ran.violations[0].message}");
		}
	});
}
""", UI), ["0", "false false the app took the input of 0 of 0 steps", "true true "])


if __name__ == "__main__":
    unittest.main()
