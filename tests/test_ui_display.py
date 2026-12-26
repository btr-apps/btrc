"""A window follows its display and its size: the session's refresh rate, its scale, and what reads them.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_ui_display.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui
from native_macos import live_session


class Display(test_stdlib_ui.UiProgram):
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
