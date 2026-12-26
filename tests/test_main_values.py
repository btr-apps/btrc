"""What wakes a window: values of other threads, and writes of states that it shows. At rest nothing does.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_main_values.py
"""

from __future__ import annotations

import os
import subprocess
import unittest

import test_stdlib_ui
from native_macos import live_session

QUEUES = """import Library.Core.Concurrency.{Atomic, JobQueue, MainQueue};
import Library.Core.Time.Clock;
import Library.UI.Tree.Values;
import Library.UI.Virtual.LODRefinery;

/// Takes the values like the loop of a system: only when it was woken.
class Loop {
	Atomic<i64> rings = Atomic<i64>(0);
	i64 heard = 0;

	Loop() {
		Atomic<i64> rings = self.rings;
		MainThread.wakeWith(() => { rings.add(1); });
	}

	/// Goes on until nobody wakes it, and returns how often it was woken.
	i64 run() {
		i64 before = self.heard;
		while (self.heard < self.rings.get()) {
			self.heard += 1;
			if (!takeValues()) { self.rings.add(1); }
		}
		return self.heard - before;
	}
}

void main() {
	Vector<i64> seen = [];
	MainQueue<i64> early = MainQueue<i64>((value) => { seen.push(value); });
	Console.print(f"none: {early.takeOne()}");
	early.sender.send(1);
	Loop loop = Loop();
	Console.print(f"sent before: woken {loop.run()} times, {seen.length} seen");

	Vector<string> steps = [];
	MainSender<i64> later = early.sender;
	MainQueue<string> dialogs = MainQueue<string>((title) => {
		steps.push(f"{title} opens");
		later.send(2);
		// The loop of the system while the dialog is open.
		i64 woken = loop.run();
		steps.push(f"{title} closes after {woken}, {seen.length} seen");
	});
	dialogs.sender.send("dialog");
	i64 woken = loop.run();
	steps.push(f"after it {seen.length} seen");
	for step in steps { Console.print(step); }
	early.sender.send(3);
	loop.run();
	Console.print(f"{seen.length} seen, left {MainThread.hasLeft()}");

	LODRefinery<i64> refinery = LODRefinery<i64>(4, 4, 4, 4, JobGroup(2, 2), 0);
	try {
		for (i64 i = 0; i < 2; i += 1) { i64 item = i; refinery.requestRefine(item, LODStage.Full, item, () => item * 10); }
		i64 applied = 0;
		while (applied < 2) { applied += refinery.drainCompleted(64); Clock.sleepMillis(1); }
		Console.print(f"{applied} of a budget of 64, then {refinery.drainCompleted(64)}");
	} finally { refinery.close(); }
}
"""

RESTING = """import Library.Core.Concurrency.WriteWatchers;
import Library.Core.Reactive.{Bindings, State};

class Told implements IWriteWatcher {
	public i64 times = 0;
	public Told() {}
	@noThrow public void onStateWritten() { self.times += 1; }
}

/// Shows one state of its own, and rests.
class Rests {
	public const Bindings bindings = Bindings();
	public const Told told = Told();
	public const State<i64> own = State(1);
	public i64 shown = 0;

	public Rests() {
		self.bindings.add(() => { self.shown = self.own.value; });
		self.bindings.watchWrites(self.told);
		self.bindings.settle(2);
	}
}

i64 toldOf(Vector<Rests> all) {
	i64 sum = 0;
	for each in all { sum += each.told.times; }
	return sum;
}

void main() {
	Vector<Rests> others = [];
	for (i64 i = 0; i < 200; i += 1) { others.push(Rests()); }
	Rests shown = Rests();
	for (i64 frame = 0; frame < 50; frame += 1) {
		shown.own.value = frame;
		shown.own.value = frame + 1;
		shown.bindings.runChanged();
	}
	Console.print(f"50 frames: {shown.told.times} for the one that shows it, {toldOf(others)} for 200 others");

	State<i64> page = State(9);
	i64 before = shown.told.times;
	Binding limit = shown.bindings.add(() => {
		shown.shown = page.value;
		if (page.value > 5) { page.value = 5; }
	});
	i64 told = shown.told.times - before;
	shown.bindings.settle(3);
	Console.print(f"a function that writes what it reads: told {told} times, and then it shows {shown.shown}");

	State<i64> late = State(0);
	late.value = 3;
	before = shown.told.times;
	Binding reader = shown.bindings.add(() => { shown.shown = late.value; });
	shown.bindings.settle(3);
	before = shown.told.times;
	late.value = 4;
	Console.print(f"a state that was written before anybody showed it: told {shown.told.times - before} times");
	reader.close();
	shown.bindings.settle(3);
	before = shown.told.times;
	late.value = 5;
	Console.print(f"after its last function is closed: told {shown.told.times - before} times");

	State<i64> other = State(0);
	State<i64> count = State(0);
	Binding thrower = shown.bindings.add(() => {
		if (count.value == 1) {
			other.value = 1;
			throw StateError("not now");
		}
	});
	shown.bindings.settle(3);
	count.value = 1;
	try { shown.bindings.runChanged(); } catch (StateError e) {}
	before = shown.told.times;
	other.value = 2;
	Console.print(f"a write after an error: told {shown.told.times - before} times");
	count.value = 0;
	shown.bindings.settle(3);
	before = shown.told.times;
	other.value = 3;
	Console.print(f"after it has run again: told {shown.told.times - before} times");
}
"""

WINDOWS = """import Library.Core.Reactive.State;
import Library.UI.Backends.DrawnUIBackend;
import Library.UI.Tree.{Display, Session};
import Library.UI.View.{UI, Window};

/// A window on a display with 120 pictures a second, which gives a signal only after it was asked for one.
class Shown {
	const UISession session;
	private const DrawnUIBackend backend;
	private i64 answered = 0;

	Shown(Window window) {
		DrawnUIBackend backend = DrawnUIBackend(320, 200);
		self.backend = backend;
		self.session = UISession.withBackend(backend, 320.0, 200.0, 120.0);
		window.mount(self.session.host);
	}

	/// Gives the signal at `at` if the session has asked, and returns whether it has.
	bool refresh(i64 at) {
		bool isAsked = self.backend.askedFrameCount > self.answered;
		self.answered = self.backend.askedFrameCount;
		if (isAsked) { self.session.showFrame(at); }
		return isAsked;
	}
}

class Clocked {
	private const Shown first;
	private const Shown other;
	private i64 now = 0;

	Clocked(Shown first, Shown other) {
		self.first = first;
		self.other = other;
	}

	/// How many pictures the two windows have in a second.
	string second() {
		i64 firsts = 0;
		i64 others = 0;
		for (i64 i = 0; i < 120; i += 1) {
			self.now += 8333333;
			firsts += self.first.refresh(self.now) ? 1 : 0;
			others += self.other.refresh(self.now) ? 1 : 0;
		}
		return f"{firsts} and {others}";
	}
}

/// Counts how often a binding has run.
class Reads {
	i64 count = 0;

	Reads() {}

	string show(i64 number) {
		self.count += 1;
		return f"{number}";
	}
}

f64 shareOf(Display? display) {
	return display == null ? 0.0 : f64(display.seenAt % 100) / 100.0;
}

void main() {
	State<i64> number = State(0);
	State<bool> isMoving = State(false);
	Reads reads = Reads();
	Window player = UI.window("Player", 320.0, 200.0);
	State<Display?> display = State<Display?>(null);
	player.body(UI.progress(isMoving.value ? shareOf(display.value) : 0.0));
	Window list = UI.window("List", 320.0, 200.0);
	list.body(UI.label(reads.show(number.value)));
	Shown first = Shown(player);
	Shown other = Shown(list);
	Clocked both = Clocked(first, other);
	display.value = first.session.display;
	try {
		both.second();
		Console.print(f"at rest: {both.second()}");
		number.value = 1;
		both.second();
		Console.print(f"after a write: {both.second()}, read {reads.count} times");
		isMoving.value = true;
		both.second();
		Console.print(f"one moves: {both.second()}, the other has read {reads.count} times");
		isMoving.value = false;
		both.second();
		Console.print(f"at rest again: {both.second()}");
	} finally {
		first.session.close();
		other.session.close();
	}
}
"""

CLOSED = """import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Reactive.State;
import Library.Core.Time.Clock;
import Library.UI.View.{UI, Window};

void main() {
	State<i64> number = State(0);
	MainQueue<i64>? numbers = null;
	UI.run((_commands) => {
		Window first = UI.window("First", 240.0, 120.0);
		first.body(UI.label("first"));
		Window second = UI.window("Second", 240.0, 120.0);
		second.body(UI.label(f"{number.value}"));
		MainQueue<i64> values = MainQueue<i64>((step) => {
			switch (step) {
				case 0:
					first.close();
				case 1:
					Console.print("a value after the first window has closed");
				default:
					second.close();
			}
		});
		numbers = values;
		MainSender<i64> sender = values.sender;
		VoidTask sending = spawn(() => {
			for (i64 i = 0; i < 3; i += 1) {
				Clock.sleepNanos(500000000);
				sender.send(i);
			}
		});
		sending.detach();
		return [first, second];
	}, () => { Console.print("ends"); });
}
"""


class MainValues(test_stdlib_ui.UiProgram):
    def test_a_value_is_taken_whenever_it_comes(self):
        """From an empty queue, before anybody can be woken, and while a function runs that has a loop of the system in it."""
        self.assertEqual(self._run_ui_prog(QUEUES), [
            "none: false", "sent before: woken 1 times, 1 seen", "dialog opens", "dialog closes after 1, 1 seen", "after it 2 seen",
            "3 seen, left false", "2 of a budget of 64, then 0"])

    def test_two_windows_at_rest_have_no_pictures(self):
        self.assertEqual(self._run_ui_prog(WINDOWS), [
            "at rest: 0 and 0", "after a write: 0 and 0, read 2 times", "one moves: 120 and 0, the other has read 2 times",
            "at rest again: 0 and 0"])

    def test_a_write_tells_only_the_windows_that_show_its_state(self):
        self.assertEqual(self._run_ui_prog(RESTING), [
            "50 frames: 50 for the one that shows it, 0 for 200 others", "a function that writes what it reads: told 1 times, and then it shows 5",
            "a state that was written before anybody showed it: told 1 times", "after its last function is closed: told 0 times",
            "a write after an error: told 1 times", "after it has run again: told 0 times"])

    @live_session
    def test_values_arrive_after_the_first_window_has_closed(self):
        folder, made = self._build_ui_prog(CLOSED)
        self.addCleanup(folder.cleanup)
        self.assertEqual(made.diagnostics, [])
        done = subprocess.run([made.executable], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual((done.returncode, done.stdout.splitlines()), (0, ["a value after the first window has closed", "ends"]), done.stderr)


if __name__ == "__main__":
    unittest.main()
