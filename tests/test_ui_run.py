"""An app that `UI.run` has started, in a real window: the display drives its pictures, and it rests when nothing changes.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_ui_run.py
"""

from __future__ import annotations

import os
import subprocess
import unittest

import test_stdlib_ui
from native_macos import live_session

APP = """import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Reactive.{State, StateList};
import Library.Core.Time.Clock;
import Library.Testing.Measure;
import Library.UI.Items.ItemLayout;
import Library.UI.View.{UI, View, Window};

/// What the bindings of the window have seen.
class Seen {
	i64 pictures = 0;
	i64 counts = 0;
	i64 firstAt = 0;
	i64 lastAt = 0;
	i64 late = 0;
	i64 allocations = 0;
	i64 before = 0;

	Seen() {}

	string count(i64 number) {
		self.counts += 1;
		return f"{number}";
	}

	/// How full the bar is in the picture that is seen at `at`.
	f64 share(i64 at) {
		i64 now = Measure.allocations();
		self.allocations += self.pictures > 10 ? now - self.before : 0;
		self.before = now;
		self.pictures += 1;
		self.firstAt = self.firstAt == 0 ? at : self.firstAt;
		self.late += at < Clock.monotonicNanos() ? 1 : 0;
		self.lastAt = at;
		return f64(at / 10000000 % 100) / 100.0;
	}
}

/// Does the steps one after the other, half a second apart. Another thread sends them, so each has to wake the window.
class Steps {
	private const MainQueue<i64> numbers;

	Steps(i64 count, @ui Function<void(i64)> take) {
		MainQueue<i64> numbers = MainQueue<i64>(take);
		MainSender<i64> sender = numbers.sender;
		self.numbers = numbers;
		VoidTask sending = spawn(() => {
			for (i64 i = 0; i < count; i += 1) {
				Clock.sleepNanos(500000000);
				sender.send(i);
			}
		});
		sending.detach();
	}
}

void main() {
	State<i64> number = State(0);
	State<bool> isMoving = State(false);
	Vector<string> names = [];
	for (i64 i = 0; i < 100000; i += 1) { names.push(f"Song {i}"); }
	StateList<string> songs = StateList<string>(names);
	Seen seen = Seen();
	i64 rested = 0;
	Steps? steps = null;
	UI.run((_commands) => {
		Window window = UI.window("Songs", 480.0, 320.0);
		window.body(UI.column([
			UI.label(seen.count(number.value)),
			UI.progress(isMoving.value ? seen.share(window.display.seenAt) : 0.0),
			UI.items<string>(songs, (song) => UI.label(song.value), ItemLayout.Rows(24.0)).grow()
		]));
		steps = Steps(6, (step) => {
			switch (step) {
				case 0:
					rested = window.display.seenAt;
				case 1:
					Console.print(f"rests: {window.display.seenAt == rested}, read {seen.counts} times");
					number.value = 1;
				case 2:
					Console.print(f"read {seen.counts} times, in a new picture: {window.display.seenAt > rested}");
					isMoving.value = true;
				case 3:
					isMoving.value = false;
					f64 rate = f64(seen.pictures - 1) * 1000000000.0 / f64(seen.lastAt - seen.firstAt);
					bool isFull = rate > window.display.refreshHz * 0.95 && rate < window.display.refreshHz * 1.05;
					Console.printError(f"{seen.pictures} pictures, {rate} a second on a display of {window.display.refreshHz}, late {seen.late}, allocations {seen.allocations}");
					Console.print(f"a picture for each refresh: {isFull}, allocations: {seen.allocations}");
				case 4:
					rested = window.display.seenAt;
				default:
					Console.print(f"rests again: {window.display.seenAt == rested}");
					window.close();
			}
		});
		return [window];
	}, () => { Console.print("ends"); });
	Console.print("returned");
}
"""

ONE_MORE = """import Library.Commands.{Command, Commands};
import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Time.Clock;
import Library.UI.View.{UI, Window};

void main() {
	Vector<Window> more = [];
	MainQueue<i64>? steps = null;
	UI.run((commands) => {
		commands.action("song.new", "New Song", () => {}, shortcut = "Primary+N", menu = "File");
		Window first = UI.window("First", 240.0, 120.0);
		first.body(UI.label("first"));
		MainQueue<i64> values = MainQueue<i64>((step) => {
			switch (step) {
				case 0:
					Command? command = commands.find("window.new");
					Console.print(f"{command.label} in {command.menu} with {command.shortcut}, first: {commands.all()[0].name}");
					commands.execute("window.new");
				case 1:
					Console.print(f"{more.length} more, on {more[0].display.refreshHz > 1.0}, {commands.undoCount} steps of undo");
					more[0].close();
				case 2:
					commands.execute("window.new");
				case 3:
					Console.print(f"{more.length} more, {commands.undoCount} steps of undo");
					first.close();
				default:
					more[1].close();
			}
		});
		steps = values;
		MainSender<i64> sender = values.sender;
		VoidTask sending = spawn(() => {
			for (i64 i = 0; i < 5; i += 1) {
				Clock.sleepNanos(500000000);
				sender.send(i);
			}
		});
		sending.detach();
		return [first];
	}, () => { Console.print("ends"); }, newWindow = (_commands) => {
		if (more.length == 2) { throw StateError("no more windows"); }
		Window next = UI.window(f"Another {more.length + 1}", 240.0, 120.0);
		next.body(UI.label("another"));
		more.push(next);
		return next;
	});
}
"""


class Run(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def lines(self, text: str) -> list[str]:
        """Builds and runs a program. Its windows stay behind the others."""
        folder, made = self._build_ui_prog(text)
        self.addCleanup(folder.cleanup)
        self.assertEqual(made.diagnostics, [])
        done = subprocess.run([made.executable], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.splitlines()

    @live_session
    def test_an_app_shows_a_picture_for_each_refresh_and_rests(self):
        self.assertEqual(self.lines(APP), [
            "rests: true, read 1 times", "read 2 times, in a new picture: true", "a picture for each refresh: true, allocations: 0",
            "rests again: true", "ends", "returned"])

    @live_session
    def test_a_person_opens_one_more_window(self):
        """With the command, which does without the app's own shortcut. The app ends with the last window, and undo knows of none."""
        self.assertEqual(self.lines(ONE_MORE), [
            "New Window in File with Primary+Shift+N, first: window.new", "1 more, on true, 0 steps of undo",
            "2 more, 0 steps of undo", "ends"])


if __name__ == "__main__":
    unittest.main()
