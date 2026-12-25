"""Filtered and Outline follow a list by its changes: they show the same as when all of it is worked out anew."""

import unittest

import test_stdlib_ui

FILTERED = """
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.MainQueue;
import Library.Core.Math.Random;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.{Bindings, Filtered, Selection, State, StateList, StateRing};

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
		for (i64 i = random.nextRange(0, 30) * random.nextRange(0, 90); i > 0; i -= 1) { many.push(random.nextRange(0, 1000)); }
		list.addAll(many);
	} else if (kind == 6 && random.nextRange(0, 20) == 0) {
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
	for (i64 i = 0; i < 300000; i += 1) { many.push(random.nextRange(0, 1000)); }
	list.setAll(many);
	least.value = 5;
	for shown in [plain, threads] {
		compare("long", list, shown, least.value);
		Bindings bindings = Bindings();
		Vector<i64> firsts = [];
		i64 runs = 0;
		bindings.add(() => {
			runs += 1;
			i64 rows = Math.min(shown.length, 40);
			firsts.clear();
			for (i64 i = 0; i < rows; i += 1) { firsts.push(shown[i]); }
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
        self.assertEqual(self._run_ui_prog(FILTERED), ["true", *["40 true false"] * 8, "allocated 0", "no", "no", "true"])

    def test_a_tree_is_what_a_new_one_would_be(self):
        self.assertEqual(self._run_ui_prog(TREE), ["true", "true", "1019 1 253", "allocated 0"])


if __name__ == "__main__":
    unittest.main()
