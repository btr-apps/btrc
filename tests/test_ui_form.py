"""A settings window as macOS shows it: groups, lines, the system's colors and fonts, and controls in their own sizes.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_ui_form.py

The program saves a picture of the window in both appearances if it gets a folder.
"""

from __future__ import annotations

import os
import subprocess
import unittest

import test_stdlib_ui
from native_macos import live_macos

SETTINGS = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Memory.Runtime;
import Library.Geometry.Rect;
import Library.Image.{Color, Image, PNGCodec};
import Library.System.File;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View, Window};

class Sound {
	public const Choice device;
	public const Parameter volume;
	public const Flag muted;
	public const Text name;
	public const Command reset;

	public Sound(Commands commands, Vector<string> devices) {
		Parameter volume = commands.number("sound.volume", "Volume", 0.8, unit = Unit.Percent);
		Flag muted = commands.flag("sound.muted", "Start Muted", true);
		self.device = commands.choice("sound.device", "Output Device", devices);
		self.volume = volume;
		self.muted = muted;
		self.name = commands.text("sound.name", "Name", "Studio");
		self.reset = commands.action("sound.reset", "Reset Sound", () => {
			volume.reset();
			muted.reset();
		}, shortcut = "Primary+R", menu = "Sound");
	}
}

View sliderWithValue(Parameter value) {
	return UI.row([UI.slider(value).grow(), UI.label(value.text).width(40.0)]).labeled(value.label);
}

/// Whether both are the same color to one step. Core Graphics rounds in another place.
bool isLike(Color a, Color b) {
	return Math.abs(i64(a.r) - i64(b.r)) <= 1 && Math.abs(i64(a.g) - i64(b.g)) <= 1 && Math.abs(i64(a.b) - i64(b.b)) <= 1;
}

Rect placeOf(UISession session, Handle<View> node) {
	return session.host.layout.frame.rectOf(session.tree, node) || Rect();
}

void look(UISession session, AppKitBackend backend, View device, View volume, View muted, View name, string saveTo) {
	session.sync();
	backend.pumpEvents();
	FrameBuffer frame = FrameBuffer();
	session.captureFrame(frame);
	Image seen = frame.copy();
	if (!saveTo.isEmpty) { File.writeBytes(saveTo, PNGCodec.encode(seen)); }
	f64 scale = f64(seen.width) / 480.0;
	Rect first = placeOf(session, session.tree.parentOf(device.handle));
	Rect next = placeOf(session, session.tree.parentOf(volume.handle));
	@ui Function<Color(f64, f64)> at = (x, y) => seen.colorAt(i64(x * scale), i64(y * scale));
	Color window = backend.colorOf(Ink.Canvas);
	Color group = backend.colorOf(Ink.Elevated);
	Color inGroup = at(first.x + 4.0, first.center.y);
	Color line = at(next.x + 60.0, next.y - 0.5);
	Console.print(f"window {isLike(at(4.0, 4.0), window)}, group {isLike(inGroup, group)} and another color {inGroup != window}, round {isLike(at(first.x + 1.0, first.y + 1.0), window)}");
	Console.print(f"line between two rows {line != inGroup}, up to {isLike(at(next.x + 4.0, next.y - 0.5), group)}, none above the first {isLike(at(first.x + 60.0, first.y + 0.5), group)}");
	Console.printError(f"window {window}, group {group} seen {inGroup}, line {line}, accent {backend.colorOf(Ink.Accent)}, text {backend.colorOf(Ink.TextPrimary)} {backend.colorOf(Ink.TextSecondary)}");
	Console.printError(f"rows {first} {next}, switch {placeOf(session, muted.handle)}, picker {placeOf(session, device.handle)}, field {placeOf(session, name.handle)}");
}

void main() {
	Commands commands = Commands();
	Sound sound = Sound(commands, ["Speakers", "Headphones", "Studio Monitors"]);
	View device = UI.picker(sound.device);
	View volume = sliderWithValue(sound.volume);
	View muted = UI.toggle(sound.muted);
	View name = UI.textField(sound.name, "Name");
	Window settings = UI.window("Sound", 480.0, 400.0).body(UI.form([
		UI.section("Output", [device, volume]),
		UI.section("Input", [name, muted]),
		UI.button(sound.reset)
	]));
	Vector<string> words = Runtime.args();
	string folder = words.length > 1 ? words[1] : "";
	AppKitWindow window = AppKitWindow.create("Sound", ThemeMode.Light);
	try {
		window.setContentSize(480.0, 400.0);
		window.show();
		AppKitBackend backend = AppKitBackend(ThemeMode.Light);
		try {
			backend.attachWindow(window);
			UISession session = UISession.withBackend(backend, 480.0, 400.0, 60.0, backend, ThemeMode.Light, 2.0, isApple = true, commands = commands);
			try {
				settings.mount(session.host);
				session.sync();
				backend.attachSession(session);
				look(session, backend, device, volume, muted, name, folder.isEmpty ? "" : f"{folder}/settings-light.png");
				session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Dark));
				look(session, backend, device, volume, muted, name, folder.isEmpty ? "" : f"{folder}/settings-dark.png");
			} finally { session.close(); }
		} finally { backend.close(); }
	} finally { window.close(); }
}
"""

FOCUS = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.StateList;
import Library.Geometry.Rect;
import Library.UI.Inspection;
import Library.UI.Items.ItemLayout;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// Where the node with the focus is in the window, and how far `form` and `list` are scrolled, when all of it has come to rest.
string seen(UISession session, Handle<View> form, Handle<View> list) {
	for (i64 i = 0; i < 120; i += 1) { session.frame(1.0 / 120.0, () => {}); }
	Rect place = session.host.layout.frame.rectOf(session.tree, session.host.focusedHandle) || Rect();
	return f"{session.tree.textOf(session.host.focusedHandle)} {i64(place.y)} to {i64(place.bottom)}, scrolled {i64(session.tree.viewportScrollYOf(form))} and {i64(session.tree.viewportScrollYOf(list))}";
}

void main() {
	UISession session = UISession.headless(300, 200, 120.0);
	try {
		Commands commands = session.commands;
		Vector<View> fields = [];
		for (i64 i = 0; i < 10; i += 1) {
			fields.push(UI.textField(commands.text(f"field{i}", f"Field {i}", f"{i}")));
		}
		Command press = commands.action("press", "Press", () => {});
		StateList<i64> numbers = StateList<i64>([0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
		View list = UI.items<i64>(numbers, (_number) => UI.button(press), ItemLayout.Rows(30.0)).height(60.0);
		fields.push(list);
		View form = UI.form([UI.section("", fields)]);
		UI.window("Fields", 300, 200).body(form).mount(session.host);
		session.sync();
		Handle<View> scroll = session.tree.firstChildOf(form.handle);
		session.host.setFocus(fields[3].handle);
		Console.print(seen(session, scroll, list.handle));
		// The keyboard of a phone comes up, and goes.
		session.dispatchEvent(UISyntheticEvent.Resize(300.0, 100.0));
		Console.print(f"lower: {seen(session, scroll, list.handle)}");
		session.dispatchEvent(UISyntheticEvent.Resize(300.0, 200.0));
		Console.print(f"higher: {seen(session, scroll, list.handle)}");
		session.dispatchEvent(UISyntheticEvent.Scroll(scroll, 0.0, 1000.0));
		session.dispatchEvent(UISyntheticEvent.Resize(300.0, 190.0));
		Console.print(f"scrolled away: {seen(session, scroll, list.handle)}");
		session.host.dispatchSetText(fields[3].handle, "3a");
		Console.print(f"typed: {seen(session, scroll, list.handle)}");
		for (i64 i = 0; i < 6; i += 1) { session.host.focusNext(); }
		Console.print(f"Tab: {seen(session, scroll, list.handle)}");
		for (i64 i = 0; i < 9; i += 1) { session.host.focusPrev(); }
		Console.print(f"back: {seen(session, scroll, list.handle)}");
		session.dispatchEvent(UISyntheticEvent.Scroll(scroll, 0.0, 1000.0));
		session.sync();
		// The button in the third row of the list is below its edge.
		Handle<View> row = session.tree.firstChildOf(session.tree.nextSiblingOf(session.tree.nextSiblingOf(session.tree.firstChildOf(list.handle))));
		Console.print(session.host.setFocus(row));
		Console.print(f"row: {seen(session, scroll, list.handle)}");
	} finally {
		session.close();
	}
}
"""

STOPS = """import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Selection, StateList};
import Library.Testing.Measure;
import Library.UI.Items.ItemLayout;
import Library.UI.Services.Menu;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// The names of all views where Tab stops, from the first to the last.
string stops(UISession session) {
	Vector<string> names = [];
	Handle<View> first = Handle();
	for (i64 i = 0; i < 50; i += 1) {
		session.host.focusNext();
		Handle<View> now = session.host.focusedHandle;
		if (now == first) { break; }
		first = first.isNone ? now : first;
		names.push(session.tree.ariaLabelOf(now));
	}
	return string.join(names, ", ");
}

void main() {
	UISession session = UISession.headless(300, 400, 120.0);
	try {
		Commands commands = session.commands;
		Command press = commands.action("press", "Press", () => {});
		StateList<i64> numbers = StateList<i64>([0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
		View picture = UI.canvas((_canvas) => {}).height(10.0).describe("picture");
		View keys = UI.canvas((_canvas) => {}).height(10.0).describe("piano");
		View plan = UI.canvas((_canvas) => {}).height(10.0).describe("plan");
		View fits = UI.scroll(UI.label("short")).height(30.0).describe("fits");
		View text = UI.scroll(UI.label("long").height(100.0)).height(30.0).describe("text");
		View around = UI.scroll(UI.column([UI.button(press).describe("press"), UI.label("long").height(100.0)])).height(30.0).describe("around");
		View chosen = UI.items<i64>(numbers, (_number) => UI.label("row"), ItemLayout.Rows(30.0), selection = Selection()).height(30.0).describe("songs");
		View log = UI.items<i64>(StateList<i64>([1]), (_number) => UI.label("row"), ItemLayout.Rows(30.0)).height(30.0).describe("log");
		UI.window("Stops", 300, 400).body(UI.column([picture, keys, plan, fits, text, around, chosen, log])).mount(session.host);
		session.host.onKey(keys.handle, (_pressed) => true);
		session.host.onClick(plan.handle, (_node) => {});
		session.sync();
		Console.print(stops(session));
	} finally { session.close(); }
}
"""

SAME = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Testing.Measure;
import Library.UI.Services.Menu;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

void main() {
	UISession session = UISession.headless(300, 400, 120.0);
	try {
		Commands commands = session.commands;
		Choice input = commands.choice("input", "Input", ["Line", "Microphone"]);
		Flag mute = commands.flag("mute", "Mute");
		Parameter volume = commands.number("volume", "Volume", 0.5);
		View menu = UI.picker(input);
		View segments = UI.picker(input, PickerStyle.Segments);
		View toggle = UI.toggle(mute);
		View slider = UI.slider(volume);
		View name = UI.textField(commands.text("name", "Name", "Blue"));
		UI.window("Same", 300, 400).body(UI.column([menu, segments, toggle, slider, name])).mount(session.host);
		session.sync();
		session.host.dispatchSelect(menu.handle, 0);
		session.host.dispatchSelect(segments.handle, 0);
		session.host.dispatchSlider(slider.handle, 0.9, false);
		session.host.dispatchSlider(slider.handle, 0.5, true);
		session.host.dispatchDoubleClick(slider.handle);
		session.host.dispatchSetText(name.handle, "Bluer");
		session.host.dispatchSetText(name.handle, "Blue");
		session.host.endTextEditing();
		Console.print(f"nothing has changed: {commands.undoCount} steps, {commands.journal.length} in the journal");
		session.host.dispatchSelect(menu.handle, 1);
		session.host.dispatchSelect(segments.handle, 1);
		session.host.dispatchToggle(toggle.handle);
		Console.print(f"two changes: {commands.undoCount} steps, {input.text}, {mute.value}");

		MenuBar bar = MenuBar(commands);
		try {
			i64 before = Measure.allocations();
			for (i64 i = 0; i < 100; i += 1) { bar.update(); }
			i64 made = Measure.allocations() - before;
			Console.print(f"a menu bar that is up to date: {made} allocations");
		} finally { bar.close(); }
	} finally { session.close(); }
}
"""

NARROW = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.State;
import Library.Geometry.Rect;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// How the label and the control of the row of `control` lie, and how high the row is.
string rowOf(UISession session, View control) {
	Handle<View> row = session.tree.parentOf(control.handle);
	Handle<View> label = session.tree.firstChildOf(row);
	Rect text = session.host.layout.frame.rectOf(session.tree, label) || Rect();
	Rect place = session.host.layout.frame.rectOf(session.tree, control.handle) || Rect();
	Rect around = session.host.layout.frame.rectOf(session.tree, row) || Rect();
	return f"{text.bottom <= place.y ? "above" : "beside"} {i64(place.x)}+{i64(place.width)} {i64(around.height)}";
}

string scrolled(UISession session, Handle<View> scroll, View control) {
	session.sync();
	Rect last = session.host.layout.frame.rectOf(session.tree, control.handle) || Rect();
	Rect place = session.host.layout.frame.rectOf(session.tree, scroll) || Rect();
	return f"{i64(place.height)} high, content {i64(session.tree.viewportContentHeightOf(scroll))}, scrolled {i64(session.tree.viewportScrollYOf(scroll))}, switch at {i64(last.y)}";
}

void main() {
	UISession session = UISession.headless(480, 400, 120.0);
	try {
		Commands commands = session.commands;
		View device = UI.picker(commands.choice("device", "Output Device", ["Speakers", "Headphones"]));
		View volume = UI.slider(commands.number("volume", "Volume", 0.5));
		View name = UI.textField(commands.text("name", "Name", "Studio"));
		View muted = UI.toggle(commands.flag("muted", "Start Muted"));
		State<bool> hasMore = State(true);
		View more = UI.button(commands.action("reset", "Reset", () => {})).visible(hasMore.value);
		View form = UI.form([UI.section("Sound", [device, volume, name, muted]), more]);
		UI.window("Settings", 480, 400).body(form).mount(session.host);
		Vector<f64> widths = [480.0, 250.0, 236.0, 180.0, 130.0, 480.0];
		for width in widths {
			session.dispatchEvent(UISyntheticEvent.Resize(width, 400.0));
			session.sync();
			Console.print(f"{width}: picker {rowOf(session, device)}, slider {rowOf(session, volume)}, field {rowOf(session, name)}, switch {rowOf(session, muted)}");
		}
		Handle<View> scroll = session.tree.firstChildOf(form.handle);
		Console.print(f"high enough: {scrolled(session, scroll, muted)}");
		session.dispatchEvent(UISyntheticEvent.Resize(480.0, 150.0));
		Console.print(f"low: {scrolled(session, scroll, muted)}");
		session.dispatchEvent(UISyntheticEvent.Scroll(scroll, 0.0, 1000.0));
		Console.print(f"at the end: {scrolled(session, scroll, muted)}");
		hasMore.value = false;
		Console.print(f"a section less: {scrolled(session, scroll, muted)}");
		session.dispatchEvent(UISyntheticEvent.Resize(480.0, 400.0));
		Console.print(f"high again: {scrolled(session, scroll, muted)}");
	} finally {
		session.close();
	}
}
"""

NAMES = """import Library.Commands.{Commands, Parameter};
import Library.Core.Reactive.{State, StateList};
import Library.Geometry.Rect;
import Library.Image.Image;
import Library.Testing.UI.LayoutAudit;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Tree.{Session, ViewTree};
import Library.UI.View.{Canvas, UI, View};

void main() {
	UISession session = UISession.headless(400, 800, 60.0);
	try {
		Commands commands = session.commands;
		Parameter volume = commands.number("volume", "Volume", 0.5);
		StateList<string> songs = StateList<string>([]);
		State<string> searched = State("");
		Vector<View> named = [
			UI.items<string>(songs, (song) => UI.label(song.value)).height(20.0).labeled("Songs"),
			UI.canvas((_scene) => {}).height(20.0).labeled("Waveform"),
			UI.image(Image.allocate(2, 2)).size(20.0, 20.0).labeled("Cover"),
			UI.textField(searched, "Name").labeled("Find"),
			UI.slider(volume),
			UI.slider(volume).labeled("Loudness"),
			UI.column([UI.label("inside")]).labeled("Group"),
			UI.button(commands.action("out", "Sign Out", () => {})).labeled("Account"),
			UI.label("1.2 ms").labeled("Latency"),
			UI.scroll(UI.label("text")).height(20.0).labeled("Notes").describe("What I wrote"),
			UI.scroll(UI.label("text")).height(20.0).describe("What I wrote").labeled("Notes")
		];
		Vector<View> without = [UI.items<string>(songs, (song) => UI.label(song.value)).height(20.0).id("songs"), UI.canvas((_scene) => {}).height(20.0).id("waveform")];
		UI.window("Names", 400, 800).body(UI.column([UI.form([UI.section("In a form", [named[0], named[4], named[9]])]).height(300.0), UI.column(named.slice(1, 4)), UI.column(named.slice(5, 9)), named[10], UI.column(without)])).mount(session.host);
		session.sync();
		Vector<string> names = ["a list", "a canvas", "a picture", "a field", "a slider", "another label", "a column", "a button", "a text", "described after", "described before"];
		for (i64 i = 0; i < names.length; i += 1) {
			UIInspectNode? seen = session.host.inspectNode(named[i].handle);
			if (seen != null) { Console.print(f"{names[i]}: {seen.ariaLabel.isEmpty ? seen.title.isEmpty ? seen.text : seen.title : seen.ariaLabel}, {seen.role}"); }
		}
		for found in LayoutAudit.audit(session).violations {
			if (found.code == "unnamed_view" || found.code == "unnamed_control") { Console.print(f"{found.severity} {found.message}"); }
		}
	} finally { session.close(); }
}
"""


ENDS = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Testing.UI.ValueEnds;
import Library.UI.Inspection;
import Library.UI.Theme;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.{Session, TextParts};
import Library.UI.View.{UI, View};

string alignOf(UISession session, View field) {
	TextAlign? align = textAlignOf(session.tree, field.handle);
	return align == null ? "the system's" : align == TextAlign.End ? "end" : align == TextAlign.Start ? "start" : "center";
}

void main() {
	UISession session = UISession.headless(480, 400, 120.0);
	try {
		Commands commands = session.commands;
		View device = UI.picker(commands.choice("device", "Output Device", ["Speakers", "Headphones"]));
		View name = UI.textField(commands.text("name", "Name", "Studio"));
		View city = UI.textField(commands.text("city", "City", "Berlin")).textAlign(TextAlign.Start);
		View muted = UI.toggle(commands.flag("muted", "Start Muted", true));
		View loose = UI.textField(commands.text("search", "Search", ""));
		UI.window("Settings", 480, 400).body(UI.column([loose, UI.form([UI.section("Sound", [device, name, muted, city])])])).mount(session.host);
		Vector<f64> widths = [480.0, 130.0, 480.0];
		for width in widths {
			session.dispatchEvent(UISyntheticEvent.Resize(width, 400.0));
			session.sync();
			Console.print(f"{width}: name {alignOf(session, name)}, city {alignOf(session, city)}, without a form {alignOf(session, loose)}");
		}
		Console.print(edgeOf(session));
		// The first and the last row have a round corner of the card in their last columns then.
		session.followTheme(() => Theme().corner(Corner.Medium, 16.0));
		session.dispatchEvent(UISyntheticEvent.SetScale(2.0));
		session.sync();
		Console.print(f"round: {edgeOf(session)}");
	} finally { session.close(); }
}

/// Whether the values of all rows end at one edge, apart from the one with a side of its own.
string edgeOf(UISession session) {
	f64 least = Math.inf();
	f64 most = 0.0;
	Vector<string> labels = [];
	for end in valueEndsOf(session) {
		labels.push(end.label);
		if (end.label != "City") {
			least = Math.min(least, end.room);
			most = Math.max(most, end.room);
		}
	}
	return f"{string.join(labels, ", ")}: {least > 4.0 && most - least < 2.0 ? "one edge" : f"from {least} to {most}"}";
}
"""

# Each key is shown before the next one comes, so what that costs counts for each key.
COUNTED = """import Library.Core.Reactive.{Selection, State, StateList};
import Library.Testing.Measure;
import Library.UI.Input.Keymap;
import Library.UI.Inspection;
import Library.UI.Items.ItemLayout;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// How many objects 200 keys make, where each second one goes to the next control and the others move a slider.
i64 made(UISession session, State<f64> level) {
	i64 before = Measure.allocations();
	for (i64 i = 0; i < 100; i += 1) {
		session.dispatchEvent(UISyntheticEvent.KeyPress("Tab"));
		level.value = f64(i % 10) * 0.1;
		session.finishInput();
	}
	return Measure.allocations() - before;
}

void main() {
	UISession session = UISession.headless(300, 400, 120.0);
	try {
		State<string> name = State("");
		State<f64> level = State(0.5);
		StateList<i64> numbers = StateList<i64>();
		for (i64 i = 0; i < 100000; i += 1) { numbers.add(i); }
		View list = UI.items<i64>(numbers, (number) => UI.label(f"{number.value}"), ItemLayout.Rows(20.0), Selection());
		UI.window("Keys", 300, 400).body(UI.column([UI.textField(name, "Name"), UI.slider(level), UI.label(f"{level.value > 0.45 ? "loud" : "soft"}"), list])).mount(session.host);
		session.sync();
		made(session, level);
		i64 all = made(session, level);
		// The event has the key as a text, which the session of an app never reads.
		i64 before = Measure.allocations();
		for (i64 i = 0; i < 100; i += 1) { KeyChord.parse("Tab"); }
		i64 parsed = Measure.allocations() - before;
		Console.print(f"{all - parsed} objects");
	} finally { session.close(); }
}
"""


class Form(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing", "Library.Testing.UI")

    def test_a_label_is_also_the_name_for_a_screen_reader(self):
        """In a form and outside of one. What an app has given no name is found by the audit, as a warning."""
        self.assertEqual(self._run_ui_prog(NAMES), [
            "a list: Songs, list", "a canvas: Waveform, canvas", "a picture: Cover, img", "a field: Find, textbox", "a slider: Volume, slider",
            "another label: Loudness, slider", "a column: Group, grid", "a button: Sign Out, button", "a text: 1.2 ms, text",
            "described after: What I wrote, scrollarea", "described before: What I wrote, scrollarea",
            'QASeverity.Warning list "songs" has no name for a screen reader: `labeled` or `describe` gives it one',
            'QASeverity.Warning Canvas "waveform" has no name for a screen reader: `labeled` or `describe` gives it one'])

    def test_what_has_the_focus_is_in_view(self):
        self.assertEqual(self._run_ui_prog(FOCUS), [
            # The text of the field with the focus, where it is in the window, and how far the form and the list in it are scrolled.
            "3 146 to 174, scrolled 0 and 0",
            "lower: 3 60 to 88, scrolled 86 and 0",
            "higher: 3 60 to 88, scrolled 86 and 0",
            "scrolled away: 3 -166 to -138, scrolled 312 and 0",
            "typed: 3a 12 to 40, scrolled 134 and 0",
            "Tab: 9 150 to 178, scrolled 236 and 0",
            "back: 0 12 to 40, scrolled 14 and 0",
            "true",
            "row:  122 to 152, scrolled 322 and 42"])

    def test_tab_stops_only_where_keys_do_something(self):
        """At a list with a selection, a text that is longer than its room, and a canvas that takes keys or clicks. Before, a form that fits
        its window, or a picture, took the focus and nothing was seen of it."""
        self.assertEqual(self._run_ui_prog(STOPS), ["piano, plan, text, press, songs"])

    def test_a_key_makes_no_object(self):
        """The session shows the change of each key at once, with 100,000 rows in the window."""
        self.assertEqual(self._run_ui_prog(COUNTED), ["0 objects"])

    def test_what_ends_as_it_was_is_no_step(self):
        self.assertEqual(self._run_ui_prog(SAME), [
            "nothing has changed: 0 steps, 0 in the journal", "two changes: 2 steps, Microphone, true",
            "a menu bar that is up to date: 0 allocations"])

    def test_a_row_stacks_before_a_word_breaks_and_a_high_form_scrolls(self):
        self.assertEqual(self._run_ui_prog(NARROW), [
            # How the control lies to its label, where it is and how wide, and the height of its row.
            "480: picker beside 325+125 40, slider beside 223+227 36, field beside 223+227 40, switch beside 406+44 36",
            "250: picker beside 95+125 48, slider beside 120+100 36, field beside 120+100 40, switch beside 176+44 36",
            "236: picker above 30+125 62, slider beside 114+92 36, field beside 114+92 40, switch beside 162+44 36",
            "180: picker above 30+120 62, slider above 30+120 58, field above 30+120 62, switch beside 106+44 48",
            "130: picker above 30+70 80, slider above 30+70 58, field above 30+70 62, switch beside 56+44 118",
            "480: picker beside 325+125 40, slider beside 223+227 36, field beside 223+227 40, switch beside 406+44 36",
            "high enough: 400 high, content 400, scrolled 0, switch at 174",
            "low: 150 high, content 294, scrolled 0, switch at 174",
            "at the end: 150 high, content 294, scrolled 144, switch at 30",
            "a section less: 150 high, content 224, scrolled 74, switch at 100",
            "high again: 400 high, content 400, scrolled 0, switch at 174"])

    def test_the_values_of_a_form_end_at_one_edge(self):
        """The text of a field ends there too, as long as it's beside its label and the app hasn't said otherwise. The room is measured in a
        picture, so it's what a person sees."""
        self.assertEqual(self._run_ui_prog(ENDS), [
            "480: name end, city start, without a form the system's", "130: name start, city start, without a form the system's",
            "480: name end, city start, without a form the system's", "Output Device, Name, Start Muted, City: one edge",
            "round: Output Device, Name, Start Muted, City: one edge"])

    @live_macos
    def test_a_form_looks_as_in_the_settings_of_macos(self):
        folder, made = self._build_ui_prog(SETTINGS)
        self.addCleanup(folder.cleanup)
        self.assertEqual(made.diagnostics, [])
        done = subprocess.run([made.executable], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            "window true, group true and another color true, round true",
            "line between two rows true, up to true, none above the first true"] * 2)


if __name__ == "__main__":
    unittest.main()
