"""What a scroll moves, what stays in place, and what it costs.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_scrolling.py
"""

from __future__ import annotations

import unittest

from test_testing_tools import UI, WINDOW, Programs


class Scrolling(Programs):
    @unittest.expectedFailure  # A scroll moves only the node it is sent to, and says that a label took it.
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


if __name__ == "__main__":
    unittest.main()
