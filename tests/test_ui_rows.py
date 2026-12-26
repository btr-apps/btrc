#!/usr/bin/env python3
"""What a list of 100,000 rows allocates while it scrolls: nothing for a picture, and nothing for a new row. The backend does nothing, so
what counts is the library's own: the cells, their bindings, the texts and the layout. A backend has to keep that for its own part."""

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


class Rows(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_a_new_row_allocates_nothing(self):
        kinds = ["a label", "with a selection", "three labels, one written", "fitted rows", "the system's rows"]
        self.assertEqual(self._run_ui_prog(ROWS), [f"{kind}: wheel 0 true, fling 0 true, bar 0 true" for kind in kinds])


if __name__ == "__main__":
    unittest.main()
