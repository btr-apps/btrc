#!/usr/bin/env python3
"""The rows of a list. What 100,000 of them allocate while they scroll: nothing for a picture, and nothing for a new row. The backend does
nothing, so what counts is the library's own: the cells, their bindings, the texts and the layout. And where a person sees them in each
frame after some came, went or moved, in a list that has a spring."""

from __future__ import annotations

import unittest

import test_stdlib_ui
import test_ui_motion

ROWS = test_ui_motion.BACKEND.replace("public i64 shiftCount = 0;", "public i64 shiftCount = 0;\n\tpublic i64 written = 0;").replace(
    "self.told[handle] = dirtyMask;", "self.written += (dirtyMask & PROP_BIT_TEXT) != 0 ? 1 : 0;").replace(
    "import Library.UI.Motion.Spring;",
    "import Library.UI.Items.{Item, ItemLayout};\nimport Library.Core.Reactive.Selection;\nimport Library.Core.Math;") + """
struct Song {
	string title;
	string artist;
	i64 seconds;
}

View line(Item<Song> song) {
	return UI.row([UI.label(song.value.title), UI.label(song.value.artist), UI.spacer(), UI.label(f"{song.value.seconds / 60}:{song.value.seconds % 60}")]);
}

/// How far the list goes in a frame of each kind: with the wheel, in a fling that ends slowly, and with the bar.
f64 stepOf(i64 way, i64 frame) {
	return way == 0 ? 40.0 : way == 1 ? 300.0 * Math.pow(0.97, f64(frame)) : 15000.0;
}

void scroll(string name, i64 labels, @ui Function<View()> make) {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 400.0, 600.0, 60.0);
	try {
		View list = make();
		UI.window("Songs", 400, 600).body(list).mount(session.host);
		session.sync();
		Vector<string> found = [];
		for (i64 way = 0; way < 3; way += 1) {
			// The first ones make the room.
			for (i64 i = 0; i < 50; i += 1) { session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, stepOf(way, 0))); session.frame(FRAME, () => {}); }
			backend.written = 0;
			i64 before = Measure.allocations();
			for (i64 i = 0; i < 100; i += 1) { session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, stepOf(way, i))); session.frame(FRAME, () => {}); }
			i64 made = Measure.allocations() - before;
			// The wheel shows more than one new row in a frame, and the bar a whole page.
			bool isScrolled = backend.written / labels > (way == 2 ? 1000 : 100);
			found.push(f"{way == 0 ? "wheel" : way == 1 ? "fling" : "bar"} {made} {isScrolled}");
		}
		Console.print(f"{name}: {string.join(found, ", ")}");
	} finally { session.close(); }
}

void main() {
	Vector<string> names = [];
	Vector<Song> songs = [];
	for (i64 i = 0; i < 100000; i += 1) {
		names.push(f"Song {i}");
		songs.push(Song(f"Song {i}", f"Artist {i % 100}", 100 + i % 300));
	}
	StateList<string> titles = StateList<string>(names);
	StateList<Song> all = StateList<Song>(songs);
	Selection chosen = Selection();
	scroll("a label", 1, () => UI.items<string>(titles, (song) => UI.label(song.value), ItemLayout.Rows(24.0)));
	scroll("with a selection", 1, () => UI.items<string>(titles, (song) => UI.label(song.value), ItemLayout.Rows(24.0), selection = chosen));
	scroll("three labels, one written", 3, () => UI.items<Song>(all, (song) => line(song), ItemLayout.Rows(24.0)));
	scroll("fitted rows", 1, () => UI.items<string>(titles, (song) => UI.label(song.value), ItemLayout.FittedRows(24.0)));
	scroll("the system's rows", 3, () => UI.items<Song>(all, (song) => line(song)));
}
"""

GLIDES = test_ui_motion.BACKEND.replace(
    "import Library.UI.Motion.Spring;", "import Library.Core.Reactive.Selection;\nimport Library.UI.Items.ItemLayout;\nimport Library.UI.Motion.Spring;") + """
class Shown {
	public const Told backend;
	public const UISession session;
	public const StateList<string> songs;
	public const Vector<View> cells;
	public const View list;

	/// A list of `count` songs in a window that shows ten rows, each 20 points high.
	public Shown(i64 count, ItemLayout layout, bool glides) {
		Vector<string> names = [];
		for (i64 i = 0; i < count; i += 1) { names.push(f"{i}"); }
		StateList<string> songs = StateList<string>(names);
		Vector<View> cells = [];
		View list = UI.items<string>(songs, (song) => {
			View cell = UI.label(song.value);
			cells.push(cell);
			return cell;
		}, layout);
		Told backend = Told();
		self.songs = songs;
		self.cells = cells;
		self.list = glides ? list.animate() : list;
		self.backend = backend;
		self.session = UISession.withBackend(backend, 100.0, 200.0, 120.0);
		UI.window("Songs", 100, 200).body(self.list).mount(self.session.host);
		self.session.sync();
		rest(self.session, self.backend);
	}

	/// Where a person sees the row of a song now, and how clearly.
	public string at(string song) {
		for cell in self.cells {
			if (self.session.tree.isValid(cell.handle) && self.session.tree.isVisible(cell.handle) && self.session.tree.textOf(cell.handle) == song) {
				Rect? place = self.session.host.layout.frame.rectOf(self.session.tree, cell.handle);
				Point away = self.backend.shifts[cell.handle] || Point();
				f64 opacity = self.session.tree.opacityOf(cell.handle);
				string faded = opacity == 1.0 ? "" : opacity == 0.0 ? " clear" : " faded";
				i64 across = i64(Math.round((place.x || 0.0) + away.x));
				return f"{across == 0 ? "" : f"{across},"}{Math.round((place.y || -1.0) + away.y)}{faded}";
			}
		}
		return "-";
	}

	/// Where these songs are in the first frame after a change, in the middle of the way, and at the end.
	public void show(string change, Vector<string> songs) {
		self.session.sync();
		string first = string.join(songs.map((song) => self.at(song)), " ");
		for (i64 i = 0; i < 8; i += 1) { self.session.frame(FRAME, () => {}); }
		string middle = string.join(songs.map((song) => self.at(song)), " ");
		rest(self.session, self.backend);
		string end = string.join(songs.map((song) => self.at(song)), " ");
		Console.print(f"{change}: {first} | {middle} | {end}");
	}
}

/// Takes the song at `index` to `to`, as a person does who drags its row.
void take(StateList<string> songs, i64 index, i64 to) {
	Selection one = Selection();
	one.set<string>(songs.keyAt(index));
	songs.move(one, to);
}

void main() {
	Shown rows = Shown(100, ItemLayout.Rows(20.0), true);
	StateList<string> songs = rows.songs;
	rows.show("at first", ["0", "9"]);
	songs.removeItem(songs.keyAt(2));
	rows.show("one goes", ["1", "2", "3", "9", "12"]);
	Handle<string> made = songs.insert(1, "new");
	rows.show("one comes", ["0", "new", "1", "9"]);
	songs.removeItem(made);
	rows.show("and goes", ["0", "new", "1", "9"]);
	take(songs, 1, 5);
	rows.show("one moves down", ["1", "3", "5", "6"]);
	take(songs, 4, 50);
	rows.show("one moves out", ["1", "6", "7"]);
	i64 now = 0;
	for (i64 i = 0; i < songs.length; i += 1) { now = songs[i] == "1" ? i : now; }
	take(songs, now, 0);
	rows.show("and back in", ["0", "1", "3"]);

	// Another change on the way: all go on from where they are seen.
	songs.insert(0, "first");
	rows.session.sync();
	for (i64 i = 0; i < 6; i += 1) { rows.session.frame(FRAME, () => {}); }
	string then = rows.at("1");
	songs.insert(0, "second");
	rows.session.sync();
	Console.print(f"on the way: {then == rows.at("1")}, {rows.session.tree.isLeaving(rows.cells[0].handle)}");
	i64 before = Measure.allocations();
	for (i64 i = 0; i < 20; i += 1) { rows.session.frame(FRAME, () => {}); }
	i64 used = Measure.allocations() - before;
	Console.print(f"allocations in 20 frames of it: {used}");
	rows.show("at rest", ["second", "first", "1"]);

	// What a person scrolls comes at once, also while rows glide.
	songs.removeItem(songs.keyAt(1));
	rows.session.sync();
	string there = rows.at("3");
	rows.session.dispatchEvent(UISyntheticEvent.Scroll(rows.list.handle, 0.0, 10.0));
	rows.session.sync();
	rows.show(f"scrolled by 10 from {there}", ["3", "4"]);

	// Everything goes, and other songs come.
	songs.setAll(["a", "b"]);
	rows.show("other songs", ["3", "a", "b"]);
	songs.setAll([]);
	rows.show("nothing left", ["a", "b"]);
	songs.addAll(["c", "d"]);
	rows.show("and new ones", ["c", "d"]);
	rows.backend.isCalm = true;
	rows.session.readColorsAgain();
	songs.insert(0, "e");
	rows.show("less motion", ["e", "c"]);
	rows.session.close();

	Shown fitted = Shown(100, ItemLayout.FittedRows(20.0), true);
	string high = fitted.at("3");
	fitted.songs.removeItem(fitted.songs.keyAt(1));
	fitted.show(f"fitted rows, from {high}", ["0", "1", "2", "3"]);
	fitted.session.close();
	Shown grid = Shown(100, ItemLayout.Grid(40.0), true);
	grid.songs.removeItem(grid.songs.keyAt(0));
	grid.show("a grid", ["0", "1", "2", "7", "8", "9"]);
	grid.session.close();
	Shown plain = Shown(100, ItemLayout.Rows(20.0), false);
	plain.songs.removeItem(plain.songs.keyAt(2));
	plain.show("without a spring", ["1", "2", "3"]);
	plain.session.close();
}
"""


class Rows(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_a_new_row_allocates_nothing(self):
        kinds = ["a label", "with a selection", "three labels, one written", "fitted rows", "the system's rows"]
        self.assertEqual(self._run_ui_prog(ROWS), [f"{kind}: wheel 0 true, fling 0 true, bar 0 true" for kind in kinds])

    def test_the_rows_of_a_list_with_a_spring_go_to_their_places(self):
        """Each line has where a person sees these rows in the first frame after a change, on the way, and at the end. The first frame shows
        them where they were, so nothing jumps, and a frame on the way allocates nothing."""
        self.assertEqual(self._run_ui_prog(GLIDES), [
            "at first: 0 180 | 0 180 | 0 180",
            "one goes: 20 40 60 180 240 | 20 40 faded 52 172 232 | 20 - 40 160 220",
            "one comes: 0 20 clear 20 160 | 0 20 faded 28 168 | 0 20 40 180",
            "and goes: 0 20 40 180 | 0 20 faded 32 172 | 0 - 20 160",
            "one moves down: 20 40 80 100 | 44 32 72 100 | 80 20 60 100",
            "one moves out: 80 100 120 | 129 faded 92 112 | - 80 100",
            "and back in: 0 -20 clear 20 | 8 -12 faded 28 | 20 0 40",
            "on the way: true, false",
            "allocations in 20 frames of it: 0",
            "at rest: -3 faded 16 faded 36 | -1 faded 19 faded 39 | 0 20 40",
            "scrolled by 10 from 80: 70 90 | 62 82 | 50 70",
            "other songs: - 0 20 | - 0 20 | - 0 20",
            "nothing left: 0 20 | 0 faded 20 faded | - -",
            "and new ones: 0 clear 20 clear | 0 faded 20 faded | 0 20",
            "less motion: 0 20 | 0 20 | 0 20",
            "fitted rows, from 54: 0 18 36 54 | 0 18 faded 29 47 | 0 - 18 36",
            "a grid: 0 50,0 50 50,150 200 50,200 | 0 faded 30,0 20,30 30,150 20,180 30,200 | - 0 50,0 150 50,150 200",
            "without a spring: 20 - 40 | 20 - 40 | 20 - 40"])


if __name__ == "__main__":
    unittest.main()
