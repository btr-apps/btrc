"""Filtered and Outline follow a list by its changes: they show the same as when all of it is worked out anew."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_stdlib_ui
from shared_tools import thread_sanitizer

# Makes a thread wait at random items, for up to 2 ms, so that the parts of a list are done in any order.
PAUSE = """
@send void pauseAtRandom(i64 number, i64 salt) {
	u64 mixed = (u64(number) ^ u64(salt)) * 0x9E3779B97F4A7C15;
	if (mixed >> 52 != 0) { return; }
	i64 until = Clock.monotonicNanos() + i64((mixed >> 20) % 2000000);
	while (Clock.monotonicNanos() < until) {}
}
"""

# Threads look at a long list while it changes at random, and the filter with it, and at the end the list and the filter are dropped, often
# while threads still read. `KIND` is what an item is.
STRESS = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.{Atomic, MainQueue};
import Library.Core.Math.Random;
import Library.Core.Reactive.{Bindings, Filtered, Selection, State, StateList, ViewPlace};
import Library.Core.Time.Clock;

class Cover {
	private const Atomic<i64> ended;
	public const i64 size;
	public Cover(Atomic<i64> ended, i64 size) { self.ended = ended; self.size = size; }
	public ~Cover() { self.ended.add(1); }
}

struct Track { public string name; public Cover cover; }

class Counts {
	public i64 made = 0;
	public i64 changedMeanwhile = 0;
	public i64 filteredMeanwhile = 0;
	public i64 droppedMeanwhile = 0;
	public i64 settled = 0;
	public const Atomic<i64> ended = Atomic<i64>(0);
	/// How many items were looked at. It's counted and read so that it puts nothing in order between threads, or the sanitizer would see
	/// less.
	public const Atomic<i64> looks = Atomic<i64>(0);

	/// Waits until a thread looks at items, for 2 ms at most.
	public void waitForThreads() {
		i64 before = self.looks.get(MemoryOrder.Relaxed);
		i64 until = Clock.monotonicNanos() + 2000000;
		while (self.looks.get(MemoryOrder.Relaxed) == before && Clock.monotonicNanos() < until) {}
	}
}

i64 makei64(Counts counts, i64 number) { return number; }
@send i64 numberOfi64(i64 item) { return item; }

Track makeTrack(Counts counts, i64 number) {
	counts.made += 1;
	return Track(f"{number}", Cover(counts.ended, number));
}

@send i64 numberOfTrack(Track item) { return item.name.length > 20 ? -1 : item.cover.size; }

""" + PAUSE + """
/// Takes long enough that threads are still in the middle of the list when it changes.
@send bool isAtLeast(Atomic<i64> looks, i64 salt, i64 number, i64 least) {
	pauseAtRandom(number + looks.add(1, MemoryOrder.Relaxed) * 1000, salt);
	i64 left = number;
	for (i64 i = 0; i < 200; i += 1) { left = (left * 7 + i) % 1000003; }
	return left >= 0 && number % 10 >= least;
}

void change(Random random, Counts counts, StateList<KIND> list, bool isRunning) {
	Selection some = Selection();
	for (i64 i = random.nextRange(1, 300); i > 0 && !list.isEmpty; i -= 1) {
		some.add(list.keyAt(random.nextRange(0, list.length)));
	}
	i64 kind = random.nextRange(0, 40);
	if (isRunning) { counts.waitForThreads(); }
	if (kind < 10) {
		list.insert(random.nextRange(0, list.length + 1), makeKIND(counts, random.nextRange(0, 1000)));
	} else if (kind < 20) {
		list.remove(some);
	} else if (kind < 25) {
		list.move(some, random.nextRange(0, list.length + 1));
	} else if (kind == 25) {
		list.setAll([]);
	} else if (kind == 26) {
		Vector<KIND> many = [];
		for (i64 i = random.nextRange(0, 5000); i > 0; i -= 1) { many.push(makeKIND(counts, random.nextRange(0, 1000))); }
		list.addAll(many);
	} else {
		list.change(some, (each) => makeKIND(counts, numberOfKIND(each) + 1));
	}
}

void once(Random random, Counts counts, i64 length) {
	Vector<KIND> items = [];
	for (i64 i = 0; i < length; i += 1) { items.push(makeKIND(counts, random.nextRange(0, 1000))); }
	StateList<KIND> list = StateList<KIND>(items);
	items = [];
	State<i64> least = State(5);
	Atomic<i64> looks = counts.looks;
	Filtered<KIND> shown = list.filteredBy(() => {
		i64 now = least.value;
		i64 salt = Clock.monotonicNanos();
		return (each) => isAtLeast(looks, salt, numberOfKIND(each), now);
	});
	// The items that the first one leaves out, so that two filters have the same blocks.
	Filtered<KIND> others = list.filteredBy(() => {
		i64 now = least.value;
		i64 salt = Clock.monotonicNanos();
		return (each) => !isAtLeast(looks, salt, numberOfKIND(each), now);
	});
	Bindings view = Bindings();
	for filter in [shown, others] {
		ViewPlace place = ViewPlace(0, 40);
		view.add(() => {
			IItems<KIND> rows = filter.soFar(place);
			for (i64 i = 0; i < Math.min(rows.length, 40); i += 1) {
				if (numberOfKIND(rows.get(i)) < 0) { throw StateError("no number"); }
			}
		});
	}
	for (i64 step = random.nextRange(5, 40); step > 0; step -= 1) {
		bool isRunning = shown.isRunning;
		if (random.nextRange(0, 4) == 0) {
			least.value = random.nextRange(0, 11);
			counts.filteredMeanwhile += isRunning ? 1 : 0;
		} else {
			change(random, counts, list, isRunning);
			counts.changedMeanwhile += isRunning ? 1 : 0;
		}
		if (random.nextRange(0, 2) == 0) { MainThread.waitForValues(random.nextRange(0, 500000)); }
		view.runChanged();
	}
	if (random.nextRange(0, 3) > 0) {
		least.value = random.nextRange(0, 11);
		view.runChanged();
		counts.droppedMeanwhile += shown.isRunning ? 1 : 0;
		counts.waitForThreads();
		return;
	}
	for (i64 wait = 0; wait < 2000 && (shown.isRunning || others.isRunning); wait += 1) {
		MainThread.waitForValues(10000000);
		view.runChanged();
	}
	i64 row = 0;
	i64 other = 0;
	for (i64 i = 0; i < list.length; i += 1) {
		if (numberOfKIND(list[i]) % 10 >= least.value) {
			if (shown.keyAt(row) != list.keyAt(i)) { throw StateError(f"row {row} is wrong"); }
			row += 1;
		} else {
			if (others.keyAt(other) != list.keyAt(i)) { throw StateError(f"row {other} of the others is wrong"); }
			other += 1;
		}
	}
	if (row != shown.length || other != others.length) { throw StateError(f"{shown.length} and {others.length} rows, not {row} and {other}"); }
	counts.settled += 1;
}

void main() {
	Counts counts = Counts();
	for (i64 seed = 1; seed <= ROUNDS; seed += 1) { once(Random(u64(seed)), counts, LENGTH); }
	// The last threads may still have some.
	for (i64 wait = 0; wait < 1000 && counts.ended.get() < counts.made; wait += 1) { Clock.sleepMillis(10); }
	Console.print(f"{counts.changedMeanwhile > 0} {counts.filteredMeanwhile > 0} {counts.droppedMeanwhile > 0} {counts.settled > 0}");
	Console.print(f"{counts.made - counts.ended.get()} left");
}
"""


class ListParts(test_stdlib_ui.UiProgram):
    def test_the_thread_sanitizer_finds_nothing_while_a_list_changes_that_threads_read(self):
        # Linux is what counts here: in an unoptimized program Apple's clang doesn't see that a thread copies a slot of 16 bytes.
        with tempfile.TemporaryDirectory() as raw:
            for kind in ("i64", "Track"):
                code = STRESS.replace("KIND", kind).replace("ROUNDS", "12").replace("LENGTH", "100000")
                with self.subTest(kind), thread_sanitizer(self, Path(raw)), \
                        mock.patch.object(type(self), "_store", Path(raw) / "store"):
                    folder, result = self._build_ui_prog(code)
                    with folder:
                        self.assertEqual(result.diagnostics, [])
                        ran = subprocess.run([result.executable], capture_output=True, text=True, timeout=600)
                    self.assertEqual((ran.stdout, ran.stderr[:3000]), ("true true true true\n0 left\n", ""))


if __name__ == "__main__":
    unittest.main()
