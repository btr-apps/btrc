"""A window follows its display and its size: the session's refresh rate, its scale, and what reads them.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_ui_display.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui
from native_macos import live_session

HEAD = """import Library.Core.Collections.Handle;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.{Display, Session};
import Library.UI.View.{UI, View};

/// The text of the label, and its size.
string shown(UISession session, View label) {
	for node in session.inspectTree() {
		if (node.handle == label.handle) { return f"{node.text}, {node.frame.width} wide"; }
	}
	return "none";
}
"""

STATES = HEAD + """
void main() {
	UISession session = UISession.headless(200, 100, 60.0);
	try {
		Display display = session.display;
		View label = UI.label(f"{display.refreshHz} Hz at {display.scale}").grow();
		UI.window("Display", 200, 100).body(label).mount(session.host);
		session.sync();
		Console.print(shown(session, label));
		bool isTaken = session.dispatchEvent(UISyntheticEvent.SetRefreshRate(143.5));
		session.dispatchEvent(UISyntheticEvent.SetScale(1.5));
		session.sync();
		Console.print(f"{shown(session, label)}, taken {isTaken}");
		bool isWrong = session.dispatchEvent(UISyntheticEvent.SetRefreshRate(0.0)) || session.dispatchEvent(UISyntheticEvent.SetRefreshRate(Math.inf()));
		Console.print(f"{session.displayRefreshHz} Hz, no rate is taken {isWrong}");
	} finally { session.close(); }
}
"""

WINDOW = HEAD + """import Library.UI.Backends.{AppKitBackend, AppKitWindow};

void main() {
	AppKitWindow window = AppKitWindow.create("Display", ThemeMode.Dark);
	try {
		window.setContentSize(320.0, 200.0);
		window.show();
		AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
		try {
			backend.attachWindow(window);
			// Neither of these is right.
			UISession session = UISession.withBackend(backend, 320.0, 200.0, 1.0, backend, ThemeMode.Dark, 7.0, 128, true);
			try {
				backend.attachSession(session);
				View label = UI.label("Wide").grow();
				UI.window("Display", 320, 200).body(label).mount(session.host);
				session.sync();
				var (shownRate, _scale) = window.display;
				f64 rate = shownRate || 0.0;
				Console.print(f"rate {rate > 1.0 && session.displayRefreshHz == rate}, scale {session.backingScale == window.backingScaleFactor}, {shown(session, label)}");
				// As when a person pulls at the window's edge: only AppKit tells of it.
				session.dispatchEvent(UISyntheticEvent.SetRefreshRate(1.0));
				window.setContentSize(400.0, 260.0);
				Console.print(f"rate {session.displayRefreshHz == rate}, {shown(session, label)}");
				session.dispatchEvent(UISyntheticEvent.Resize(300.0, 150.0));
				Console.print(f"{shown(session, label)}");
				// A scale that somebody has set stays.
				session.dispatchEvent(UISyntheticEvent.SetScale(3.0));
				window.setContentSize(310.0, 150.0);
				Console.print(f"scale {session.backingScale}, {shown(session, label)}");
				backend.attachSession(null);
				window.setContentSize(500.0, 150.0);
				Console.print(f"without the session: {shown(session, label)}");
			} finally { session.close(); }
		} finally { backend.close(); }
		window.setContentSize(320.0, 200.0);
	} finally { window.close(); }
}
"""

# A window that the test moves between displays, also while its list scrolls. As a system's backend does, it tells the session how
# it is now after each change. What a window shows then has to be, pixel by pixel, what it shows
# when it was on that display from the start.
MOVES = HEAD + """import Library.Core.Reactive.{Selection, State, StateList};
import Library.Geometry.{Point, Rect};
import Library.Image.{Color, Image};
import Library.Testing.Measure;
import Library.UI.FrameBuffer;
import Library.UI.Items.ItemLayout;
import Library.UI.View.{Canvas, ImageFit};

/// A display, and the largest window that has room on it.
struct Screen {
	f64 rate;
	f64 scale;
	Size most = Size(4000.0, 4000.0);
}

/// A window, the session that shows its content, and the views of it.
class TestWindow {
	const UISession session;
	const View list;
	Size size;
	Screen? screen;

	TestWindow(Screen screen, Size size, StateList<string> songs, Image cover, ItemLayout layout, bool isAlone) {
		self.session = UISession.headless(i64(size.width), i64(size.height), screen.rate, backingScale = screen.scale);
		self.size = size;
		self.screen = screen;
		self.list = UI.items<string>(songs, (song) => UI.row([UI.image(cover, ImageFit.Fit).width(17.0).height(13.0), UI.label(song.value)]), layout, Selection()).grow();
		View drawing = UI.canvas((canvas) => {
			canvas.line(Point(0.0, 7.3), Point(canvas.bounds.width, 7.3), Ink.Accent);
			canvas.text("Volume", Rect(3.0, 8.0, 60.0, 15.0));
		}).height(24.0);
		UI.window("Songs", size.width, size.height).body(isAlone ? self.list : UI.column([UI.label("Songs"), drawing, self.list])).mount(self.session.host);
	}

	/// Says how it is now, as a system does it after each change.
	void tell() {
		Screen? on = self.screen;
		self.session.followWindow(self.size, on != null ? on.rate : null, on != null ? on.scale : null);
	}

	/// Moves it to `screen`, which can be too small for it, or to none.
	void moveTo(Screen? screen) {
		self.screen = screen;
		if (screen != null) { self.size = Size(Math.min(self.size.width, screen.most.width), Math.min(self.size.height, screen.most.height)); }
		self.tell();
	}

	void scroll(f64 by) {
		self.session.dispatchEvent(UISyntheticEvent.Scroll(self.list.handle, 0.0, by));
		self.session.sync();
	}
}

/// The song at the top of the list, and where its row begins.
(string, f64) topRow(TestWindow window) {
	Vector<UIInspectNode> nodes = window.session.inspectTree();
	f64 listTop = 0.0;
	for node in nodes { listTop = node.handle == window.list.handle ? node.frame.y : listTop; }
	f64 top = 1000000.0;
	Handle<View> first = Handle();
	for node in nodes {
		if (node.parentHandle == window.list.handle && node.visible && node.frame.bottom > listTop + 1.0 && node.frame.y < top) {
			top = node.frame.y;
			first = node.handle;
		}
	}
	return (songIn(window, first), top - listTop);
}

string songIn(TestWindow window, Handle<View> row) {
	for node in window.session.inspectTree() {
		if (node.parentHandle == row && node.text.startsWith("Song")) { return node.text; }
	}
	return "none";
}

/// Where the row of `song` begins.
f64 placeOf(TestWindow window, string song) {
	Vector<UIInspectNode> nodes = window.session.inspectTree();
	f64 listTop = 0.0;
	for node in nodes { listTop = node.handle == window.list.handle ? node.frame.y : listTop; }
	for node in nodes {
		if (node.parentHandle == window.list.handle && node.visible && songIn(window, node.handle) == song) { return node.frame.y - listTop; }
	}
	return Math.nan();
}

/// Whether a song is still where it was, but for the pixels that it snaps to.
bool isStill(TestWindow window, string song, f64 place) {
	return Math.abs(placeOf(window, song) - place) <= 1.0;
}

/// How many pixels differ from a window that was on this display from the start and shows the same song at the same place.
i64 differing(TestWindow window, Screen screen, f64 scrolled, StateList<string> songs, Image cover, ItemLayout layout, bool isAlone) {
	TestWindow other = TestWindow(screen, window.size, songs, cover, layout, isAlone);
	try {
		other.session.sync();
		other.scroll(scrolled);
		// Rows that were measured on the way can be higher or lower than expected, so the same place is another distance.
		var (first, place) = topRow(window);
		for (i64 i = 0; i < 4 && placeOf(other, first) != place; i += 1) { other.scroll(placeOf(other, first) - place); }
		FrameBuffer mine = FrameBuffer();
		FrameBuffer expected = FrameBuffer();
		window.session.captureFrame(mine);
		other.session.captureFrame(expected);
		if (mine.width != expected.width || mine.height != expected.height) { return -1; }
		return mine.copy().differingPixels(expected.copy());
	} finally { other.session.close(); }
}

void move(ItemLayout layout, string name, bool isAlone) {
	StateList<string> songs = StateList<string>();
	for (i64 i = 0; i < 100000; i += 1) { songs.add(f"Song {i}"); }
	Image cover = Image.allocate(40, 20);
	cover.fillRect(0, 0, 40, 10, Color(255, 0, 0, 255));
	Screen laptop = Screen(120.0, 2.0, Size(300.0, 200.0));
	Screen large = Screen(59.94, 1.0);
	Screen odd = Screen(143.5, 1.25);
	TestWindow window = TestWindow(large, Size(420.0, 300.0), songs, cover, layout, isAlone);
	try {
		window.session.sync();
		f64 scrolled = 163.3;
		window.scroll(scrolled);
		var (first, place) = topRow(window);
		// Most of it is on the laptop now, then on the large one again, while the list scrolls. The window is as large as before.
		bool isRight = true;
		for (i64 i = 0; i < 6; i += 1) {
			Screen now = i % 2 == 0 ? Screen(laptop.rate, laptop.scale) : odd;
			window.moveTo(now);
			isRight = isRight && isStill(window, first, place) && window.session.displayRefreshHz == now.rate;
			i64 wrong = differing(window, now, scrolled, songs, cover, layout, isAlone);
			if (wrong != 0) { Console.print(f"  move {i}: {wrong} pixels"); }
			window.scroll(3.7);
			scrolled += 3.7;
			var (next, there) = topRow(window);
			first = next;
			place = there;
			wrong = differing(window, now, scrolled, songs, cover, layout, isAlone);
			if (wrong != 0) { Console.print(f"  scroll {i}: {wrong} pixels"); }
		}
		Console.print(f"{name}: across two displays, still rows and the right rates {isRight}");
		// The display is unplugged: the window is on none for a moment, and then on the laptop's, which is smaller. The laptop closes, and
		// it's the same the other way round.
		window.moveTo(null);
		Console.print(f"{name}: on no display {window.session.displayRefreshHz} Hz, {isStill(window, first, place)}, {differing(window, odd, scrolled, songs, cover, layout, isAlone)} pixels differ");
		window.moveTo(laptop);
		Console.print(f"{name}: on the laptop {window.session.displayRefreshHz} Hz, {window.size}, {isStill(window, first, place)}, {differing(window, laptop, scrolled, songs, cover, layout, isAlone)} pixels differ");
		window.moveTo(null);
		window.moveTo(large);
		Console.print(f"{name}: it's closed {window.session.displayRefreshHz} Hz, {isStill(window, first, place)}, {differing(window, large, scrolled, songs, cover, layout, isAlone)} pixels differ");
		// Another rate alone arranges nothing and allocates nothing.
		i64 nodes = window.session.host.totalReconciledNodes;
		i64 before = Measure.allocations();
		for (i64 rate = 24; rate <= 120; rate += 24) {
			window.screen = Screen(f64(rate), large.scale);
			window.tell();
		}
		i64 made = Measure.allocations() - before;
		Console.print(f"{name}: another rate {window.session.displayRefreshHz} Hz, {window.session.host.totalReconciledNodes - nodes} nodes changed, {made} allocations");
	} finally { window.session.close(); }
}

void main() {
	move(ItemLayout.Rows(20.0), "rows", false);
	// A list that fills the window keeps its size, so only the scale tells it of the other display.
	move(ItemLayout.Rows(20.0), "only rows", true);
	move(ItemLayout.FittedRows(20.0), "fitted rows", false);
}
"""


class Display(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_bindings_follow_the_rate_and_the_scale(self):
        self.assertEqual(self._run_ui_prog(STATES), [
            "60 Hz at 1, 200 wide", "143.5 Hz at 1.5, 200 wide, taken true", "143.5 Hz, no rate is taken false"])

    def test_a_window_moves_between_displays(self):
        self.assertEqual(self._run_ui_prog(MOVES), [line for name in ("rows", "only rows", "fitted rows") for line in (
            f"{name}: across two displays, still rows and the right rates true",
            f"{name}: on no display 143.5 Hz, true, 0 pixels differ",
            f"{name}: on the laptop 120 Hz, Size(300, 200), true, 0 pixels differ",
            f"{name}: it's closed 59.94 Hz, true, 0 pixels differ",
            f"{name}: another rate 120 Hz, 0 nodes changed, 0 allocations")])

    @live_session
    def test_a_window_of_appkit_tells_its_session(self):
        self.assertEqual(self._run_ui_prog(WINDOW), [
            "rate true, scale true, Wide, 320 wide", "rate true, Wide, 400 wide", "Wide, 300 wide", "scale 3, Wide, 310 wide",
            "without the session: Wide, 310 wide"])

    @live_session
    def test_the_bars_of_appkit_that_take_room(self):
        """The person's own choice of scroll bars, which an argument sets here for this program alone. AppKit's bar takes as much as the
        layout has left for it."""
        program = """import Library.Core.Reactive.StateList;
import Library.Geometry.Rect;
import Library.UI.Backends.{AppKitBackend, AppKitReader};
import Library.UI.Items.ItemLayout;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{Axis, UI, View};

StateList<string> songs(i64 count) {
	Vector<string> names = [];
	for (i64 i = 0; i < count; i += 1) { names.push(f"Song {i}"); }
	return StateList<string>(names);
}

void main() {
	AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
	try {
		f64 room = backend.viewLook.barRoom;
		Vector<string> names = ["many rows", "few rows", "a wide content", "a large content"];
		Vector<View> views = [UI.items<string>(songs(1000), (song) => UI.label(song.value), ItemLayout.Rows(20.0)), UI.items<string>(songs(3), (song) => UI.label(song.value), ItemLayout.Rows(20.0)),
			UI.scroll(UI.label("wide").size(900.0, 20.0), Axis.Both), UI.scroll(UI.label("large").size(900.0, 900.0), Axis.Both)];
		UISession session = UISession.withBackend(backend, 800.0, 200.0, 60.0);
		try {
			backend.attachSession(session);
			UI.window("Bars", 800, 200).body(UI.row(views)).mount(session.host);
			session.sync();
			Console.print(f"takes room {room > 0.0}");
			for (i64 i = 0; i < 4; i += 1) {
				View view = views[i];
				Rect place = backend.shown.frameOf(view.handle) || Rect();
				Rect seen = backend.shown.visibleRectOf(view.handle) || Rect();
				var (isDown, isAcross) = session.tree.barsOf(view.handle);
				Console.print(f"{names[i]}: beside it {isDown} {place.width - seen.width == (isDown ? room : 0.0)}, below it {isAcross} {place.height - seen.height == (isAcross ? room : 0.0)}");
			}
		} finally { session.close(); }
	} finally { backend.close(); }
}
"""
        self.assertEqual(self._run_ui_prog(program, arguments=("-AppleShowScrollBars", "Always")), [
            "takes room true", "many rows: beside it true true, below it false true", "few rows: beside it false true, below it false true",
            "a wide content: beside it false true, below it true true", "a large content: beside it true true, below it true true"])
        self.assertEqual(self._run_ui_prog(program, arguments=("-AppleShowScrollBars", "WhenScrolling")), [
            "takes room false", *(f"{name}: beside it false true, below it false true" for name in ("many rows", "few rows", "a wide content", "a large content"))])


if __name__ == "__main__":
    unittest.main()
