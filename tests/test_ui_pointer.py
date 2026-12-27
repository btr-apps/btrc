"""What the session does with a mouse, a finger and a pen, and what a view hears of them."""

import unittest

import test_stdlib_ui

HEAD = """import Library.Commands.Command;
import Library.Core.Collections.Handle;
import Library.Geometry.{Point, Rect};
import Library.Testing.Measure;
import Library.UI.Input.{Drag, HeldKeys, Pinch, Pointer};
import Library.UI.Inspection;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

Point middleOf(UISession session, View view) {
	return (session.host.layout.frame.rectOf(session.tree, view.handle) || Rect()).center;
}
"""

PRESSES = HEAD + """
void main() {
	UISession session = UISession.headless(300, 200, 120.0);
	try {
		i64 clicks = 0;
		i64 doubles = 0;
		View find = UI.button(session.commands.action("find", "Find", () => { clicks += 1; })).height(40.0);
		View pad = UI.column([UI.label("Pad")]).height(100.0);
		UI.window("Pointer", 300, 200).body(UI.column([find, pad])).mount(session.host);
		session.host.onDoubleClick(find.handle, (_node) => { doubles += 1; });
		session.host.onDragged(pad.handle, (_node, drag) => {
			Console.print(f"{drag.phase} by {drag.x} with {drag.pointer.kind}, {drag.pointer.pressure}");
		});
		session.sync();
		Point at = middleOf(session, find);
		bool isTaken = session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(at, 0, button = MouseButton.Secondary)));
		bool isReleased = session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(at, 1, button = MouseButton.Secondary)));
		Console.print(f"secondary: {isTaken} {isReleased}, {clicks} clicks");
		// The system counts the clicks: 1 and 1 at once is no double click, and 1 and 2 after ten seconds is one.
		for (i64 i = 0; i < 2; i += 1) {
			session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(at, 10 + i, clicks = 1)));
			session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(at, 10 + i, clicks = 1)));
		}
		Console.print(f"{clicks} clicks, {doubles} double");
		session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(at, 10000000000, clicks = 2)));
		session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(at, 10000000000, clicks = 2)));
		Console.print(f"{clicks} clicks, {doubles} double");
		// A pen draws, and a finger beside it changes nothing.
		Point start = middleOf(session, pad);
		session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(start, 0, kind = PointerKind.Pen, pressure = 0.25, finger = 7)));
		Console.print(session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(at, 1, kind = PointerKind.Finger, finger = 8))));
		session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(start.x + 30.0, start.y), 2, kind = PointerKind.Pen, pressure = 0.5, finger = 7)));
		session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(start.x + 90.0, start.y), 2, kind = PointerKind.Finger, finger = 8)));
		Console.print(session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(start.x + 90.0, start.y), 3, kind = PointerKind.Finger, finger = 8))));
		Console.print(session.dispatchEvent(UISyntheticEvent.PointerCancel(Pointer(finger = 8))));
		session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(start.x + 40.0, start.y), 4, kind = PointerKind.Pen, pressure = 0.0, finger = 7)));
		session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(start, 5, finger = 9)));
		session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(start.x + 30.0, start.y), 6, finger = 9)));
		Console.print(session.dispatchEvent(UISyntheticEvent.PointerCancel(Pointer(finger = 9))));
	} finally { session.close(); }
}
"""

MOVES = HEAD + """
void main() {
	UISession session = UISession.headless(300, 300, 120.0);
	try {
		View inner = UI.column([UI.label("Inner")]).height(60.0);
		View outer = UI.column([inner, UI.label("Outer").height(40.0)]);
		View rows = UI.scroll(UI.column([UI.label("Rows").height(500.0)])).height(80.0);
		View all = UI.column([outer, rows]);
		UI.window("Pointer", 300, 300).body(all).mount(session.host);
		session.sync();
		i64 heard = 0;
		bool isLoud = true;
		session.host.onHovered(inner.handle, (pointer) => {
			heard += 1;
			if (isLoud) { Console.print(pointer != null ? f"inner {pointer.kind} {pointer.pressure}" : "inner left"); }
		});
		session.host.onHovered(outer.handle, (pointer) => {
			heard += 1;
			if (isLoud) { Console.print(pointer != null ? "outer" : "outer left"); }
		});
		session.host.onWheel(all.handle, (_pointer, x, y) => { Console.print(f"wheel {x} {y}"); });
		session.host.onPinched(outer.handle, (pinch) => { Console.print(f"pinch {pinch.factor}, turn {pinch.turn}, moved {pinch.moved.x} {pinch.moved.y}"); });
		Point within = middleOf(session, inner);
		Point below = Point(within.x, within.y + 50.0);
		Point inRows = middleOf(session, rows);
		Console.print(session.dispatchEvent(UISyntheticEvent.Hover(Pointer(within, kind = PointerKind.Pen))));
		session.dispatchEvent(UISyntheticEvent.Hover(Pointer(below)));
		Console.print(session.dispatchEvent(UISyntheticEvent.Hover(Pointer(inRows))));
		session.dispatchEvent(UISyntheticEvent.Hover(Pointer(within)));
		session.dispatchEvent(UISyntheticEvent.Hover(null));
		Console.print(session.dispatchEvent(UISyntheticEvent.Hover(null)));
		Console.print(session.dispatchEvent(UISyntheticEvent.Wheel(Pointer(within), 0.0, 12.0)));
		Console.print(session.dispatchEvent(UISyntheticEvent.Wheel(Pointer(inRows), 0.0, 12.0)));
		session.dispatchEvent(UISyntheticEvent.Pinch(within.x, within.y, 2.0, 0.5, Point(3.0, 4.0)));
		isLoud = false;
		i64 before = 0;
		for (i64 round = 0; round < 2; round += 1) {
			before = Measure.allocations();
			for (i64 i = 0; i < 500; i += 1) {
				session.dispatchEvent(UISyntheticEvent.Hover(Pointer(i % 2 == 0 ? within : below, i)));
			}
		}
		Console.print(f"{Measure.allocations() - before} objects for 500 movements, {heard > 1000}");
	} finally { session.close(); }
}
"""


class PointerTest(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_a_press_belongs_to_one_finger_and_the_first_button(self):
        """Other buttons click nothing. The system's own count of clicks says what is a double click."""
        self.assertEqual(self._run_ui_prog(PRESSES), [
            "secondary: false false, 0 clicks", "2 clicks, 0 double", "3 clicks, 1 double", "false", "DragPhase.Move by 30 with PointerKind.Pen, 0.5", "false", "false",
            "DragPhase.End by 40 with PointerKind.Pen, 0", "DragPhase.Move by 30 with PointerKind.Mouse, 1", "DragPhase.Cancel by 0 with PointerKind.Mouse, 1", "true"])

    def test_the_nearest_view_hears_of_a_pointer_that_isnt_pressed(self):
        """A wheel goes to a view that uses it, unless one that scrolls is nearer. Nothing is allocated for a movement."""
        self.assertEqual(self._run_ui_prog(MOVES), [
            "inner PointerKind.Pen 0", "true", "inner left", "outer", "outer left", "false", "inner PointerKind.Mouse 0", "inner left", "false", "wheel 0 12", "true", "false",
            "pinch 2, turn 0.5, moved 3 4", "0 objects for 500 movements, true"])


if __name__ == "__main__":
    unittest.main()
