"""What a view can read and show, and what a backend and an application of a system get and say.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_contract.py
"""

from __future__ import annotations

import re
import unittest

import test_stdlib_ui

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
ICONS = re.findall(r'case IconKind\.(\w+):\s+(?://[^\n]*\n\s+)*return IconNames\(.*"([^"]*)"\);', (test_stdlib_ui.UI_STDLIB / "IconCatalog.btrc").read_text())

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
    def test_new_window_comes_and_goes_with_what_the_system_can_do(self):
        """It's always the first command, and nothing changes when the answer is the same."""
        edit = "edit.cut Primary+X, edit.copy Primary+C, edit.paste Primary+V, edit.selectAll Primary+A"
        less, more = f"song.save Primary+S, {edit}", f"window.new Primary+N, song.save Primary+S, {edit}"
        lines = self._run_ui_prog(FOLDED)
        self.assertEqual([each.rpartition(", changed ")[0] for each in lines], [
            f"false: {less}", f"true: {more}", f"true: {more}", f"false: {less}", f"true: {more}"])
        self.assertEqual([each.endswith(" 0") for each in lines], [True, False, True, False, False])

    def test_a_backend_hears_where_the_text_of_a_field_in_a_form_lies(self):
        """At its start, and whenever its row changes between beside and below, but not for each new width."""
        self.assertEqual(self._run_ui_prog(FIELDS), ["480 told: end", "130 told: start", "131 not told: start", "480 told: end"])

    def test_a_view_that_is_made_again_gets_every_property(self):
        """The names come from the list of properties itself, so a new one is in the test at once. A label has its padding around it."""
        self.assertGreater(len(PROPERTIES), 28)
        self.assertEqual(self._run_ui_prog(RENEWED), [
            "destructive true, told true", "10 10 20 20", "true false"])

    def test_a_circle_in_an_icon_is_whole(self):
        """One arc of a path is at most a half here, so a part that begins with an arc has as many as it takes to come back to its start."""
        self.assertGreater(len(ICONS), 20)
        circles = [(name, part) for name, path in ICONS for part in path.split("M") if re.match(r"[\d.]+ [\d.]+a", part)]
        self.assertEqual([name for name, _part in circles], ["None", "Record", "Search", "Settings", "Info", "Album", "Album", "Playlist"])
        for name, part in circles:
            arcs = [[float(number) for number in re.findall(r"-?[\d.]+", arc)] for arc in part.split("a")[1:]]
            self.assertEqual((sum(arc[5] for arc in arcs), sum(arc[6] for arc in arcs)), (0.0, 0.0), f"{name}: {part}")


if __name__ == "__main__":
    unittest.main()
