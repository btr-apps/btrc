"""Filtered and Outline follow a list by its changes: they show the same as when all of it is worked out anew."""

import unittest

import test_stdlib_ui

FILTERED = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.{Atomic, MainQueue};
import Library.Core.Math.Random;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Bindings, Filtered, Selection, State, StateList, StateRing};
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
		bindings.add(() => {
			runs += 1;
			IItems<i64> soFar = shown.soFar(0, 40);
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
	view.add(() => { i64 _rows = held.soFar(0, 40).length; });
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
import Library.Core.Reactive.{Bindings, Filtered, State, StateList};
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
	view.add(() => { rows = slow.soFar(0, 40).length; });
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

# A view of 40 rows that jumps about while filters change. What it shows is right in every frame.
SHOWN = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.MainQueue;
import Library.Core.Math.Random;
import Library.Core.Reactive.{Bindings, Filtered, Selection, State, StateList};

const i64 ROOM = 40;

/// Shows rows as UI.items does: it asks for those at its place, and again as long as that is another one.
class View {
	public Vector<Handle<i64>> keys = [];
	public i64 first = 0;
	public i64 wanted = 0;
	/// The rows that were there before and pass the filter, and that this doesn't show any more though nobody has scrolled.
	public i64 lost = 0;
	private bool isIn(Handle<i64> key) {
		for each in self.keys { if (each == key) { return true; } }
		return false;
	}
	public void show(StateList<i64> list, Filtered<i64> all, i64 parts) {
		Handle<i64> top = self.keys.isEmpty || self.wanted >= 0 ? Handle<i64>() : self.keys[0];
		IItems<i64> items = all.soFar(self.first, ROOM);
		for (i64 round = 0; round < 3; round += 1) {
			i64 length = items.length;
			// The first row that was shown and is still there stays the first one.
			i64 kept = -1;
			for (i64 i = 0; self.wanted < 0 && i < self.keys.length && kept < 0; i += 1) { kept = items.placeOf(self.keys[i]); }
			IFilteredItems<i64>? filter = items as IFilteredItems<i64>?;
			if (kept < 0 && self.wanted < 0 && !self.keys.isEmpty && filter != null) { kept = filter.placeFrom(self.keys[0]); }
			self.first = Math.clamp(self.wanted >= 0 ? self.wanted : Math.max(0, kept), 0, Math.max(0, length - ROOM));
			items = all.soFar(self.first, ROOM);
			if (items.length == length) { break; }
		}
		self.keys.clear();
		for (i64 i = self.first; i < Math.min(items.length, self.first + ROOM); i += 1) {
			self.keys.push(items.keyAt(i));
			if (items.get(i) < 0) { throw StateError("no number"); }
		}
		i64 place = list.placeOf(top);
		self.lost += place >= 0 && list[place] % parts == 0 && !self.isIn(top) ? 1 : 0;
		self.wanted = -1;
	}
}

/// Whether the view has rows of the filter only, and none is missing between two of them.
bool isRight(StateList<i64> list, Vector<Handle<i64>> keys, i64 parts) {
	i64 before = -1;
	for key in keys {
		i64 place = list.placeOf(key);
		if (place <= before || list[place] % parts != 0) { return false; }
		for (i64 at = before + 1; before >= 0 && at < place; at += 1) { if (list[at] % parts == 0) { return false; } }
		before = place;
	}
	return true;
}

void main() {
	Random random = Random(5);
	StateList<i64> list = StateList<i64>();
	Vector<i64> many = [];
	for (i64 i = 0; i < ROWS; i += 1) { many.push(random.nextRange(0, 1000000)); }
	list.addAll(many);
	State<i64> parts = State(1);
	Filtered<i64> plain = list.filtered((each) => each % parts.value == 0);
	Filtered<i64> threads = list.filteredBy(() => {
		i64 now = parts.value;
		return (each) => each % now == 0;
	});
	i64 frames = 0;
	i64 partial = 0;
	i64 lost = 0;
	Vector<string> wrong = [];
	Vector<i64> filters = [2, 3, 1, 5000, 7, 100, 1, 999983, 3, 20000, 1000001, 2, 1];
	for shown in [plain, threads] {
		View view = View();
		Bindings bindings = Bindings();
		// Something else follows the filter too, and hears of new rows before the view does.
		i64 changes = 0;
		bindings.add(() => { changes += shown.isRunning ? 1 : 0; });
		bindings.add(() => { view.show(list, shown, parts.value); });
		for (i64 turn = 0; turn < 60; turn += 1) {
			parts.value = filters[turn % filters.length];
			i64 settled = 0;
			for (i64 frame = 0; frame < 3000 && settled < 2; frame += 1) {
				if (frame > 0) { MainThread.waitForValues(2000000); }
				if (frame < 40 && random.nextRange(0, 4) == 0) {
					// A scroll to another place, or a change of the list.
					i64 length = shown.soFar(view.first, ROOM).length;
					i64 kind = random.nextRange(0, 5);
					view.wanted = kind == 0 ? 0 : (kind == 1 ? length : random.nextRange(0, length + 1));
				}
				if (random.nextRange(0, 6) == 0 && !view.keys.isEmpty) {
					Selection some = Selection();
					some.add(view.keys[random.nextRange(0, view.keys.length)]);
					i64 kind = random.nextRange(0, 3);
					if (kind == 0) { list.remove(some); } else if (kind == 1) { list.move(some, random.nextRange(0, list.length + 1)); } else { list.insert(list.placeOf(view.keys[0]), 0); }
				}
				bindings.runChanged();
				if (view.wanted >= 0) { view.show(list, shown, parts.value); }
				frames += 1;
				bool isRunning = shown.isRunning;
				partial += isRunning ? 1 : 0;
				settled += isRunning ? 0 : 1;
				if (!isRight(list, view.keys, parts.value)) { wrong.push(f"turn {turn}, frame {frame}, filter {parts.value}, from {view.first} on"); }
				if (!isRunning && view.keys.length != Math.min(shown.length, ROOM)) { wrong.push(f"turn {turn}, frame {frame}: {view.keys.length} of {shown.length}"); }
			}
			if (settled < 2) { wrong.push(f"turn {turn} never ends"); }
		}
		lost += view.lost;
	}
	Console.print(f"wrong {wrong}, lost {lost}, partial {partial > 50} of {frames > 200}");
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
        self.assertEqual(self._run_ui_prog(SHOWN.replace("ROWS", "100000")), ["wrong [], lost 0, partial true of true"])

    def test_a_filter_on_the_main_thread_takes_items_that_only_that_one_can_end(self):
        self.assertEqual(self._run_ui_prog(OWNED), ["1 filter list", "0 2"])

    def test_a_tree_is_what_a_new_one_would_be(self):
        self.assertEqual(self._run_ui_prog(TREE), ["true", "true", "1019 1 253", "allocated 0"])


if __name__ == "__main__":
    unittest.main()
