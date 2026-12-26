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
				f64 rate = window.refreshRateHz || 0.0;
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


class Display(test_stdlib_ui.UiProgram):
    def test_bindings_follow_the_rate_and_the_scale(self):
        self.assertEqual(self._run_ui_prog(STATES), [
            "60 Hz at 1, 200 wide", "143.5 Hz at 1.5, 200 wide, taken true", "143.5 Hz, no rate is taken false"])

    @live_session
    def test_a_window_of_appkit_tells_its_session(self):
        self.assertEqual(self._run_ui_prog(WINDOW), [
            "rate true, scale true, Wide, 320 wide", "rate true, Wide, 400 wide", "Wide, 300 wide", "scale 3, Wide, 310 wide",
            "without the session: Wide, 310 wide"])


if __name__ == "__main__":
    unittest.main()
