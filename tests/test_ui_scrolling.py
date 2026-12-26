"""What a scroll moves, what stays in place, and what it costs.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_scrolling.py
"""

from __future__ import annotations

import subprocess
import unittest

from native_macos import live_macos
from test_testing_tools import UI, WINDOW, Programs, build


LOG = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateRing};
import Library.Geometry.Rect;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// The first and the last line that are shown whole.
string seen(UISession session, View log) {
	session.sync();
	UIInspectNode? view = session.inspectNode(log.handle);
	if (view == null) {
		return "no view";
	}
	string first = "";
	string last = "";
	f64 top = 100000.0;
	f64 bottom = -1.0;
	for node in session.inspectTree() {
		Rect at = node.frame;
		if (!node.text.startsWith("line ") || at.y < view.frame.y - 0.5 || at.y + at.height > view.frame.y + view.frame.height + 0.5) {
			continue;
		}
		if (at.y < top) {
			top = at.y;
			first = node.text;
		}
		if (at.y > bottom) {
			bottom = at.y;
			last = node.text;
		}
	}
	return f"{first} to {last}";
}

void write(StateRing<string> lines, i64 first, i64 end) {
	for (i64 line = first; line < end; line += 1) {
		lines.add(f"line {line}");
	}
}

void main() {
	UISession session = UISession.headless(640, 200, 120.0);
	try {
		StateRing<string> lines = StateRing<string>(64);
		State<bool> follows = State(true);
		View log = UI.items<string>(lines, (line) => UI.label(line.value), ItemLayout.Rows(20.0), followsEnd = follows.value);
		UI.window("Log", 640, 200).body(log).mount(session.host);
		session.sync();
		write(lines, 0, 50);
		Console.print(f"at the end: {seen(session, log)}");
		session.dispatchEvent(UISyntheticEvent.Scroll(log.handle, 0.0, -400.0));
		Console.print(f"scrolled back: {seen(session, log)}");
		write(lines, 50, 51);
		Console.print(f"one more line: {seen(session, log)}");
		write(lines, 51, 81);
		Console.print(f"after the oldest are gone: {seen(session, log)}");
		write(lines, 81, 111);
		Console.print(f"after these are gone too: {seen(session, log)}");
		session.dispatchEvent(UISyntheticEvent.Scroll(log.handle, 0.0, 100000.0));
		write(lines, 111, 112);
		Console.print(f"back at the end: {seen(session, log)}");
		session.dispatchEvent(UISyntheticEvent.Resize(640.0, 100.0));
		session.sync();
		write(lines, 112, 113);
		Console.print(f"in a smaller window: {seen(session, log)}");
		follows.value = false;
		write(lines, 113, 114);
		Console.print(f"not to follow: {seen(session, log)}");
		follows.value = true;
		Console.print(f"to follow: {seen(session, log)}");
	} finally {
		session.close();
	}
}
"""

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

BESIDE = """import Library.Commands.Commands;
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Selection, State, StateList};
import Library.Geometry.Point;
import Library.UI.Input.Pointer;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// What a person sees at a point: the text of a row, or the title of a button.
string at(UISession session, f64 x, f64 y) {
	Handle<View> node = session.host.hitTest(x, y);
	if (node.isNone) { return "no node"; }
	string text = session.tree.textOf(node);
	string title = session.tree.titleOf(node);
	return !text.isEmpty ? text : !title.isEmpty ? title : "nothing";
}

void press(UISession session, f64 x, f64 y) {
	session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(x, y), 1000000)));
	session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(x, y), 2000000)));
}

void main() {
	UISession session = UISession.headless(400, 600, 60.0);
	try {
		Vector<string> names = [];
		for (i64 i = 0; i < 1000; i += 1) { names.push(f"row {i}"); }
		StateList<string> rows = StateList<string>(names);
		Selection chosen = Selection();
		i64 counted = 0;
		State<bool> isOpen = State(false);
		View count = UI.button(session.commands.action("count", "Count", () => { counted += 1; })).height(40.0);
		View more = UI.popover(UI.label("more").height(60.0), isOpen);
		View list = UI.items<string>(rows, (row) => UI.label(row.value), ItemLayout.Rows(24.0), selection = chosen);
		View notes = UI.scroll(UI.column([UI.label("notes").height(20.0), more, UI.label("the end").height(900.0)], gap = 0.0));
		UI.window("Songs", 400, 600).body(UI.column([count, list, UI.label("below").height(100.0), notes], gap = 0.0)).mount(session.host);
		session.sync();
		// The list has 40 to 270, what is below it 270 to 370, and the notes 370 to 600.
		Console.print(f"at first: {at(session, 20.0, 30.0)}, {at(session, 20.0, 55.0)}, {at(session, 20.0, 290.0)}");
		for (i64 i = 0; i < 10; i += 1) {
			session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, 47.0));
			session.sync();
		}
		Console.print(f"scrolled: {at(session, 20.0, 30.0)}, {at(session, 20.0, 55.0)}, {at(session, 20.0, 290.0)}");
		press(session, 20.0, 30.0);
		Console.print(f"a press above: counted {counted}, selected {chosen.length}");
		press(session, 20.0, 55.0);
		Console.print(f"a press on a row: counted {counted}, selected {chosen.length}");
		// What opens over the window goes beyond the view that it belongs to, and the content of that view doesn't.
		isOpen.value = true;
		session.dispatchEvent(UISyntheticEvent.Scroll(notes.handle, 0.0, 40.0));
		session.sync();
		Handle<View> over = session.host.hitTest(20.0, 360.0);
		while (!over.isNone && over != more.handle) { over = session.tree.parentOf(over); }
		Console.print(f"above the notes the popover: {over == more.handle}");
		isOpen.value = false;
		session.sync();
		Console.print(f"without the popover: {at(session, 20.0, 360.0)}");
	} finally { session.close(); }
}
"""


class Scrolling(Programs):
    def test_a_scroll_goes_on_to_the_nearest_container_that_can_move(self):
        self.assertEqual(self.lines(WINDOW + """import Library.UI.Virtual.ViewportMode;
import Library.UI.Inspection;

Handle<View> inside(UISession session, Handle<View> parent, ControlKind kind, string tag, f64 width, f64 height) {
	Handle<View> made = session.host.createNode(kind, tag);
	session.tree.setPreferredSize(made, width, height);
	session.host.appendChild(parent, made);
	return made;
}

Handle<View> scroller(UISession session, Handle<View> parent, string tag, ViewportMode mode, f64 content) {
	Handle<View> made = inside(session, parent, ControlKind.Viewport, tag, 200.0, 100.0);
	bool sideways = mode == ViewportMode.ScrollX;
	session.tree.setMaxSize(made, 200.0, 100.0);
	session.tree.setViewportMode(made, mode);
	session.tree.setViewportContentSize(made, sideways ? content : 200.0, sideways ? 100.0 : content);
	session.host.onScroll(made, (Handle<View> _node, f64 x, f64 y) => { Console.print(f"{tag} moved {i64(x)} {i64(y)}"); });
	return made;
}

void scroll(UISession session, string name, Handle<View> node, f64 x, f64 y) {
	Console.print(f"{name}: {session.dispatchEvent(UISyntheticEvent.Scroll(node, x, y))}");
}

void main() {
	UISession session = UISession.headless(640, 400, 120.0);
	try {
		Handle<View> root = window(session, 640.0, 400.0);
		Handle<View> page = scroller(session, root, "page", ViewportMode.ScrollY, 1000.0);
		Handle<View> list = scroller(session, page, "list", ViewportMode.ScrollY, 150.0);
		Handle<View> strip = scroller(session, list, "strip", ViewportMode.ScrollX, 260.0);
		Handle<View> title = inside(session, strip, ControlKind.Label, "title", 60.0, 20.0);
		Handle<View> play = inside(session, strip, ControlKind.Button, "play", 60.0, 20.0);
		Handle<View> plot = inside(session, list, ControlKind.Canvas, "plot", 60.0, 20.0);
		Handle<View> menu = inside(session, page, ControlKind.Popover, "menu", 80.0, 40.0);
		Handle<View> choice = inside(session, menu, ControlKind.Label, "choice", 60.0, 20.0);
		Handle<View> alone = inside(session, root, ControlKind.Label, "alone", 60.0, 20.0);
		session.sync();
		scroll(session, "down on a label", title, 0.0, 30.0);
		scroll(session, "as far as the list goes", play, 0.0, 30.0);
		scroll(session, "past its end", title, 0.0, 30.0);
		scroll(session, "sideways and down", title, 20.0, 5.0);
		scroll(session, "back", title, 0.0, -10.0);
		scroll(session, "to the end of the strip", title, 60.0, 0.0);
		scroll(session, "with nowhere to go", title, 10.0, 0.0);
		scroll(session, "in a popover", choice, 0.0, 10.0);
		scroll(session, "outside", alone, 0.0, 10.0);
		session.host.onScroll(plot, (Handle<View> _node, f64 x, f64 y) => { Console.print(f"plot {i64(x)} {i64(y)}"); });
		scroll(session, "on a canvas that takes it", plot, 1.0, 2.0);
	} finally {
		session.close();
	}
}
""", UI), ["list moved 0 30", "down on a label: true", "list moved 0 20", "as far as the list goes: true",
           "page moved 0 30", "past its end: true", "strip moved 20 0", "page moved 0 5", "sideways and down: true",
           "list moved 0 -10", "back: true", "strip moved 40 0", "to the end of the strip: true",
           "with nowhere to go: false", "in a popover: false", "outside: false",
           "plot 1 2", "on a canvas that takes it: true"])

    def test_a_scroll_moves_the_content_as_far_as_the_finger_at_every_zoom(self):
        """The camera counts in units of the content, so at zoom 2 a scroll of 10 points moves it by 5 of them."""
        self.assertEqual(self.lines(WINDOW + """import Library.UI.Inspection;
import Library.UI.Virtual.ViewportMode;

void main() {
	UISession session = UISession.headless(640, 400, 120.0);
	try {
		Handle<View> view = session.host.createNode(ControlKind.Viewport, "view");
		session.tree.setPreferredSize(view, 200.0, 100.0);
		session.tree.setMaxSize(view, 200.0, 100.0);
		session.host.appendChild(window(session, 640.0, 400.0), view);
		session.tree.setViewportMode(view, ViewportMode.PanZoom2D);
		session.tree.setViewportContentSize(view, 400.0, 200.0);
		session.host.onScroll(view, (_node, x, y) => { Console.print(f"moved {x} {y}"); });
		session.sync();
		Vector<f64> zooms = [1.0, 2.0, 0.5];
		Vector<f64> ways = [10.0, 1000.0];
		for zoom in zooms {
			session.tree.setViewportCamera(view, 0.0, 0.0, zoom);
			for y in ways {
				bool taken = session.dispatchEvent(UISyntheticEvent.Scroll(view, 0.0, y));
				Console.print(f"zoom {zoom}, by {y}: {taken}, at {session.tree.viewportScrollYOf(view)}");
			}
		}
	} finally {
		session.close();
	}
}
""", UI), ["moved 0 10", "zoom 1, by 10: true, at 10", "moved 0 90", "zoom 1, by 1000: true, at 100",
           "moved 0 10", "zoom 2, by 10: true, at 5", "moved 0 290", "zoom 2, by 1000: true, at 150",
           "zoom 0.5, by 10: false, at 0", "zoom 0.5, by 1000: false, at 0"])

    def test_a_frame_solves_the_layout_only_after_something_could_have_moved(self):
        self.assertEqual(self.lines("""import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Selection, State, StateList};
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Layout.LayoutFrame;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// Does `step` and a frame, and says how many layouts that solved and how many nodes it moved.
void count(string what, UISession session, @ui Function<void()> step) {
	LayoutFrame places = session.host.layout.frame;
	i64 before = places.solveCount;
	step();
	i64 moved = session.sync();
	i64 solved = places.solveCount - before;
	Console.print(f"{what}: {solved > 0} {moved > 0} {session.sync()} {places.solveCount - before - solved}");
}

void main() {
	UISession session = UISession.headless(320, 200, 120.0);
	try {
		StateList<string> songs = StateList<string>();
		for (i64 i = 0; i < 1000; i += 1) {
			songs.add(f"Song {i}");
		}
		Selection selection = Selection();
		State<bool> isShown = State(true);
		View list = UI.items<string>(songs, (song) => UI.label(song.value), ItemLayout.Rows(20.0), selection);
		View title = UI.label("Songs").visible(isShown.value);
		UI.window("Songs", 320, 200).body(UI.column([title, list.grow()])).mount(session.host);
		session.sync();
		count("nothing", session, () => {});
		count("a selection", session, () => { selection.set(songs.keyAt(2)); });
		count("another theme", session, () => { session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Light)); });
		count("the same camera", session, () => { session.tree.setViewportCamera(list.handle, 0.0, 0.0); });
		count("an item that isn't seen", session, () => { songs.changeItem(songs.keyAt(900), (_old) => "Other"); });
		count("a longer text", session, () => { session.tree.setText(title.handle, "All the songs"); });
		count("a scroll", session, () => { session.tree.setViewportCamera(list.handle, 0.0, 30.0); });
		count("a hidden view", session, () => { isShown.value = false; });
		count("another size", session, () => { session.dispatchEvent(UISyntheticEvent.Resize(300.0, 180.0)); });
		count("another scale", session, () => { session.dispatchEvent(UISyntheticEvent.SetScale(2.0)); });
		count("a node that is told again", session, () => { session.host.layout.frame.invalidateSlot(session.tree.slotOf(list.handle) || -1); });
	} finally {
		session.close();
	}
}
""", UI), [
            "nothing: false false 0 0", "a selection: false false 0 0", "another theme: false false 0 0",
            "the same camera: false false 0 0", "an item that isn't seen: false false 0 0", "a longer text: true false 0 0",
            "a scroll: true false 0 0", "a hidden view: true true 0 0", "another size: true false 0 0",
            "another scale: true false 0 0", "a node that is told again: true true 0 0"])

    def test_a_quiet_scroll_moves_the_content_without_calling_the_app(self):
        self.assertEqual(self.lines("""import Library.UI.Inspection;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

void main() {
	UISession session = UISession.headless(200, 100, 120.0);
	try {
		ControlHost host = session.host;
		View page = UI.scroll(UI.column([UI.label("first").height(100), UI.label("second").height(100)], gap = 0.0));
		UI.window("Pages", 200, 100).body(page).mount(host);
		session.sync();
		host.onScroll(page.handle, (_node, _x, _y) => { Console.print("notified"); });
		host.withQuiet(() => {
			host.tree.setViewportCamera(page.handle, 0.0, 100.0);
			host.dispatchScroll(page.handle, 0.0, 100.0);
		});
		session.sync();
		Console.print(host.tree.textOf(host.hitTest(20.0, 50.0)));
		session.dispatchEvent(UISyntheticEvent.Scroll(page.handle, 0.0, -100.0));
		Console.print(host.tree.textOf(host.hitTest(20.0, 50.0)));
	} finally {
		session.close();
	}
}
""", UI), ["second", "notified", "first"])

    def test_a_row_that_changes_the_rows_ends_with_the_newer_text(self):
        """While the first text of a row is read, all texts change and the rows may be scrolled. After an error the next change shows them."""
        self.assertEqual(self.lines("""import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateList};
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

/// What runs once while the first text of a row is read.
class Rows {
	public State<string> name = State("a");
	public i64 again = -1;
	public @ui Function<void()> change = () => {};
	public Rows() {}
	public string first(i64 item) {
		string name = self.name.value;
		if (item == self.again) {
			self.again = -1;
			@ui Function<void()> now = self.change;
			now();
		}
		return f"{name}{item}";
	}
}

/// The rows that can be seen, from the top down.
string seen(ControlHost host, View list) {
	Vector<string> rows = [];
	for (i64 y = 25; y < 100; y += 50) {
		Handle<View> cell = host.tree.parentOf(host.hitTest(20.0, f64(y)));
		Handle<View> one = host.tree.firstChildOf(cell);
		rows.push(f"{host.tree.textOf(one)}/{host.tree.textOf(host.tree.nextSiblingOf(one))}");
	}
	return string.join(rows, " ");
}

void main() {
	for (i64 way = 0; way < 4; way += 1) {
		UISession session = UISession.headless(200, 100, 120.0);
		try {
			ControlHost host = session.host;
			Rows rows = Rows();
			StateList<i64> numbers = StateList<i64>();
			for (i64 i = 0; i < 20; i += 1) {
				numbers.add(i);
			}
			View list = UI.items<i64>(numbers, (item) => UI.column([UI.label(rows.first(item.value)), UI.label(f"{rows.name.value}{item.value}")], gap = 0.0), ItemLayout.Rows(50.0));
			UI.window("Rows", 200, 100).body(list).mount(host);
			session.sync();
			// The rows stay, or go on by one, so that the cell gets another item, or go far away.
			f64 to = way == 1 ? 50.0 : way == 2 ? 500.0 : 0.0;
			rows.again = 1;
			rows.change = () => {
				rows.name.value = "c";
				host.tree.setViewportCamera(list.handle, 0.0, to);
				host.dispatchScroll(list.handle, 0.0, 0.0);
				if (way == 3) {
					throw StateError("failed");
				}
			};
			rows.name.value = "b";
			try { session.sync(); } catch (StateError error) { Console.print(error.message()); }
			session.sync();
			Console.print(f"{way}: {seen(host, list)}");
			rows.change = () => {};
		} finally {
			session.close();
		}
	}
}
""", UI), ["0: c0/c0 c1/c1", "1: c1/c1 c2/c2", "2: c10/c10 c11/c11", "failed", "3: c0/c0 c1/c1"])

    def test_a_press_beside_a_list_goes_to_what_a_person_sees_there(self):
        """A list has rows above and below what it shows, so that a scroll shows no gap. None of them takes what is meant for a neighbor."""
        self.assertEqual(self.lines(BESIDE, UI), [
            "at first: Count, row 0, below", "scrolled: Count, row 20, below",
            "a press above: counted 1, selected 0", "a press on a row: counted 1, selected 1",
            "above the notes the popover: true", "without the popover: below"])

    def test_a_log_follows_its_end_only_while_the_reader_is_there(self):
        self.assertEqual(self.lines(LOG, UI), ["at the end: line 40 to line 49", "scrolled back: line 20 to line 29", "one more line: line 20 to line 29",
           "after the oldest are gone: line 20 to line 29", "after these are gone too: line 47 to line 56",
           "back at the end: line 102 to line 111", "in a smaller window: line 108 to line 112",
           "not to follow: line 108 to line 112", "to follow: line 109 to line 113"])

    def test_a_resize_error_belongs_to_the_frame_that_ran_the_handler(self):
        self.assertEqual(self.lines(WINDOW + """
void main() {
	UISession session = UISession.headless(320, 200, 120.0);
	try {
		ControlHost host = session.host;
		Handle<View> root = window(session, 320.0, 200.0);
		Handle<View> child = button(session, root, "child");
		host.onResized(root, (_node, _size) => { throw StateError("window resized"); });
		host.onResized(child, (_node, _size) => {
			@weak(host)?.syncFrame(320.0, 200.0);
			Console.print("nested frame finished");
		});
		try { session.sync(); } catch (StateError error) { Console.print(error.message()); }
		session.sync();
	} finally {
		session.close();
	}
}
""", UI), ["nested frame finished", "window resized"])

    def test_a_node_has_no_rect_before_it_is_laid_out(self):
        self.assertEqual(self.lines(WINDOW + """
void main() {
	UISession session = UISession.headless(320, 200, 120.0);
	try {
		Handle<View> root = window(session, 320.0, 200.0);
		Handle<View> gone = button(session, root, "gone");
		session.sync();
		Console.print(session.host.layout.frame.rectOf(session.tree, gone) != null);
		session.host.destroySubtree(gone);
		Handle<View> fresh = button(session, root, "fresh");
		Console.print(session.host.layout.frame.rectOf(session.tree, gone) != null);
		Console.print(session.host.layout.frame.rectOf(session.tree, fresh) != null);
		session.sync();
		Console.print(session.host.layout.frame.rectOf(session.tree, fresh) != null);
	} finally {
		session.close();
	}
}
""", UI), ["true", "false", "false", "true"])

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

    # Showing a new row makes 7 objects for its native text, and nothing else allocates.
    @live_macos
    def test_a_scroll_in_a_real_window_allocates_nothing_but_the_text_of_new_rows(self):
        self.assertEqual(self.lines("""import Library.Testing.Measure;
import Library.Core.Collections.Handle;
import Library.Core.Reactive.StateList;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

/// The most that one of `frames` scrolls by `step` allocates.
i64 most(UISession session, Handle<View> view, f64 step, i64 frames) {
	UISyntheticEvent on = UISyntheticEvent.Scroll(view, 0.0, step);
	i64 found = 0;
	for (i64 i = 0; i < frames; i += 1) {
		i64 before = Measure.allocations();
		session.dispatchEvent(on);
		found = Math.max(found, Measure.allocations() - before);
	}
	return found;
}

void main() {
	AppKitWindow win = AppKitWindow.create("Scroll", ThemeMode.Dark);
	try {
		win.setContentSize(320.0, 200.0);
		win.show();
		AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
		try {
			backend.attachWindow(win);
			UISession session = UISession.withBackend(backend, 320.0, 200.0, 120.0, backend, ThemeMode.Dark, win.backingScaleFactor, 128, true);
			try {
				backend.attachSession(session);
				Handle<View> root = session.host.createNode(ControlKind.Window, "window");
				session.tree.setPreferredSize(root, 320.0, 200.0);
				Vector<string> songs = Vector<string>();
				for (i64 i = 0; i < 100000; i += 1) { songs.push(f"Song {100000 + i}"); }
				StateList<string> list = StateList<string>(songs);
				Handle<View> view = UI.items<string>(list, (song) => UI.label(song.value), ItemLayout.Rows(40.0)).mount(session.host, root);
				session.sync();
				most(session, view, 40.0, 10);
				i64 near = most(session, view, 40.0, 10);
				most(session, view, 1.0, 1);
				i64 moved = most(session, view, 1.0, 30);
				most(session, view, 9.0, 1);
				most(session, view, 3000000.0, 1);
				Console.print(f"{moved} for no new row, {most(session, view, 40.0, 10) - near} more for one far down");
			} finally { session.close(); }
		} finally { backend.close(); }
	} finally { win.close(); }
}
""", UI), ["0 for no new row, 0 more for one far down"])


if __name__ == "__main__":
    unittest.main()
