"""What scrolls goes on under the bars of the system up to the edges of the window, and its content begins and ends beside them. The window here
is 1000 by 800 points large, with a bar of 100 points at the top and 34 points at the bottom.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_edges.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui

EDGES = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateList};
import Library.Geometry.Rect;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Items.ItemLayout;
import Library.UI.Layout.{EdgeRoom, LayoutAlign};
import Library.UI.Tree.{Session, TextParts, ViewTree};
import Library.UI.View.{UI, View, Window};

/// Where a view that scrolls is, how much of it is free, how long what the system scrolls is, and where its first and its last row are.
void tell(UISession session, string name, View list) {
	ViewTree tree = session.tree;
	Rect at = session.host.layout.frame.rectOf(tree, list.handle) || Rect();
	Rect free = session.host.layout.shownOf(tree, list.handle) || Rect();
	f64 first = Math.inf();
	f64 last = -Math.inf();
	Handle<View> row = tree.firstChildOf(list.handle);
	while (!row.isNone) {
		if (tree.isVisible(row)) {
			Rect place = session.host.layout.frame.rectOf(tree, row) || Rect();
			// The spare rows beyond the edges aren't seen.
			if (place.bottom > at.y && place.y < at.bottom) {
				first = Math.min(first, place.y);
				last = Math.max(last, place.bottom);
			}
		}
		row = tree.nextSiblingOf(row);
	}
	string rows = f"rows from {i64(first)}, " + (last >= at.bottom ? "to the edge" : f"to {i64(last)}");
	Console.print(f"{name}: {i64(at.y)} to {i64(at.bottom)}, free {i64(free.y)} to {i64(free.bottom)}, content {i64(contentSizeOf(tree, list.handle).height)}, {rows}");
}

View listOf(StateList<i64> numbers) {
	return UI.items<i64>(numbers, (number) => UI.label(f"{number.value}"), ItemLayout.Rows(40.0));
}

/// Whether a person sees all of `view` between the bars, once it has come to rest.
bool isFree(UISession session, View view, f64 top, f64 bottom) {
	for (i64 i = 0; i < 120; i += 1) { session.frame(1.0 / 60.0, () => {}); }
	Rect at = session.host.layout.frame.rectOf(session.tree, view.handle) || Rect();
	return at.height > 0.0 && at.y >= top && at.bottom <= bottom;
}

void main() {
	StateList<i64> numbers = StateList<i64>();
	for (i64 i = 0; i < 1000; i += 1) { numbers.add(i); }
	State<string> text = State("");
	View long = listOf(numbers);
	View short = listOf(StateList<i64>([1, 2, 3]));
	View padded = listOf(numbers);
	View inner = listOf(numbers).height(100.0);
	View scrolled = UI.scroll(UI.column([inner, UI.label("Below").height(900.0)], gap = 0.0));
	View field = UI.textField(text, "Name");
	View below = UI.scroll(UI.column([UI.label("Above").height(1000.0), field], gap = 0.0));
	View all = UI.row([long, short, UI.column([padded]).pad(20.0).grow(), scrolled, below], gap = 0.0, align = LayoutAlign.Stretch);
	UISession session = UISession.headless(1000, 800, 60.0);
	try {
		UI.window("Numbers", 1000, 800).body(all).mount(session.host);
		session.followWindow(Size(1000.0, 800.0), 60.0, 2.0, Insets(0.0, 100.0, 0.0, 34.0));
		session.sync();
		tell(session, "long", long);
		tell(session, "short", short);
		tell(session, "with room around it", padded);
		tell(session, "in another one", inner);
		session.dispatchEvent(UISyntheticEvent.Scroll(long.handle, 0.0, 60.0));
		session.sync();
		tell(session, "60 further", long);
		session.dispatchEvent(UISyntheticEvent.Scroll(long.handle, 0.0, 1000000.0));
		session.sync();
		tell(session, "at the end", long);
		session.host.setFocus(field.handle);
		session.sync();
		Console.print(f"the field is free: {isFree(session, field, 100.0, 766.0)}");
		session.followWindow(Size(1000.0, 800.0), 60.0, 2.0, Insets(0.0, 100.0, 0.0, 334.0));
		session.sync();
		tell(session, "with a keyboard", long);
		Console.print(f"the field is free: {isFree(session, field, 100.0, 466.0)}");
		session.followWindow(Size(1000.0, 800.0), 60.0, 2.0, Insets());
		session.sync();
		tell(session, "without bars", long);
	} finally { session.close(); }
}
"""

TITLE = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.State;
import Library.UI.ControlCatalog;
import Library.UI.Tree.{Session, TextParts, ViewTree};
import Library.UI.View.{UI, View, Window};

void main() {
	State<string> song = State("First");
	Vector<Window> windows = [UI.window(song.value, 300, 200), UI.window(song.value, 300, 200, TitleBar.Small), UI.window("Game", 300, 200, TitleBar.None), UI.window("", 300, 200)];
	for window in windows {
		UISession session = UISession.headless(300, 200, 60.0);
		try {
			View all = UI.label("All");
			window.body(all).mount(session.host);
			session.sync();
			Handle<View> root = session.tree.parentOf(all.handle);
			string before = session.tree.titleOf(root);
			song.value = "Second";
			session.sync();
			Console.print(f"{before}, then {session.tree.titleOf(root)}, bar {i64(titleBarOf(session.tree, root))}");
			song.value = "First";
		} finally { session.close(); }
	}
}
"""


class Edges(test_stdlib_ui.UiProgram):
    maxDiff = None

    def test_what_scrolls_goes_on_under_the_bars(self):
        self.assertEqual(self._run_ui_prog(EDGES), [
            "long: 0 to 800, free 100 to 766, content 40134, rows from 100, to the edge",
            "short: 0 to 800, free 100 to 766, content 254, rows from 100, to 220",
            "with room around it: 120 to 746, free 120 to 746, content 40000, rows from 120, to the edge",
            # Only the outer one goes under the bars.
            "in another one: 100 to 200, free 100 to 200, content 40000, rows from 100, to the edge",
            # The first row is still under the bar at the top.
            "60 further: 0 to 800, free 100 to 766, content 40134, rows from 40, to the edge",
            "at the end: 0 to 800, free 100 to 766, content 40134, rows from -34, to 766",
            "the field is free: true",
            "with a keyboard: 0 to 800, free 100 to 466, content 40434, rows from -34, to 766",
            "the field is free: true",
            "without bars: 0 to 800, free 0 to 800, content 40000, rows from 0, to the edge"])

    def test_the_title_of_a_window_follows_its_state_and_says_which_bar_it_wants(self):
        """0 is a large title, 1 a small one and 2 none, which a window without a title has as well."""
        self.assertEqual(self._run_ui_prog(TITLE), [
            "First, then Second, bar 0", "First, then Second, bar 1", "Game, then Game, bar 2", ", then , bar 2"])


if __name__ == "__main__":
    unittest.main()
