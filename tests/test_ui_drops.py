"""What a person drags over a window, what a view does with it, and what a backend has to do for that."""

import tempfile
import unittest
from pathlib import Path

import test_stdlib_ui
import test_ui_contract

HEAD = test_ui_contract.RENEWED[:test_ui_contract.RENEWED.index("void main()")].replace(
    "import Library.Core.Reactive.{State, StateList};", "import Library.Core.Reactive.{Selection, State, StateList};\nimport Library.System.PickedFile;").replace(
    "import Library.UI.Input.Keymap;", "import Library.Core.Text.JSON;\nimport Library.UI.Input.{Drop, HeldKeys, Keymap};").replace(
    "import Library.Core.Text.JSON;\n", "").replace(
    "import Library.UI.Layout.{", "import Library.UI.Items.ItemLayout;\nimport Library.UI.Layout.{").replace(
    "Tree.{ControlHost, Session, ViewTree}", "Tree.{ControlHost, Drops, Session, ViewTree}")
# The head may name the commands already, for the windows of its own tests.
HEAD = (HEAD.replace("import Library.Commands.{Command, Commands};", "import Library.Commands.{Command, CommandJournal, Commands, Content};")
        if "import Library.Commands.{Command, Commands};" in HEAD else
        ("" if "import Library.Commands" in HEAD else "import Library.Commands.{Command, CommandJournal, Commands, Content};\n") + HEAD) + """
Point middleOf(UISession session, View view) {
	return (session.host.layout.frame.rectOf(session.tree, view.handle) || Rect()).center;
}

/// What the backend has heard of the views that take a drag, and which one does now.
string lit(Told backend, UISession session, Vector<View> views) {
	string all = "";
	for (i64 i = 0; i < views.length; i += 1) {
		u64 told = backend.told[views[i].handle] || 0;
		if ((told & PROP_BIT_DROP_TARGET) != 0) {
			all += isDropTarget(session.tree, views[i].handle) ? f" on {i}" : f" off {i}";
		}
	}
	backend.told.clear();
	return all.isEmpty ? " nothing" : all;
}

/// What a job finds at `paths`.
Vector<PickedFile> filesAt(Vector<string> paths) {
	return paths.map<PickedFile>((path) => factsOf(path).file());
}

string titlesIn(StateList<string> list) {
	string all = "";
	for (i64 i = 0; i < list.length; i += 1) { all += list.get(i); }
	return all;
}
"""

FILES = HEAD + """
/// Drags `offer` to the middle of `view`, and says what would happen to it there.
void hover(Told backend, UISession session, Vector<View> views, string what, ContentOffer offer, View view) {
	DropEffect effect = session.drops.over(middleOf(session, view), offer);
	session.sync();
	Console.print(f"{what}: {effect},{lit(backend, session, views)}");
}

void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 400.0, 300.0, 60.0);
	try {
		StateList<string> names = session.commands.list<string>();
		State<string> note = State("");
		State<bool> isAsking = State(false);
		State<bool> isOpen = State(true);
		Command add = session.commands.receive("photos.add", "Add Photos", [ContentType.files(["png", ".JPG"])], (given) => {
			for file in given.files { names.add(file.name); }
			Console.print(f"at {given.x} {given.y}, before {given.index || -1}");
		}, isEnabled = () => isOpen.value);
		Command write = session.commands.receive("note.set", "Write", [ContentType.text()], (given) => { note.value = given.text; });
		Command one = session.commands.receive("file.one", "Take One", [ContentType.files(several = false)], (_given) => { Console.print("one"); });
		Command any = session.commands.receive("file.any", "Take Files", [ContentType.files()], (given) => { Console.print(f"the window gets {given.files.length}"); });
		View photos = UI.column([UI.label("Photos")]).height(80.0).takes(add);
		View text = UI.label("Note").height(40.0).takes(write).takes(one);
		View closed = UI.column([UI.label("Closed")]).height(40.0).takes(one).enabled(false);
		View all = UI.column([photos, text, closed]).takes(any);
		UI.window("Drops", 400.0, 300.0).body(UI.layers([all, UI.dialog(UI.label("Sure?"), isAsking)])).mount(session.host);
		session.sync();
		Vector<View> views = [photos, text, closed, all];
		lit(backend, session, views);
		ContentOffer pictures = ContentOffer(2, ["png", "txt"]);
		ContentOffer unknown = ContentOffer(1);
		ContentOffer papers = ContentOffer(1, ["pdf"]);
		ContentOffer words = ContentOffer(0, [], true);
		hover(backend, session, views, "pictures", pictures, photos);
		hover(backend, session, views, "unknown", unknown, photos);
		hover(backend, session, views, "papers", papers, photos);
		hover(backend, session, views, "words", words, photos);
		hover(backend, session, views, "words", words, text);
		hover(backend, session, views, "papers", papers, text);
		hover(backend, session, views, "two files", pictures, text);
		hover(backend, session, views, "pictures", pictures, closed);
		session.drops.leave();
		session.sync();
		Console.print(f"left:{lit(backend, session, views)}");
		isAsking.value = true;
		session.sync();
		Console.print(f"behind a dialog: {session.drops.over(middleOf(session, photos), pictures)}");
		isAsking.value = false;
		isOpen.value = false;
		session.sync();
		// A command that can't run now takes nothing, so the view around it does.
		lit(backend, session, views);
		hover(backend, session, views, "the command can't run", pictures, photos);
		isOpen.value = true;
		session.sync();
		bool isTaken = session.dispatchEvent(UISyntheticEvent.DropOn(photos.handle, Point(10.0, 20.0), filesAt(["/a/Sunset.PNG", "/a/notes.txt", "/a/b.jpg"])));
		JournalEntry last = session.commands.journal[session.commands.journal.length - 1];
		Console.print(f"{isTaken}: {names.length} photos, undo {session.commands.undoLabel}, {last.command} {last.arguments}");
		session.commands.undo();
		Console.print(f"{names.length} photos");
		session.dispatchEvent(UISyntheticEvent.DropOn(text.handle, Point(5.0, 5.0), [], "Hello"));
		Console.print(note.value);
		Console.print(session.dispatchEvent(UISyntheticEvent.DropOn(text.handle, Point(5.0, 5.0), filesAt(["/a/b.pdf"]))));
	} finally { session.close(); }
}
"""

LISTS = HEAD + """
void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 400.0, 60.0);
	try {
		StateList<string> songs = session.commands.list<string>(["a", "b", "c", "d", "e", "f"]);
		StateList<string> other = session.commands.list<string>();
		StateList<i64> numbers = StateList<i64>();
		numbers.add(1);
		Selection chosen = Selection();
		Command move = session.commands.receive("songs.move", "Move Songs", [ContentType.items<string>()], (given) => {
			if (given.isCopy) { Console.print("a copy"); } else { songs.move(given.items<string>(), given.index || songs.length); }
		});
		Command copy = session.commands.receive("songs.copy", "Copy Songs", [ContentType.items<string>()], (given) => {
			Selection items = given.items<string>();
			for (i64 i = 0; i < items.length; i += 1) {
				string? title = songs.item(Handle<string>(items.keyAt(i)));
				if (title != null) { other.insert(given.index || other.length, title); }
			}
			Console.print(f"copy {given.isCopy}");
		});
		View list = UI.items<string>(songs, (song) => UI.label(song.value).gives(() => Content.ofItems<string>(chosen).withText(() => song.value)), ItemLayout.Rows(20.0), chosen).takes(move, DropSource.Here);
		View copies = UI.items<string>(other, (song) => UI.label(song.value).gives(() => Content.ofItem<string>(song.key)), ItemLayout.Rows(20.0)).takes(copy);
		View counts = UI.items<i64>(numbers, (number) => UI.label(f"{number.value}").gives(() => Content.ofItem<i64>(number.key)), ItemLayout.Rows(20.0));
		UI.window("Songs", 200.0, 400.0).body(UI.column([list.height(100.0), copies.height(100.0), counts.height(100.0)])).mount(session.host);
		session.sync();
		Rect place = session.host.layout.frame.rectOf(session.tree, list.handle) || Rect();
		ContentOffer nothing = ContentOffer();
		Content empty = Content.ofFiles([]);
		// The second song isn't selected, so it's selected when it's dragged.
		Content? what = session.drops.begin(Point(place.centerX, place.y + 30.0));
		Console.print(f"{what != null}, {chosen.length} selected, for others {what.isForOthers}");
		Vector<f64> heights = [2.0, 12.0, 28.0, 32.0, 72.0];
		for y in heights {
			DropEffect effect = session.drops.over(Point(place.centerX, place.y + y), nothing);
			i64 before = session.tree.nodeCount;
			session.sync();
			Console.print(f"{y}: {effect}, the list itself{lit(backend, session, [list])}, {before} nodes");
		}
		// The pointer rests at the lower edge, and the list scrolls by itself.
		session.drops.over(Point(place.centerX, place.bottom - 1.0), nothing);
		for (i64 i = 0; i < 60; i += 1) { session.frame(1.0 / 60.0, () => {}); }
		Console.print(f"scrolled {session.tree.viewportScrollYOf(list.handle)}");
		session.drops.drop(Point(place.centerX, place.bottom - 1.0), empty);
		Console.print(f"{titlesIn(songs)}, undo {session.commands.undoLabel}");
		session.commands.undo();
		session.sync();
		Console.print(titlesIn(songs));
		Point below = middleOf(session, copies);
		session.drops.begin(Point(place.centerX, place.y + 10.0));
		Console.print(f"{session.drops.over(below, nothing)}, with Ctrl {session.drops.over(below, nothing, HeldKeys(ctrl = true))}");
		session.drops.drop(below, empty);
		session.drops.begin(Point(place.centerX, place.y + 10.0));
		Console.print(f"{session.drops.over(Point(place.centerX, place.y + 50.0), nothing, HeldKeys(ctrl = true))}");
		session.drops.drop(Point(place.centerX, place.y + 50.0), empty, HeldKeys(ctrl = true));
		Console.print(f"{titlesIn(songs)} and {titlesIn(other)}");
		// The first list only changes its own order.
		session.drops.begin(Point(below.x, below.y - 40.0));
		Console.print(f"{session.drops.over(Point(place.centerX, place.y + 30.0), nothing)}");
		session.drops.end();
		// Without a mouse: Alt and the arrows run the same command.
		session.host.setFocus(list.handle);
		chosen.set<string>(songs.keyAt(1));
		chosen.add<string>(songs.keyAt(2));
		Vector<string> keys = ["Alt+Down", "Alt+Down", "Alt+Up", "Alt+Up", "Alt+Up", "Alt+Up", "Alt+Left"];
		string orders = "";
		for each in keys {
			bool isUsed = session.dispatchEvent(UISyntheticEvent.KeyPress(each));
			session.sync();
			orders += f" {titlesIn(songs)}{isUsed ? "" : "!"}";
		}
		Console.print(f"keys:{orders}, undo {session.commands.undoLabel}");
		// A number is no song.
		session.drops.begin(Point(place.centerX, middleOf(session, counts).y - 45.0));
		Console.print(f"{session.drops.over(below, nothing)}");
		session.drops.end();
		Console.print(f"{session.drops.over(below, nothing)}");
	} finally { session.close(); }
}
"""

COUNTED = HEAD.replace("import Library.UI.Backends", "import Library.Testing.Measure;\nimport Library.UI.Backends", 1) + """
void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 400.0, 60.0);
	try {
		StateList<i64> numbers = StateList<i64>();
		for (i64 i = 0; i < 100000; i += 1) { numbers.add(i); }
		View list = UI.items<i64>(numbers, (number) => UI.label(f"{number.value}"), ItemLayout.Rows(20.0)).takes(session.commands.receive("add", "Add", [ContentType.files(["png"])], (_given) => {}));
		UI.window("Numbers", 200.0, 400.0).body(list).mount(session.host);
		session.sync();
		ContentOffer offer = ContentOffer(10000, ["png"]);
		for (i64 round = 0; round < 2; round += 1) {
			i64 before = Measure.allocations();
			for (i64 i = 0; i < 200; i += 1) {
				session.drops.over(Point(100.0, 40.0 + f64(i)), offer);
				session.sync();
			}
			if (round == 1) { Console.print(f"{Measure.allocations() - before} objects"); }
		}
	} finally { session.close(); }
}
"""


class Drops(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_a_view_takes_what_its_command_takes(self):
        """The view in front goes first. A disabled one, one behind a dialog and one whose command can't run take nothing. A drop is one step for
        undo, and the journal has the names of the files and not where they are."""
        self.assertEqual(self._run_ui_prog(FILES), [
            "pictures: DropEffect.Copy, on 0", "unknown: DropEffect.Copy, nothing", "papers: DropEffect.Copy, off 0 on 3", "words: DropEffect.None, off 3",
            "words: DropEffect.Copy, on 1", "papers: DropEffect.Copy, nothing", "two files: DropEffect.Copy, off 1 on 3", "pictures: DropEffect.Copy, nothing",
            "left: off 3", "behind a dialog: DropEffect.None", "the command can't run: DropEffect.Copy, on 3", "at 10 20, before -1",
            'true: 2 photos, undo Add Photos, photos.add {"copy": true, "files": ["Sunset.PNG", "b.jpg"], "x": 10.0, "y": 20.0}', "0 photos", "Hello", "one", "true"])

    def test_items_move_in_their_list_and_are_copied_to_another_one(self):
        """Alt and the arrows run the same command without a mouse."""
        lines = self._run_ui_prog(LISTS)
        self.assertEqual(lines[0], "true, 1 selected, for others true")
        self.assertEqual([line.split(", ")[:2] for line in lines[1:6]], [[f"{y}: DropEffect.Move", "the list itself nothing"] for y in (2, 12, 28, 32, 72)])
        self.assertEqual(len({line.split(", ")[2] for line in lines[2:6]}), 1, lines)
        self.assertEqual(lines[6:], [
            "scrolled 20", "acdefb, undo Move Songs", "abcdef", "DropEffect.Copy, with Ctrl DropEffect.Copy", "copy true", "DropEffect.Copy", "a copy",
            "abcdef and b", "DropEffect.None", "keys: adbcef adebcf adbcef abcdef bcadef bcadef bcadef!, undo Move Songs", "DropEffect.None", "DropEffect.None"])

    def test_a_drag_over_a_long_list_makes_no_object(self):
        self.assertEqual(self._run_ui_prog(COUNTED), ["0 objects"])


if __name__ == "__main__":
    unittest.main()
