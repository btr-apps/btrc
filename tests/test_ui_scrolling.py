"""What a scroll moves, what stays in place, and what it costs.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_scrolling.py
"""

from __future__ import annotations

import subprocess
import unittest

from test_testing_tools import UI, Programs, build


LONG = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Filtered, Outline, Selection, StateList, StateRing};
import Library.Testing.Measure;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.FrameBuffer;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// Scrolls a view from its start to its end and back in `frames` frames each way, and prints how many of them allocated.
/// The first `uncounted` of them may allocate.
void scrollThrough(string name, UISession session, View shown, bool sideways, f64 length, i64 frames, i64 uncounted = 0) {
	UI.window("Songs", 320, 200).body(shown).mount(session.host);
	FrameBuffer frame = FrameBuffer();
	session.sync();
	session.captureFrame(frame);
	Handle<View> view = shown.handle;
	f64 step = length / f64(frames);
	UISyntheticEvent on = UISyntheticEvent.Scroll(view, sideways ? step : 0.0, sideways ? 0.0 : step);
	UISyntheticEvent back = UISyntheticEvent.Scroll(view, sideways ? -step : 0.0, sideways ? 0.0 : -step);
	i64 moved = 0;
	i64 allocating = 0;
	i64 most = 0;
	for (i64 i = 0; i < frames * 2; i += 1) {
		i64 before = Measure.allocations();
		moved += session.dispatchEvent(i < frames ? on : back) ? 1 : 0;
		session.captureFrame(frame);
		i64 made = Measure.allocations() - before;
		if (i >= uncounted) {
			allocating += made > 0 ? 1 : 0;
			most = Math.max(most, made);
		}
	}
	Console.print(f"{name}: {moved > frames} {allocating} frames allocated, {most} at most");
}

i32 main(Vector<string> args) {
	string shown = args[1];
	i64 rows = shown == "log" ? 1024 : 100000;
	Vector<string> songs = Vector<string>();
	for (i64 i = 0; i < rows; i += 1) {
		songs.push(f"Song {i}");
	}
	UISession session = UISession.headless(320, 200, 120.0);
	try {
		StateList<string> list = StateList<string>(songs);
		@ui Function<View(Item<string>)> cell = (song) => UI.label(song.value);
		if (shown == "list") {
			scrollThrough(shown, session, UI.items<string>(list, cell, ItemLayout.Rows(40.0)), false, f64(rows) * 40.0, 100);
		} else if (shown == "list by the pixel") {
			scrollThrough(shown, session, UI.items<string>(list, cell, ItemLayout.Rows(40.0)), false, 90.0, 90);
		} else if (shown == "numbered") {
			// Each text is put together while it is shown. A label has its memory after three of them.
			scrollThrough(shown, session, UI.items<string>(list, (song) => UI.label(f"Track {100000 + song.index}").describe(f"{100000 + song.index}"), ItemLayout.Rows(40.0)), false, f64(rows) * 40.0, 100, 3);
		} else if (shown == "filtered") {
			Filtered<string> some = list.filtered((song) => song.endsWith("7"));
			// The filter has looked at every song before the scroll begins, so that only the scroll is measured.
			i64 _all = some.length;
			scrollThrough(shown, session, UI.items<string>(some, cell, ItemLayout.Rows(40.0), Selection()), false, f64(rows) * 4.0, 40);
		} else if (shown == "grid") {
			scrollThrough(shown, session, UI.items<string>(list, cell, ItemLayout.Grid(150.0), Selection(), 8.0), false, f64(rows / 2) * 164.0, 40);
		} else if (shown == "strip") {
			scrollThrough(shown, session, UI.items<string>(list, cell, ItemLayout.Strip(100.0)), true, f64(rows) * 100.0, 40);
		} else if (shown == "tree") {
			// Each tenth one is a parent, and all are open.
			StateList<i64> nodes = StateList<i64>();
			Vector<i64> numbers = [];
			for (i64 i = 0; i < rows; i += 1) {
				numbers.push(i);
			}
			nodes.addAll(numbers);
			Selection opened = Selection();
			for (i64 i = 0; i < rows; i += 10) {
				opened.add<i64>(nodes.keyAt(i));
			}
			Outline<i64> tree = nodes.outline((node) => node, (node) => node % 10 == 0 ? -1 : node - node % 10, opened);
			scrollThrough(shown, session, UI.items<i64>(tree, (node) => UI.branch<i64>(tree, node, UI.label(songs[node.value])), ItemLayout.Rows(40.0)), false, f64(rows) * 40.0, 40);
		} else {
			StateRing<string> log = StateRing<string>(rows);
			for song in songs {
				log.add(song);
			}
			scrollThrough(shown, session, UI.items<string>(log, cell, ItemLayout.Rows(40.0), followsEnd = true), false, -1024.0 * 40.0, 40);
		}
	} finally {
		session.close();
	}
	return 0;
}
"""


class Scrolling(Programs):
    # A program for each view, all at once: an unoptimized build paints a frame of these in 20 to 60 ms.
    def test_a_scroll_through_a_long_list_allocates_nothing(self):
        made = build(self.package("Program", {"Program.btrc": LONG}, UI), self.store, jobs=2)
        self.assertEqual(made.diagnostics, [])
        views = ("list", "list by the pixel", "numbered", "filtered", "grid", "strip", "tree", "log")
        running = [subprocess.Popen([made.executable, view], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                   for view in views]
        try:
            self.assertEqual([each.communicate(timeout=60)[0] for each in running],
                             [f"{view}: true 0 frames allocated, 0 at most\n" for view in views])
        finally:
            for each in running:
                each.kill()
                each.wait()


if __name__ == "__main__":
    unittest.main()
