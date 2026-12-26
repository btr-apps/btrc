"""Values that jobs hand to the main thread, while jobs are cancelled and queues close or end on another thread."""

import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from shared_tools import thread_sanitizer
from test_build import run_program
from test_soundness import Programs

HANDED = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.{Atomic, JobQueue, MainQueue, MainReceivers, Parallel, Task, WriteWatchers};
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Bindings, State};
import Library.Core.Text.TextBuffer;
import Library.Core.Time.Clock;

class Ends {
	Atomic<i64> ends;
	public Ends(Atomic<i64> ends) { self.ends = ends; }
	public ~Ends() { self.ends.add(1); }
	@send public void keep() {}
}

class Tally {
	const Atomic<i64> made = Atomic<i64>(0);
	const Atomic<i64> ended = Atomic<i64>(0);
	Tally() {}
	@exclusive @send Ends make() {
		self.made.add(1);
		return Ends(self.ended);
	}
}

/// What a window has: a text that each value changes, and what it keeps.
class Panel {
	string text = "";
	const TextBuffer buffer = TextBuffer();
	i64 taken = 0;
	/// How often it allocated to show a number.
	i64 allocations = 0;
	Ends? last = null;
	const Ends own;

	Panel(Ends own) { self.own = own; }

	void take(Ends value) {
		self.last = value;
		self.show(self.taken + 1);
	}

	void show(i64 number) {
		i64 before = Runtime.allocationCount();
		self.taken = number;
		self.text = self.buffer.write(f"value {number}");
		self.allocations += Runtime.allocationCount() - before;
	}
}

/// A job that sends a value, and that can be the last one to have the queue.
struct Hand {
	MainSender<Ends> sender;
	MainQueue<Ends>? queue;
}

/// In each round, jobs send values to a queue of the main thread. Meanwhile the main thread takes some, cancels jobs, and closes the queue
/// or lets go of it, so that it ends on another thread. Prints how many values, panels and queues are left.
void handValues(i64 rounds) {
	Tally tally = Tally();
	i64 taken = 0;
	for (i64 round = 0; round < rounds; round += 1) {
		Panel panel = Panel(tally.make());
		MainQueue<Ends>? queue = MainQueue<Ends>((value) => { panel.take(value); });
		JobGroup group = JobGroup();
		JobQueue<Hand> jobs = JobQueue<Hand>(group, 64, (Hand hand, RunningJob _job) => {
			hand.sender.send(tally.make());
		});
		Vector<Handle<Hand>> given = [];
		if (queue != null) {
			for (i64 i = 0; i < 48; i += 1) {
				given.push(jobs.add(Hand(queue.sender, i % 7 == 0 ? queue : null)));
			}
		}
		// Another moment in each round.
		i64 until = Clock.monotonicNanos() + round % 50 * 1000;
		while (Clock.monotonicNanos() < until) {}
		MainThread.takeAll();
		for (i64 i = round % 5; i < given.length; i += 5) { jobs.cancel(given[i]); }
		if (round % 3 == 0) {
			queue?.close();
		} else if (round % 3 == 1) {
			queue = null;
		}
		MainThread.takeAll();
		if (round % 2 == 0) { jobs.close(); }
		while (group.waitingCount > 0) { MainThread.waitForValues(100000); }
		taken += panel.taken;
	}
	for (i64 wait = 0; wait < 500 && tally.ended.get() < tally.made.get(); wait += 1) {
		Clock.sleepMillis(10);
		MainThread.takeAll();
	}
	Console.print(f"{tally.made.get() - tally.ended.get()} {taken > 0}");
}

/// Jobs that still send when `main` returns, to a queue that the program keeps. They don't stop between two values unless many wait.
class Working implements IKeptByProgram {
	const Panel panel;
	MainQueue<Ends> queue;
	JobQueue<i64> jobs;

	Working() {
		Tally tally = Tally();
		Panel panel = Panel(tally.make());
		MainQueue<Ends> queue = MainQueue<Ends>((value) => { panel.take(value); });
		MainSender<Ends> sender = queue.sender;
		self.panel = panel;
		self.queue = queue;
		self.jobs = JobQueue<i64>(JobGroup(), 8, (i64 _number, RunningJob job) => {
			while (!job.isStale) {
				if (tally.made.get() - tally.ended.get() < 1000) { sender.send(tally.make()); } else { Clock.sleepMillis(1); }
			}
		});
	}

	void begin() {
		for (i64 i = 0; i < 8; i += 1) { self.jobs.add(i); }
		while (self.panel.taken == 0) { MainThread.waitForValues(1000000); }
	}
}

/// How often a panel allocates that shows a number, after the threads of the pool have used the pool.
i64 allocationsOfAPanel() {
	Tally tally = Tally();
	Panel panel = Panel(tally.make());
	MainQueue<i64> queue = MainQueue<i64>((value) => { panel.show(value); });
	Atomic<i64> sum = Atomic<i64>(0);
	@send Function<void(i64)> add = (i64 i) => { sum.add(i); };
	Parallel.forRange(0, 1000, add);
	for (i64 number = 1000; number < 1100; number += 1) {
		panel.allocations = number == 1010 ? 0 : panel.allocations;
		queue.sender.send(number);
		MainThread.takeAll();
	}
	return panel.allocations;
}
"""
WATCHER = """
class Watcher implements IWriteWatcher {
	@noThrow public void onStateWritten() {}
}
"""

# `main` returns while jobs still send to a queue that the program keeps.
ENDS = ("Working working = Working();", "working.begin();", "MainThread.keep(working);")

# What leads to the queues of the main thread.
ONLY_THERE = (
    "MainQueue<i64> own = MainQueue<i64>((value) => {});",
    "MainThread.keep(Working());",
    "MainThread.letGo(Working());",
    "Console.print(MainThread.kept((thing) => true) == null);",
    "MainThread.takeAll();",
    "MainThread.waitForValues(1);",
    "Bindings().watchWrites(Watcher());",
    "State<i64> own = State(1);",
)


class MainQueues(Programs):
    def test_each_value_is_taken_or_dropped_once(self):
        self.prints(["0 true"], "handValues(2000);", *ENDS, before=HANDED)

    def test_what_takes_the_values_is_not_shared_with_the_pool(self):
        """A shared text can't be written in place, so each value would allocate."""
        self.prints(["0"], "Console.print(allocationsOfAPanel());", before=HANDED)

    def test_only_the_main_thread_has_the_queues(self):
        lines = ["VoidTask other" + str(at) + " = spawn(() => { " + line + " });" for at, line in enumerate(ONLY_THERE)]
        joins = [f"other{at}.join();" for at in range(len(ONLY_THERE))]
        found = self.reports_code("E0136", *lines, *joins, before=HANDED + WATCHER).splitlines()
        self.assertEqual(len([each for each in found if "sharedMut" in each]), len(ONLY_THERE), found)

    def test_the_thread_sanitizer_finds_nothing(self):
        with tempfile.TemporaryDirectory() as folder, thread_sanitizer(self, Path(folder)):
            self.runs_clean(Path(folder))

    def test_the_address_sanitizer_finds_nothing(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            compiler = folder / "asan"
            compiler.write_text("#!/bin/sh\nexec cc -fsanitize=address -g \"$@\"\n")
            compiler.chmod(0o755)
            with unittest.mock.patch.dict(os.environ, BTRC_CC=str(compiler), ASAN_OPTIONS="detect_leaks=0"):
                self.runs_clean(folder)

    def runs_clean(self, folder: Path):
        workspace = self.program(("handValues(1000);", *ENDS), HANDED, "Gallery", {})
        workspace.store = folder / "store"
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        done = run_program(result.executable, seconds=300)
        self.assertEqual((done.stdout, done.stderr, done.returncode), ("0 true\n", "", 0))


if __name__ == "__main__":
    unittest.main()
