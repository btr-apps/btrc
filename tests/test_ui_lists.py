"""What a person selects in a list with the keyboard and with modifier keys, how a list scrolls to an item, and rows of different
heights.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_lists.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui

HEAD = """
import Library.Commands.Command;
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Selection, State, StateList};
import Library.Geometry.Rect;
import Library.Testing.Measure;
import Library.UI.Input.HeldKeys;
import Library.UI.Inspection;
import Library.UI.Items.{ItemLayout, ScrollPosition, ShownItem};
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// The numbers of the selected items, up to eight of them, and how many there are.
string selected(StateList<string> list, Selection selection) {
	string all = "";
	i64 told = 0;
	for (i64 i = 0; i < list.length && told < 8; i += 1) {
		if (selection.has<string>(list.keyAt(i))) {
			all += f" {i}";
			told += 1;
		}
	}
	return f"{selection.length}:{all}";
}

/// The text in a row.
string textIn(UISession session, Handle<View> row) { return string.join(textsIn(session.tree, row, []), " "); }

StateList<string> named(i64 count) {
	StateList<string> list = StateList<string>();
	for (i64 i = 0; i < count; i += 1) { list.add(f"Song {i}"); }
	return list;
}
"""

FILTERING = HEAD + """
import Library.Core.Concurrency.MainQueue;
import Library.Core.Math.Random;
import Library.Core.Reactive.Filtered;

/// The rows that are seen, from the top on, and whether each fits the filter.
string seen(UISession session, View list, string end) {
	string first = "";
	f64 top = 1000000.0;
	bool isRight = true;
	for node in session.inspectTree() {
		if (node.parentHandle == list.handle && node.visible && node.frame.y > -20.0 && node.frame.y < 200.0) {
			string text = textIn(session, node.handle);
			isRight = isRight && text.endsWith(end);
			if (node.frame.y < top) {
				top = node.frame.y;
				first = text;
			}
		}
	}
	return f"{first} at {i64(top)}, all right {isRight}";
}

void main() {
	for onThreads in [false, true] {
		StateList<string> list = named(200000);
		State<string> end = State("");
		Filtered<string> some = onThreads ? list.filteredBy(() => {
			string wanted = end.value;
			return (song) => song.endsWith(wanted);
		}) : list.filtered((song) => song.endsWith(end.value));
		Selection selection = Selection();
		ScrollPosition position = ScrollPosition();
		UISession session = UISession.headless(200, 200, 120.0);
		try {
			View rows = UI.items<string>(some, (song) => UI.label(song.value), ItemLayout.Rows(20.0), selection, position = position);
			UI.window("Songs", 200, 200).body(rows).mount(session.host);
			i64 _all = some.length;
			session.sync();
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 100007.0 * 20.0));
			session.sync();
			selection.set(list.keyAt(100017));
			Console.print(f"before: {seen(session, rows, "")}");
			end.value = "7";
			Set<string> looks = Set<string>();
			i64 frames = 0;
			while (frames == 0 || some.isRunning) {
				session.sync();
				looks.add(seen(session, rows, "7"));
				frames += 1;
				MainThread.waitForValues(10000000);
			}
			session.sync();
			looks.add(seen(session, rows, "7"));
			Console.print(f"several frames {frames > 1}, looks {looks.length}: {seen(session, rows, "7")}");
			Console.print(f"selected {selected(list, selection)} of {some.length}, from {i64(session.tree.viewportScrollYOf(rows.handle))}");
			// The view goes to a far place in the same frame in which the filter changes.
			end.value = "3";
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 300000.0));
			bool isRight = true;
			do {
				session.sync();
				isRight = isRight && seen(session, rows, "3").endsWith("true");
				MainThread.waitForValues(10000000);
			} while (some.isRunning);
			Console.print(f"far away: all right {isRight}");
			// And it goes from place to place while one filter after the other runs.
			Random random = Random(3);
			for (i64 turn = 0; turn < 40; turn += 1) {
				end.value = f"{turn % 10}";
				for (i64 frame = 0; frame < 12 && (frame == 0 || some.isRunning); frame += 1) {
					f64 distance = f64(random.nextRange(-60000, 60000)) * (frame % 3 == 0 ? 20.0 : 0.1);
					session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, distance));
					session.sync();
					isRight = isRight && seen(session, rows, end.value).endsWith("true");
					MainThread.waitForValues(10000000);
				}
				while (turn % 2 == 0 && some.isRunning) {
					MainThread.waitForValues(10000000);
					session.sync();
				}
				isRight = isRight && some.length == 20000;
			}
			Console.print(f"from place to place: all right {isRight}");
			// The item that is asked for comes with the filter, which hasn't found it yet. How far the scrolls above have come depends on the
			// threads, and one that is far away comes to the middle, so the view goes to the end first.
			while (some.isRunning) {
				MainThread.waitForValues(10000000);
				session.sync();
			}
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 4000000.0));
			session.sync();
			end.value = "5";
			position.scrollTo(list.keyAt(195));
			session.sync();
			bool ranOn = some.isRunning;
			while (some.isRunning) {
				MainThread.waitForValues(10000000);
				session.sync();
			}
			session.sync();
			Console.print(f"the request came before its row {ranOn}");
			Console.print(f"asked for: {seen(session, rows, "5")}");
			// Keys that go to rows which the new filter hasn't looked at wait for it, and a step on the screen doesn't.
			session.host.setFocus(rows.handle);
			for chord in ["End", "Home", "PageDown", "Primary+A"] {
				end.value = end.value == "9" ? "8" : "9";
				session.sync();
				bool wasRunning = some.isRunning;
				session.dispatchEvent(UISyntheticEvent.KeyPress(chord));
				Console.print(f"{chord}: {selected(list, selection)}, had to end {wasRunning && !some.isRunning}");
			}
			selection.set(list.keyAt(9));
			end.value = "9";
			position.scrollTo(list.keyAt(9));
			while (some.isRunning) {
				MainThread.waitForValues(10000000);
				session.sync();
			}
			end.value = "";
			session.sync();
			session.dispatchEvent(UISyntheticEvent.KeyPress("Down"));
			Console.print(f"Down: {selected(list, selection)}, had to end {!some.isRunning}");
		} finally { session.close(); }
	}
}
"""

BAR = HEAD + """
import Library.Core.Concurrency.MainQueue;
import Library.Core.Reactive.Filtered;
import Library.Core.Time.Clock;

/// The song in this row.
string songIn(UISession session, Handle<View> row) {
	for node in session.inspectTree() {
		if (node.parentHandle == row && node.text.startsWith("Song")) { return node.text; }
	}
	return "none";
}

/// The row at the top of the view, and where it is.
string topRow(UISession session, View list) {
	Handle<View> first = Handle();
	f64 top = 1000000.0;
	for node in session.inspectTree() {
		if (node.parentHandle == list.handle && node.visible && node.frame.bottom > 0.0 && node.frame.y < top) {
			top = node.frame.y;
			first = node.handle;
		}
	}
	return first.isNone ? "none" : f"{songIn(session, first)} at {i64(top)}";
}

/// The scroll bar: how far the view is scrolled, and how long the content is.
string barOf(UISession session, View list) {
	return f"{i64(session.tree.viewportScrollYOf(list.handle))} of {i64(session.tree.viewportContentHeightOf(list.handle))}";
}

/// The song in the row whose button has the focus.
string focusOf(UISession session) {
	Handle<View> focused = session.host.focusedHandle;
	return focused.isNone ? "none" : songIn(session, session.tree.parentOf(focused));
}

/// Runs a filter to its end, and prints what the bar, the first row and the focus were in its frames.
void watch(UISession session, View list, Filtered<string> some, State<string> end, string wanted) {
	string focused = focusOf(session);
	Set<string> bars = Set<string>();
	Set<string> firsts = Set<string>();
	string before = barOf(session, list);
	bool isStill = true;
	bool isFocused = true;
	i64 frames = 0;
	end.value = wanted;
	session.sync();
	while (some.isRunning) {
		bars.add(barOf(session, list));
		isStill = isStill && barOf(session, list) == before;
		string first = topRow(session, list);
		if (first != "none") { firsts.add(first); }
		isFocused = isFocused && focusOf(session) == focused;
		frames += 1;
		MainThread.waitForValues(10000000);
		session.sync();
	}
	isFocused = isFocused && focusOf(session) == focused;
	Console.print(f"'{wanted}' ran on {frames > 0}: {bars.length} bar, as before {isStill}; {firsts.length} first row; then {barOf(session, list)}, {topRow(session, list)}; {focused} has the focus {isFocused}");
}

/// Whether each row that is seen begins where the one above it ends.
bool isTight(UISession session, View list) {
	Vector<Rect> frames = [];
	for node in session.inspectTree() {
		if (node.parentHandle == list.handle && node.visible) { frames.push(node.frame); }
	}
	frames.sortBy((one, other) => i64(one.y * 100.0) - i64(other.y * 100.0));
	bool isRight = frames.length > 0;
	for (i64 i = 1; i < frames.length; i += 1) {
		isRight = isRight && Math.abs(frames[i - 1].y + frames[i - 1].height - frames[i].y) < 0.01;
	}
	return isRight;
}

/// Rows of one and of two lines, while filters come and go.
void fitted(bool onThreads) {
	StateList<string> list = StateList<string>();
	for (i64 i = 0; i < 200000; i += 1) { list.add(i % 3 == 0 ? f"Song {i}\\nby two people {i}" : f"Song {i}"); }
	State<string> end = State("");
	Filtered<string> some = onThreads ? list.filteredBy(() => {
		string wanted = end.value;
		return (song) => song.endsWith(wanted);
	}) : list.filtered((song) => song.endsWith(end.value));
	UISession session = UISession.headless(200, 200, 120.0);
	try {
		View rows = UI.items<string>(some, (song) => UI.row([UI.label(song.value)]), ItemLayout.FittedRows(20.0));
		UI.window("Songs", 200, 200).body(rows).mount(session.host);
		i64 _all = some.length;
		session.sync();
		session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 100007.0 * 20.0));
		session.sync();
		// Up to a row that all of the filters keep, and that begins above the view.
		for (i64 i = 0; i < 20 && !topRow(session, rows).startsWith("Song 100002"); i += 1) {
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, -10.0));
			session.sync();
		}
		string first = topRow(session, rows);
		bool isRight = !first.endsWith(" at 0");
		for wanted in ["02", "2", "", "02", ""] {
			end.value = wanted;
			session.sync();
			for (i64 frame = 0; frame == 0 || some.isRunning; frame += 1) {
				isRight = isRight && isTight(session, rows) && topRow(session, rows) == first;
				MainThread.waitForValues(10000000);
				session.sync();
			}
			isRight = isRight && isTight(session, rows) && topRow(session, rows) == first;
		}
		Console.print(f"rows of different heights: {first.replace("\\n", ", ").split(" at ")[0]}, stays and has no gaps {isRight}");
	} finally { session.close(); }
}

/// The first row that is seen goes, and the next one that fits is found long after some above it.
void waiting(ItemLayout layout) {
	StateList<string> list = StateList<string>();
	for (i64 i = 0; i < 4000; i += 1) { list.add(i >= 1980 && i < 2000 || i >= 3980 ? f"Song {i}!" : f"Song {i}"); }
	State<string> end = State("");
	Filtered<string> some = list.filteredBy(() => {
		string wanted = end.value;
		return (song) => {
			i64 until = Clock.monotonicNanos() + (song.startsWith("Song 2") || song.startsWith("Song 3") ? 20000 : 0);
			while (wanted != "" && Clock.monotonicNanos() < until) {}
			return song.endsWith(wanted);
		};
	});
	UISession session = UISession.headless(200, 200, 120.0);
	try {
		View rows = UI.items<string>(some, (song) => UI.row([UI.label(song.value)]), layout);
		UI.window("Songs", 200, 200).body(rows).mount(session.host);
		i64 _all = some.length;
		session.sync();
		session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 2100.0 * 20.0));
		session.sync();
		end.value = "!";
		session.sync();
		bool isStill = true;
		while (some.isRunning) {
			string seen = topRow(session, rows);
			isStill = isStill && (seen == "none" || seen == "Song 3980! at 0");
			MainThread.waitForValues(10000000);
			session.sync();
		}
		Console.print(f"the next row is far below: {topRow(session, rows)}, and no other was there before {isStill}");
	} finally { session.close(); }
}

/// A new filter comes while the view is at the end, and in the same frame a person scrolls to the start or to the middle. One step of the
/// filter takes longer than a frame, so the rows there are still those of the last filter when the view gets there.
void jumping(ItemLayout layout, f64 distance) {
	StateList<string> list = named(4000);
	State<string> end = State("");
	Filtered<string> some = list.filtered((song) => {
		i64 until = Clock.monotonicNanos() + (end.value == "" ? 0 : 5000);
		while (Clock.monotonicNanos() < until) {}
		return song.endsWith(end.value);
	});
	UISession session = UISession.headless(200, 200, 120.0);
	try {
		View rows = UI.items<string>(some, (song) => UI.row([UI.label(song.value)]), layout);
		UI.window("Songs", 200, 200).body(rows).mount(session.host);
		i64 _all = some.length;
		session.sync();
		bool isRight = true;
		for digit in ["3", "8", "5"] {
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 100000.0));
			end.value = digit;
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, distance));
			for (i64 frame = 0; frame == 0 || some.isRunning; frame += 1) {
				for node in session.inspectTree() {
					if (node.parentHandle == rows.handle && node.visible && node.frame.bottom > 0.0 && node.frame.y < 200.0) {
						isRight = isRight && songIn(session, node.handle).endsWith(digit);
					}
				}
				MainThread.waitForValues(10000000);
				session.sync();
			}
		}
		Console.print(f"a jump with a new filter: only its rows {isRight}, and in the end {topRow(session, rows)}");
	} finally { session.close(); }
}

void main() {
	fitted(false);
	fitted(true);
	jumping(ItemLayout.Rows(20.0), -100000.0);
	jumping(ItemLayout.Rows(20.0), -30000.0);
	jumping(ItemLayout.FittedRows(20.0), -100000.0);
	waiting(ItemLayout.Rows(20.0));
	waiting(ItemLayout.FittedRows(20.0));
	for onThreads in [false, true] {
		StateList<string> list = named(200000);
		State<string> end = State("");
		Filtered<string> some = onThreads ? list.filteredBy(() => {
			string wanted = end.value;
			return (song) => song.endsWith(wanted);
		}) : list.filtered((song) => song.endsWith(end.value));
		UISession session = UISession.headless(200, 200, 120.0);
		try {
			View rows = UI.items<string>(some, (song) => UI.row([UI.label(song.value), UI.textField(State("a note"))]), ItemLayout.Rows(20.0));
			UI.window("Songs", 200, 200).body(rows).mount(session.host);
			i64 _all = some.length;
			session.sync();
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 100007.0 * 20.0));
			session.sync();
			for node in session.inspectTree() {
				if (node.text == "a note" && songIn(session, node.parentHandle) == "Song 100007") { session.host.setFocus(node.handle); }
			}
			// One row in a hundred, and the first one stays. Then all come back.
			watch(session, rows, some, end, "07");
			watch(session, rows, some, end, "");
			// The first four rows go, and the next one moves up.
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, -80.0));
			session.sync();
			watch(session, rows, some, end, "7");
			watch(session, rows, some, end, "");
			// The first row goes, and the next one that fits is far below. The focus is on a row that a person has scrolled away from, and
			// which of the two is found first depends on the threads. All come back when the bar is at its end, so it gets longer.
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 5000.0));
			session.sync();
			watch(session, rows, some, end, "0007");
			watch(session, rows, some, end, "");
			// A person who scrolls meanwhile moves the bar as far as the rows.
			end.value = "7";
			session.sync();
			string before = f"{barOf(session, rows)}, {topRow(session, rows)}";
			session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 40.0));
			session.sync();
			Console.print(f"from {before} to {barOf(session, rows)}, {topRow(session, rows)}, runs {some.isRunning}");
		} finally { session.close(); }
	}
}
"""


class Lists(test_stdlib_ui.UiProgram):
    def test_a_filter_over_several_frames(self):
        """The rows that are seen are right in the first frame and stay where they are while the filter runs."""
        self.maxDiff = None
        self.assertEqual(self._run_ui_prog(FILTERING), [
            "before: Song 100007 at 0, all right true", "several frames true, looks 1: Song 100007 at 0, all right true",
            "selected 1: 100017 of 20000, from 200000", "far away: all right true", "from place to place: all right true",
            "the request came before its row true", "asked for: Song 145 at -10, all right true",
            "End: 1: 199999, had to end true", "Home: 1: 8, had to end true", "PageDown: 1: 99, had to end true",
            "Primary+A: 20000: 8 18 28 38 48 58 68 78, had to end true", "Down: 1: 10, had to end false"] * 2)

    def test_the_bar_while_a_filter_runs(self):
        self.maxDiff = None
        half = [
            "'07' ran on true: 1 bar, as before true; 1 first row; then 19980 of 39980, Song 100007 at 0; Song 100007 has the focus true",
            "'' ran on true: 1 bar, as before true; 1 first row; then 2000140 of 4000000, Song 100007 at 0; Song 100007 has the focus true",
            "'7' ran on true: 1 bar, as before true; 1 first row; then 200000 of 400000, Song 100007 at 0; Song 100007 has the focus true",
            "'' ran on true: 1 bar, as before true; 1 first row; then 2000140 of 4000000, Song 100007 at 0; Song 100007 has the focus true",
            "'0007' ran on true: 1 bar, as before true; 1 first row; then 180 of 380, Song 100007 at 0; Song 100007 has the focus true",
            "'' ran on true: 1 bar, as before false; 1 first row; then 2000140 of 4000000, Song 100007 at 0; Song 100007 has the focus true",
            "from 2000140 of 4000000, Song 100007 at 0 to 2000180 of 4000000, Song 100027 at 0, runs true"]
        self.assertEqual(self._run_ui_prog(BAR), ["rows of different heights: Song 100002, by two people 100002, stays and has no gaps true"] * 2 + [
            "a jump with a new filter: only its rows true, and in the end Song 5 at 0"] * 3 + [
            "the next row is far below: Song 3980! at 0, and no other was there before true"] * 2 + half * 2)


if __name__ == "__main__":
    unittest.main()
