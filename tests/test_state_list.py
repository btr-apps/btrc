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
	plain.change(selection, (each) => each.toUpperAscii());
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
		songs.change(chosen, (song) => song.toUpperAscii());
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


class StateLists(test_stdlib_ui.UiProgram):
    packages = ("Library.Core", "Library.Commands")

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
