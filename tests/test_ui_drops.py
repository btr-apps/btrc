"""What a person drags over a window, what a view does with it, and what a backend has to do for that."""

import tempfile
import unittest
from pathlib import Path

import test_stdlib_ui
import test_ui_contract

HEAD = test_ui_contract.RENEWED[:test_ui_contract.RENEWED.index("void main()")].replace(
    "import Library.Core.Reactive.{State, StateList};", "import Library.Core.Reactive.{Selection, State, StateList};").replace(
    "import Library.UI.Input.Keymap;", "import Library.Core.Text.JSON;\nimport Library.UI.Input.{Drop, HeldKeys, Keymap};").replace(
    "import Library.Core.Text.JSON;\n", "").replace(
    "import Library.UI.Layout.{", "import Library.UI.Items.ItemLayout;\nimport Library.UI.Layout.{").replace(
    "Tree.{ControlHost, Session, ViewTree}", "Tree.{ControlHost, Drops, Session, ViewTree}") + """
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

string titlesIn(StateList<string> list) {
	string all = "";
	for (i64 i = 0; i < list.length; i += 1) { all += list.get(i); }
	return all;
}
"""

FILES = HEAD + """
/// Drags `offer` to the middle of `view`, and says what would happen to it there.
void hover(Told backend, UISession session, Vector<View> views, string what, DragOffer offer, View view) {
	DropEffect effect = session.dragOver(middleOf(session, view), offer);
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
		View photos = UI.column([UI.label("Photos")]).height(80.0).takesFiles((drop) => {
			for file in drop.files { names.add(file.name); }
			Console.print(f"at {drop.at.x} {drop.at.y}, before {drop.index}");
		}, ["png", "jpg"], "Add Photos");
		View text = UI.label("Note").height(40.0).takesText((drop) => { note.value = drop.text; });
		View closed = UI.column([UI.label("Closed")]).height(40.0).takesFiles((_drop) => { Console.print("closed"); }).enabled(false);
		View all = UI.column([photos, text, closed]).takesFiles((drop) => { Console.print(f"the window gets {drop.files.length}"); });
		UI.window("Drops", 400.0, 300.0).body(UI.layers([all, UI.dialog(UI.label("Sure?"), isAsking)])).mount(session.host);
		session.sync();
		Vector<View> views = [photos, text, closed, all];
		lit(backend, session, views);
		DragOffer pictures = DragOffer(2, ["png", "txt"]);
		DragOffer unknown = DragOffer(1);
		DragOffer papers = DragOffer(1, ["pdf"]);
		DragOffer words = DragOffer(0, [], true);
		hover(backend, session, views, "pictures", pictures, photos);
		hover(backend, session, views, "unknown", unknown, photos);
		hover(backend, session, views, "papers", papers, photos);
		hover(backend, session, views, "words", words, photos);
		hover(backend, session, views, "words", words, text);
		hover(backend, session, views, "pictures", pictures, closed);
		session.dragLeft();
		session.sync();
		Console.print(f"left:{lit(backend, session, views)}");
		isAsking.value = true;
		session.sync();
		Console.print(f"behind a dialog: {session.dragOver(middleOf(session, photos), pictures)}");
		isAsking.value = false;
		session.sync();
		bool isTaken = session.dispatchEvent(UISyntheticEvent.DropOn(photos.handle, Point(10.0, 20.0), ["/a/Sunset.PNG", "/a/notes.txt", "/a/b.jpg"]));
		Console.print(f"{isTaken}: {names.length} photos, undo {session.commands.undoLabel}");
		session.commands.undo();
		Console.print(f"{names.length} photos");
		session.dispatchEvent(UISyntheticEvent.DropOn(text.handle, Point(5.0, 5.0), [], "Hello"));
		Console.print(note.value);
		Console.print(session.dispatchEvent(UISyntheticEvent.DropOn(text.handle, Point(5.0, 5.0), ["/a/b.pdf"])));
	} finally { session.close(); }
}
"""

LISTS = HEAD + """
void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 400.0, 60.0);
	try {
		StateList<string> songs = session.commands.list<string>();
		StateList<string> other = session.commands.list<string>();
		StateList<i64> numbers = StateList<i64>();
		numbers.add(1);
		for title in ["a", "b", "c", "d", "e", "f"] { songs.add(title); }
		Selection chosen = Selection();
		View list = UI.items<string>(songs, (song) => UI.label(song.value).gives(() => Dragged.items<string>(chosen)), ItemLayout.Rows(20.0), chosen).takesItems<string>((drop) => {
			songs.move(drop.items, drop.index);
		}, "Move Songs");
		View copies = UI.items<string>(other, (song) => UI.label(song.value), ItemLayout.Rows(20.0)).takesItems<string>((drop) => {
			for (i64 i = 0; i < drop.items.length; i += 1) {
				string? title = songs.item(Handle<string>(drop.items.keyAt(i)));
				if (title != null) { other.insert(drop.index, title); }
			}
			if (!drop.isCopy) { songs.remove(drop.items); }
		});
		View counts = UI.items<i64>(numbers, (number) => UI.label(f"{number.value}").gives(() => Dragged.item<i64>(number.key)), ItemLayout.Rows(20.0));
		UI.window("Songs", 200.0, 400.0).body(UI.column([list.height(100.0), copies.height(100.0), counts.height(100.0)])).mount(session.host);
		session.sync();
		Rect place = session.host.layout.frame.rectOf(session.tree, list.handle) || Rect();
		DragOffer nothing = DragOffer();
		// The second song isn't selected, so it's selected when it's dragged.
		Dragged? what = session.beginDrag(Point(place.centerX, place.y + 30.0));
		Console.print(f"{what != null}, {chosen.length} selected, for others {what?.isForOthers}");
		Vector<f64> heights = [2.0, 12.0, 28.0, 32.0, 72.0];
		for y in heights {
			DropEffect effect = session.dragOver(Point(place.centerX, place.y + y), nothing);
			i64 before = session.tree.nodeCount;
			session.sync();
			Console.print(f"{y}: {effect}, the list itself{lit(backend, session, [list])}, {before} nodes");
		}
		// The pointer rests at the lower edge, and the list scrolls by itself.
		session.dragOver(Point(place.centerX, place.bottom - 1.0), nothing);
		for (i64 i = 0; i < 60; i += 1) { session.frame(1.0 / 60.0, () => {}); }
		Console.print(f"scrolled {session.tree.viewportScrollYOf(list.handle)}");
		session.drop(Point(place.centerX, place.bottom - 1.0), nothing);
		Console.print(f"{titlesIn(songs)}, undo {session.commands.undoLabel}");
		session.commands.undo();
		Console.print(titlesIn(songs));
		Point below = middleOf(session, copies);
		session.beginDrag(Point(place.centerX, place.y + 10.0));
		Console.print(f"{session.dragOver(below, nothing)}, with Ctrl {session.dragOver(below, nothing, HeldKeys(ctrl = true))}");
		session.drop(below, nothing, held = HeldKeys(ctrl = true));
		session.beginDrag(Point(place.centerX, place.y + 10.0));
		session.drop(below, nothing);
		Console.print(f"{titlesIn(songs)} and {titlesIn(other)}");
		// A number is no song.
		session.beginDrag(Point(place.centerX, middleOf(session, counts).y - 45.0));
		Console.print(session.dragOver(below, nothing));
		session.endDrag();
		Console.print(session.dragOver(below, nothing));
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
		View list = UI.items<i64>(numbers, (number) => UI.label(f"{number.value}"), ItemLayout.Rows(20.0)).takesFiles((_drop) => {});
		UI.window("Numbers", 200.0, 400.0).body(list).mount(session.host);
		session.sync();
		DragOffer offer = DragOffer(10000, ["png"]);
		for (i64 round = 0; round < 2; round += 1) {
			i64 before = Measure.allocations();
			for (i64 i = 0; i < 200; i += 1) {
				session.dragOver(Point(100.0, 40.0 + f64(i)), offer);
				session.sync();
			}
			if (round == 1) { Console.print(f"{Measure.allocations() - before} objects"); }
		}
	} finally { session.close(); }
}
"""


class Drops(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_a_view_takes_what_it_says(self):
        """The view in front goes first, a disabled one and one behind a dialog take nothing, and a drop is one step for undo."""
        self.assertEqual(self._run_ui_prog(FILES), [
            "pictures: Copy, on 0", "unknown: Copy, nothing", "papers: Copy, off 0 on 3", "words: None, off 3", "words: Copy, on 1", "pictures: Copy, off 1 on 3",
            "left: off 3", "behind a dialog: None", "at 10 20, before 0", "true: 2 photos, undo Add Photos", "0 photos", "Hello", "the window gets 1", "true"])

    def test_items_move_in_a_list_and_to_another_one(self):
        lines = self._run_ui_prog(LISTS)
        self.assertEqual(lines[0], "true, 1 selected, for others false")
        self.assertEqual([line.split(", ")[:2] for line in lines[1:6]], [[f"{y}: Move", "the list itself nothing"] for y in (2, 12, 28, 32, 72)])
        self.assertEqual(len({line.split(", ")[2] for line in lines[2:6]}), 1, lines)
        self.assertEqual(lines[6:], [
            "scrolled 20", "acdefb, undo Move Songs", "abcdef", "Move, with Ctrl Copy", "bcdef and aa", "None", "None"])

    def test_a_drag_over_a_long_list_makes_no_object(self):
        self.assertEqual(self._run_ui_prog(COUNTED), ["0 objects"])


if __name__ == "__main__":
    unittest.main()
