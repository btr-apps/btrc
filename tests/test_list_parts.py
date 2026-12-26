"""Filtered and Outline follow a list by its changes: they show the same as when all of it is worked out anew."""

import os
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

FILTERED = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.{Atomic, MainQueue};
import Library.Core.Math.Random;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Bindings, Filtered, Selection, State, StateList, StateRing, ViewPlace};
import Library.Core.Time.Clock;

void compare(string what, IItems<i64> all, Filtered<i64> shown, i64 least) {
	i64 row = 0;
	for (i64 i = 0; i < all.length; i += 1) {
		i64 at = shown.placeOf(all.keyAt(i));
		if (all.get(i) % 10 >= least) {
			if (at != row || shown[row] != all.get(i) || shown.keyAt(row) != all.keyAt(i) || shown.revisionAt(row) != all.revisionAt(i)) {
				throw StateError(f"{what}: row {row} is wrong");
			}
			row += 1;
		} else if (at != -1) {
			throw StateError(f"{what}: {all.get(i)} is shown");
		}
	}
	if (row != shown.length) {
		throw StateError(f"{what}: {shown.length} rows, not {row}");
	}
}

/// Changes one thing, or several.
void change(Random random, StateList<i64> list, State<i64> least, i64 kind) {
	Selection some = Selection();
	for (i64 i = random.nextRange(1, 6); i > 0 && !list.isEmpty; i -= 1) {
		some.add(list.keyAt(random.nextRange(0, list.length)));
	}
	if (kind == 0) {
		least.value = random.nextRange(0, 11);
	} else if (kind <= 2) {
		list.insert(random.nextRange(0, list.length + 1), random.nextRange(0, 1000));
	} else if (kind == 3) {
		list.remove(some);
	} else if (kind == 4) {
		list.move(some, random.nextRange(0, list.length + 1));
	} else if (kind == 5) {
		Vector<i64> many = [];
		for (i64 i = random.nextRange(0, 20) * random.nextRange(0, 60); i > 0; i -= 1) { many.push(random.nextRange(0, 1000)); }
		list.addAll(many);
	} else if (kind == 6 && random.nextRange(0, 3) == 0) {
		list.setAll([1, 2, 3, 14, 15, 16, 27, 28, 29]);
	} else {
		list.change(some, (each) => each + random.nextRange(0, 10));
	}
}

void main() {
	Random random = Random(11);
	StateList<i64> list = StateList<i64>();
	State<i64> least = State(5);
	Filtered<i64> plain = list.filtered((each) => each % 10 >= least.value);
	Filtered<i64> threads = list.filteredBy(() => {
		i64 now = least.value;
		return (each) => each % 10 >= now;
	});
	i64 most = 0;
	for (i64 round = 0; round < 1500; round += 1) {
		for (i64 i = random.nextRange(1, 4); i > 0; i -= 1) {
			change(random, list, least, random.nextRange(0, 9));
		}
		if (random.nextRange(0, 3) > 0) {
			compare(f"round {round}", list, plain, least.value);
			compare(f"round {round}, threads", list, threads, least.value);
		}
		most = Math.max(most, list.length);
	}
	Console.print(f"{most > 3000}");

	// A view reads rows while a long list is looked through, and the list goes on changing.
	Vector<i64> many = [];
	for (i64 i = 0; i < 100000; i += 1) { many.push(random.nextRange(0, 1000)); }
	list.setAll(many);
	least.value = 5;
	for shown in [plain, threads] {
		compare("long", list, shown, least.value);
		Bindings bindings = Bindings();
		Vector<i64> firsts = [];
		i64 runs = 0;
		ViewPlace place = ViewPlace(0, 40);
		bindings.add(() => {
			runs += 1;
			IItems<i64> soFar = shown.soFar(place);
			i64 rows = Math.min(soFar.length, 40);
			firsts.clear();
			for (i64 i = 0; i < rows; i += 1) { firsts.push(soFar.get(i)); }
		});
		for (i64 turn = 0; turn < 4; turn += 1) {
			least.value = turn * 2 + 1;
			bindings.runChanged();
			// The rows that are seen are right at once, and the others later.
			i64 row = 0;
			for (i64 i = 0; row < firsts.length; i += 1) {
				if (list[i] % 10 >= least.value) {
					if (firsts[row] != list[i]) { throw StateError(f"row {row} is wrong at first"); }
					row += 1;
				}
			}
			i64 before = runs;
			for (i64 wait = 0; wait < 2000 && shown.isRunning; wait += 1) {
				if (wait % 2 == 0) { change(random, list, least, random.nextRange(1, 5)); }
				MainThread.waitForValues(10000000);
				bindings.runChanged();
			}
			Console.print(f"{row} {runs > before} {shown.isRunning}");
			compare(f"turn {turn}", list, shown, least.value);
		}
	}

	// A change needs no memory of its own.
	Handle<i64> some = list.keyAt(1000);
	i64 allocated = 0;
	for (i64 round = 0; round < 50; round += 1) {
		list.changeItem(some, (each) => each + 5);
		i64 before = Runtime.allocationCount();
		i64 length = plain.length + threads.length;
		// The first changes make the room that all others need.
		allocated += round < 5 ? 0 : Runtime.allocationCount() - before;
	}
	Console.print(f"allocated {allocated}");

	StateRing<i64> ring = StateRing<i64>(100);
	Filtered<i64> last = ring.filtered((each) => each % 10 >= least.value);
	for (i64 i = 0; i < 3000; i += 1) {
		ring.add(random.nextRange(0, 1000));
		if (i % 7 == 0 || i > 2950) { compare(f"ring {i}", ring, last, least.value); }
	}

	// An error in the filter comes to the reader, again and again, until the filter is another one.
	State<bool> fails = State(true);
	i64 never = 100000;
	list.add(never);
	Filtered<i64> failing = list.filteredBy(() => {
		bool now = fails.value;
		return (each) => {
			if (now && each == never) { throw StateError("no"); }
			return true;
		};
	});
	for (i64 time = 0; time < 2; time += 1) {
		try {
			Console.print(failing.length);
		} catch (StateError error) {
			Console.print(error.message());
		}
	}
	fails.value = false;
	Console.print(f"{failing.length == list.length}");

	// An item changes while other threads look at the list. They go on with the ones that they were given.
	StateList<string> names = StateList<string>();
	for (i64 i = 0; i < 3000; i += 1) { names.add(f"old {i}"); }
	Atomic<bool> goOn = Atomic<bool>(false);
	Atomic<i64> looksAtNew = Atomic<i64>(0);
	Filtered<string> held = names.filteredBy(() => {
		return (each) => {
			i64 until = Clock.monotonicNanos() + 2000000;
			// The main thread has time for the first items only, and the others wait.
			while (each == "old 0" && Clock.monotonicNanos() < until) {}
			while (each.length > 7 && !goOn.get()) {}
			looksAtNew.add(each.startsWith("new") ? 1 : 0);
			return true;
		};
	});
	Bindings view = Bindings();
	ViewPlace place = ViewPlace(0, 40);
	view.add(() => { i64 _rows = held.soFar(place).length; });
	for (i64 i = 1500; i < 2500; i += 1) { names.changeItem(names.keyAt(i), (each) => f"new {i}"); }
	goOn.set(true);
	for (i64 wait = 0; wait < 2000 && held.isRunning; wait += 1) {
		MainThread.waitForValues(10000000);
		view.runChanged();
	}
	Console.print(f"{held.isRunning} {held.length} {held[2499]} {looksAtNew.get()}");
}
"""

# What a program reads first after a new filter is right, wherever it reads it.
WHOLE = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.MainQueue;
import Library.Core.Reactive.{Bindings, Filtered, State, StateList, ViewPlace};
import Library.Core.Time.Clock;

/// What should be shown.
class Wanted {
	public Vector<i64> rows = [];
	public Handle<i64> lastKey = Handle();
	public i64 sum = 0;
	public Wanted(StateList<i64> list, i64 least) {
		for (i64 i = 0; i < list.length; i += 1) {
			if (list[i] % 10 >= least) {
				self.rows.push(list[i]);
				self.sum += list[i];
				self.lastKey = list.keyAt(i);
			}
		}
	}
}

i64 sumOf(Filtered<i64> some) {
	i64 sum = 0;
	for each in some { sum += each; }
	return sum;
}

void main() {
	StateList<i64> list = StateList<i64>();
	Vector<i64> many = [];
	for (i64 i = 0; i < ROWS; i += 1) { many.push(i * 7919 % 100003); }
	list.addAll(many);
	State<i64> least = State(5);
	Filtered<i64> plain = list.filtered((each) => each % 10 >= least.value);
	Filtered<i64> threads = list.filteredBy(() => {
		i64 now = least.value;
		return (each) => each % 10 >= now;
	});
	Vector<string> wrong = [];
	for some in [plain, threads] {
		// Each of these is the first read after a new filter.
		Vector<@ui Function<bool(Wanted)>> reads = [
			(wanted) => some[0] == wanted.rows[0],
			(wanted) => some[wanted.rows.length - 1] == wanted.rows[wanted.rows.length - 1],
			(wanted) => sumOf(some) == wanted.sum,
			(wanted) => some.length == wanted.rows.length,
			(wanted) => some.placeOf(wanted.lastKey) == wanted.rows.length - 1,
			(wanted) => some.keyAt(wanted.rows.length - 1) == wanted.lastKey,
			(wanted) => some.isEmpty == wanted.rows.isEmpty,
		];
		for (i64 read = 0; read < reads.length; read += 1) {
			State<bool> isOn = State(false);
			Wanted wanted = Wanted(list, 5);
			Bindings bindings = Bindings();
			bool isRight = false;
			Computed<bool> computed = Computed<bool>(() => reads[read](wanted));
			for (i64 place = 0; place < 3; place += 1) {
				least.value = place;
				wanted = Wanted(list, place);
				if (place == 0) {
					isRight = reads[read](wanted);
				} else if (place == 1) {
					isRight = false;
					bindings.add(() => { isRight = reads[read](wanted); });
					least.value = 9;
					wanted = Wanted(list, 9);
					isRight = false;
					bindings.runChanged();
				} else {
					isRight = computed.value;
				}
				if (!isRight) { wrong.push(f"read {read} in place {place}"); }
			}
		}
	}
	Console.print(f"wrong {wrong}");

	// A view shows a part of the rows while other code reads all of them, and then it gets the others too.
	bool isSlow = true;
	i64 looks = 0;
	Filtered<i64> slow = list.filtered((each) => {
		looks += 1;
		i64 until = Clock.monotonicNanos() + 1000000;
		while (isSlow && looks % 256 == 0 && Clock.monotonicNanos() < until) {}
		return each % 10 >= least.value;
	});
	least.value = 4;
	Bindings view = Bindings();
	i64 rows = 0;
	ViewPlace place = ViewPlace(0, 40);
	view.add(() => { rows = slow.soFar(place).length; });
	// New bindings run once more for what was written before they were there.
	view.runChanged();
	i64 part = rows;
	bool wasRunning = slow.isRunning;
	isSlow = false;
	i64 all = slow.length;
	view.runChanged();
	Console.print(f"{wasRunning} {part < all} {rows == all} {slow.isRunning} {all == Wanted(list, 4).rows.length}");
}
"""

# Two views of 40 rows that jump about while filters and the list change. What each shows is right in every frame.
SHOWN = """
IMPORTS
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.MainQueue;
import Library.Core.Math.Random;
import Library.Core.Reactive.{Bindings, Filtered, Selection, State, StateList, ViewPlace};
import Library.Core.Time.Clock;

const i64 ROOM = 40;
""" + PAUSE + """
/// Shows rows as UI.items does.
class View {
	public Vector<Handle<i64>> keys = [];
	public ViewPlace place = ViewPlace(0, ROOM);
	private State<i64> scrolls = State(0);
	private bool isAtStart = true;
	private bool hasScrolled = false;
	/// The item after the first row that the list still has, if that row goes now. A new filter can have it, and this view can know that
	/// before the row goes, if it asks for its rows to scroll.
	private Handle<i64> follower = Handle<i64>();
	/// What the last frame did, for a report.
	public string log = "";

	public void scrollTo(i64 first) {
		self.place.first = first;
		self.hasScrolled = true;
		self.scrolls.value += 1;
	}

	/// Called before some items of the list go.
	public void beforeRemoval(StateList<i64> list, Selection some) {
		i64 at = self.keys.isEmpty ? list.length : list.placeOf(self.keys[0]);
		while (at < list.length && some.has(list.keyAt(at))) { at += 1; }
		self.follower = at < list.length ? list.keyAt(at) : Handle<i64>();
	}

	/// Returns what is wrong with the rows that it shows.
	public string show(StateList<i64> list, Filtered<i64> all, i64 parts) {
		// The first row stays, also when it's moved. If it's gone, the view starts at the next one that is left, once that is found.
		i64 top = -1;
		for (i64 i = 0; i < self.keys.length && top < 0 && !self.hasScrolled; i += 1) { top = list.placeOf(self.keys[i]); }
		i64 _scrolls = self.scrolls.value;
		i64 asked = self.place.first;
		IItems<i64> items = all.soFar(self.place);
		self.log = f"asked for {asked} and got {self.place.first} of {items.length}, the first row was at {top}";
		self.place.first = Math.clamp(self.place.first, 0, Math.max(0, items.length - ROOM));
		self.hasScrolled = false;
		self.keys.clear();
		for (i64 i = self.place.first; i < Math.min(items.length, self.place.first + ROOM); i += 1) {
			self.keys.push(items.keyAt(i));
			if (items.get(i) < 0) { throw StateError("no number"); }
		}
		string wrong = self.wrongRows(list, parts);
		IFilteredItems<i64>? filter = items as IFilteredItems<i64>?;
		bool isKnown = top >= 0 && list[top] % parts == 0 || filter != null && filter.isFilled;
		if (wrong == "" && top >= 0 && isKnown && !self.isAtStart) {
			while (top < list.length && list[top] % parts != 0) { top += 1; }
			i64 least = self.follower.isNone ? top : list.placeOf(self.follower);
			while (least < top && list[least] % parts != 0) { least += 1; }
			if (top < list.length && (self.keys.isEmpty || list.placeOf(self.keys[0]) > top || list.placeOf(self.keys[self.keys.length - 1]) < least)) { wrong = f"{top} was the first row and isn't there"; }
		}
		self.follower = Handle<i64>();
		// While only a part of the rows is known, number 0 can have others above it.
		self.isAtStart = self.place.first == 0;
		for (i64 i = self.isAtStart && !self.keys.isEmpty ? list.placeOf(self.keys[0]) - 1 : -1; i >= 0 && self.isAtStart; i -= 1) {
			self.isAtStart = list[i] % parts != 0;
		}
		return wrong == "" ? "" : f"{wrong}: {self.log}";
	}

	/// Whether a row isn't of the filter, or one is missing between two of them.
	private string wrongRows(StateList<i64> list, i64 parts) {
		i64 before = -1;
		for key in self.keys {
			i64 place = list.placeOf(key);
			if (place <= before) { return f"{place} is behind {before}"; }
			if (list[place] % parts != 0) { return f"{place} isn't of the filter"; }
			for (i64 at = before + 1; before >= 0 && at < place; at += 1) { if (list[at] % parts == 0) { return f"{at} is missing"; } }
			before = place;
		}
		return "";
	}
}

void main() {
	i64 seed = 5;
	START
	Random random = Random(u64(seed));
	StateList<i64> list = StateList<i64>();
	Vector<i64> many = [];
	for (i64 i = 0; i < ROWS; i += 1) { many.push(random.nextRange(0, 1000000)); }
	list.addAll(many);
	State<i64> parts = State(1);
	Filtered<i64> plain = list.filtered((each) => each % parts.value == 0);
	Filtered<i64> threads = list.filteredBy(() => {
		i64 now = parts.value;
		i64 salt = Clock.monotonicNanos();
		return (each) => { pauseAtRandom(each, salt); return each % now == 0; };
	});
	i64 frames = 0;
	i64 partial = 0;
	Vector<string> wrong = [];
	Vector<i64> filters = [2, 3, 1, 5000, 7, 100, 1, 999983, 3, 20000, 1000001, 2, 1];
	for shown in [plain, threads] {
		Vector<View> views = [View(), View()];
		Bindings bindings = Bindings();
		// Something else follows the filter too, and hears of new rows before the views do.
		i64 changes = 0;
		string now = "";
		bindings.add(() => { changes += shown.isRunning ? 1 : 0; });
		for each in views {
			const View view = each;
			bindings.add(() => {
				string what = view.show(list, shown, parts.value);
				if (what != "") { wrong.push(f"{now}, filter {parts.value}: {what}"); }
			});
		}
		for (i64 turn = 0; turn < 60; turn += 1) {
			parts.value = filters[turn % filters.length];
			i64 settled = 0;
			// Frames are no measure here: on a computer with much to do, a thread that has a part can wait for seconds.
			i64 until = Clock.monotonicNanos() + 60000000000;
			for (i64 frame = 0; settled < 2 && Clock.monotonicNanos() < until; frame += 1) {
				now = f"turn {turn}, frame {frame}";
				if (frame > 0) { MainThread.waitForValues(2000000); }
				// One change of the list in a frame. If a row moves and then goes, nobody can say which one is next after it.
				bool isChanged = false;
				for view in views {
					if (frame < 40 && random.nextRange(0, 6) == 0) {
						i64 length = shown.soFar(view.place).length;
						i64 kind = random.nextRange(0, 5);
						view.scrollTo(kind == 0 ? 0 : (kind == 1 ? length : random.nextRange(0, length + 1)));
					}
					if (!isChanged && random.nextRange(0, 9) == 0 && !view.keys.isEmpty) {
						isChanged = true;
						Selection some = Selection();
						i64 kind = random.nextRange(0, 4);
						for (i64 i = random.nextRange(0, 3); i >= 0; i -= 1) { some.add(view.keys[Math.min(kind == 3 ? i : random.nextRange(0, ROOM), view.keys.length - 1)]); }
						if (kind == 1) { list.move(some, random.nextRange(0, list.length + 1)); } else if (kind == 2) { list.insert(Math.max(0, list.placeOf(view.keys[0])), 0); } else { for each in views { each.beforeRemoval(list, some); } list.remove(some); }
					}
				}
				i64 ran = bindings.runChanged();
				frames += 1;
				bool isRunning = shown.isRunning;
				partial += isRunning ? 1 : 0;
				settled = isRunning || ran > 0 ? 0 : settled + 1;
			}
			if (settled < 2) { wrong.push(f"turn {turn} never ends"); }
			// Asking whether the filter runs can bring it to its end. The views hear of that, so it's settled once none of them asks again.
			for view in views {
				if (wrong.isEmpty && view.keys.length != Math.min(shown.length, ROOM)) { wrong.push(f"after turn {turn} it shows {view.keys.length} of {shown.length}"); }
			}
		}
	}
	for each in wrong { Console.print(each); }
	Console.print(f"{wrong.length} wrong, partial {partial > 50} of {frames > 200}");
}
"""

# Items with a destructor that only the main thread can run. `filteredBy` could end them elsewhere, and the compiler refuses that.
OWNED = """
import Library.Core.Reactive.{Filtered, StateList};

class Counter { public i64 ended = 0; }

class Entry {
	private Counter counter;
	public i64 number;
	public Entry(Counter counter, i64 number) { self.counter = counter; self.number = number; }
	public ~Entry() { self.counter.ended += 1; }
}

class View<T> {
	public string kindOf(IItems<T> items) {
		return (items as Filtered<T>?) == null ? "list" : "filter";
	}
}

void main() {
	Counter counter = Counter();
	StateList<Entry> list = StateList<Entry>([Entry(counter, 1), Entry(counter, 2)]);
	Filtered<Entry> shown = list.filtered((each) => each.number > 1);
	Console.print(f"{shown.length} {View<Entry>().kindOf(shown)} {View<Entry>().kindOf(list)}");
	list.setAll([]);
	Console.print(f"{shown.length} {counter.ended}");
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

# How much memory a change takes while other threads have every block of the list.
SPARES = """
import Library.Core.Concurrency.{Atomic, MainQueue};
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Bindings, Filtered, State, StateList, ViewPlace};
import Library.Core.Time.Clock;

void main() {
	Atomic<bool> goOn = Atomic<bool>(true);
	State<i64> version = State(0);
	StateList<i64> list = StateList<i64>();
	for (i64 i = 0; i < 40 * 512; i += 1) { list.add(i); }
	Filtered<i64> shown = list.filteredBy(() => {
		i64 now = version.value;
		return (each) => {
			i64 until = Clock.monotonicNanos() + 2000000;
			while (each == 0 && Clock.monotonicNanos() < until) {}
			while (each > 4095 && !goOn.get()) {}
			return now >= 0;
		};
	});
	Bindings view = Bindings();
	ViewPlace place = ViewPlace(0, 40);
	view.add(() => { i64 _rows = shown.soFar(place).length; });
	// How many blocks change while threads have all of them. The first few times make the room that the list's own records need.
	Vector<i64> turns = [8, 8, 8, 16, 40, 40, 40];
	for blocks in turns {
		for (i64 wait = 0; wait < 2000 && shown.isRunning; wait += 1) {
			MainThread.waitForValues(10000000);
			view.runChanged();
		}
		goOn.set(false);
		version.value += 1;
		view.runChanged();
		i64 before = Runtime.allocationCount();
		for (i64 i = 0; i < blocks; i += 1) { list.changeItem(list.keyAt(i * 512 + 7), (each) => -1); }
		i64 made = Runtime.allocationCount() - before;
		Console.print(f"{blocks} blocks, {made}");
		goOn.set(true);
	}
}
"""

TREE = """
import Library.Core.Collections.Handle;
import Library.Core.Math.Random;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Outline, Selection, State, StateList};

struct Node {
	public i64 number;
	public i64 above;
	public i64 name;
}

/// What the tree has to show, from all of its nodes.
class Expected {
	public Vector<i64> places = [];
	public Vector<i64> depths = [];
	public Map<i64, i64> placeOf = {};
	private StateList<Node> nodes;
	private Selection opened;

	public Expected(StateList<Node> nodes, Selection opened) {
		self.nodes = nodes;
		self.opened = opened;
		for (i64 i = 0; i < nodes.length; i += 1) {
			if (nodes[i].number >= 0 && !self.placeOf.has(nodes[i].number)) { self.placeOf[nodes[i].number] = i; }
		}
		self.under(-1, 0);
	}

	/// The place of the node that this one is under, -1 for a root, and -2 when it isn't in the tree.
	public i64 parentOf(i64 place) {
		Node node = self.nodes[place];
		return self.placeOf[node.number] != place ? -2 : (self.placeOf[node.above] || -1);
	}

	private void under(i64 parent, i64 depth) {
		for (i64 i = 0; i < self.nodes.length; i += 1) {
			if (self.parentOf(i) == parent) {
				self.places.push(i);
				self.depths.push(depth);
				if (self.opened.has<Node>(self.nodes.keyAt(i))) { self.under(i, depth + 1); }
			}
		}
	}
}

void compare(string what, StateList<Node> nodes, Selection opened, Outline<Node> tree) {
	Expected expected = Expected(nodes, opened);
	bool isSame = tree.length == expected.places.length;
	for (i64 row = 0; isSame && row < tree.length; row += 1) {
		i64 place = expected.places[row];
		Handle<Node> key = nodes.keyAt(place);
		isSame = tree.keyAt(row) == key && tree.depthAt(row) == expected.depths[row] && tree.placeOf(key) == row && tree[row].name == nodes[place].name;
	}
	for (i64 place = 0; isSame && place < nodes.length; place += 1) {
		bool hasChildren = false;
		for (i64 i = 0; i < nodes.length; i += 1) { hasChildren = hasChildren || expected.parentOf(i) == place; }
		isSame = tree.hasChildren(nodes.keyAt(place)) == hasChildren;
	}
	if (!isSame) {
		throw StateError(f"{what}: another tree than expected, with {tree.length} rows instead of {expected.places.length}");
	}
}

void run(Random random, bool canRepeat) {
	StateList<Node> nodes = StateList<Node>();
	Selection opened = Selection();
	State<i64> plus = State(0);
	Outline<Node> tree = nodes.outline((node) => node.number < 0 ? -1 : node.number + plus.value, (node) => node.above < 0 ? -1 : node.above + plus.value, opened);
	i64 made = 0;
	i64 most = 0;
	for (i64 round = 0; round < 1200; round += 1) {
		for (i64 i = random.nextRange(1, 5); i > 0; i -= 1) {
			i64 kind = random.nextRange(0, 14);
			Selection some = Selection();
			for (i64 each = random.nextRange(1, 4); each > 0 && !nodes.isEmpty; each -= 1) {
				some.add(nodes.keyAt(random.nextRange(0, nodes.length)));
			}
			// A number that a node has or had, one that none has yet, or none at all.
			i64 above = random.nextRange(-1, made + 3);
			if (kind <= 3 && nodes.length < 60) {
				made += 1;
				nodes.insert(random.nextRange(0, nodes.length + 1), Node(canRepeat ? random.nextRange(-1, 40) : made, above, made));
			} else if (kind == 4) {
				nodes.remove(some);
			} else if (kind == 5) {
				nodes.move(some, random.nextRange(0, nodes.length + 1));
			} else if (kind == 6) {
				nodes.change(some, (node) => Node(node.number, node.above, node.name + 1000));
			} else if (kind == 7) {
				nodes.change(some, (node) => Node(node.number, above, node.name));
			} else if (kind == 8) {
				nodes.change(some, (node) => {
					made += 1;
					return Node(canRepeat ? random.nextRange(-1, 40) : made, node.above, node.name);
				});
			} else if (kind == 9 && random.nextRange(0, 6) == 0) {
				opened.clear();
			} else if (kind == 10 && random.nextRange(0, 20) == 0) {
				plus.value = random.nextRange(0, 3);
			} else {
				for (i64 each = 0; each < some.length; each += 1) { opened.toggle<Node>(nodes.keyAt(random.nextRange(0, nodes.length))); }
			}
		}
		compare(f"round {round}", nodes, opened, tree);
		most = Math.max(most, tree.length);
	}
	Console.print(f"{most > 30}");
}

void main() {
	Random random = Random(5);
	run(random, false);
	run(random, true);

	Vector<Node> many = [];
	Selection opened = Selection();
	for (i64 i = 0; i < 20000; i += 1) { many.push(Node(i, i % 20 == 0 ? -1 : i - i % 20, i)); }
	StateList<Node> nodes = StateList<Node>(many);
	Outline<Node> tree = nodes.outline((node) => node.number, (node) => node.above, opened);
	opened.add(nodes.keyAt(5000));
	Console.print(f"{tree.length} {tree.depthAt(251)} {tree.placeOf(nodes.keyAt(5003))}");
	i64 allocated = 0;
	for (i64 round = 0; round < 50; round += 1) {
		nodes.changeItem(nodes.keyAt(5003), (node) => Node(node.number, node.above == 5000 ? 5020 : 5000, round));
		opened.toggle<Node>(nodes.keyAt(5020));
		i64 before = Runtime.allocationCount();
		i64 length = tree.length;
		// The first changes make the room that all others need.
		allocated += round < 5 ? 0 : Runtime.allocationCount() - before;
	}
	Console.print(f"allocated {allocated}");
}
"""


class ListParts(test_stdlib_ui.UiProgram):
    packages = ("Library.Core",)

    def test_a_filtered_list_is_what_a_new_one_would_be(self):
        self.assertEqual(self._run_ui_prog(FILTERED), ["true", *["40 true false"] * 8, "allocated 0", "no", "no", "true", "false 3000 new 2499 1000"])

    def test_a_program_reads_all_rows_of_a_new_filter(self):
        self.assertEqual(self._run_ui_prog(WHOLE.replace("ROWS", "100000")), ["wrong []", "true true true false true"])

    def test_a_view_shows_only_rows_that_a_new_filter_lets_through(self):
        code = SHOWN.replace("ROWS", "100000").replace("IMPORTS", "").replace("START", "")
        self.assertEqual(self._run_ui_prog(code), ["0 wrong, partial true of true"])

    def test_a_filter_on_the_main_thread_takes_items_that_only_that_one_can_end(self):
        self.assertEqual(self._run_ui_prog(OWNED), ["1 filter list", "0 2"])

    def test_changes_while_threads_read_take_no_memory(self):
        lines = [line.rsplit(" ", 1) for line in self._run_ui_prog(SPARES)]
        self.assertEqual([what for what, _made in lines], [f"{n} blocks," for n in (8, 8, 8, 16, 40, 40, 40)])
        # A table has 16 spare blocks. When 40 change at once, it makes the others the first time only.
        made = [int(made) for _what, made in lines]
        self.assertEqual(made[:4] + made[5:], [0] * 6)
        self.assertGreater(made[4], 0)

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

    def test_a_tree_is_what_a_new_one_would_be(self):
        self.assertEqual(self._run_ui_prog(TREE), ["true", "true", "1019 1 253", "allocated 0"])


if __name__ == "__main__":
    unittest.main()
