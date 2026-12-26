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
		Vector<Known> all = [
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
import Library.Geometry.{Point, Rect};
import Library.Image.Color;
import Library.UI.Backends.{DrawnUIBackend, UIBackend};
import Library.UI.ControlCatalog;
import Library.UI.Input.Keymap;
import Library.UI.Inspection;
import Library.UI.Layout.{FormLook, TextMeasurer, ViewLook};
import Library.UI.Services.{FallbackServices, UIServices};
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

void tryApp(bool? packed, bool hasMore) {
	useApplication(Quiet(packed));
	Function<Window(Commands)>? more = null;
	if (hasMore) { more = (_commands) => UI.window("More", 200, 100); }
	try {
		UI.run((commands) => {
			commands.action("tab.close", "Close Tab", () => {}, shortcut = "Primary+W", menu = "File");
			commands.action("song.save", "Save", () => {}, shortcut = "Primary+S", menu = "File");
			return [UI.window("Songs", 200, 100).body(UI.label("songs")).toolbar([UI.label(string.join(commands.all().map<string>((each) => {
				Console.print(f"{each.name} has '{commands.keysOf(each)}'");
				return each.name;
			}), " "))])];
		}, newWindow = more);
	} catch (IError error) { Console.print(error.message()); }
}

void main() {
	tryApp(null, true);
	tryApp(true, true);
	tryApp(false, false);
	tryApp(true, false);
	tryApp(false, true);
}
"""

# A backend that keeps which properties it was told of.
RENEWED = HEAD + """
class Told implements IUIBackend {
	public Map<Handle<View>, u64> told = {};
	public Told() {}
	public UIBackendKind backendKind { get => UIBackendKind.Drawn; }
	public ITextMeasurer texts { get => DrawnTextMeasurer(); }
	public void attachSession(UISession? _session) {}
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
	public void setThemeMode(ThemeMode _mode) {}
	public Color colorOf(Ink ink) { return themeColor(ThemeMode.Dark, ink); }
	public FormLook formLook { get => desktopFormLook(); }
	public ViewLook viewLook { get => ViewLook(); }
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
			for (prop, name) in [PROPS] {
				if ((told & prop) == 0) { Console.print(f"{name} isn't told"); }
			}
		}
		Rect? box = session.host.layout.frame.rectOf(session.tree, padded.handle);
		Rect? text = session.host.layout.frame.rectOf(session.tree, session.tree.findByTag("inside"));
		if (box != null && text != null) {
			Console.print(f"{text.x - box.x} {text.y - box.y} {box.width - text.width} {box.height - text.height}");
			Console.print(f"{session.tree.backgroundOf(padded.handle) != null} {session.tree.backgroundOf(session.tree.findByTag("inside")) != null}");
		}
	} finally { session.close(); }
}
"""

# A backend with a look of its own, in a window that gets wider.
LOOK = RENEWED[:RENEWED.index("void main()")].replace("public ViewLook viewLook { get => ViewLook(); }", """public ViewLook viewLook { get; private set; } = phone(16.0);
	public void lookWider() { self.viewLook = phone(20.0); }""").replace("class Told", """ViewLook phone(f64 padding) {
	return ViewLook(gap = 6.0, padding = padding, toolbarInsets = Insets.symmetric(16.0, 4.0), mediumCorner = 20.0, largeCorner = 30.0, rowHeight = 44.0, sheetsBelow = 600.0);
}

class Told""", 1) + """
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
		View sheet = UI.popover(UI.label("a sheet"), isOpen).size(200.0, 300.0);
		View rows = UI.items<string>(StateList<string>(["a", "b", "c"]), (song) => UI.label(song.value));
		UI.window("Look", 400.0, 600.0).toolbar([tool]).body(UI.layers([UI.column([padded, own, surface, round, rows]), sheet])).mount(session.host);
		session.sync();
		ViewTree tree = session.tree;
		Handle<View> bar = tree.parentOf(tool.handle);
		Function<string()> all = () => f"tool {placeOf(session, tool)}, padded {placeOf(session, padded)}, own {placeOf(session, own)}, sheet {placeOf(session, sheet)} {tree.isSheet(sheet.handle)}";
		Console.print(all());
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
		Console.print(all());
		session.host.dismiss(sheet.handle);
		Console.print(f"open {isOpen.value}");
	} finally { session.close(); }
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

    def test_keys_that_the_system_keeps_and_an_app_that_its_package_knows(self):
        """A command whose keys the system keeps has none. The package and `UI.run` have to say the same of more windows."""
        with_more = ["window.new has ''", "tab.close has ''", "song.save has 'Primary+S'"]
        self.assertEqual(self._run_ui_prog(APP), with_more * 2 + with_more[1:] + [
            "btrc.toml says `many-windows = true` under [app], but UI.run got no `newWindow`",
            "UI.run got a `newWindow`, but btrc.toml doesn't say `many-windows = true` under [app]"])

    def test_a_view_that_is_made_again_gets_every_property(self):
        """The names come from the list of properties itself, so a new one is in the test at once. A label has its padding around it."""
        names = re.findall(r"PROP_BIT_\w+(?= = )", (test_stdlib_ui.UI_STDLIB / "ControlCatalog.btrc").read_text())
        self.assertGreater(len(names), 28)
        props = ", ".join(f'({name}, "{name}")' for name in names)
        self.assertEqual(self._run_ui_prog(RENEWED.replace("[PROPS]", f"[{props}]").replace(
            "import Library.Geometry", "import Library.Core.Data.JSON;\nimport Library.Geometry", 1)), [
            "destructive true, told true", "10 10 20 20", "true false"])

    def test_what_a_view_has_from_the_look_of_the_system(self):
        """Room, corners and the height of a row come from the system where the app gives none, and follow it. A popover is a sheet in a
        narrow window."""
        self.assertEqual(self._run_ui_prog(LOOK.replace(
            "import Library.Geometry.{Point, Rect}", "import Library.Core.Reactive.{State, StateList};\nimport Library.Geometry.{Point, Rect}", 1)), [
            "tool 16 4 32 20, padded 0 28 400 58, own 0 92 400 25, sheet 0 300 400 300 true", "20 30 30, row 44",
            "sheet 0 270 400 300", "sheet 0 28 200 300 false, told true",
            "tool 16 4 32 20, padded 0 28 800 66, own 0 100 800 25, sheet 0 28 200 300 false", "open false"])


if __name__ == "__main__":
    unittest.main()
