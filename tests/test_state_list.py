"""StateList, Selection and Filtered: keys that stay with their items, what is followed, and undo."""

import unittest

import test_stdlib_ui

LISTS = """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Core.Reactive.{Bindings, Selection, State, StateList};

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


if __name__ == "__main__":
    unittest.main()
