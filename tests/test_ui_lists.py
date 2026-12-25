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
import Library.UI.Items.{ItemLayout, ScrollPosition};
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

StateList<string> named(i64 count) {
	StateList<string> list = StateList<string>();
	for (i64 i = 0; i < count; i += 1) { list.add(f"Song {i}"); }
	return list;
}
"""

SELECTING = HEAD + """
void press(UISession session, StateList<string> list, Selection selection, string chord) {
	session.dispatchEvent(UISyntheticEvent.KeyPress(chord));
	session.sync();
	Console.print(f"{chord} {selected(list, selection)}, from {i64(session.tree.viewportScrollYOf(session.host.focusedHandle))}");
}

/// Clicks the row that is so many rows below the top of the view.
void click(UISession session, StateList<string> list, Selection selection, i64 row, HeldKeys held = HeldKeys()) {
	f64 y = f64(row) * 20.0 + 10.0;
	session.dispatchEvent(UISyntheticEvent.PointerDown(30.0, y, 0, held));
	session.dispatchEvent(UISyntheticEvent.PointerUp(30.0, y, 1, held));
	session.sync();
	Console.print(f"click {row} {selected(list, selection)}");
}

void main() {
	for isApple in [true, false] {
		UISession session = UISession.headless(200, 200, 120.0, isApple = isApple);
		try {
			StateList<string> list = named(100000);
			Selection selection = Selection();
			Command open = session.commands.action("song.open", "Open", () => { Console.print(f"open {selected(list, selection)}"); });
			View rows = UI.items<string>(list, (song) => UI.label(song.value).opens(open), ItemLayout.Rows(20.0), selection);
			UI.window("Songs", 200, 200).body(rows).mount(session.host);
			session.sync();
			HeldKeys more = HeldKeys(meta = isApple, ctrl = !isApple);
			click(session, list, selection, 2);
			click(session, list, selection, 5, HeldKeys(shift = true));
			click(session, list, selection, 4, more);
			click(session, list, selection, 7, more);
			click(session, list, selection, 9, HeldKeys(shift = true));
			click(session, list, selection, 1);
			if (!isApple) { continue; }
			press(session, list, selection, "Down");
			press(session, list, selection, "Shift+Down");
			press(session, list, selection, "Shift+Down");
			press(session, list, selection, "Shift+Up");
			press(session, list, selection, "Shift+Up");
			press(session, list, selection, "Shift+Up");
			press(session, list, selection, "Up");
			press(session, list, selection, "Up");
			press(session, list, selection, "PageDown");
			press(session, list, selection, "PageDown");
			press(session, list, selection, "End");
			press(session, list, selection, "Return");
			press(session, list, selection, "Shift+PageUp");
			press(session, list, selection, "Home");
			press(session, list, selection, "Primary+A");
			press(session, list, selection, "Shift+Home");
			press(session, list, selection, "Return");
			press(session, list, selection, "Left");
			// The app selects something else, and the arrows go on from there.
			selection.set(list.keyAt(50));
			press(session, list, selection, "Down");
			list.removeItem(list.keyAt(51));
			press(session, list, selection, "Down");
		} finally { session.close(); }
	}
}
"""

GRID = HEAD + """
void main() {
	UISession session = UISession.headless(400, 200, 120.0);
	try {
		StateList<string> list = named(10);
		Selection selection = Selection();
		View cells = UI.items<string>(list, (song) => UI.label(song.value), ItemLayout.Grid(100.0), selection);
		UI.window("Photos", 400, 200).body(cells).mount(session.host);
		session.sync();
		session.host.setFocus(cells.handle);
		string line = "";
		for chord in ["Right", "Right", "Down", "Down", "Down", "Left", "Up", "Up", "Up", "Shift+Down", "End", "Right"] {
			session.dispatchEvent(UISyntheticEvent.KeyPress(chord));
			line += f"{chord} {selected(list, selection)} | ";
		}
		Console.print(line);
	} finally { session.close(); }
}
"""

SCROLLING = HEAD + """
void main() {
	UISession session = UISession.headless(200, 200, 120.0);
	try {
		StateList<string> list = named(100000);
		ScrollPosition position = ScrollPosition();
		View rows = UI.items<string>(list, (song) => UI.label(song.value), ItemLayout.Rows(20.0), position = position);
		UI.window("Songs", 200, 200).body(rows).mount(session.host);
		session.sync();
		for index in [i64(3), 12, 50000, 50001, 99999, 0] {
			position.scrollTo(list.keyAt(index));
			session.sync();
			Console.print(f"{index}: from {i64(session.tree.viewportScrollYOf(rows.handle))}");
		}
		position.scrollTo(list.keyAt(500));
		session.sync();
		session.dispatchEvent(UISyntheticEvent.Scroll(rows.handle, 0.0, 1000.0));
		session.sync();
		f64 scrolled = session.tree.viewportScrollYOf(rows.handle);
		position.scrollTo(list.keyAt(500));
		session.sync();
		Console.print(f"away at {i64(scrolled)}, and again at {i64(session.tree.viewportScrollYOf(rows.handle))}");
		Handle<string> gone = list.keyAt(9);
		list.removeItem(gone);
		position.scrollTo(gone);
		session.sync();
		Console.print(f"an item that is gone: {i64(session.tree.viewportScrollYOf(rows.handle))}");
		// Without a selection the keys scroll.
		session.host.setFocus(rows.handle);
		string line = "";
		for chord in ["Home", "Down", "PageDown", "End"] {
			session.dispatchEvent(UISyntheticEvent.KeyPress(chord));
			session.sync();
			line += f"{chord} {i64(session.tree.viewportScrollYOf(rows.handle))} ";
		}
		Console.print(line);
	} finally { session.close(); }
}
"""

FITTED = HEAD + """
/// The message number `i`, which has one to six lines.
string messageOf(i64 i) {
	string text = f"Message {i}";
	for (i64 line = 0; line < i * 7 % 6; line += 1) { text += f"\\nline {line}"; }
	return text;
}

/// How high labels with one to six lines are in a column.
Vector<f64> heightsInColumn() {
	UISession session = UISession.headless(300, 900, 120.0);
	try {
		Vector<View> labels = [];
		for (i64 i = 0; i < 6; i += 1) {
			string text = messageOf(i);
			labels.push(UI.label(text));
		}
		UI.window("Labels", 300, 900).body(UI.column(labels)).mount(session.host);
		session.sync();
		Vector<f64> heights = [];
		heights.resize(6, 0.0);
		for (i64 i = 0; i < 6; i += 1) {
			heights[i * 7 % 6] = session.inspectNode(labels[i].handle).frame.height || 0.0;
		}
		return heights;
	} finally { session.close(); }
}

/// Whether the rows that are seen lie right under each other, each as high as its lines, and what the first one is. In a column
/// an edge can be rounded the other way, so a height can be one more or less there.
string look(UISession session, View list, Vector<f64> heights) {
	Vector<UIInspectNode> rows = [];
	for node in session.inspectTree() {
		if (node.parentHandle == list.handle) { rows.push(node); }
	}
	rows.sortBy((some, other) => some.frame.y < other.frame.y ? -1 : 1);
	bool isRight = !rows.isEmpty && rows[0].frame.y <= 0.0;
	f64 end = rows.isEmpty ? 0.0 : rows[0].frame.y;
	string first = "";
	for row in rows {
		Vector<string> lines = row.text.split("\\n");
		f64 height = heights[lines.length - 1];
		isRight = isRight && Math.abs(row.frame.y - end) < 0.001 && Math.abs(row.frame.height - height) <= 1.0;
		end += row.frame.height;
		if (first.isEmpty && end > 0.0) { first = f"{lines[0]} at {i64(row.frame.y)}"; }
	}
	return f"{isRight && end >= 300.0}, {first}";
}

void main() {
	Vector<f64> heights = heightsInColumn();
	for count in [i64(1000), 100000] {
		UISession session = UISession.headless(300, 300, 120.0);
		try {
			StateList<string> list = StateList<string>();
			for (i64 i = 0; i < count; i += 1) { list.add(messageOf(i)); }
			ScrollPosition position = ScrollPosition();
			View messages = UI.items<string>(list, (message) => UI.label(message.value), ItemLayout.FittedRows(40.0), position = position);
			UI.window("Chat", 300, 300).body(messages).mount(session.host);
			session.sync();
			Console.print(f"{count}: {look(session, messages, heights)}");
			bool isRight = true;
			for (i64 i = 0; i < 200; i += 1) {
				session.dispatchEvent(UISyntheticEvent.Scroll(messages.handle, 0.0, 35.0));
				session.sync();
				isRight = isRight && look(session, messages, heights).startsWith("true");
			}
			Console.print(f"down: {isRight}, {look(session, messages, heights)}");
			position.scrollTo(list.keyAt(500));
			session.sync();
			Console.print(f"far: {look(session, messages, heights)}");
			// Rows above that are measured now, come and go move nothing.
			session.dispatchEvent(UISyntheticEvent.Scroll(messages.handle, 0.0, 3.0));
			session.sync();
			string seen = look(session, messages, heights);
			list.insert(0, messageOf(5000));
			list.insert(400, messageOf(5001));
			session.sync();
			list.removeItem(list.keyAt(3));
			session.sync();
			Console.print(f"others come and go: {look(session, messages, heights) == seen}");
			for (i64 i = 0; i < 100; i += 1) {
				session.dispatchEvent(UISyntheticEvent.Scroll(messages.handle, 0.0, -35.0));
				session.sync();
				isRight = isRight && look(session, messages, heights).startsWith("true");
			}
			Console.print(f"up: {isRight}");
			// The list keeps the heights that it has measured, so a jump there and back ends where it started.
			i64 allocated = 0;
			string places = "";
			for (i64 i = 0; i < 12; i += 1) {
				i64 before = Measure.allocations();
				session.dispatchEvent(UISyntheticEvent.Scroll(messages.handle, 0.0, i % 2 == 0 ? 4000.0 : -4000.0));
				session.sync();
				allocated = Measure.allocations() - before;
				if (i == 7) { places = look(session, messages, heights); }
			}
			Console.print(f"there and back: {look(session, messages, heights) == places}, {allocated} allocations");
			position.scrollTo(list.keyAt(0));
			session.sync();
			Console.print(f"start: {look(session, messages, heights)}");
		} finally { session.close(); }
	}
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
			isRight = isRight && node.text.endsWith(end);
			if (node.frame.y < top) {
				top = node.frame.y;
				first = node.text;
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
			// The item that is asked for comes with the filter, which hasn't found it yet.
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

INDEX = """import Library.Core.Math.Random;
import Library.UI.Virtual.VirtualIndex;

/// Whether the index answers as the sums of `heights` do.
bool isRight(VirtualIndex index, Vector<f64> heights) {
	f64 top = 0.0;
	bool isRight = index.itemCount == heights.length;
	for (i64 i = 0; isRight && i < heights.length; i += 1) {
		isRight = index.heightOf(i) == heights[i] && index.offsetOf(i) == top;
		isRight = isRight && index.itemAtOffset(top) == i && index.itemAtOffset(top + heights[i] - 0.5) == i;
		top += heights[i];
	}
	return isRight && index.totalHeight == top;
}

void main() {
	Random random = Random(7);
	VirtualIndex index = VirtualIndex.variable(1000, 8.0);
	Vector<f64> heights = [];
	heights.resize(1000, 8.0);
	i64 wrong = 0;
	for (i64 step = 0; step < 3000; step += 1) {
		i64 what = random.nextRange(0, 4);
		i64 at = random.nextRange(0, heights.length + 1);
		if (what == 0) {
			i64 count = random.nextRange(1, step % 50 == 0 ? 700 : 4);
			index.insert(at, count);
			for (i64 i = 0; i < count; i += 1) { heights.insert(at, 8.0); }
		} else if (what == 1) {
			i64 count = Math.min(heights.length - at, random.nextRange(1, step % 50 == 0 ? 700 : 4));
			index.remove(at, count);
			for (i64 i = 0; i < count; i += 1) { heights.removeAt(at); }
		} else if (at < heights.length) {
			heights[at] = f64(random.nextRange(1, 40));
			index.updateHeight(at, heights[at]);
		}
		if (step % 20 == 0 && !isRight(index, heights)) { wrong += 1; }
	}
	index.remove(0, index.itemCount);
	Console.print(f"{wrong} wrong, {index.itemCount} left, {index.totalHeight} high, {index.itemAtOffset(5.0)}");
}
"""


class Lists(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_clicks_with_modifier_keys_and_the_keyboard_select(self):
        clicks = [
            "click 2 1: 2", "click 5 4: 2 3 4 5", "click 4 3: 2 3 5", "click 7 4: 2 3 5 7", "click 9 3: 7 8 9", "click 1 1: 1"]
        self.assertEqual(self._run_ui_prog(SELECTING), clicks + [
            "Down 1: 2, from 0", "Shift+Down 2: 2 3, from 0", "Shift+Down 3: 2 3 4, from 0", "Shift+Up 2: 2 3, from 0",
            "Shift+Up 1: 2, from 0", "Shift+Up 2: 1 2, from 0", "Up 1: 0, from 0", "Up 1: 0, from 0",
            "PageDown 1: 9, from 0", "PageDown 1: 18, from 180", "End 1: 99999, from 1999800",
            "open 1: 99999", "Return 1: 99999, from 1999800",
            "Shift+PageUp 10: 99990 99991 99992 99993 99994 99995 99996 99997, from 1999800", "Home 1: 0, from 0",
            "Primary+A 100000: 0 1 2 3 4 5 6 7, from 0", "Shift+Home 1: 0, from 0", "open 1: 0", "Return 1: 0, from 0",
            "Left 1: 0, from 0", "Down 1: 51, from 930", "Down 1: 0, from 0"] + clicks)

    def test_the_arrows_in_a_grid(self):
        self.assertEqual(self._run_ui_prog(GRID), [
            "Right 1: 0 | Right 1: 1 | Down 1: 5 | Down 1: 9 | Down 1: 9 | Left 1: 8 | Up 1: 4 | Up 1: 0 | Up 1: 0 | "
            "Shift+Down 5: 0 1 2 3 4 | End 1: 9 | Right 1: 9 | "])

    def test_the_app_scrolls_to_an_item(self):
        """A near item comes in at the edge, and a far one in the middle. Without a selection the keys scroll."""
        self.assertEqual(self._run_ui_prog(SCROLLING), [
            "3: from 0", "12: from 60", "50000: from 999910", "50001: from 999910", "99999: from 1999800", "0: from 0",
            "away at 10910, and again at 9910", "an item that is gone: 9890", "Home 0 Down 40 PageDown 200 End 1999780 "])

    def test_rows_of_different_heights(self):
        """The first frame is right, and so is each one after a scroll, a jump and a change of rows that aren't seen."""
        lines = self._run_ui_prog(FITTED)
        for at in (0, 7):
            self.assertRegex(lines[at], r"^\d+: true, Message 0 at 0$")
            self.assertRegex(lines[at + 1], r"^down: true, true, Message \d+ at ")
            self.assertRegex(lines[at + 2], r"^far: true, Message 49\d at ")
            self.assertEqual(lines[at + 3:at + 7], [
                "others come and go: true", "up: true", "there and back: true, 0 allocations", "start: true, Message 5000 at 0"])

    def test_a_filter_over_several_frames(self):
        """The rows that are seen are right in the first frame and stay where they are while the filter runs."""
        self.maxDiff = None
        self.assertEqual(self._run_ui_prog(FILTERING), [
            "before: Song 100007 at 0, all right true", "several frames true, looks 1: Song 100007 at 0, all right true",
            "selected 1: 100017 of 20000, from 200000", "far away: all right true", "from place to place: all right true",
            "the request came before its row true", "asked for: Song 145 at -10, all right true",
            "End: 1: 199999, had to end true", "Home: 1: 8, had to end true", "PageDown: 1: 99, had to end true",
            "Primary+A: 20000: 8 18 28 38 48 58 68 78, had to end true", "Down: 1: 10, had to end false"] * 2)

    def test_items_of_the_index_come_and_go(self):
        self.assertEqual(self._run_ui_prog(INDEX), ["0 wrong, 0 left, 0 high, 0"])


if __name__ == "__main__":
    unittest.main()
