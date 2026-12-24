"""Screens made with the functions of `UI`: where their parts are, what a person changes in them, and what is an error.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_screens.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui

HEAD = """import Library.Core.Reactive.State;
import Library.Geometry.{PanZoom, Point, Rect};
import Library.UI.Inspection;
import Library.UI.PixelSurface;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.NodeStorage;
import Library.UI.Tree.Session;
import Library.UI.View.Canvas;
import Library.UI.View.Edit;
import Library.UI.View.ImageFit;
import Library.UI.View.Pane;
import Library.UI.View.UI;
import Library.UI.View.View;
import Library.UI.View.Window;

void show(UiSession session, string name, View view) {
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

PANES = HEAD + """
void drag(UiSession session, EditPhase phase, f64 distance) {
	var divider = session.tree.findByTag("list.divider");
	if (divider != null) {
		session.host.dispatchDrag(divider, Drag(phase, Point(242.0, 10.0), Point(242.0 + distance, 90.0)));
	}
	session.sync();
}

void main() {
	UiSession session = UiSession.headless(1000, 400, 120.0);
	try {
		State<bool> listOpen = State(true);
		State<bool> factsOpen = State(true);
		View list = UI.text("List").id("list");
		View stage = UI.text("Stage");
		View facts = UI.text("Facts");
		Pane side = UI.pane(list, PaneRole.Sidebar, open = listOpen);
		View split = UI.split([side, UI.pane(stage, min = 300.0), UI.pane(facts, PaneRole.Inspector, size = 280.0, open = factsOpen)]);
		UI.window("Panes", 1000, 400).body(split).mount(session.host);
		session.sync();
		show(session, "list", list);
		show(session, "stage", stage);
		show(session, "facts", facts);
		listOpen.value = false;
		factsOpen.value = false;
		session.sync();
		show(session, "stage alone", stage);
		listOpen.value = true;
		factsOpen.value = true;
		session.sync();
		show(session, "stage again", stage);
		drag(session, EditPhase.Change, 100.0);
		show(session, "wider", list);
		drag(session, EditPhase.Change, 900.0);
		show(session, "as wide as the stage allows", list);
		show(session, "least stage", stage);
		drag(session, EditPhase.Cancel, 900.0);
		show(session, "taken back", list);
		drag(session, EditPhase.Change, 60.0);
		drag(session, EditPhase.End, 60.0);
		Console.print(f"kept {side.size.peek()}");
		drag(session, EditPhase.End, -900.0);
		show(session, "narrowest", list);
	} finally {
		session.close();
	}
	refused("no pane", () => { UI.split([]); });
	refused("nothing fills the rest", () => { UI.split([UI.pane(UI.text("a"), PaneRole.Sidebar)]); });
	refused("two directions", () => { UI.split([UI.pane(UI.text("a"))], Axis.Both); });
	refused("size below min", () => { UI.pane(UI.text("a"), size = 10.0, min = 20.0); });
}
"""

LAYERS = HEAD + """
void main() {
	UiSession session = UiSession.headless(800, 500, 120.0);
	try {
		State<bool> shown = State(true);
		State<string> name = State("one");
		View stage = UI.text("Stage");
		View panel = UI.surface(UI.label(() => name.value)).size(220, 36).align(LayoutAlign.End).visible(() => shown.value);
		Window window = UI.window("Layers", 800, 500).body(UI.layers([stage, panel]));
		window.mount(session.host);
		session.sync();
		show(session, "stage", stage);
		show(session, "panel", panel);
		shown.value = false;
		session.sync();
		show(session, "stage alone", stage);
		ControlHost host = session.host;
		refused("second mount", () => { window.mount(host); });
		window.unmount(session.host);
		Console.print(f"nodes {session.tree.nodeCount}");
	} finally {
		session.close();
	}
}
"""

SCROLLING = HEAD + """
void main() {
	UiSession session = UiSession.headless(400, 300, 120.0);
	try {
		View first = UI.text("First").height(500);
		View second = UI.text("Second").height(400);
		View list = UI.scroll(UI.column([first, second], gap = 0.0));
		State<PanZoom> camera = State(PanZoom(10.0, 20.0, 2.0));
		View plan = UI.canvas((canvas) => { canvas.fill(canvas.bounds, Ink.Accent); });
		View map = UI.zoomable(plan, Size(400.0, 300.0), camera);
		UI.window("Scrolling", 400, 300).body(UI.row([list, map], gap = 0.0, align = LayoutAlign.Stretch)).mount(session.host);
		session.sync();
		show(session, "first", first);
		show(session, "second", second);
		show(session, "plan", plan);
		Console.print(f"scrolled {session.dispatchEvent(UiSyntheticEvent.Scroll(list.handle, 0.0, 100.0))}");
		session.sync();
		show(session, "first", first);
		session.dispatchEvent(UiSyntheticEvent.Scroll(list.handle, 0.0, 9000.0));
		session.sync();
		show(session, "second at the end", second);
		camera.value = PanZoom(0.0, 0.0, 1.0);
		session.sync();
		show(session, "plan at zoom 1", plan);
		session.dispatchEvent(UiSyntheticEvent.Scroll(map.handle, 5.0, 0.0));
		session.sync();
		show(session, "plan scrolled", plan);
		Console.print(f"camera {camera.peek().x} {camera.peek().y} {camera.peek().zoom}");
	} finally {
		session.close();
	}
	refused("no size", () => { UI.zoomable(UI.text("a"), Size(), State(PanZoom())); });
}
"""

PICTURES = HEAD + """
/// Compares two versions of a photo at a line, and shows the part that will stay: a prefab.
View comparison(State<f64> line, Rect kept) {
	return UI.canvas((canvas) => {
		Rect all = canvas.bounds;
		// The line is 2 points wide, and stays inside at both ends.
		f64 x = 1.0 + (all.width - 2.0) * line.value;
		canvas.line(Point(x, 0.0), Point(x, all.height), Ink.Border, 2.0);
		canvas.outline(Rect(kept.x * all.width, kept.y * all.height, kept.width * all.width, kept.height * all.height), Ink.Accent);
	});
}

void shapes(string name, Canvas canvas) {
	for shape in canvas.shapes {
		Console.print(f"{name}: {shape.from.x} {shape.from.y} {shape.to.x} {shape.to.y}");
	}
}

void showPicture(UiSession session, View view) {
	RgbaFrame? picture = session.tree.imageOf(view.handle);
	Console.print(picture != null ? f"picture {picture.width}" : "no picture");
}

void place(string name, Size picture, Size view, ImageFit fit, f64 backingScale = 1.0) {
	Rect at = placeImage(picture, view, fit, backingScale);
	Console.print(f"{name}: {at.x} {at.y} {at.width} {at.height}");
}

void main() {
	Size screen = Size(320.0, 240.0);
	place("pixels", screen, Size(700.0, 500.0), ImageFit.Pixels);
	place("pixels at 2x", screen, Size(500.0, 500.0), ImageFit.Pixels, 2.0);
	place("pixels in a small view", screen, Size(160.0, 200.0), ImageFit.Pixels);
	place("fit", screen, Size(1000.0, 480.0), ImageFit.Fit);
	place("fill", screen, Size(1000.0, 500.0), ImageFit.Fill);
	place("stretch", screen, Size(100.0, 50.0), ImageFit.Stretch);
	place("empty", Size(), Size(100.0, 50.0), ImageFit.Fit);
	UiSession session = UiSession.headless(400, 200, 120.0);
	try {
		State<bool> second = State(false);
		RgbaFrame one = RgbaFrame.allocate(16, 12);
		RgbaFrame two = RgbaFrame.allocate(8, 8);
		State<f64> line = State(0.5);
		View photo = UI.image(() => second.value ? two : one);
		View over = comparison(line, Rect(0.25, 0.5, 0.5, 0.25));
		UI.window("Pictures", 400, 200).body(UI.layers([photo, over])).mount(session.host);
		session.sync();
		showPicture(session, photo);
		second.value = true;
		session.sync();
		showPicture(session, photo);
		shapes("at first", session.tree.drawingOf(over.handle));
		line.value = 1.0;
		session.dispatchEvent(UiSyntheticEvent.Resize(200.0, 100.0));
		session.sync();
		shapes("smaller", session.tree.drawingOf(over.handle));
	} finally {
		session.close();
	}
}
"""

CONTROLS = HEAD + """
void main() {
	UiSession session = UiSession.headless(400, 300, 120.0);
	try {
		State<f64> tile = State(160.0);
		State<bool> grid = State(true);
		State<string> name = State("Lake");
		View size = UI.slider(tile, min = 80.0, max = 400.0).labeled("Size");
		View asGrid = UI.toggle(grid).labeled("Show as a long word");
		View title = UI.textField(name, "Name").labeled("Name");
		View shown = UI.label(() => f"{name.value} {i64(tile.value)}").enabled(() => grid.value);
		UI.window("Controls", 400, 300).body(UI.form([size, UI.section("More", [asGrid, title]), shown])).mount(session.host);
		session.sync();
		Rect? first = session.host.layout.frame.rectOf(session.tree, size.handle);
		Rect? other = session.host.layout.frame.rectOf(session.tree, title.handle);
		Console.print(f"one column {first != null && other != null && first.x == other.x && other.y > first.y}");
		Console.print(f"slider {session.tree.valueOf(size.handle)}");
		session.host.dispatchSlider(size.handle, 0.5, EditPhase.Change);
		session.host.dispatchToggle(asGrid.handle);
		session.host.dispatchTextEdit(title.handle, "Sea", EditPhase.Change);
		session.sync();
		Console.print(f"{session.tree.textOf(shown.handle)}, enabled {session.tree.isEnabled(shown.handle)}");
		session.host.dispatchTextEdit(title.handle, "Lake", EditPhase.Cancel);
		tile.value = 400.0;
		session.sync();
		Console.print(f"{session.tree.textOf(shown.handle)}, slider {session.tree.valueOf(size.handle)}");
		Console.print(session.tree.textOf(title.handle));
	} finally {
		session.close();
	}
}
"""


class Screens(test_stdlib_ui.UiProgram):
    def test_panes_open_close_and_follow_their_divider(self):
        self.assertEqual(self._run_ui_prog(PANES), [
            "list: 0 0 240 400", "stage: 245 0 470 400", "facts: 720 0 280 400", "stage alone: 0 0 1000 400",
            "stage again: 245 0 470 400", "wider: 0 0 340 400", "as wide as the stage allows: 0 0 410 400",
            "least stage: 415 0 300 400", "taken back: 0 0 240 400", "kept 300", "narrowest: 0 0 160 400",
            "no pane: refused", "nothing fills the rest: refused", "two directions: refused", "size below min: refused"])

    def test_a_layer_over_a_stage_never_moves_it(self):
        self.assertEqual(self._run_ui_prog(LAYERS), [
            "stage: 0 0 800 500", "panel: 580 464 220 36", "stage alone: 0 0 800 500", "second mount: too late", "nodes 0"])

    def test_content_moves_as_far_as_it_goes(self):
        self.assertEqual(self._run_ui_prog(SCROLLING), [
            "first: 0 0 200 500", "second: 0 500 200 400", "plan: 180 -40 800 600", "scrolled true",
            "first: 0 -100 200 500", "second at the end: 0 -100 200 400", "plan at zoom 1: 200 0 400 300",
            "plan scrolled: 195 0 400 300", "camera 5 0 1", "no size: refused"])

    def test_a_picture_and_a_canvas_follow_their_view(self):
        self.assertEqual(self._run_ui_prog(PICTURES), [
            "pixels: 30 10 640 480", "pixels at 2x: 10 70 480 360", "pixels in a small view: 0 40 160 120",
            "fit: 180 0 640 480", "fill: 0 -125 1000 750", "stretch: 0 0 100 50", "empty: 0 0 0 0",
            "picture 16", "picture 8", "at first: 200 0 200 200", "at first: 100 100 300 150",
            "smaller: 199 0 199 100", "smaller: 50 50 150 75"])

    def test_a_control_changes_a_state_and_shows_it(self):
        self.assertEqual(self._run_ui_prog(CONTROLS), [
            "one column true", "slider 0.25", "Sea 240, enabled false", "Lake 400, slider 1", "Lake"])


if __name__ == "__main__":
    unittest.main()
