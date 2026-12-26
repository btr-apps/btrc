"""StateList, Selection and Filtered: keys that stay with their items, what is followed, and undo."""

import unittest

import test_stdlib_ui

LISTS = """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Core.Reactive.{Bindings, Filtered, Selection, State, StateList};

string all(IItems<string> items) {
	string text = "";
	for (i64 i = 0; i < items.length; i += 1) {
		text = f"{text}{items.get(i)}";
	}
	return text;
}

void main() {
	StateList<string> plain = StateList<string>(["a", "b", "c", "d", "e"]);
	Selection selection = Selection();
	Vector<Handle<string>> keys = [];
	for (i64 i = 0; i < 5; i += 1) {
		keys.push(plain.keyAt(i));
	}
	selection.setAll<string>([keys[3], keys[1]]);
	plain.insert(0, "x");
	Console.print(f"inserted: {all(plain)}, d is at {plain.placeOf(keys[3])}, first selected {plain.first(selection) || "none"}");
	plain.change(selection, (each) => each.toUpperASCII());
	Console.print(f"changed: {all(plain)}");
	plain.move(selection, 6);
	Console.print(f"moved to the end: {all(plain)}");
	plain.move(selection, 0);
	Console.print(f"moved to the start: {all(plain)}, c is at {plain.placeOf(keys[2])}");
	plain.remove(selection);
	Console.print(f"removed: {all(plain)}, d is at {plain.placeOf(keys[3])}, {plain.item(keys[4]) || "none"}");
	Handle<string> added = plain.add("n");
	Console.print(f"a new key: {added != keys[1] && added != keys[3]}, d is at {plain.placeOf(keys[3])}");

	Commands commands = Commands();
	StateList<string> songs = commands.list<string>(["a", "b", "c", "d"]);
	State<string> without = State("");
	Filtered<string> shown = songs.filtered((song) => song != without.value);
	Bindings bindings = Bindings();
	i64 runs = 0;
	bindings.add(() => {
		runs += 1;
		Console.print(f"  shows {all(shown)}");
	});
	Function<void()> show = () => { bindings.runChanged(); };
	Selection chosen = Selection();
	chosen.setAll<string>([songs.keyAt(1), songs.keyAt(2)]);
	commands.action("song.remove", "Remove", () => { songs.remove(chosen); });
	commands.action("song.last", "Move to End", () => { songs.move(chosen, songs.length); });
	commands.action("song.add", "Add", () => { songs.add("z"); });
	commands.action("song.loud", "Loud", () => {
		songs.change(chosen, (song) => song.toUpperASCII());
		songs.remove(chosen);
	});
	commands.execute("song.remove");
	show();
	commands.undo();
	show();
	Console.print(f"back with their keys: {songs.placeOf(songs.keyAt(1))}, {songs.first(chosen) || "none"}");
	commands.execute("song.last");
	show();
	commands.undo();
	show();
	commands.redo();
	show();
	commands.execute("song.loud");
	show();
	commands.undo();
	show();
	without.value = "a";
	show();
	Console.print(f"the place of a in the filtered list: {shown.placeOf(songs.keyAt(0))}, of b: {shown.placeOf(songs.keyAt(2))}");
	for (i64 step = 1; step <= 3; step += 1) {
		i64 now = step;
		commands.preview("drag", () => { songs.change(chosen, (song) => f"{now}"); });
	}
	show();
	commands.dropPreview("drag");
	show();
	commands.preview("drag", () => { songs.change(chosen, (_song) => "7"); });
	commands.preview("drag", () => { songs.change(chosen, (_song) => "8"); });
	commands.keepPreview("drag");
	show();
	commands.undo();
	show();
	while (commands.undo()) {}
	show();
	Console.print(f"runs {runs}, steps {commands.undoCount}");
	try {
		songs.add("no");
	} catch (StateError _error) {
		Console.print(f"outside a command: refused, {songs.length}");
	}
}
"""


TREES = """
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Filtered, Outline, Selection, StateList, StateRing};

struct Folder {
	public const i64 number;
	public const i64 above;
	public const string name;

	public Folder(i64 number, i64 above, string name) {
		self.number = number;
		self.above = above;
		self.name = name;
	}
}

void show(string what, Outline<Folder> tree) {
	string text = "";
	for (i64 i = 0; i < tree.length; i += 1) {
		string depth = "";
		for (i64 level = 0; level < tree.depthAt(i); level += 1) {
			depth = f"{depth}-";
		}
		text = f"{text} {depth}{tree[i].name}";
		if (tree.placeOf(tree.keyAt(i)) != i) {
			text = f"{text} (at a wrong place)";
		}
	}
	Console.print(f"{what}:{text}");
}

void main() {
	// 7 and 8 are in each other, the second 1 has the number of another, and -1 is no number.
	StateList<Folder> folders = StateList<Folder>([Folder(1, -1, "a"), Folder(5, 2, "a2x"), Folder(2, 1, "a2"), Folder(3, -1, "b"), Folder(4, 1, "a4"), Folder(6, 99, "c"),
		Folder(7, 8, "seven"), Folder(8, 7, "eight"), Folder(1, 2, "again"), Folder(-1, -1, "none")]);
	Selection opened = Selection();
	Outline<Folder> tree = folders.outline((folder) => folder.number, (folder) => folder.above, opened);
	show("closed", tree);
	tree.toggle(folders.keyAt(0));
	show("a is open", tree);
	tree.toggle(folders.keyAt(4));
	tree.toggle(folders.keyAt(2));
	show("a2 too", tree);
	Console.print(f"children: a {tree.hasChildren(folders.keyAt(0))}, b {tree.hasChildren(folders.keyAt(3))}, a4 is open {tree.isOpen(folders.keyAt(4))}");
	folders.insert(0, Folder(9, 3, "b9"));
	tree.toggle(folders.keyAt(4));
	show("one more under b", tree);
	tree.toggle(folders.keyAt(1));
	show("a is closed", tree);
	Console.print(f"a2 is at {tree.placeOf(folders.keyAt(3))}");

	StateRing<string> lines = StateRing<string>(4);
	Handle<string> first = lines.add("0");
	Handle<string> second = lines.add("1");
	for (i64 i = 2; i < 5; i += 1) {
		lines.add(f"{i}");
	}
	Console.print(f"ring: {lines[0]} to {lines[3]}, {lines.length}, the first at {lines.placeOf(first)}, the second at {lines.placeOf(second)}, the last at {lines.placeOf(lines.keyAt(3))}");
	Filtered<string> odd = lines.filtered((line) => line == "1" || line == "3");
	Console.print(f"odd: {odd.length}, {odd[1]}");
	lines.add("5");
	Console.print(f"odd: {odd.length}, {odd[0]}, the second at {odd.placeOf(second)}");
}
"""


RANDOM = """
import Library.Commands.Commands;
import Library.Core.Collections.Handle;
import Library.Core.Math.Random;
import Library.Core.Reactive.{Selection, StateList};

/// The same list as a plain one, which every change copies whole.
Vector<string> without(Vector<string> items, Vector<string> gone) {
	return items.filter((item) => !gone.contains(item));
}

void compare(string what, StateList<string> list, Vector<string> expected, Map<string, Handle<string>> keys) {
	bool isSame = list.length == expected.length;
	for (i64 i = 0; i < expected.length && isSame; i += 1) {
		Handle<string> key = keys[expected[i]] || Handle<string>();
		isSame = list[i] == expected[i] && list.keyAt(i) == key && list.placeOf(key) == i;
	}
	if (!isSame) {
		throw StateError(f"{what}: another list than expected");
	}
}

void main() {
	Random random = Random(7);
	Commands commands = Commands();
	StateList<string> list = commands.list<string>();
	Map<string, Handle<string>> keys = {};
	Vector<Vector<string>> steps = [[]];
	i64 made = 0;
	for (i64 round = 0; round < 400; round += 1) {
		Vector<string> now = steps[steps.length - 1];
		Selection some = Selection();
		Vector<string> chosen = [];
		for item in now {
			if (random.nextRange(0, 3) == 0) {
				chosen.push(item);
				some.add(keys[item] || Handle<string>());
			}
		}
		i64 at = random.nextRange(0, now.length + 1);
		Vector<string> next = [];
		i64 kind = random.nextRange(0, 5);
		if (kind <= 1 || chosen.isEmpty) {
			Vector<string> added = [];
			for (i64 i = random.nextRange(1, 9); i > 0; i -= 1) {
				made += 1;
				added.push(f"item {made}");
			}
			next = now.clone();
			next.extend(added);
			commands.transaction("add", () => { list.addAll(added); });
			for (i64 i = now.length; i < next.length; i += 1) {
				keys[next[i]] = list.keyAt(i);
			}
		} else if (kind == 2) {
			next = now.clone();
			commands.transaction("insert", () => {
				for (i64 i = random.nextRange(1, 7); i > 0; i -= 1) {
					made += 1;
					string one = f"item {made}";
					i64 place = random.nextRange(0, next.length + 1);
					next.insert(place, one);
					keys[one] = list.insert(place, one);
				}
			});
		} else if (kind == 3) {
			next = without(now, chosen);
			commands.transaction("remove", () => { list.remove(some); });
		} else {
			next = without(now.slice(0, at), chosen);
			next.extend(chosen);
			next.extend(without(now.sliceFrom(at), chosen));
			commands.transaction("move", () => { list.move(some, at); });
		}
		steps.push(next);
		compare(f"round {round}", list, next, keys);
		// Some steps back, and as many on again.
		i64 back = Math.min(random.nextRange(0, 6), steps.length - 1);
		for (i64 i = 1; i <= back; i += 1) {
			commands.undo();
			compare(f"round {round}, undo {i}", list, steps[steps.length - 1 - i], keys);
		}
		for (i64 i = back - 1; i >= 0; i -= 1) {
			commands.redo();
			compare(f"round {round}, redo {i}", list, steps[steps.length - 1 - i], keys);
		}
	}
	while (commands.undo()) {}
	Console.print(f"{made > 400} {list.length}");

	// A long list, whose keys lie in blocks: many keys at one place, at both ends and anywhere, and then almost all of them go.
	Vector<string> plain = [];
	for (i64 i = 0; i < 2500; i += 1) { plain.push(f"row {i}"); }
	StateList<string> rows = StateList<string>(plain);
	keys.clear();
	for (i64 i = 0; i < plain.length; i += 1) { keys[plain[i]] = rows.keyAt(i); }
	for (i64 round = 0; round < 6000; round += 1) {
		i64 kind = random.nextRange(0, round < 3000 ? 6 : 12);
		if (kind < 5) {
			i64 at = kind == 0 ? 0 : (kind == 1 ? plain.length : (kind < 4 ? Math.min(700, plain.length) : random.nextRange(0, plain.length + 1)));
			string one = f"new {round}";
			plain.insert(at, one);
			keys[one] = rows.insert(at, one);
		} else if (!plain.isEmpty) {
			i64 at = random.nextRange(0, plain.length);
			rows.removeItem(rows.keyAt(at));
			plain.removeAt(at);
		}
		if (round % 1000 == 999) {
			// Some that lie apart, few for the length of the list, go to another place.
			Selection some = Selection();
			Vector<string> chosen = [];
			for (i64 at = 100; at < plain.length; at += 900) {
				some.add(rows.keyAt(at));
				chosen.push(plain[at]);
			}
			rows.move(some, 50);
			Vector<string> next = without(plain.slice(0, 50), chosen);
			next.extend(chosen);
			next.extend(without(plain.sliceFrom(50), chosen));
			plain = next;
			compare(f"long list, round {round}", rows, plain, keys);
		}
	}
	i64 most = rows.length;
	while (rows.length > 3) {
		i64 at = random.nextRange(0, plain.length);
		rows.removeItem(rows.keyAt(at));
		plain.removeAt(at);
		if (plain.length % 500 == 3) { compare(f"{plain.length} rows are left", rows, plain, keys); }
	}
	rows.setAll([]);
	Console.print(f"{most > 2500} {rows.length} {rows.placeOf(keys["row 1"] || Handle<string>())}");
}
"""


# How much memory a list takes for each row: filled at once, and after many rows that came before the same one, the first of a block.
MEMORY = """
import Library.Core.Reactive.StateList;
import Library.System.ProcessMetrics;

void main() {
	Vector<i64> rows = [];
	for (i64 i = 0; i < ROWS; i += 1) { rows.push(i); }
	i64 before = ProcessMetrics.sample().rssBytes;
	StateList<i64> list = StateList<i64>();
	list.addAll(rows);
	i64 filled = ProcessMetrics.sample().rssBytes;
	for (i64 i = 0; i < ROWS / 4; i += 1) { list.insert(ROWS / 2 + i, i); }
	i64 more = ProcessMetrics.sample().rssBytes;
	Console.print((filled - before) / rows.length);
	Console.print((more - filled) / (list.length - rows.length));
}
"""


# How many objects a list makes while its length doubles, one item after the other, without undo and with it.
OBJECTS = """
import Library.Commands.Commands;
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.StateList;

void double(string what, StateList<i64> list) {
	for (i64 i = 0; i < ROWS; i += 1) { list.add(i); }
	i64 before = Runtime.allocationCount();
	for (i64 i = 0; i < ROWS / 2; i += 1) { list.add(i); }
	for (i64 i = 0; i < ROWS / 2; i += 1) { list.insert(i * 2, i); }
	Console.print(f"{what} {Runtime.allocationCount() - before}");
}

void main() {
	double("plain", StateList<i64>());
	Commands commands = Commands();
	StateList<i64> list = commands.list<i64>();
	commands.transaction("Fill", () => { double("undone", list); });
	Console.print(f"{commands.undo()} {list.length} {commands.redo()} {list.length}");
}
"""


class ListMemory(test_stdlib_ui.UiProgram):
    packages = ("Library.Core", "Library.System")

    def test_a_list_takes_little_more_memory_than_its_items(self):
        # An item is a number of 8 bytes here. The rest is its key, its place and its last change, and spare room while the list grows.
        filled, more = map(int, self._run_ui_prog(MEMORY.replace("ROWS", str(2 ** 17))))
        self.assertLess(filled, 100)
        self.assertLess(more, 500)


class StateLists(test_stdlib_ui.UiProgram):
    packages = ("Library.Core", "Library.Commands")

    def test_a_list_makes_no_objects_for_an_item(self):
        rows = 2 ** 13
        plain, undone, back = self._run_ui_prog(OBJECTS.replace("ROWS", str(rows)))
        for line in (plain, undone):
            # Only the blocks for many items at once, and the arrays that double.
            self.assertLess(int(line.split()[1]), rows / 64, line)
        self.assertEqual(back, f"true 0 true {rows * 2}")

    def test_random_changes_agree_with_a_plain_list(self):
        self.assertEqual(self._run_ui_prog(RANDOM), ["true 0", "true 0 -1"])

    def test_items_keep_their_keys_and_changes_are_undone(self):
        self.assertEqual(self._run_ui_prog(LISTS), [
            "inserted: xabcde, d is at 4, first selected b",
            "changed: xaBcDe",
            "moved to the end: xaceBD",
            "moved to the start: BDxace, c is at 4",
            "removed: xace, d is at -1, e",
            "a new key: true, d is at -1",
            "  shows abcd",
            "  shows ad",
            "  shows abcd",
            "back with their keys: 1, b",
            "  shows adbc",
            "  shows abcd",
            "  shows adbc",
            "  shows ad",
            "  shows adbc",
            "  shows dbc",
            "the place of a in the filtered list: -1, of b: 1",
            "  shows d33",
            "  shows dbc",
            "  shows d88",
            "  shows dbc",
            "  shows bcd",
            "runs 14, steps 0",
            "outside a command: refused, 4",
        ])

    def test_a_tree_is_rows_and_a_ring_loses_its_oldest(self):
        self.assertEqual(self._run_ui_prog(TREES), [
            "closed: a b c",
            "a is open: a -a2 -a4 b c",
            "a2 too: a -a2 --a2x -a4 b c",
            "children: a true, b false, a4 is open false",
            "one more under b: a -a2 --a2x -a4 b -b9 c",
            "a is closed: a b -b9 c",
            "a2 is at -1",
            "ring: 1 to 4, 4, the first at -1, the second at 0, the last at 3",
            "odd: 2, 3",
            "odd: 1, 3, the second at -1",
        ])


if __name__ == "__main__":
    unittest.main()
