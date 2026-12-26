"""Screens made with the functions of `UI`: where their parts are, what a person changes in them, and what is an error.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_screens.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui

HEAD = """import Library.Core.Reactive.State;
import Library.Image.Image;
import Library.Geometry.{PanZoom, Point, Rect};
import Library.UI.Input.Drag;
import Library.UI.Inspection;
import Library.UI.FrameBuffer;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.NodeStorage;
import Library.UI.Layout.LayoutAlign;
import Library.UI.Tree.Session;
import Library.UI.View.Axis;
import Library.UI.View.Canvas;
import Library.UI.View.ImageFit;
import Library.UI.View.Pane;
import Library.UI.View.UI;
import Library.UI.View.View;
import Library.UI.View.Window;

void show(UISession session, string name, View view) {
	Rect? at = session.host.layout.frame.rectOf(session.tree, view.handle);
	Console.print(at != null ? f"{name}: {i64(at.x)} {i64(at.y)} {i64(at.width)} {i64(at.height)}" : f"{name}: none");
}

void refused(string name, Function<void()> run) {
	try {
		run();
		Console.print(f"{name}: accepted");
	} catch (InvalidArgumentError _error) {
		Console.print(f"{name}: refused");
	} catch (StateError _error) {
		Console.print(f"{name}: too late");
	}
}
"""


class Screens(test_stdlib_ui.UiProgram):
    pass


if __name__ == "__main__":
    unittest.main()
