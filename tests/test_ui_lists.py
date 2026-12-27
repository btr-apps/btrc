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
import Library.Geometry.{Point, Rect};
import Library.Testing.Measure;
import Library.UI.Input.{HeldKeys, Pointer};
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

SELECTING = HEAD + """
void press(UISession session, StateList<string> list, Selection selection, string chord) {
	session.dispatchEvent(UISyntheticEvent.KeyPress(chord));
	session.sync();
	Console.print(f"{chord} {selected(list, selection)}, from {i64(session.tree.viewportScrollYOf(session.host.focusedHandle))}");
}

/// Clicks the row that is so many rows below the top of the view.
void click(UISession session, StateList<string> list, Selection selection, i64 row, HeldKeys held = HeldKeys()) {
	f64 y = f64(row) * 20.0 + 10.0;
	session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(30.0, y), 0, held)));
	session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(30.0, y), 1, held)));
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
		Vector<string> lines = textIn(session, row.handle).split("\\n");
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

INDEX = """import Library.Core.Math.Random;
import Library.Testing.Measure;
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
	// With a limit: a person looks at 40 items here and there, and others come. Those in view are right, and those far away are only
	// as high as their neighbours on average, but each still starts where the one before it ends.
	VirtualIndex few = VirtualIndex.variable(100000, 8.0);
	few.keep(60);
	Vector<f64> here = [];
	here.resize(40, 0.0);
	bool isExact = true;
	i64 before = Measure.allocations();
	for (i64 turn = 0; turn < 2000; turn += 1) {
		i64 first = random.nextRange(0, 99000);
		for (i64 i = 0; i < 40; i += 1) {
			here[i] = f64(random.nextRange(1, 40));
			few.updateHeight(first + i, here[i]);
		}
		if (turn % 5 == 0) {
			few.insert(first + 20, 3);
			isExact = isExact && few.heightOf(first + 21) == 8.0;
		}
		for (i64 i = 0; i < 20; i += 1) {
			isExact = isExact && few.heightOf(first + i) == here[i] && few.itemAtOffset(few.offsetOf(first + i) + 0.5) == first + i;
		}
	}
	i64 allocated = Measure.allocations() - before;
	f64 top = 0.0;
	bool isTight = true;
	for (i64 i = 0; i < few.itemCount; i += 1) {
		isTight = isTight && Math.abs(few.offsetOf(i) - top) < 0.01;
		top += few.heightOf(i);
	}
	isTight = isTight && Math.abs(few.totalHeight - top) < 0.01;
	Console.print(f"with a limit: exact {isExact}, no gaps {isTight}, {few.itemCount} items, {allocated} allocations");
	// A flattened page keeps the height of its items together.
	VirtualIndex pages = VirtualIndex.variable(100000, 8.0);
	pages.keep(60);
	for (i64 i = 0; i < 100000; i += 1000) { pages.updateHeight(i, 108.0); }
	Console.print(f"after 100 pages: {Math.round(pages.totalHeight)} high, the last one {pages.heightOf(99000)}");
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
        self.assertEqual(self._run_ui_prog(INDEX), [
            "0 wrong, 0 left, 0 high, 0", "with a limit: exact true, no gaps true, 101200 items, 0 allocations",
            "after 100 pages: 810000 high, the last one 108"])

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
