"""What a scroll moves, what stays in place, and what it costs.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_scrolling.py
"""

from __future__ import annotations

import unittest

from test_testing_tools import UI, WINDOW, Programs


class Scrolling(Programs):
    def test_a_scroll_goes_on_to_the_nearest_container_that_can_move(self):
        self.assertEqual(self.lines(WINDOW + """import Library.UI.Geometry;
import Library.UI.Inspection;

u64 inside(UiSession session, u64 parent, ControlKind kind, string tag, f64 width, f64 height) {
	u64 made = session.host.createNode(kind, tag);
	session.tree.setPreferredSize(made, width, height);
	session.host.appendChild(parent, made);
	return made;
}

u64 scroller(UiSession session, u64 parent, string tag, ViewportMode mode, f64 content) {
	u64 made = inside(session, parent, ControlKind.Viewport, tag, 200.0, 100.0);
	bool sideways = mode == ViewportMode.ScrollX;
	session.tree.setMaxSize(made, 200.0, 100.0);
	session.tree.setViewportMode(made, mode);
	session.tree.setViewportContentSize(made, sideways ? content : 200.0, sideways ? 100.0 : content);
	session.host.onScroll(made, (u64 _node, f64 x, f64 y) => { Console.print(f"{tag} moved {i64(x)} {i64(y)}"); });
	return made;
}

void scroll(UiSession session, string name, u64 node, f64 x, f64 y) {
	Console.print(f"{name}: {session.dispatchEvent(UiSyntheticEvent.Scroll(node, x, y))}");
}

void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		u64 root = window(session, 640.0, 400.0);
		u64 page = scroller(session, root, "page", ViewportMode.ScrollY, 1000.0);
		u64 list = scroller(session, page, "list", ViewportMode.ScrollY, 150.0);
		u64 strip = scroller(session, list, "strip", ViewportMode.ScrollX, 260.0);
		u64 title = inside(session, strip, ControlKind.Label, "title", 60.0, 20.0);
		u64 play = inside(session, strip, ControlKind.Button, "play", 60.0, 20.0);
		u64 plot = inside(session, list, ControlKind.Canvas, "plot", 60.0, 20.0);
		u64 menu = inside(session, page, ControlKind.Popover, "menu", 80.0, 40.0);
		u64 choice = inside(session, menu, ControlKind.Label, "choice", 60.0, 20.0);
		u64 alone = inside(session, root, ControlKind.Label, "alone", 60.0, 20.0);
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
		session.host.onScroll(plot, (u64 _node, f64 x, f64 y) => { Console.print(f"plot {i64(x)} {i64(y)}"); });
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

    @unittest.expectedFailure  # Each new line takes the view to the end, and gives it a size that isn't its own.
    def test_a_log_follows_its_end_only_while_the_reader_is_there(self):
        self.assertEqual(self.lines(WINDOW + """import Library.UI.Geometry;
import Library.UI.Inspection;
import Library.UI.Widgets.LogView;

/// The first and the last line that are shown whole.
string seen(UiSession session, LogView log) {
	session.sync();
	UiInspectNode? view = session.inspectNode(session.tree.findByTag("log.vp") || 0);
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

void scroll(UiSession session, string tag, f64 y) {
	session.dispatchEvent(UiSyntheticEvent.Scroll(session.tree.findByTag(tag) || 0, 0.0, y));
}

void write(UiSession session, LogView log, i64 first, i64 end) {
	for (i64 line = first; line < end; line += 1) {
		log.append(session.host, LogLevel.Info, f"line {line}");
	}
}

void main() {
	UiSession session = UiSession.headless(640, 238, 120.0);
	try {
		LogView log = LogView(session.host, window(session, 640.0, 238.0), "log", 64, 20.0);
		session.sync();
		write(session, log, 0, 50);
		Console.print(f"at the end: {seen(session, log)}");
		scroll(session, "log.vp", -400.0);
		Console.print(f"scrolled back: {seen(session, log)}");
		write(session, log, 50, 51);
		Console.print(f"one more line: {seen(session, log)}");
		write(session, log, 51, 81);
		Console.print(f"after the oldest are gone: {seen(session, log)}");
		write(session, log, 81, 111);
		Console.print(f"after these are gone too: {seen(session, log)}");
		scroll(session, "log.vp", 100000.0);
		write(session, log, 111, 112);
		Console.print(f"back at the end: {seen(session, log)}");
		session.dispatchEvent(UiSyntheticEvent.Resize(640.0, 138.0));
		session.tree.setPreferredSize(session.host.root, 640.0, 138.0);
		session.sync();
		write(session, log, 112, 113);
		Console.print(f"in a smaller window: {seen(session, log)}");
		log.setFollowTail(session.host, false);
		write(session, log, 113, 114);
		Console.print(f"not to follow: {seen(session, log)}");
		session.dispatchEvent(UiSyntheticEvent.Click(log.followSwitchHandle));
		Console.print(f"to follow: {seen(session, log)}");
	} finally {
		session.close();
	}
}
""", UI), ["at the end: line 40 to line 49", "scrolled back: line 20 to line 29", "one more line: line 20 to line 29",
           "after the oldest are gone: line 20 to line 29", "after these are gone too: line 47 to line 56",
           "back at the end: line 102 to line 111", "in a smaller window: line 108 to line 112",
           "not to follow: line 108 to line 112", "to follow: line 109 to line 113"])


if __name__ == "__main__":
    unittest.main()
