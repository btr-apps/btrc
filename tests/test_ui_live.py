"""What a person sees and does in a window goes on when live reload brings newer code.

On Linux the second test needs the shell of test_gtk, which has weston and GTK.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_ui_live
"""

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_gtk
from manifests import manifest
from native_macos import live_session
from tool_commands import LiveRun

ROOT = Path(__file__).resolve().parents[1]
MODEL = """import Library.Core.Reactive.{State, StateList};

public class Model {
	public const State<string> name = State("");
	public const State<bool> isLoud = State(false);
	public const StateList<string> songs;

	public Model() {
		Vector<string> names = [];
		for (i64 i = 0; i < 1000; i += 1) { names.push(f"Song {i}"); }
		self.songs = StateList<string>(names);
	}
}
"""

SCREEN = """import Library.UI.Items.ItemLayout;
import Library.UI.View.{UI, View};
import Live.Model;

View lines() {
	Vector<View> lines = [];
	for (i64 i = 0; i < 40; i += 1) { lines.push(UI.label(f"line {i}")); }
	return UI.scroll(UI.column(lines)).id("text");
}

public View screen(Model model) {
	return UI.column([
		UI.label("first").id("title"),
		UI.textField(model.name).id("name"),
		UI.toggle(model.isLoud).id("loud"),
		lines(),
		UI.items<string>(model.songs, (song) => UI.label(song.value), ItemLayout.Rows(20.0)).id("songs"),
	]);
}
"""

MAIN = """import Library.Core.Collections.Handle;
import Library.Core.Time.Clock;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Tree.{Session, ViewTree};
import Library.UI.View.{UI, View};
import Live.{Model, Screen};

/// What a person sees in the window, and what has the focus.
string seen(UISession session) {
	ViewTree tree = session.tree;
	UIInspectNode? list = session.inspectNode(tree.findByTag("songs"));
	f64 top = list == null ? 0.0 : list.frame.y;
	string title = "";
	string song = "none";
	f64 highest = Math.inf();
	for node in session.inspectTree() {
		if (node.kind != ControlKind.Label || !node.visible) { continue; }
		if (!node.text.startsWith("Song")) {
			title = title.isEmpty ? node.text : title;
		} else if (node.frame.bottom > top && node.frame.y < highest) {
			highest = node.frame.y;
			song = node.text;
		}
	}
	Handle<View> focused = session.host.focusedHandle;
	f64 text = tree.viewportScrollYOf(tree.findByTag("text"));
	f64 songs = tree.viewportScrollYOf(tree.findByTag("songs"));
	return f"{title}, focus {focused.isNone ? "none" : tree.tagOf(focused)}, name {tree.textOf(tree.findByTag("name"))}, loud {tree.isChecked(tree.findByTag("loud"))}, text at {text}, songs at {songs} from {song}";
}

void main() {
	Model model = Model();
	UISession session = UISession.headless(400, 600, 60.0);
	try {
		UI.window("Live", 400.0, 600.0).body(screen(model)).mount(session.host);
		session.frame(0.016, () => {});
		Handle<View> field = session.tree.findByTag("name");
		session.host.setFocus(field);
		session.host.dispatchSetText(field, "Wal");
		session.host.dispatchToggle(session.tree.findByTag("loud"));
		session.host.setFocus(field);
		session.dispatchEvent(UISyntheticEvent.Scroll(session.tree.findByTag("text"), 0.0, 120.0));
		session.dispatchEvent(UISyntheticEvent.Scroll(session.tree.findByTag("songs"), 0.0, 400.0));
		session.frame(0.016, () => {});
		string before = "";
		while (session.tree.textOf(session.tree.findByTag("title")) != "last") {
			string now = seen(session);
			if (now != before) { Console.print(now); }
			before = now;
			session.frame(0.016, () => {});
			Clock.sleepMillis(5);
		}
		session.host.dispatchSetText(session.tree.findByTag("name"), "Waltz");
		Console.print(f"{seen(session)}, the app has {model.name.value}");
	} finally {
		session.close();
	}
}
"""

PAGE = """import Library.UI.View.{UI, View};

/// Says what the window called `name` shows, when it shows it.
string shown(string name, string text) {
	Console.print(f"{name} shows {text}");
	return text;
}

public View page(string name) {
	return UI.column([UI.label(shown(name, "one"))]);
}
"""

# An app with two windows, which keeps no variable for either. It opens the second one by itself.
TWO = """import Library.Core.Concurrency.MainQueue;
import Library.UI.View.UI;
import Live.Page;

void main() {
	MainQueue<i64>? steps = null;
	UI.run((commands) => {
		MainQueue<i64> values = MainQueue<i64>((_step) => { commands.execute("window.new"); });
		steps = values;
		values.sender.send(1);
		return [UI.window("First", 320.0, 120.0).body(page("first"))];
	}, newWindow = (_commands) => UI.window("Second", 320.0, 120.0).body(page("second")));
}
"""


class LiveWindow(unittest.TestCase):
    def package(self, **texts: str) -> Path:
        directory = tempfile.TemporaryDirectory(prefix="btrc-ui-live-")
        self.addCleanup(directory.cleanup)
        package = Path(directory.name) / "Live"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Live", "Library.Core", "Library.UI"))
        for name, text in texts.items():
            (package / f"{name}.btrc").write_text(text)
        return package

    def test_an_edit_shows_in_the_window_that_is_open(self):
        """The app's state, the focus, a text that is being typed, and how far each view is scrolled stay."""
        package = self.package(Model=MODEL, Screen=SCREEN, Main=MAIN)
        stays = "focus name, name Wal, loud true, text at 120, songs at 400 from Song 20"
        run, printed, done = LiveRun(self, package, ROOT / "spec"), [f"first, {stays}"], ["start"]
        run.until(lambda: run.events())
        # Another text, a view more before the others, one less, and then the end.
        for old, new, said in (('UI.label("first")', 'UI.label("second")', "second"),
                               ("UI.column([\n", 'UI.column([\n\t\tUI.label("more"),\n', "more"),
                               ('\t\tUI.label("more"),\n', "", "second"), ('"second"', '"last"', "last")):
            run.until(lambda: run.output.read_text().splitlines() == printed)
            path = package / "Screen.btrc"
            path.write_text(path.read_text().replace(old, new))
            done.append("patch")
            run.until_events(*done)
            printed.append(f"{said}, {stays}")
        printed[-1] = printed[-1].replace("name Wal", "name Waltz") + ", the app has Waltz"
        self.assertEqual(run.ended(), (0, "".join(f"{line}\n" for line in printed), ""))

    @(live_session if sys.platform == "darwin" else unittest.skipUnless(sys.platform.startswith("linux"), "needs a window of macOS or GTK"))
    def test_a_second_window_that_the_app_opens_itself(self):
        """Both windows show the newer code, though the app has no variable for either."""
        package = self.package(Page=PAGE, Main=TWO)
        display = test_gtk.GtkTests().display() if sys.platform.startswith("linux") else contextlib.nullcontext({})
        with display as environment, mock.patch.dict(os.environ, {**environment, "BTRC_GUI_BACKGROUND": "1"}):
            run, printed = LiveRun(self, package, ROOT / "spec"), []
            for before, text in ((None, "one"), ("one", "two"), ("two", "three")):
                if before:
                    path = package / "Page.btrc"
                    path.write_text(path.read_text().replace(f'"{before}"', f'"{text}"'))
                printed += [f"first shows {text}", f"second shows {text}"]
                run.until(lambda: len(run.output.read_text().splitlines()) >= len(printed))
                self.assertEqual(sorted(run.output.read_text().splitlines()), sorted(printed))
            self.assertEqual(run.names(), ["start", "patch", "patch"], run.errors.read_text())  # where GTK also writes of what a test's display lacks
            run.stop()


if __name__ == "__main__":
    unittest.main()
