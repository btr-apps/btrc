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

PANES = HEAD + """
void drag(UISession session, DragPhase phase, f64 distance) {
	session.host.dispatchDrag(session.tree.findByTag("list.divider"), Drag(phase, Point(242.0, 10.0), Point(242.0 + distance, 90.0)));
	session.sync();
}

void main() {
	UISession session = UISession.headless(1000, 400, 120.0);
	try {
		State<bool> listOpen = State(true);
		State<bool> factsOpen = State(true);
		View list = UI.label("List").id("list");
		View stage = UI.label("Stage");
		View facts = UI.label("Facts");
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
		drag(session, DragPhase.Move, 100.0);
		show(session, "wider", list);
		drag(session, DragPhase.Move, 900.0);
		show(session, "as wide as the stage allows", list);
		show(session, "least stage", stage);
		drag(session, DragPhase.Cancel, 900.0);
		show(session, "taken back", list);
		drag(session, DragPhase.Move, 60.0);
		drag(session, DragPhase.End, 60.0);
		Console.print(f"kept {side.size.peek()}");
		drag(session, DragPhase.End, -900.0);
		show(session, "narrowest", list);
	} finally {
		session.close();
	}
	refused("no pane", () => { UI.split([]); });
	refused("nothing fills the rest", () => { UI.split([UI.pane(UI.label("a"), PaneRole.Sidebar)]); });
	refused("two directions", () => { UI.split([UI.pane(UI.label("a"))], Axis.Both); });
	refused("size below min", () => { UI.pane(UI.label("a"), size = 10.0, min = 20.0); });
}
"""

LAYERS = HEAD + """
void main() {
	UISession session = UISession.headless(800, 500, 120.0);
	try {
		State<bool> shown = State(true);
		State<string> name = State("one");
		View stage = UI.label("Stage");
		View panel = UI.surface(UI.label(name.value)).size(220, 36).align(LayoutAlign.End).visible(shown.value);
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
	UISession session = UISession.headless(400, 300, 120.0);
	try {
		View first = UI.label("First").height(500);
		View second = UI.label("Second").height(400);
		View list = UI.scroll(UI.column([first, second], gap = 0.0));
		State<PanZoom> camera = State(PanZoom(10.0, 20.0, 2.0));
		View plan = UI.canvas((canvas) => { canvas.fill(canvas.bounds, Ink.Accent); });
		View map = UI.zoomable(plan, Size(400.0, 300.0), camera);
		UI.window("Scrolling", 400, 300).body(UI.row([list, map], gap = 0.0, align = LayoutAlign.Stretch)).mount(session.host);
		session.sync();
		show(session, "first", first);
		show(session, "second", second);
		show(session, "plan", plan);
		Console.print(f"scrolled {session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, 100.0))}");
		session.sync();
		show(session, "first", first);
		session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, 9000.0));
		session.sync();
		show(session, "second at the end", second);
		camera.value = PanZoom(0.0, 0.0, 1.0);
		session.sync();
		show(session, "plan at zoom 1", plan);
		session.dispatchEvent(UISyntheticEvent.Scroll(map.handle, 5.0, 0.0));
		session.sync();
		show(session, "plan scrolled", plan);
		Console.print(f"camera {camera.peek().x} {camera.peek().y} {camera.peek().zoom}");
	} finally {
		session.close();
	}
	refused("no size", () => { UI.zoomable(UI.label("a"), Size(), State(PanZoom())); });
}
"""

PICTURES = HEAD + """
import Library.Core.Concurrency.MainQueue;
import Library.Image.{Color, ColorSpace, PixelFormat};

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

void shapes(string name, Canvas? canvas) {
	if (canvas == null) {
		Console.print(f"{name}: none");
		return;
	}
	for shape in canvas.shapes {
		Console.print(f"{name}: {shape.from.x} {shape.from.y} {shape.to.x} {shape.to.y}");
	}
}

void showPicture(UISession session, View view) {
	Image? picture = session.tree.imageOf(view.handle);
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
	UISession session = UISession.headless(400, 200, 120.0);
	try {
		State<Image> shown = State(Image.allocate(16, 12));
		State<f64> line = State(0.5);
		View photo = UI.image(shown.value);
		View over = comparison(line, Rect(0.25, 0.5, 0.5, 0.25));
		UI.window("Pictures", 400, 200).body(UI.layers([photo, over])).mount(session.host);
		session.sync();
		showPicture(session, photo);
		shown.value = Image.allocate(8, 8);
		session.sync();
		showPicture(session, photo);
		// A picture in another format is converted in the background, and the one before it is seen meanwhile.
		Image linear = Image.allocate(4, 4, PixelFormat.RGBA32F, ColorSpace.LinearSRGB);
		linear.fill(Color.white);
		shown.value = linear;
		session.sync();
		showPicture(session, photo);
		while (session.tree.imageOf(photo.handle).width == 8) {
			MainThread.waitForValues(1000000000);
		}
		showPicture(session, photo);
		Console.print(f"{session.tree.imageOf(photo.handle).format == PixelFormat.RGBA8} {session.tree.imageOf(photo.handle)?.colorAt(3, 3)}");
		shapes("at first", session.tree.drawingOf(over.handle));
		line.value = 1.0;
		session.dispatchEvent(UISyntheticEvent.Resize(200.0, 100.0));
		session.sync();
		shapes("smaller", session.tree.drawingOf(over.handle));
	} finally {
		session.close();
	}
}
"""

CONTROLS = HEAD + """
void main() {
	UISession session = UISession.headless(400, 300, 120.0);
	try {
		State<f64> tile = State(160.0);
		State<bool> grid = State(true);
		State<string> name = State("Lake");
		View size = UI.slider(tile, min = 80.0, max = 400.0).labeled("Size");
		View asGrid = UI.toggle(grid).labeled("Show as a long word");
		View title = UI.textField(name, "Name").labeled("Name");
		View shown = UI.label(f"{name.value} {i64(tile.value)}").enabled(grid.value);
		UI.window("Controls", 400, 300).body(UI.form([size, UI.section("More", [asGrid, title]), shown])).mount(session.host);
		session.sync();
		Rect? first = session.host.layout.frame.rectOf(session.tree, size.handle);
		Rect? other = session.host.layout.frame.rectOf(session.tree, title.handle);
		Console.print(f"one column {first != null && other != null && first.x == other.x && other.y > first.y}");
		Console.print(f"slider {session.tree.valueOf(size.handle)}");
		session.host.dispatchSlider(size.handle, 0.5, false);
		session.host.dispatchToggle(asGrid.handle);
		session.host.dispatchSetText(title.handle, "Sea");
		session.sync();
		Console.print(f"{session.tree.textOf(shown.handle)}, enabled {session.tree.isEnabled(shown.handle)}");
		session.host.cancelTextEditing();
		tile.value = 400.0;
		session.sync();
		Console.print(f"{session.tree.textOf(shown.handle)}, slider {session.tree.valueOf(size.handle)}");
		Console.print(session.tree.textOf(title.handle));
	} finally {
		session.close();
	}
}
"""

POINTER = HEAD + """
import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Geometry.Point;
import Library.UI.Input.Pointer;

void main() {
	UISession session = UISession.headless(1000, 400, 120.0);
	try {
		Commands commands = session.commands;
		Text title = commands.text("song.title", "Title", "Song");
		Parameter volume = commands.number("song.volume", "Volume", 0.5);
		Command reset = commands.action("song.reset", "Reset", () => { title.reset(); });
		Pane side = UI.pane(UI.label("List"), PaneRole.Sidebar);
		View field = UI.textField(title).height(30);
		View button = UI.button(reset).size(100, 30);
		View slider = UI.slider(volume).size(200, 30);
		UI.window("Pointer", 1000, 400).body(UI.split([side, UI.pane(UI.column([field, button, slider], gap = 0, align = LayoutAlign.Start))])).mount(session.host);
		session.sync();
		// The divider is between 240 and 245.
		session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(242.0, 100.0), 1000000)));
		session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(244.0, 100.0), 2000000)));
		Console.print(f"a small move: {side.size.value}");
		session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(302.0, 120.0), 3000000)));
		Console.print(f"dragged: {side.size.value}");
		session.dispatchEvent(UISyntheticEvent.KeyPress("Escape"));
		Console.print(f"Escape: {side.size.value}");
		session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(500.0, 120.0), 4000000)));
		session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(500.0, 120.0), 5000000)));
		Console.print(f"after Escape: {side.size.value}");
		session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(242.0, 100.0), 6000000)));
		session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(252.0, 100.0), 7000000)));
		session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(262.0, 100.0), 8000000)));
		session.sync();
		Console.print(f"released: {side.size.value}, {commands.undoCount} steps");

		session.host.setFocus(field.handle);
		session.dispatchEvent(UISyntheticEvent.TextInput(field.handle, "Sea"));
		session.dispatchEvent(UISyntheticEvent.KeyPress("Escape"));
		Console.print(f"typed, Escape: {title.value}, {commands.undoCount} steps");
		session.dispatchEvent(UISyntheticEvent.TextInput(field.handle, "Sea"));
		session.dispatchEvent(UISyntheticEvent.KeyPress("Return"));
		Console.print(f"typed, Return: {title.value}, {commands.undoCount} steps");

		// The slider goes from 265 to 465, and its value from 0.5 by 0.005 for each point.
		session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(300.0, 75.0), 1000000000)));
		for (i64 step = 1; step <= 20; step += 1) {
			session.dispatchEvent(UISyntheticEvent.PointerMove(Pointer(Point(300.0 + f64(step), 75.0), 1000000000 + step)));
		}
		session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(320.0, 75.0), 1000000100)));
		Console.print(f"slider: {volume.text}, {commands.undoCount} steps");
		session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(300.0, 45.0), 2000000000)));
		session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(300.0, 45.0), 2000000100)));
		Console.print(f"button: {title.value}, {commands.undoCount} steps");
	} finally {
		session.close();
	}
}
"""

ITEMS = HEAD + """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Selection, StateList};
import Library.Image.Color;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.ViewTree;

struct Photo {
	public const string name;
	public const i64 stars;

	public Photo(string name, i64 stars) {
		self.name = name;
		self.stars = stars;
	}
}

void main() {
	UISession session = UISession.headless(400, 300, 120.0);
	try {
		Commands commands = session.commands;
		Vector<Photo> many = [];
		for (i64 i = 0; i < 100000; i += 1) {
			many.push(Photo(f"photo {i}", i % 6));
		}
		StateList<Photo> photos = commands.list<Photo>(many);
		Selection selection = Selection();
		State<f64> tile = State(100.0);
		i64 cells = 0;
		View grid = UI.items<Photo>(photos, (photo) => {
			cells += 1;
			return UI.column([UI.label(f"{photo.value.name}, {photo.value.stars} stars, number {photo.index}")]);
		}, ItemLayout.Grid(tile.value), selection);
		UI.window("Photos", 400, 300).body(grid).mount(session.host);
		ControlHost host = session.host;
		// The cell whose label is at (10, y).
		Function<void(string, f64)> say = (what, y) => {
			host.syncFrame(400.0, 300.0);
			string first = "none";
			ViewTree tree = host.tree;
			Handle<View> hit = host.hitTest(10.0, y);
			Handle<View> cell = tree.parentOf(hit);
			Rect? place = host.layout.frame.rectOf(tree, cell);
			if (place != null) {
				first = f"{tree.textOf(hit)} at {place.x} {place.y} {place.width} {place.height}, selected {(tree.backgroundOf(cell) || Color.transparent) != Color.transparent}";
			}
			Console.print(f"{what}: {first}, {cells} cells, {tree.nodeCount} nodes");
		};
		say("at first", 5.0);
		session.dispatchEvent(UISyntheticEvent.Scroll(grid.handle, 0.0, 250.0));
		say("scrolled by 250", 55.0);
		session.dispatchEvent(UISyntheticEvent.Scroll(grid.handle, 0.0, 1.0e9));
		say("at the end", 5.0);
		session.dispatchEvent(UISyntheticEvent.Scroll(grid.handle, 0.0, -1.0e9));
		session.dispatchEvent(UISyntheticEvent.Click(host.hitTest(10.0, 5.0)));
		say("clicked", 5.0);
		commands.action("photo.remove", "Remove", () => { photos.remove(selection); });
		commands.action("photo.add", "Add", () => { photos.insert(0, Photo("new", 5)); });
		commands.action("photo.rate", "Rate", () => { photos.change(selection, (photo) => Photo(photo.name, 9)); });
		commands.execute("photo.add");
		say("one added before it", 5.0);
		commands.undo();
		commands.execute("photo.rate");
		say("rated", 5.0);
		commands.execute("photo.remove");
		say("removed", 5.0);
		commands.undo();
		say("undone", 5.0);
		tile.value = 200.0;
		say("larger", 5.0);
	} finally {
		session.close();
	}
}
"""

PALETTE = HEAD + """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.UI.ControlCatalog;

/// The labels that can be seen in the window, from the top down.
string shown(UISession session) {
	session.sync();
	// A reused cell keeps its place in the tree even when it shows another row.
	Vector<UIInspectNode> labels = session.inspectTree().filter((node) => node.kind == ControlKind.Label && !node.text.isEmpty);
	labels.sortBy((a, b) => {
		f64 distance = a.parentHandle == b.parentHandle ? a.frame.x - b.frame.x : a.frame.y - b.frame.y;
		return distance < 0.0 ? -1 : (distance > 0.0 ? 1 : 0);
	});
	string text = "";
	for node in labels {
		text = f"{text} [{node.text}]";
	}
	return text;
}

void main() {
	UISession session = UISession.headless(800, 600, 120.0);
	try {
		Commands commands = session.commands;
		State<bool> isOpen = State(false);
		commands.register(Command("song.export", "Export Song", "Writes a WAV file", "Primary+E"), (_arguments) => {
			Console.print("exported");
			return JSONValue.Null;
		});
		commands.action("song.play", "Play", () => { Console.print("played"); });
		UI.window("Song", 800, 600).body(UI.layers([UI.label("Song"), UI.commandPalette(commands, isOpen)])).mount(session.host);
		Console.print(f"closed:{shown(session)}");
		isOpen.value = true;
		Console.print(f"open:{shown(session)}");
		Handle<View> field = session.host.focusedHandle;
		Console.print(f"has the focus: {session.tree.kindOf(field) == ControlKind.SearchField}");
		session.host.dispatchSetText(field, "WAV");
		Console.print(f"typed:{shown(session)}");
		for node in session.inspectTree() {
			if (node.text == "Export Song") {
				session.dispatchEvent(UISyntheticEvent.Click(node.handle));
			}
		}
		Console.print(f"after a click:{shown(session)}");
		commands.action("song.stop", "Stop", () => {});
		isOpen.value = true;
		Console.print(f"open again:{shown(session)}");
	} finally {
		session.close();
	}
}
"""

QUESTION = HEAD + """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.UI.ControlCatalog;

/// The button in the window with this title, or none.
Handle<View> button(UISession session, string title) {
	session.sync();
	for node in session.inspectTree() {
		if (node.kind == ControlKind.Button && node.title == title) {
			return node.handle;
		}
	}
	return Handle();
}

void state(UISession session, i64 cleared, string what) {
	Console.print(f"{what}: asks {!button(session, "Cancel").isNone}, cleared {cleared}");
}

void main() {
	UISession session = UISession.headless(800, 600, 120.0);
	try {
		i64 cleared = 0;
		Command clear = Command("song.clear", "Clear Song", "Removes all tracks", "Primary+K", destructive = true, needsConfirmation = true);
		session.commands.register(clear, (_arguments) => {
			cleared += 1;
			return JSONValue.Null;
		});
		View start = UI.button(clear).id("start");
		UI.window("Song", 800, 600).body(UI.column([start])).mount(session.host);
		state(session, cleared, "at first");
		session.dispatchEvent(UISyntheticEvent.Click(start.handle));
		state(session, cleared, "clicked");
		Console.print(f"Cancel has the focus: {session.host.focusedHandle == button(session, "Cancel")}");
		session.dispatchEvent(UISyntheticEvent.Click(button(session, "Cancel")));
		state(session, cleared, "cancelled");
		session.dispatchEvent(UISyntheticEvent.KeyPress("Primary+K"));
		state(session, cleared, "by its keys");
		session.dispatchEvent(UISyntheticEvent.KeyPress("Escape"));
		state(session, cleared, "Escape");
		session.dispatchEvent(UISyntheticEvent.Click(start.handle));
		session.dispatchEvent(UISyntheticEvent.KeyPress("Primary+K"));
		state(session, cleared, "asked twice");
		for node in session.inspectTree() {
			if (node.handle != start.handle && node.kind == ControlKind.Button && node.title == "Clear Song") {
				session.dispatchEvent(UISyntheticEvent.Click(node.handle));
			}
		}
		state(session, cleared, "confirmed");
	} finally {
		session.close();
	}
}
"""

DOCUMENT = HEAD + """
import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Data.JSON;
import Library.Core.Math.ParameterRange;

void main() {
	UISession session = UISession.headless(400, 300, 120.0);
	try {
		Commands commands = Commands();
		Parameter volume = commands.number("sound.volume", "Volume", 0.8, unit = Unit.Percent);
		Parameter cutoff = commands.number("sound.cutoff", "Cutoff", 200.0, 20.0, 20000.0, Unit.Hertz, Taper.Logarithmic);
		Choice device = commands.choice("sound.device", "Output", ["Speakers", "Headphones"]);
		Flag muted = commands.flag("sound.muted", "Start Muted");
		Text title = commands.text("sound.title", "Title", "Song");
		Command reset = commands.action("sound.reset", "Reset Sound", () => {
			volume.reset();
			muted.reset();
		});
		ControlHost host = session.host;
		host.commands = commands;
		View slider = UI.slider(volume);
		View picker = UI.picker(device);
		View toggle = UI.toggle(muted);
		View field = UI.textField(title);
		View button = UI.button(reset);
		View percent = UI.label(volume.text);
		UI.window("Sound", 400, 300).body(UI.form([slider, UI.slider(cutoff), picker, toggle, field, button, percent])).mount(host);
		session.sync();
		Function<void(string)> state = (what) => {
			host.syncFrame(400.0, 300.0);
			Console.print(f"{what}: {host.tree.textOf(percent.handle)} {device.text} {muted.value} {title.value}, {commands.undoCount} steps");
		};
		state("at first");
		Vector<f64> places = [0.7, 0.6, 0.5];
		for step in places {
			host.dispatchSlider(slider.handle, step, false);
		}
		state("while dragging");
		host.dispatchSlider(slider.handle, 0.4, true);
		state("dragged");
		host.dispatchSlider(slider.handle, 0.1, false);
		host.cancelSliderGesture();
		state("cancelled");
		host.dispatchToggle(toggle.handle);
		host.dispatchSelect(picker.handle, 1);
		host.dispatchSetText(field.handle, "Son");
		host.dispatchSetText(field.handle, "So");
		host.endTextEditing();
		state("changed");
		host.dispatchSetText(field.handle, "S");
		host.cancelTextEditing();
		state("typing taken back");
		host.dispatchClick(button.handle);
		state("reset");
		commands.undo();
		state("reset undone");
		while (commands.undo()) {}
		state("all undone");
		while (commands.redo()) {}
		state("all again");
		commands.execute("sound.device", {"value": JSONValue.Text("Speakers")});
		commands.execute("sound.volume", {"value": JSONValue.Int(3)});
		state("by a call");
		refused("option", () => { commands.execute("sound.device", {"value": JSONValue.Text("Radio")}); });
		refused("outside a command", () => { volume.value = 0.5; });
		commands.register(Command("sound.try", "Try"), (_args) => {
			try {
				commands.transaction("Part", () => {
					volume.value = 0.2;
					throw InvalidArgumentError("no");
				});
			} catch (InvalidArgumentError _error) {}
			volume.value = 0.3;
			return JSONValue.Null;
		});
		commands.execute("sound.try");
		state("after a part failed");
		commands.undo();
		state("and undone");
		commands.unregister("sound.try"); // its function has the commands
	} finally {
		session.close();
	}
}
"""

MIXER = HEAD + """
import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Data.JSON;

void tell(UISession session, string what, Parameter drums, Parameter voice, Flag muted) {
	session.sync();
	Console.print(f"{what}: {drums.value} {voice.value} {muted.value}, {session.commands.undoCount} steps");
}

void main() {
	UISession session = UISession.headless(400, 300, 120.0);
	try {
		Commands commands = session.commands;
		Parameter drums = commands.number("drums", "Drums", 0.5);
		Parameter voice = commands.number("voice", "Voice", 0.5);
		Flag muted = commands.flag("mute", "Mute");
		ControlHost host = session.host;
		View left = UI.slider(drums);
		View right = UI.slider(voice);
		UI.window("Mixer", 400, 300).body(UI.column([left, right])).mount(host);
		session.sync();
		host.dispatchSlider(left.handle, 0.6, false);
		host.dispatchSlider(right.handle, 0.2, false);
		host.dispatchSlider(left.handle, 0.7, false);
		tell(session, "two fingers", drums, voice, muted);
		host.commitSlider(left.handle);
		host.dispatchSlider(right.handle, 0.3, false);
		tell(session, "one has left", drums, voice, muted);
		host.dispatchSlider(left.handle, 0.8, false);
		commands.press("mute");
		tell(session, "a command", drums, voice, muted);
		host.commitSlider(right.handle);
		host.dispatchSlider(left.handle, 0.8, true);
		tell(session, "the fingers leave after it", drums, voice, muted);
		while (commands.undo()) { tell(session, "undone", drums, voice, muted); }
		host.dispatchSlider(left.handle, 0.9, false);
		host.dispatchSlider(right.handle, 0.9, false);
		host.cancelSliderGesture(left.handle);
		tell(session, "one taken back", drums, voice, muted);
		host.cancelSliderGesture();
		tell(session, "both", drums, voice, muted);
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
            "picture 16", "picture 8", "picture 8", "picture 4", "true #FFFFFF",
            "at first: 200 0 200 200", "at first: 100 100 300 150", "smaller: 199 0 199 100", "smaller: 50 50 150 75"])

    def test_a_control_changes_a_state_and_shows_it(self):
        self.assertEqual(self._run_ui_prog(CONTROLS), [
            "one column true", "slider 0.25", "Sea 240, enabled false", "Lake 400, slider 1", "Lake"])

    def test_two_fingers_drag_two_sliders(self):
        """Each has a preview of its own. A command keeps those that are open, each as a step before its own."""
        self.assertEqual(self._run_ui_prog(MIXER), [
            "two fingers: 0.7 0.2 false, 0 steps", "one has left: 0.7 0.3 false, 1 steps", "a command: 0.8 0.3 true, 4 steps",
            "the fingers leave after it: 0.8 0.3 true, 4 steps", "undone: 0.8 0.3 false, 3 steps", "undone: 0.7 0.3 false, 2 steps",
            "undone: 0.7 0.5 false, 1 steps", "undone: 0.5 0.5 false, 0 steps", "one taken back: 0.5 0.9 false, 0 steps",
            "both: 0.5 0.5 false, 0 steps"])

    def test_an_edit_of_a_document_is_one_undo_step(self):
        self.assertEqual(self._run_ui_prog(DOCUMENT), [
            "at first: 80% Speakers false Song, 0 steps",
            "while dragging: 50% Speakers false Song, 0 steps",
            "dragged: 40% Speakers false Song, 1 steps",
            "cancelled: 40% Speakers false Song, 1 steps",
            "changed: 40% Headphones true So, 4 steps",
            "typing taken back: 40% Headphones true So, 4 steps",
            "reset: 80% Headphones false So, 5 steps",
            "reset undone: 40% Headphones true So, 4 steps",
            "all undone: 80% Speakers false Song, 0 steps",
            "all again: 80% Headphones false So, 5 steps",
            "by a call: 100% Speakers false So, 7 steps",
            "option: refused",
            "outside a command: too late",
            "after a part failed: 30% Speakers false So, 8 steps",
            "and undone: 100% Speakers false So, 7 steps",
        ])

    def test_a_pointer_drags_a_divider_and_escape_takes_it_back(self):
        self.assertEqual(self._run_ui_prog(POINTER), [
            "a small move: 240",
            "dragged: 300",
            "Escape: 240",
            "after Escape: 240",
            "released: 260, 0 steps",
            "typed, Escape: Song, 0 steps",
            "typed, Return: Sea, 1 steps",
            "slider: 0.6, 2 steps",
            "button: Song, 3 steps",
        ])

    def test_100000_items_need_only_the_cells_that_are_seen(self):
        self.assertEqual(self._run_ui_prog(ITEMS), [
            "at first: photo 0, 0 stars, number 0 at 0 0 100 100, selected false, 32 cells, 66 nodes",
            "scrolled by 250: photo 12, 0 stars, number 12 at 0 50 100 100, selected false, 32 cells, 66 nodes",
            "at the end: photo 99988, 4 stars, number 99988 at 0 0 100 100, selected false, 32 cells, 66 nodes",
            "clicked: photo 0, 0 stars, number 0 at 0 0 100 100, selected true, 32 cells, 66 nodes",
            "one added before it: new, 5 stars, number 0 at 0 0 100 100, selected false, 32 cells, 66 nodes",
            "rated: photo 0, 9 stars, number 0 at 0 0 100 100, selected true, 32 cells, 66 nodes",
            "removed: photo 1, 1 stars, number 0 at 0 0 100 100, selected false, 32 cells, 66 nodes",
            "undone: photo 0, 9 stars, number 0 at 0 0 100 100, selected true, 32 cells, 66 nodes",
            "larger: photo 0, 9 stars, number 0 at 0 0 200 200, selected true, 32 cells, 66 nodes",
        ])

    def test_a_command_is_found_by_a_part_of_its_name(self):
        self.assertEqual(self._run_ui_prog(PALETTE), [
            "closed: [Song]",
            "open: [Song] [Export Song] [Writes a WAV file] [Ctrl+E] [Play]",
            "has the focus: true",
            "typed: [Song] [Export Song] [Writes a WAV file] [Ctrl+E]",
            "exported",
            "after a click: [Song]",
            "open again: [Song] [Export Song] [Writes a WAV file] [Ctrl+E] [Play] [Stop]",
        ])

    def test_a_command_that_needs_a_confirmation_asks_first(self):
        self.assertEqual(self._run_ui_prog(QUESTION), [
            "at first: asks false, cleared 0",
            "clicked: asks true, cleared 0",
            "Cancel has the focus: true",
            "cancelled: asks false, cleared 0",
            "by its keys: asks true, cleared 0",
            "Escape: asks false, cleared 0",
            "asked twice: asks true, cleared 0",
            "confirmed: asks false, cleared 1",
        ])


if __name__ == "__main__":
    unittest.main()
