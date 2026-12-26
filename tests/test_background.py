"""Background and MainQueue: work on other threads whose results come back to the main thread, in a program and in a window."""

import subprocess
import unittest

import test_stdlib_ui

RESULTS = """
import Library.Core.Concurrency.MainQueue;
import Library.Core.Concurrency.{JobQueue, Task};
import Library.Core.Reactive.{Background, Bindings};
import Library.Core.Time.Clock;
import Library.System.File;

class Model {
	public Background<string> note = Background("");
	public Model() {}
}

void main() {
	i64 total = 0;
	MainQueue<i64> sizes = MainQueue<i64>((size) => { total += size; });
	MainQueue<string> names = MainQueue<string>((name) => { Console.print(name); });
	MainSender<i64> sender = sizes.sender;
	MainSender<string> other = names.sender;
	VoidTask counting = spawn(() => { sender.send(3); other.send("a"); sender.send(4); other.send("b"); });
	counting.join();
	Console.print(total);
	Console.print(MainThread.takeAll());
	Console.print(total);
	VoidTask late = spawn(() => { other.send("late"); });
	Console.print(MainThread.waitForValues(2000000000));
	names.close();
	Console.print(other.send("gone"));
	Console.print(MainThread.takeAll());

	Model model = Model();
	Bindings bindings = Bindings();
	bindings.add(() => { Console.print(f"shows '{model.note.value}' {model.note.isRunning} '{model.note.error}'"); });
	string path = "x.txt";
	Run first = model.note.run(() => "text of " + path, (text) => { Console.print("done " + text); });
	bindings.runChanged();
	first.whenDone((run) => { Console.print(f"ended '{run.error}'"); });
	while (!first.isDone) { MainThread.waitForValues(1000000000); }
	bindings.runChanged();
	Run second = model.note.run(() => File.readText("/no/such/file"));
	while (!second.isDone) { MainThread.waitForValues(1000000000); }
	bindings.runChanged();
	Run slow = model.note.run(() => { Clock.sleepMillis(50); return "slow"; });
	Run fast = model.note.run(() => "fast");
	Console.print(f"{slow.isDone} '{slow.error}'");
	while (!fast.isDone) { MainThread.waitForValues(1000000000); }
	Clock.sleepMillis(100);
	MainThread.takeAll();
	bindings.runChanged();
	Run lost = model.note.run(() => "lost");
	model = Model();
	Console.print(f"{lost.isDone} '{lost.error}'");
}
"""

IN_A_WINDOW = """
import Library.Core.Concurrency.{JobQueue, MainQueue};
import Library.Core.Reactive.Background;
import Library.Core.Time.Clock;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, Window};
import Library.UI.Virtual.LODRefinery;

void main() {
	LODRefinery<i64> lod = LODRefinery<i64>(4, 4, 4, 4, JobGroup(2, 2), 0);
	try {
		for (i64 i = 0; i < 4; i += 1) { i64 item = i; lod.requestRefine(item, LODStage.Full, item, () => item * 10); }
		i64 applied = 0;
		while (applied < 4) { applied += lod.drainCompleted(1); Clock.sleepMillis(1); }
		var (stage, payload) = lod.bestAvailable(3);
		Console.print(f"{applied} {lod.committedCount} {payload || -1}");
	} finally { lod.close(); }
	Background<string> note = Background("empty");
	UISession session = UISession.headless(320, 200, 120.0);
	try {
		UI.window("Note", 320, 200).body(UI.column([UI.label(note.value), UI.label("busy").visible(note.isRunning)])).mount(session.host);
		session.sync();
		note.run(() => "read");
		i64 frames = 0;
		while (frames < 1000 && (frames == 0 || note.isRunning)) { session.frame(0.008, () => {}); frames += 1; Clock.sleepMillis(1); }
		session.sync();
		for each in session.inspectTree() { Console.print(f"{each.text} {each.visible}"); }
	} finally { session.close(); }
}
"""

# Work that nobody waits for: of five, one was replaced and one taken back.
UNHEARD = """
import Library.Core.Concurrency.MainQueue;
import Library.Core.Reactive.Background;

void main() {{
	Background<i64> kept = Background(0);
	Background<i64> canceled = Background(0);
	canceled.run(() => {{ Console.print("runs"); return 1; }});
	canceled.cancel();
	kept.run(() => {{ Console.print("runs"); return 1; }});
	kept.run(() => {{ Console.print("runs"); return 2; }});
	Run.start<i64>(() => {{ Console.print("runs"); return 3; }}, (_made) => {{}});
	Run last = kept.run(() => 4);
	{}
	Console.print(kept.peek());
}}
"""


CLOSING = """
import Library.Commands.{Command, Commands};
import Library.Core.Reactive.Background;
import Library.Core.Time.Clock;
import Library.UI.Tree.Session;
import Library.UI.View.UI;

/// Closes a window whose command still works for `millis`, and waits for it for `patience` milliseconds.
void closeWhile(i64 millis, string error, i64 patience) {
	string saved = "nothing";
	Background<i64> file = Background(0);
	UISession session = UISession.headless(320, 200, 120.0);
	try {
		UI.window("Note", 320, 200).body(UI.label("Note")).mount(session.host);
		session.closingNanos = patience * 1000000;
		session.commands.registerBackground(Command("file.save", "Save"), (_args) => file.run(() => {
			Clock.sleepMillis(millis);
			if (error != "") {
				throw StateError(error);
			}
			return 1;
		}, (_made) => { saved = "the file"; }));
		session.commands.press("file.save");
		session.frame(0.008, () => {});
	} finally {
		session.close();
	}
	Console.print(f"saved {saved}");
}

void main() {
	closeWhile(50, "", 30000);
	closeWhile(50, "the disk is full", 30000);
	closeWhile(2000, "", 50);
}
"""

PROGRESS = """
import Library.Core.Concurrency.{Atomic, AtomicSlot, MainQueue, Progress};
import Library.Core.Error;
import Library.Core.Reactive.{Background, State};
import Library.Core.Time.Clock;

/// Adds up the numbers in four parts, and waits for the main thread after each.
@send i64 sumOf(Vector<i64> numbers, Progress progress, Atomic<i64> seen) {
	i64 sum = 0;
	for (i64 part = 0; part < 4; part += 1) {
		for (i64 i = 0; i < 25; i += 1) { sum += numbers[part * 25 + i]; }
		progress.report(f64(part + 1) / 4.0);
		while (seen.get() <= part && !progress.isCanceled) { Clock.sleepMillis(1); }
	}
	return sum;
}

void main() {
	Vector<i64> numbers = [];
	for (i64 i = 0; i < 100; i += 1) { numbers.push(i); }
	Background<i64> sum = Background(0);
	for (i64 round = 0; round < 3; round += 1) {
		AtomicSlot<Vector<i64>> copy = AtomicSlot<Vector<i64>>(numbers.clone());
		Atomic<i64> seen = Atomic<i64>(0);
		Run run = sum.runWithProgress((progress) => sumOf(copy.take(), progress, seen));
		numbers[0] += 1000;
		Vector<f64> shares = [sum.progress];
		while (!run.isDone) {
			MainThread.waitForValues(1000000000);
			if (sum.progress > shares[shares.length - 1]) {
				shares.push(sum.progress);
				if (round == 1 && shares.length == 3) { sum.cancel(); }
				if (round == 2 && shares.length == 3) { break; }
				seen.add(1);
			}
		}
		if (round == 2) { run = sum.run(() => 7); }
		while (!run.isDone) { MainThread.waitForValues(1000000000); }
		Console.print(f"{sum.value} {shares.length} {shares[shares.length - 1]} {run.isCanceled} '{run.error}'");
	}
	// Two files are saved one after the other. Nothing replaces either, and canceling the second leaves the first alone.
	Atomic<i64> seen = Atomic<i64>(0);
	AtomicSlot<Vector<i64>> first = AtomicSlot<Vector<i64>>(numbers.clone());
	AtomicSlot<Vector<i64>> second = AtomicSlot<Vector<i64>>(numbers.clone());
	Vector<i64> saved = [];
	Run one = Run.startWithProgress<i64>((progress) => sumOf(first.take(), progress, seen), (made) => { saved.push(made); });
	Run two = Run.startWithProgress<i64>((progress) => sumOf(second.take(), progress, seen), (made) => { saved.push(made); });
	Computed<string> bar = Computed(() => f"{one.progress} {one.isDone} {two.isCanceled}");
	Console.print(bar.value);
	while (one.progress == 0.0) { MainThread.waitForValues(1000000000); }
	two.cancel();
	Console.print(bar.value);
	seen.add(4);
	while (!one.isDone) { MainThread.waitForValues(1000000000); }
	two.cancel();
	Console.print(f"{bar.value} {saved.length} '{one.error}' '{two.error}'");
	AtomicSlot<Vector<i64>> empty = AtomicSlot<Vector<i64>>();
	try { empty.take(); } catch (StateError error) { Console.print(error.message()); }
}
"""

IN_ORDER = """
import Library.Core.Concurrency.{Atomic, Parallel, Task};
import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;

@send MemoryRange<u8> bytesOf(i64 number) {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(1000);
	bytes.fill(u8(number & 255));
	return bytes;
}

void main() {
	StringBuilder text = StringBuilder();
	Parallel.inOrder(4, (i64 number) => f"part {number}, ", (string part) => { text.append(part); });
	Console.print(text.toString());
	Atomic<i64> now = Atomic<i64>(0);
	Atomic<i64> most = Atomic<i64>(0);
	i64 sum = 0;
	i64 next = 0;
	Parallel.inOrder(1000, (i64 number) => {
		i64 made = now.add(1) + 1;
		i64 seen = most.get();
		while (made > seen && !most.trySet(seen, made)) { seen = most.get(); }
		if (number % 97 == 0) { Clock.sleepMillis(3); }
		return bytesOf(number);
	}, (MemoryRange<u8> bytes) => {
		sum += bytes[0] == u8(next & 255) ? 1 : 0;
		next += 1;
		now.sub(1);
	});
	Console.print(f"{sum} right, {most.get() <= Runtime.cpuCount() * 2 + 1}");
	for (i64 which = 0; which < 3; which += 1) {
		const i64 bad = which;
		i64 taken = 0;
		try {
			Parallel.inOrder(200, (i64 number) => { if (number == 77 && bad == 0) { throw StateError("make"); } return number; }, (i64 number) => {
				if (number == 50 && bad == 1) { throw StateError("take"); }
				taken += 1;
			});
			Console.print(f"{taken} taken");
		} catch (StateError error) { Console.print(f"{error.message()} after {taken}"); }
	}
	// Loops in all threads at once, each with a loop inside.
	Atomic<i64> all = Atomic<i64>(0);
	Parallel.forRange(0, 200, (i64 outer) => {
		i64 last = outer - 1;
		Parallel.inOrder(20, (i64 number) => number + outer, (i64 number) => { if (number != last + 1) { throw StateError("order"); } last = number; });
		all.add(last - outer);
	});
	Console.print(all.get());
}
"""


class BackgroundWork(test_stdlib_ui.UiProgram):
    def test_results_come_back_in_order_and_newer_work_replaces_older(self):
        self.assertEqual(self._run_ui_prog(RESULTS), [
            "0", "a", "b", "4", "7", "late", "1", "false", "0",
            "shows '' false ''",
            "shows '' true ''",
            "done text of x.txt",
            "ended ''",
            "shows 'text of x.txt' false ''",
            "shows 'text of x.txt' false 'open '/no/such/file': no such file or directory (code 2)'",
            "true 'newer work has replaced this'",
            "shows 'fast' false ''",
            "true 'nobody needs the result any more'",
        ])

    def test_work_says_how_much_is_done_until_it_is_canceled(self):
        self.assertEqual(self._run_ui_prog(PROGRESS), [
            "4950 5 1 false ''", "4950 3 0.5 true 'canceled'", "7 3 0.5 false ''",
            "0 false false", "0.25 false true", "1 true true 1 '' 'canceled'", "the slot is empty"])

    def test_a_loop_gives_its_values_out_in_order(self):
        self.assertEqual(self._run_ui_prog(IN_ORDER), [
            "part 0, part 1, part 2, part 3, ", "1000 right, true", "make after 77", "take after 50", "200 taken", "3800"])

    def test_a_program_says_that_its_work_never_ran(self):
        """The threads start when the main thread looks for values. Without that the work waits for ever."""
        heard = "while (!last.isDone) { MainThread.waitForValues(1000000000); }"
        said = ("the program ended with jobs in the background that never ran: 2, "
                "because the main thread never called MainThread.waitForValues\n")
        for looks, value, error in (("", "0", said), (heard, "4", "")):
            with self.subTest(looks):
                folder, made = self._build_ui_prog(UNHEARD.format(looks))
                self.addCleanup(folder.cleanup)
                self.assertEqual([], made.diagnostics)
                done = subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=60)
                self.assertEqual((0, error, value), (done.returncode, done.stderr, done.stdout.splitlines()[-1]))

    def test_a_window_shows_a_result_at_the_start_of_a_frame(self):
        self.assertEqual(self._run_ui_prog(IN_A_WINDOW), ["4 4 30", " true", " true", "read true"])

    def test_a_window_that_closes_says_which_commands_failed_or_were_not_done(self):
        folder, made = self._build_ui_prog(CLOSING)
        self.addCleanup(folder.cleanup)
        self.assertEqual([], made.diagnostics)
        done = subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=60)
        self.assertEqual((0, ["saved the file", "saved nothing", "saved nothing"],
                          ["'Save' failed while its window closed: the disk is full",
                           "the window closed while 'Save' still worked"]),
                         (done.returncode, done.stdout.splitlines(), done.stderr.splitlines()))


if __name__ == "__main__":
    unittest.main()
