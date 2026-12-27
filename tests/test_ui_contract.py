"""What a view can read and show, and what a backend and an application of a system get and say.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_contract.py
"""

from __future__ import annotations

import re
import unittest

import test_stdlib_ui

# Labels that each read one value. Every step prints the labels that show something else after it.
VALUES = """import Library.Commands.{Command, Commands, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Core.Reactive.{Background, Filtered, Selection, StateList};
import Library.UI.Inspection;
import Library.UI.Theme;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

struct Known {
	const string name;
	const @ui Function<string()> read;
}

/// Shows what has changed, and prints the labels that have another text now.
void step(UISession session, Vector<Known> all, Vector<View> labels, Vector<string> before, string what) {
	session.sync();
	Vector<string> changed = [];
	for (i64 i = 0; i < all.length; i += 1) {
		string now = session.tree.textOf(labels[i].handle);
		if (now != before[i]) { changed.push(f"{all[i].name} {now}"); }
		before[i] = now;
	}
	Console.print(f"{what}: {string.join(changed, ", ")}");
}

Vector<Known> known(UISession session, Parameter volume, Background<i64> work, Selection selection, StateList<string> songs, Filtered<string> some) {
	Commands commands = session.commands;
	return [
		Known("undoCount", () => f"{commands.undoCount}"), Known("redoCount", () => f"{commands.redoCount}"),
		Known("undoLabel", () => commands.undoLabel || "none"), Known("redoLabel", () => commands.redoLabel || "none"),
		Known("revision", () => f"{commands.revision}"), Known("journal", () => f"{commands.revision >= 0 ? commands.journal.length : 0}"),
		Known("working", () => f"{commands.working.length}"), Known("commands", () => f"{commands.all().length}"),
		Known("isEnabled", () => f"{commands.isEnabled("later")}"), Known("isPreviewed", () => f"{volume.isPreviewed}"),
		Known("text", () => volume.text), Known("isRunning", () => f"{work.isRunning}"), Known("result", () => f"{work.value}"),
		Known("error", () => work.error), Known("selection", () => f"{selection.length}"), Known("isSelected", () => f"{selection.has<string>(songs.keyAt(0))}"),
		Known("list", () => f"{songs.length}"), Known("filtered", () => f"{some.length}"),
		Known("refreshHz", () => f"{session.display.refreshHz}"), Known("scale", () => f"{session.display.scale}"),
		Known("theme", () => themeModeWireName(session.themeMode))
	];
}

void main() {
	UISession session = UISession.headless(400, 800, 60.0);
	try {
		Commands commands = session.commands;
		Parameter volume = commands.number("volume", "Volume", 0.5);
		Background<i64> work = Background(0);
		commands.registerBackground(Command("count", "Count"), (_args) => work.run(() => 7));
		Selection selection = Selection();
		StateList<string> songs = StateList<string>(["one", "two"]);
		Filtered<string> some = songs.filtered((song) => song.startsWith("t"));
		Vector<Known> all = known(session, volume, work, selection, songs, some);
		Vector<View> labels = [];
		Vector<string> before = [];
		for each in all {
			labels.push(UI.label(each.read()));
			before.push("");
		}
		UI.window("Values", 400, 800).body(UI.column(labels, gap = 0.0)).mount(session.host);
		step(session, all, labels, before, "at first");
		volume.preview(0.75);
		step(session, all, labels, before, "a drag");
		volume.commit();
		step(session, all, labels, before, "its end");
		commands.undo();
		step(session, all, labels, before, "undone");
		commands.redo();
		step(session, all, labels, before, "redone");
		commands.action("later", "Later", () => {});
		step(session, all, labels, before, "one more command");
		commands.execute("count");
		step(session, all, labels, before, "work begins");
		commands.waitForRuns();
		step(session, all, labels, before, "work ends");
		selection.add<string>(songs.keyAt(0));
		songs.add("three");
		step(session, all, labels, before, "one is selected, and one more there");
		session.dispatchEvent(UISyntheticEvent.SetRefreshRate(120.0));
		session.dispatchEvent(UISyntheticEvent.SetScale(2.0));
		session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Light));
		step(session, all, labels, before, "another display and theme");
	} finally { session.close(); }
}
"""

HEAD = """import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Core.Reactive.{State, StateList};
import Library.Geometry.{Point, Rect};
import Library.Image.Color;
import Library.UI.Backends.{DrawnUIBackend, UIBackend};
import Library.UI.ControlCatalog;
import Library.UI.Input.Keymap;
import Library.UI.Inspection;
import Library.UI.Layout.{FormLook, LayoutAlign, TextMeasurer, ViewLook};
import Library.UI.Services.{FallbackServices, Menu, UIServices};
import Library.UI.Theme;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.{ControlHost, Session, ViewTree};
import Library.UI.View.{UI, View, Window};
"""

# A system that opens a window which nobody sees, and closes the app at once.
APP = HEAD + """
class Quiet implements IUIApplication {
	private const bool? packed;
	public IUIServices services { get; private set; } = FallbackServices();
	public Quiet(bool? packed) { self.packed = packed; }
	public bool isApple { get => false; }
	public bool hasManyWindows { get => true; }
	public bool? isPackedForManyWindows { get => self.packed; }
	public bool keepsKeys(string shortcut) { return isOneOfKeys(shortcut, ["Ctrl+N", "Ctrl+Shift+N", "Ctrl+W"], false); }
	public void run(Function<void()> open, Function<void()>? _another, Function<void()> end) {
		try { open(); } finally { end(); }
	}
	@noThrow public void askForWindow() {}
	public OpenedWindow openWindow(string _title, f64 width, f64 height) {
		return OpenedWindow(DrawnUIBackend(i64(width), i64(height), ThemeMode.Dark, 1.0), Size(width, height), 60.0, 1.0, ThemeMode.Dark);
	}
}

void tryApp(bool? packed, bool hasMore, bool hasTwo = false) {
	useApplication(Quiet(packed));
	Function<Window(Commands)>? more = null;
	if (hasMore) { more = (_commands) => UI.window("More", 200, 100); }
	try {
		UI.run((commands) => {
			commands.action("tab.close", "Close Tab", () => {}, shortcut = "Primary+W", menu = "File");
			commands.action("song.save", "Save", () => {}, shortcut = "Primary+S", menu = "File");
			Vector<Window> windows = [UI.window("Songs", 200, 100).body(UI.label("songs")).toolbar([UI.label(string.join(commands.all().map<string>((each) => {
				Console.print(f"{each.name} has '{commands.keysOf(each)}'");
				return each.name;
			}), " "))])];
			if (hasTwo) { windows.push(UI.window("Mixer", 200, 100)); }
			return windows;
		}, newWindow = more);
	} catch (IError error) { Console.print(error.message()); }
}

void main() {
	tryApp(null, true);
	tryApp(true, true);
	tryApp(false, false);
	Console.print("two windows");
	tryApp(true, false, true);
	tryApp(true, false);
	tryApp(false, true);
	tryApp(false, false, true);
}
"""

# An app with two windows. The system does what a person would do in them.
WINDOWS = HEAD + APP[APP.index("class Quiet"):APP.index("void tryApp(")].replace(
    "class Quiet implements IUIApplication {", """class Quiet implements IUIApplication {
	public Vector<Told> backends = [];
	public Function<void(Quiet)>? person = null;""").replace(
    "try { open(); } finally { end(); }", """try {
			open();
			Function<void(Quiet)>? person = self.person;
			if (person != null) { person(self); }
		} finally { end(); }""").replace(
    "return OpenedWindow(DrawnUIBackend(i64(width), i64(height), ThemeMode.Dark, 1.0),", """Told made = Told();
		self.backends.push(made);
		return OpenedWindow(made,""") + """
TOLD
struct Kept {
	const MenuBar bar;
	@noThrow Kept(@closes MenuBar bar) { self.bar = bar; }
}

void main() {
	Quiet system = Quiet(null);
	useApplication(system);
	Vector<View> buttons = [];
	Vector<View> shown = [];
	Vector<Window> windows = [];
	Vector<Kept> menus = [];
	Commands? app = null;
	system.person = (quiet) => {
		UISession? first = quiet.backends[0].session;
		UISession? second = quiet.backends[1].session;
		Commands? commands = app;
		if (first == null || second == null || commands == null) { return; }
		MenuBar menu = menus[0].bar;
		Function<string()> asked = () => f"{first.host.hasDialog} {second.host.hasDialog}";
		// A press on a control of the second window, and then a command of the menu that asks first.
		second.host.dispatchClick(buttons[1].handle);
		menu.triggerItem("song.delete");
		first.sync();
		second.sync();
		Console.print(f"after a click in the second: {asked()}");
		// Its dialog blocks what belongs to the window, and not what belongs to the app.
		Console.print(f"with a dialog: {menu.triggerItem("song.delete")} {menu.triggerItem("undo")} {menu.triggerItem("app.settings")}");
		second.dispatchEvent(UISyntheticEvent.KeyPress("Escape"));
		second.sync();
		// The system gives the first window the keys.
		second.setActive(false);
		first.setActive(true);
		first.sync();
		second.sync();
		Console.print(f"active: {first.tree.textOf(shown[0].handle)} {second.tree.textOf(shown[1].handle)}");
		menu.triggerItem("song.delete");
		first.sync();
		Console.print(f"in the first: {asked()}");
		first.dispatchEvent(UISyntheticEvent.KeyPress("Escape"));
		first.sync();
		Console.print(f"undo {menu.triggerItem("undo")} {commands.undoCount}, {menu.triggerItem("redo")} {commands.undoCount}");
		// The second window is closed, and the commands stay with the first.
		second.closeAtOnce();
		menu.triggerItem("song.delete");
		first.sync();
		Console.print(f"after the second is closed: {first.host.hasDialog}");
	};
	UI.run((commands) => {
		app = commands;
		commands.action("song.play", "Play", () => { commands.record(() => {}, () => {}); });
		commands.register(Command("song.delete", "Delete", menu = "Song", needsConfirmation = true), (_args) => JSONValue.Null);
		commands.action("app.settings", "Settings", () => {}, menu = "Tools", ofApp = true);
		menus.push(Kept(MenuBar(commands)));
		for (i64 i = 0; i < 2; i += 1) {
			Command? play = commands.find("song.play");
			if (play != null) { buttons.push(UI.button(play)); }
			Window window = UI.window(f"{i}", 300, 300);
			windows.push(window);
			shown.push(UI.label(f"{window.isActive}"));
			windows[i].body(UI.column([buttons[i], shown[i]]));
		}
		return windows;
	});
	menus[0].bar.close();
}
"""

PROPERTIES = re.findall(r"PROP_BIT_\w+(?= = )", (test_stdlib_ui.UI_STDLIB / "ControlCatalog.btrc").read_text())
ICONS = re.findall(r'case IconKind\.(\w+):\s+return IconNames\(.*"([^"]*)"\);', (test_stdlib_ui.UI_STDLIB / "IconCatalog.btrc").read_text())

# A backend that keeps which properties it was told of.
RENEWED = HEAD + """
class Told implements IUIBackend {
	public Map<Handle<View>, u64> told = {};
	@weak public UISession? session = null;
	public Told() {}
	public UIBackendKind backendKind { get => UIBackendKind.Drawn; }
	public ITextMeasurer texts { get => DrawnTextMeasurer(); }
	public void attachSession(UISession? session) { self.session = session; }
	@noThrow public void askForFrame() {}
	public void showWindow() {}
	public void closeWindow() {}
	public void createNativeNode(Handle<View> _handle, ControlKind _kind) {}
	public void destroyNativeNode(Handle<View> _handle) {}
	public void attachChild(Handle<View> _parent, Handle<View> _child) {}
	public void detachChild(Handle<View> _parent, Handle<View> _child) {}
	public void setMenu(Handle<View> _handle, @ui Function<Vector<Command>(Point?)>? _shown, Commands _commands) {}
	public void updateProps(ViewTree _tree, Handle<View> handle, u64 dirtyMask) { self.told[handle] = dirtyMask; }
	public void beginBatchArrange() {}
	public void arrangeNode(Handle<View> _handle, f64 _x, f64 _y, f64 _width, f64 _height) {}
	public void endBatchArrange() {}
	public void shiftNode(Handle<View> _handle, f64 _x, f64 _y) {}
	public void setThemeMode(ThemeMode _mode) {}
	public Color colorOf(Ink ink) { return themeColor(ThemeMode.Dark, ink); }
	public FormLook formLook { get => desktopFormLook(); }
	public ViewLook viewLook { get => ViewLook(); }
	public bool reducesMotion { get => false; }
	public bool hasHighContrast { get => false; }
	public void useTheme(Theme? _theme) {}
	public void resizeSurface(f64 _width, f64 _height) {}
	public void setBackingScale(f64 _scale) {}
}

void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 200.0, 60.0);
	try {
		Commands commands = session.commands;
		commands.register(Command("trash", "Trash", destructive = true), (_args) => JSONValue.Null);
		Command? trash = commands.find("trash");
		if (trash == null) { return; }
		View label = UI.label("a song");
		View button = UI.button(trash);
		View padded = UI.label("inside").pad(10.0).background(Ink.Elevated).id("inside");
		UI.window("Songs", 200.0, 200.0).body(UI.column([label, button, padded], gap = 0.0)).mount(session.host);
		session.sync();
		Console.print(f"destructive {session.tree.isDestructive(button.handle)}, told {(backend.told[button.handle] || 0) & PROP_BIT_DESTRUCTIVE != 0}");
		backend.told.clear();
		session.renewViews();
		for each in [label, button, padded] {
			u64 told = backend.told[each.handle] || 0;
			PROPS
		}
		Rect? box = session.host.layout.frame.rectOf(session.tree, padded.handle);
		Rect? text = session.host.layout.frame.rectOf(session.tree, session.tree.findByTag("inside"));
		if (box != null && text != null) {
			Console.print(f"{text.x - box.x} {text.y - box.y} {box.width - text.width} {box.height - text.height}");
			Console.print(f"{session.tree.backgroundOf(padded.handle) != null} {session.tree.backgroundOf(session.tree.findByTag("inside")) != null}");
		}
	} finally { session.close(); }
}
""".replace("PROPS", " ".join(f'if ((told & {name}) == 0) {{ Console.print("{name} isn\'t told"); }}' for name in PROPERTIES))

# A backend with a look of its own, in a window that gets wider.
LOOK = RENEWED[:RENEWED.index("void main()")].replace("public ViewLook viewLook { get => ViewLook(); }", """public ViewLook viewLook { get; private set; } = phone(16.0);
	public void lookWider() { self.viewLook = phone(20.0); }""").replace("import Library.Core.Reactive.{State, StateList};", "import Library.Core.Reactive.{Selection, State, StateList};\nimport Library.UI.IconCatalog;").replace("class Told", """ViewLook phone(f64 padding) {
	return ViewLook(gap = 6.0, padding = padding, toolbarInsets = Insets.symmetric(16.0, 4.0), mediumCorner = 20.0, largeCorner = 30.0, rowHeight = 44.0, sheetsBelow = 600.0);
}

class Told""", 1) + """
string placesOf(UISession session, View tool, View padded, View own, View sheet) {
	return f"tool {placeOf(session, tool)}, padded {placeOf(session, padded)}, own {placeOf(session, own)}, sheet {placeOf(session, sheet)} {session.tree.isSheet(sheet.handle)}";
}

string placeOf(UISession session, View view) {
	Rect? place = session.host.layout.frame.rectOf(session.tree, view.handle);
	return place == null ? "none" : f"{place.x} {place.y} {place.width} {place.height}";
}

void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 400.0, 600.0, 60.0);
	try {
		State<bool> isOpen = State(true);
		View tool = UI.label("tool").height(20.0);
		View padded = UI.column([UI.label("one").height(10.0), UI.label("two").height(10.0)]).pad();
		View own = UI.column([UI.label("one").height(10.0), UI.label("two").height(10.0)], gap = 1.0).pad(2.0);
		View surface = UI.surface(UI.label("on glass"));
		View round = UI.surface(UI.label("on glass")).corner(Corner.Large);
		View sheet = UI.popover(UI.label("a sheet"), isOpen).size(200.0, 300.0).align(LayoutAlign.Center);
		View rows = UI.items<string>(StateList<string>(["a", "b", "c"]), (song) => UI.label(song.value));
		UI.window("Look", 400.0, 600.0).toolbar([tool]).body(UI.layers([UI.column([padded, own, surface, round, rows]), sheet])).mount(session.host);
		session.sync();
		ViewTree tree = session.tree;
		Console.print(placesOf(session, tool, padded, own, sheet));
		Console.print(f"{tree.cornerRadiusOf(surface.handle)} {tree.cornerRadiusOf(round.handle)} {tree.cornerRadiusOf(sheet.handle)}, row {session.host.layout.frame.rectOf(tree, tree.firstChildOf(rows.handle)).height || 0.0}");
		// The safe area is outside of the sheet.
		session.followWindow(Size(400.0, 600.0), null, null, Insets(0.0, 40.0, 0.0, 30.0));
		session.sync();
		Console.print(f"sheet {placeOf(session, sheet)}");
		backend.told.clear();
		session.followWindow(Size(800.0, 600.0), null, null);
		session.sync();
		Console.print(f"sheet {placeOf(session, sheet)} {tree.isSheet(sheet.handle)}, told {(backend.told[sheet.handle] || 0) & PROP_BIT_MATERIAL != 0}");
		backend.lookWider();
		session.readColorsAgain();
		session.sync();
		Console.print(placesOf(session, tool, padded, own, sheet));
		session.host.dismiss(sheet.handle);
		Console.print(f"open {isOpen.value}");
	} finally { session.close(); }
	showCorners();
}

/// What can fill the window goes to its corners, and a selected row has the system's.
void showCorners() {
	UISession session = UISession.withBackend(Told(), 400.0, 600.0, 60.0);
	try {
		View question = UI.dialog(UI.label("a question"), State(true));
		StateList<string> songs = StateList<string>(["a"]);
		View chosen = UI.items<string>(songs, (song) => UI.label(song.value), selection = Selection());
		State<bool> isPlaying = State(false);
		View play = UI.button(session.commands.action("play", "Play", () => {})).icon(isPlaying.value ? IconKind.Pause : IconKind.Play);
		View column = UI.column([UI.label("on a color"), play]).background(Ink.Elevated);
		UI.window("Corners", 400.0, 600.0).body(UI.layers([UI.column([column, chosen.background(Ink.Elevated)]), question])).mount(session.host);
		session.sync();
		ViewTree tree = session.tree;
		Handle<View> asked = tree.firstChildOf(question.handle);
		Console.print(f"window {tree.cornerRadiusOf(tree.parentOf(question.handle))}, dimming {tree.cornerRadiusOf(question.handle)}, dialog {tree.cornerRadiusOf(asked)}, list {tree.cornerRadiusOf(chosen.handle)}, row {tree.cornerRadiusOf(tree.firstChildOf(chosen.handle))}, column {tree.cornerRadiusOf(column.handle)}, button {tree.cornerRadiusOf(play.handle)}");
		IconKind before = tree.iconOf(play.handle);
		isPlaying.value = true;
		session.sync();
		Console.print(f"a button with {before}, then {tree.iconOf(play.handle)}, {tree.titleOf(play.handle)}");
	} finally { session.close(); }
}
"""

# A size that follows a state, with the room around a label and without, and what stands behind the views.
SIZES = """import Library.Core.Math;
import Library.Core.Reactive.State;
import Library.Geometry.Rect;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

void main() {
	State<f64> width = State(0.0);
	State<bool> isHigh = State(false);
	View bar = UI.label("a text").width(width.value).height(isHigh.value ? 40.0 : 20.0);
	View padded = UI.label("b").pad(4.0).size(width.value + 10.0, 30.0);
	View behind = UI.label("behind");
	UISession session = UISession.headless(600, 200, 120.0);
	try {
		UI.window("Sizes", 600, 200).body(UI.column([UI.row([bar, padded, behind], gap = 5.0)])).mount(session.host);
		Vector<f64> widths = [0.0, 200.0, 50.0, 0.0];
		for next in widths {
			width.value = next;
			isHigh.value = next == 50.0;
			session.sync();
			Vector<string> places = [];
			for each in [bar, padded, behind] {
				Rect at = session.host.layout.frame.rectOf(session.tree, each.handle) || Rect();
				places.push(f"{Math.round(at.x)} {Math.round(at.width)} by {Math.round(at.height)}");
			}
			Console.print(string.join(places, ", "));
		}
	} finally { session.close(); }
}
"""

# A backend whose scroll bars take room, until its person chooses ones that lie over the content.
BARS = RENEWED[:RENEWED.index("void main()")].replace("ViewLook viewLook { get => ViewLook(); }", """ViewLook viewLook { get; private set; } = ViewLook(barRoom = 15.0);
	public void lieOver() { self.viewLook = ViewLook(); }""").replace("import Library.UI.Layout.{", "import Library.UI.Items.ItemLayout;\nimport Library.UI.Layout.{").replace("View.{UI, View, Window};", "View.{Axis, UI, View, Window};") + """
string barsOf(UISession session, View view) {
	var (isDown, isAcross) = session.tree.barsOf(view.handle);
	return (isDown ? "|" : "") + (isAcross ? "_" : "") + (isDown || isAcross ? "" : "none");
}

f64 widthOf(UISession session, View view) {
	Rect? place = session.host.layout.frame.rectOf(session.tree, view.handle);
	return place == null ? -1.0 : place.width;
}

/// The bars of a scroll view with this content in a window that is 200 points wide and high, and how wide the content is.
void show(string name, View content, Axis axis = Axis.Vertical) {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 200.0, 60.0);
	try {
		View view = UI.scroll(content, axis);
		UI.window("Bars", 200.0, 200.0).body(view).mount(session.host);
		session.sync();
		string before = f"{barsOf(session, view)} {widthOf(session, content)}";
		backend.lieOver();
		session.measureAgain();
		session.sync();
		Console.print(f"{name}: {before}, over it {barsOf(session, view)} {widthOf(session, content)}");
	} finally { session.close(); }
}

View listOf(i64 count, ItemLayout layout) {
	StateList<string> songs = StateList<string>();
	for (i64 i = 0; i < count; i += 1) {
		songs.add(f"Song {i}");
	}
	return UI.items<string>(songs, (song) => UI.label(song.value), layout);
}

void showList(string name, View list) {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 200.0, 60.0);
	try {
		UI.window("Bars", 200.0, 200.0).body(list).mount(session.host);
		session.sync();
		Rect? first = session.host.layout.frame.rectOf(session.tree, session.tree.firstChildOf(list.handle));
		string cell = first == null ? "none" : f"{first.width} by {first.height}";
		session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 100000.0, 100000.0));
		session.sync();
		Console.print(f"{name}: {barsOf(session, list)}, a cell {cell}, scrolled to {session.tree.viewportScrollXOf(list.handle)} {session.tree.viewportScrollYOf(list.handle)}");
	} finally { session.close(); }
}

/// In windows of each height, first higher and higher and then lower again, how often the bar comes and goes.
void resize() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 40.0, 60.0);
	try {
		View text = UI.label("a text that is so long that it has to be broken into some more lines than it has in a view that is wider");
		View view = UI.scroll(text);
		UI.window("Bars", 200.0, 40.0).body(view).mount(session.host);
		session.sync();
		Vector<string> bars = [];
		i64 changes = 0;
		i64 cutOff = 0;
		i64 others = 0;
		for (i64 step = 0; step <= 320; step += 1) {
			f64 height = step <= 160 ? 40.0 + f64(step) : 40.0 + f64(320 - step);
			session.dispatchEvent(UISyntheticEvent.Resize(200.0, height));
			session.sync();
			string now = barsOf(session, view);
			Rect place = session.host.layout.frame.rectOf(session.tree, text.handle) || Rect();
			cutOff += now == "none" && place.height > height + 0.5 ? 1 : 0;
			if (step > 0 && now != bars[bars.length - 1]) {
				changes += 1;
			}
			if (step > 160 && now != bars[320 - step]) {
				others += 1;
			}
			bars.push(now);
		}
		Console.print(f"higher and lower: {changes} changes, {others} heights with another bar than before, {cutOff} cut off, {bars[0]} and {bars[160]}");
	} finally { session.close(); }
}

void main() {
	Vector<View> many = [];
	for (i64 i = 0; i < 40; i += 1) {
		many.push(UI.label(f"line {i}").height(20.0));
	}
	show("a long content", UI.column(many));
	show("a short content", UI.column([UI.label("one").height(20.0)]));
	show("a wide content", UI.label("wide").size(500.0, 20.0), Axis.Horizontal);
	show("as large as the view", UI.label("whole").size(200.0, 200.0), Axis.Both);
	show("a bit higher", UI.label("higher").size(200.0, 210.0), Axis.Both);
	show("narrower and higher", UI.label("higher").size(150.0, 210.0), Axis.Both);
	showList("many rows", listOf(1000, ItemLayout.Rows(20.0)));
	showList("few rows", listOf(10, ItemLayout.Rows(20.0)));
	showList("one more", listOf(11, ItemLayout.Rows(20.0)));
	showList("beside each other", listOf(30, ItemLayout.Strip(50.0)));
	showList("a grid", listOf(30, ItemLayout.Grid(37.0)));
	resize();
}
"""

# Lists on systems whose selected row goes from side to side, or stays away from them.
KEYS = RENEWED[:RENEWED.index("void main()")].replace(
    "public void updateProps(ViewTree _tree, Handle<View> handle, u64 dirtyMask) { self.told[handle] = dirtyMask; }", """
	/// The control that the system gives the keys to, and what each control shows.
	public Handle<View> keys = Handle();
	public Map<Handle<View>, f64> values = {};
	public Map<Handle<View>, string> written = {};
	public void updateProps(ViewTree tree, Handle<View> handle, u64 dirtyMask) {
		if ((dirtyMask & PROP_BIT_FOCUSED) != 0 && tree.isFocused(handle)) { self.keys = handle; }
		if ((dirtyMask & PROP_BIT_VALUE) != 0) { self.values[handle] = tree.valueOf(handle); }
		if ((dirtyMask & PROP_BIT_TEXT) != 0) { self.written[handle] = tree.textOf(handle); }
	}
""") + """
/// Presses keys as a system does it: the session gets each one first, and what it doesn't take goes to the control that has the keys.
void press(Told backend, UISession session, Vector<string> keys) {
	for key in keys {
		Handle<View> at = backend.keys;
		if (session.dispatchEvent(UISyntheticEvent.KeyPress(key))) { continue; }
		switch (session.tree.kindOf(at)) {
			case ControlKind.TextField:
				backend.written[at] = (backend.written[at] || "") + key;
				session.host.dispatchSetText(at, backend.written[at] || "");
			case ControlKind.Slider:
				backend.values[at] = (backend.values[at] || 0.0) + (key == "right" ? 0.125 : 0.0);
				session.host.dispatchSlider(at, backend.values[at] || 0.0, true);
			default:
				Console.print(f"{key} is for nothing");
		}
		session.finishInput();
	}
}

void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 400.0, 60.0);
	try {
		State<string> name = State("");
		State<string> city = State("");
		State<string> search = State("");
		State<bool> isOpen = State(false);
		State<f64> volume = State(0.5);
		i64 plays = 0;
		Command play = session.commands.action("play", "Play", () => { plays += 1; });
		session.commands.action("mute", "Mute", () => { volume.value = 0.25; }, "Primary+M");
		session.commands.action("find", "Find", () => { isOpen.value = true; }, "Primary+K");
		View first = UI.textField(name, "Name");
		View slider = UI.slider(volume);
		View full = UI.label("Full");
		View around = UI.layers([UI.column([first, UI.textField(city, "City"), UI.button(play), slider, full]), UI.dialog(UI.textField(search, "Search"), isOpen)]);
		UI.window("Songs", 200.0, 400.0).body(around).mount(session.host);
		// A click on a text leaves the focus where it is.
		session.host.onClick(full.handle, (_node) => { volume.value = 0.75; });
		session.sync();
		session.host.setFocus(first.handle);
		session.sync();
		press(backend, session, ["a", "tab", "b", "c"]);
		Console.print(f"name {name.value}, city {city.value}");
		press(backend, session, ["tab", "space"]);
		Console.print(f"played {plays}");
		press(backend, session, ["tab", "right", "right"]);
		Console.print(f"volume {volume.value}");
		press(backend, session, ["Primary+M", "right"]);
		Console.print(f"after a command {volume.value}");
		session.dispatchEvent(UISyntheticEvent.Click(full.handle));
		press(backend, session, ["right"]);
		Console.print(f"after a click {volume.value}");
		press(backend, session, ["Primary+K", "d"]);
		Console.print(f"search {search.value}, city {city.value}");
	} finally { session.close(); }
}
"""

FILLED = """import Library.Core.Reactive.StateList;
import Library.UI.Layout.LayoutAlign;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

void main() {
	StateList<string> songs = StateList<string>(["So What", "Blue in Green"]);
	Vector<View> views = [UI.items<string>(songs, (song) => UI.label(song.value)), UI.scroll(UI.label("Notes")), UI.scroll(UI.label("Low")).height(40.0),
		UI.scroll(UI.label("End")).height(30.0).align(LayoutAlign.End)];
	UISession session = UISession.headless(430, 100, 60.0);
	try {
		UI.window("Music", 430, 100).body(UI.row(views, gap = 10.0)).mount(session.host);
		session.sync();
		for view in views { Console.print(f"{session.inspectNode(view.handle).frame}"); }
	} finally { session.close(); }
}
"""

MARGINS = RENEWED[:RENEWED.index("void main()")].replace("ViewLook viewLook { get => ViewLook(); }", """ViewLook viewLook { get; private set; } = ViewLook();
	public void lookLike(ViewLook look) { self.viewLook = look; }""").replace("import Library.Core.Reactive.{State, StateList};", "import Library.Core.Reactive.{Selection, State, StateList};").replace(
    "import Library.UI.Layout.{", "import Library.UI.Items.ItemLayout;\nimport Library.UI.Layout.{") + """
string placeOf(UISession session, Handle<View> node) {
	Rect place = session.host.layout.frame.rectOf(session.tree, node) || Rect();
	return f"{place.x} to {place.right}";
}

/// Where the first row of a list is that is 200 points wide, and where what it shows is.
void show(string name, ViewLook look, ItemLayout layout, f64? margin, @ui Function<View()> cell) {
	Told backend = Told();
	backend.lookLike(look);
	UISession session = UISession.withBackend(backend, 200.0, 200.0, 60.0);
	try {
		StateList<i64> numbers = StateList<i64>([1, 2, 3]);
		View list = UI.items<i64>(numbers, (_number) => cell(), layout, Selection(), margin = margin);
		UI.window("Margins", 200.0, 200.0).body(list).mount(session.host);
		session.sync();
		Handle<View> row = session.tree.firstChildOf(list.handle);
		Handle<View> inside = session.tree.firstChildOf(row);
		string before = f"{placeOf(session, row)}, {inside.isNone ? "nothing in it" : placeOf(session, inside)}";
		// The system says another number while the app runs.
		backend.lookLike(ViewLook(rowMargin = 30.0));
		session.measureAgain();
		session.sync();
		row = session.tree.firstChildOf(list.handle);
		inside = session.tree.firstChildOf(row);
		Console.print(f"{name}: {before}; then {placeOf(session, row)}, {inside.isNone ? "nothing in it" : placeOf(session, inside)}");
	} finally { session.close(); }
}

void main() {
	ViewLook phone = ViewLook(rowMargin = 16.0);
	ViewLook mac = ViewLook(rowMargin = 16.0, selectionMargin = 10.0);
	@ui Function<View()> text = () => UI.label("text").grow();
	@ui Function<View()> padded = () => UI.row([UI.label("text").grow()]).pad(8.0);
	@ui Function<View()> further = () => UI.row([UI.label("text").grow()]).pad(24.0);
	show("a text on a phone", phone, ItemLayout.SystemRows, null, text);
	show("a text on a Mac", mac, ItemLayout.Rows(24.0), null, text);
	show("a row", mac, ItemLayout.Rows(60.0), null, padded);
	show("a row with more room", mac, ItemLayout.FittedRows(60.0), null, further);
	show("none", mac, ItemLayout.Rows(24.0), 0.0, text);
	show("less than the selection", mac, ItemLayout.Rows(24.0), 4.0, text);
	show("a grid", mac, ItemLayout.Grid(90.0), null, text);
}
"""

# What a backend hears of a field in a form, which is the only one that has its lines from its row.
FIELDS = RENEWED[:RENEWED.index("void main()")].replace("import Library.UI.Tree.{ControlHost, Session, ViewTree};", "import Library.UI.Tree.{ControlHost, Session, TextParts, ViewTree};") + """
string heard(Told backend, UISession session, View field) {
	u64 told = backend.told[field.handle] || 0;
	TextAlign? align = textAlignOf(session.tree, field.handle);
	string place = align == null ? "the system's" : align == TextAlign.End ? "end" : "start";
	backend.told.clear();
	return f"{(told & PROP_BIT_TEXT_ALIGN) != 0 ? "told" : "not told"}: {place}";
}

void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 480.0, 200.0, 60.0);
	try {
		State<string> text = State("Berlin");
		View field = UI.textField(text, "City").labeled("City");
		UI.window("Fields", 480.0, 200.0).body(UI.form([UI.section("Place", [field])])).mount(session.host);
		Vector<f64> widths = [480.0, 130.0, 131.0, 480.0];
		for width in widths {
			session.dispatchEvent(UISyntheticEvent.Resize(width, 200.0));
			session.sync();
			Console.print(f"{width} {heard(backend, session, field)}");
		}
	} finally { session.close(); }
}
"""

# Counts how often the layout asks for the size of a text, for a person who has the texts one and a half times as large.
QUESTIONS = MARGINS[:MARGINS.index("string placeOf(")].replace("import Library.UI.Items.ItemLayout;", "import Library.UI.Items.{Item, ItemLayout};").replace("ITextMeasurer texts { get => DrawnTextMeasurer(); }", "ITextMeasurer texts { get; private set; } = Asked();").replace("class Told", """class Asked implements ITextMeasurer {
	public i64 questions = 0;
	const DrawnTextMeasurer drawn = DrawnTextMeasurer();
	public Asked() {}
	@ui public f64 textScale { get => 1.5; }
	@ui public Size sizeOfControl(ViewTree tree, Handle<View> control) { self.questions += 1; return self.drawn.sizeOfControl(tree, control); }
	@ui public TextExtent measure(Handle<View> label, string text, TextFont font) { self.questions += 1; return self.drawn.measure(label, text, font); }
	@ui public f64? baselineOf(ViewTree tree, Handle<View> control, f64 height) { self.questions += 1; return self.drawn.baselineOf(tree, control, height); }
	@ui public i64 countLines(Handle<View> label, string text, TextFont font, f64 width) { self.questions += 1; return self.drawn.countLines(label, text, font, width); }
}

class Told""", 1) + """
/// Shows 1000 songs and scrolls through 100 of them.
void show(string name, ItemLayout layout, Selection? selection, @ui Function<View(Item<string>)> cell) {
	Told backend = Told();
	backend.lookLike(ViewLook(rowMargin = 16.0));
	UISession session = UISession.withBackend(backend, 200.0, 200.0, 60.0);
	try {
		StateList<string> songs = StateList<string>();
		for (i64 i = 0; i < 1000; i += 1) { songs.add(f"Song {i}"); }
		View list = UI.items<string>(songs, cell, layout, selection);
		UI.window("Songs", 200.0, 200.0).body(list).mount(session.host);
		session.sync();
		ViewTree tree = session.tree;
		Handle<View> row = tree.firstChildOf(list.handle);
		Handle<View> text = tree.kindOf(row) == ControlKind.Label ? row : tree.firstChildOf(row);
		Rect place = session.host.layout.frame.rectOf(tree, text) || Rect();
		i64 nodes = (tree.nodeCount - 2) / tree.childCountOf(list.handle);
		Asked? asked = backend.texts as Asked?;
		i64 before = asked != null ? asked.questions : -1;
		for (i64 i = 0; i < 100; i += 1) {
			session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, 40.0));
			session.sync();
		}
		i64 after = asked != null ? asked.questions : -1;
		Console.print(f"{name}: {nodes} a row, the text from {place.x} to {place.right}, {place.height} high, asked {before == 0 ? "never" : "at first"} and {after == before ? "never" : "again"} while it scrolls");
	} finally { session.close(); }
}

void main() {
	ItemLayout rows = ItemLayout.Rows(40.0);
	show("a list", rows, null, (song) => UI.label(song.value));
	show("with a selection", rows, Selection(), (song) => UI.label(song.value));
	show("with a color", rows, null, (song) => UI.label(song.value).background(Ink.Elevated));
	show("with room around it", rows, null, (song) => UI.label(song.value).pad(4.0));
	show("as high as its text", ItemLayout.FittedRows(40.0), null, (song) => UI.label(song.value));
}
"""

WINDOWS = WINDOWS.replace("TOLD", RENEWED[RENEWED.index("class Told"):RENEWED.index("void main()")])

# A phone that can have more windows only while it's unfolded.
FOLDED = WINDOWS[:WINDOWS.index("struct Kept")].replace(
    "public bool hasManyWindows { get => true; }", "public bool isOpen = false;\n\tpublic bool hasManyWindows { get => self.isOpen; }") + """
void main() {
	Quiet system = Quiet(null);
	useApplication(system);
	Commands? app = null;
	system.person = (quiet) => {
		UISession? session = quiet.backends[0].session;
		Commands? commands = app;
		if (session == null || commands == null) { return; }
		for isOpen in [false, true, true, false, true] {
			quiet.isOpen = isOpen;
			i64 before = commands.listRevision;
			session.windowsMayHaveChanged();
			Console.print(f"{isOpen}: {string.join(commands.all().map<string>((each) => f"{each.name} {each.shortcut}"), ", ")}, changed {commands.listRevision - before}");
		}
	};
	UI.run((commands) => {
		app = commands;
		commands.action("song.save", "Save", () => {}, shortcut = "Primary+S", menu = "File");
		return [UI.window("Songs", 300, 300).body(UI.label("songs"))];
	}, newWindow = (_commands) => UI.window("More", 300, 300));
}
"""


class Contract(test_stdlib_ui.UiProgram):
    def test_a_label_follows_every_value_that_it_can_read(self):
        self.assertEqual(self._run_ui_prog(VALUES), [
            "at first: undoCount 0, redoCount 0, undoLabel none, redoLabel none, revision 0, journal 0, working 0, commands 2, "
            "isEnabled false, isPreviewed false, text 0.5, isRunning false, result 0, selection 0, isSelected false, list 2, "
            "filtered 1, refreshHz 60, scale 1, theme dark",
            "a drag: isPreviewed true, text 0.75",
            "its end: undoCount 1, undoLabel Volume, revision 1, journal 1, isPreviewed false",
            "undone: undoCount 0, redoCount 1, undoLabel none, redoLabel Volume, revision 2, journal 2, text 0.5",
            "redone: undoCount 1, redoCount 0, undoLabel Volume, redoLabel none, revision 3, journal 3, text 0.75",
            "one more command: commands 3, isEnabled true",
            "work begins: working 1, isRunning true",
            "work ends: revision 4, journal 4, working 0, isRunning false, result 7",
            "one is selected, and one more there: selection 1, isSelected true, list 3, filtered 2",
            "another display and theme: refreshHz 120, scale 2, theme light"])

    def test_a_size_follows_a_state_and_moves_what_stands_behind(self):
        """0 is no width at all, and not the width of the content."""
        self.assertEqual(self._run_ui_prog(SIZES), [
            "0 0 by 20, 5 10 by 30, 20 49 by 18", "0 200 by 20, 205 210 by 30, 420 49 by 18", "0 50 by 40, 55 60 by 30, 120 49 by 18",
            "0 0 by 20, 5 10 by 30, 20 49 by 18"])

    def test_keys_that_the_system_keeps_and_an_app_that_its_package_knows(self):
        """A command whose keys the system keeps has none. The package and `UI.run` have to say the same of more windows."""
        more = "window.new has ''"
        songs = ["tab.close has ''", "song.save has 'Primary+S'"]
        none = "the app can have more than one window, but btrc.toml doesn't say `many-windows = true` under [app]"
        self.assertEqual(self._run_ui_prog(APP), [more] + songs + [more] + songs + songs + ["two windows"] + songs + [
            # These don't start, so nothing is built.
            "btrc.toml says `many-windows = true` under [app], but the app has one window, and UI.run got no `newWindow`", none, none])

    def test_new_window_comes_and_goes_with_what_the_system_can_do(self):
        """It's always the first command, and nothing changes when the answer is the same."""
        less, more = "song.save Primary+S", "window.new Primary+N, song.save Primary+S"
        lines = self._run_ui_prog(FOLDED)
        self.assertEqual([each.rpartition(", changed ")[0] for each in lines], [
            f"false: {less}", f"true: {more}", f"true: {more}", f"false: {less}", f"true: {more}"])
        self.assertEqual([each.endswith(" 0") for each in lines], [True, False, True, False, False])

    def test_a_command_asks_in_the_window_that_is_used(self):
        """A press on a control, or the keys that the system gives a window, say which one that is. A dialog blocks the window that it's in,
        and not what belongs to the app."""
        self.assertEqual(self._run_ui_prog(WINDOWS), [
            "after a click in the second: false true", "with a dialog: false false true", "active: true false", "in the first: true false",
            "undo true 0, true 1", "after the second is closed: true"])

    def test_a_view_that_is_made_again_gets_every_property(self):
        """The names come from the list of properties itself, so a new one is in the test at once. A label has its padding around it."""
        self.assertGreater(len(PROPERTIES), 28)
        self.assertEqual(self._run_ui_prog(RENEWED), [
            "destructive true, told true", "10 10 20 20", "true false"])

    def test_what_a_view_has_from_the_look_of_the_system(self):
        """Room, corners and the height of a row come from the system where the app gives none, and follow it. A popover is a sheet in a
        narrow window. Only cards, sheets and selected rows are round without being asked."""
        self.assertEqual(self._run_ui_prog(LOOK), [
            "tool 16 4 33 20, padded 0 28 400 58, own 0 92 400 25, sheet 0 300 400 300 true", "20 30 30, row 44",
            "sheet 0 270 400 300", "sheet 300 164 200 300 false, told true",
            "tool 16 4 33 20, padded 0 28 800 66, own 0 100 800 25, sheet 300 164 200 300 false", "open false",
            "window 0, dimming 0, dialog 30, list 0, row 0, column 0, button 6",
            "a button with IconKind.Play, then IconKind.Pause, Play"])

    def test_the_rows_of_a_list_keep_off_its_sides(self):
        """The system says how far, or the app. What a cell leaves itself counts too, and a grid goes up to the sides."""
        self.assertEqual(self._run_ui_prog(MARGINS), [
            "a text on a phone: 0 to 200, 16 to 184; then 0 to 200, 30 to 170", "a text on a Mac: 10 to 190, 16 to 184; then 0 to 200, 30 to 170",
            "a row: 10 to 190, 24 to 176; then 0 to 200, 38 to 162", "a row with more room: 10 to 190, 40 to 160; then 0 to 200, 54 to 146",
            "none: 0 to 200, nothing in it; then 0 to 200, nothing in it", "less than the selection: 4 to 196, 4 to 196; then 0 to 200, 4 to 196",
            "a grid: 0 to 100, nothing in it; then 0 to 100, nothing in it"])

    def test_a_backend_hears_where_the_text_of_a_field_in_a_form_lies(self):
        """At its start, and whenever its row changes between beside and below, but not for each new width."""
        self.assertEqual(self._run_ui_prog(FIELDS), ["480 told: end", "130 told: start", "131 not told: start", "480 told: end"])

    def test_a_text_in_a_row_is_the_row_and_nobody_measures_it(self):
        """The list has given the row its size, so the backend isn't asked. A row that a person can press or that has a color stands in a
        box from side to side. Only a row that is as high as its text needs a measurement."""
        self.assertEqual(self._run_ui_prog(QUESTIONS), [
            "a list: 1 a row, the text from 16 to 184, 40 high, asked never and never while it scrolls",
            "with a selection: 2 a row, the text from 16 to 184, 40 high, asked never and never while it scrolls",
            "with a color: 2 a row, the text from 16 to 184, 40 high, asked never and never while it scrolls",
            "with room around it: 2 a row, the text from 20 to 180, 32 high, asked never and never while it scrolls",
            "as high as its text: 1 a row, the text from 16 to 184, 18 high, asked at first and again while it scrolls"])

    def test_a_key_before_the_next_picture_finds_what_the_last_one_has_left(self):
        """All of it comes in one frame: letters after Tab, Space on the next button, arrows on a slider that a key and a click have
        moved, and a letter for a dialog that has just opened."""
        self.assertEqual(self._run_ui_prog(KEYS), [
            "name a, city bc", "played 1", "volume 0.75", "after a command 0.375", "after a click 0.875", "search d, city bc"])

    def test_a_list_and_a_scrolled_view_fill_the_height_of_a_row(self):
        """They have no height of their own, so in the middle of the row nobody would see them. What the app says counts."""
        self.assertEqual(self._run_ui_prog(FILLED), [
            "Rect(0, 0, 100, 100)", "Rect(110, 0, 100, 100)", "Rect(220, 30, 100, 40)", "Rect(330, 70, 100, 30)"])

    def test_the_room_of_a_scroll_bar(self):
        """Bars that take room get it from the content, and only where there is something to scroll. A text that is longer beside its bar
        keeps the bar, so the same size of the view always has the same one."""
        self.assertEqual(self._run_ui_prog(BARS), [
            "a long content: | 185, over it none 200", "a short content: none 200, over it none 200",
            "a wide content: _ 500, over it none 500", "as large as the view: none 200, over it none 200",
            "a bit higher: |_ 200, over it none 200", "narrower and higher: | 185, over it none 200",
            "many rows: |, a cell 153 by 20, scrolled to 0 19800", "few rows: none, a cell 168 by 20, scrolled to 0 0",
            "one more: |, a cell 153 by 20, scrolled to 0 20", "beside each other: _, a cell 50 by 185, scrolled to 1300 0",
            "a grid: |, a cell 37 by 37, scrolled to 0 22",
            "higher and lower: 2 changes, 0 heights with another bar than before, 0 cut off, | and none"])

    def test_a_circle_in_an_icon_is_whole(self):
        """One arc of a path is at most a half here, so a part that begins with an arc has as many as it takes to come back to its start."""
        self.assertGreater(len(ICONS), 20)
        circles = [(name, part) for name, path in ICONS for part in path.split("M") if re.match(r"[\d.]+ [\d.]+a", part)]
        self.assertEqual([name for name, _part in circles], ["None", "Record", "Search", "Settings", "Info"])
        for name, part in circles:
            arcs = [[float(number) for number in re.findall(r"-?[\d.]+", arc)] for arc in part.split("a")[1:]]
            self.assertEqual((sum(arc[5] for arc in arcs), sum(arc[6] for arc in arcs)), (0.0, 0.0), f"{name}: {part}")


if __name__ == "__main__":
    unittest.main()
