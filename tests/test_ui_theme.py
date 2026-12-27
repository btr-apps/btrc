#!/usr/bin/env python3
"""The look of an app that has one of its own: its colors in each mode, its corners and its fonts, from the first picture on and after a
change, and an error for a text that can't be read."""

from __future__ import annotations

import unittest

import test_stdlib_ui
import test_ui_contract

WARM = """
Theme warm() {
	return Theme().accent(light = Color.hex(0xB4430EFF), dark = Color.hex(0xFF9D5CFF)).corner(Corner.Medium, 14.0).family("Avenir Next").font(Font.LargeTitle, TextFont(34.0, FontWeight.Bold, "Didot"));
}
"""

VIEWS = test_ui_contract.HEAD + WARM + """
string said(TextFont font) {
	return f"{font.family || "the system's"} {font.size} {font.weight} for {font.role}";
}

string shown(UISession session, View link, View still, View glass, View title) {
	ViewTree tree = session.tree;
	return f"{tree.foregroundOf(link.handle) || Color.transparent} for {tree.foregroundInkOf(link.handle)}, {tree.foregroundInkOf(still.handle)}, corner {tree.cornerRadiusOf(glass.handle)}, {said(tree.fontOf(title.handle))}, {said(tree.fontOf(link.handle))}";
}

void main() {
	UISession session = UISession.headless(300, 300, 60.0);
	try {
		session.useTheme(warm());
		View link = UI.label("a link").color(Ink.Accent);
		View still = UI.label("still").color(Ink.TextSecondary);
		View glass = UI.surface(UI.label("on glass"));
		View title = UI.label("Title").font(Font.LargeTitle);
		View own = UI.label("own").textSize(20.0);
		UI.window("Theme", 300, 300).body(UI.column([link, still, glass, title, own])).mount(session.host);
		session.sync();
		Console.print(f"dark: {shown(session, link, still, glass, title)}, {said(session.tree.fontOf(own.handle))}");
		IUIBackend system = session.backend;
		Console.print(f"{system.colorOf(Ink.Accent)}, on it {system.colorOf(Ink.AccentForeground)}, selected {system.colorOf(Ink.Selection)}, {system.colorOf(Ink.Danger) == themeColor(ThemeMode.Dark, Ink.Danger)}");
		session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Light));
		session.sync();
		Console.print(f"light: {shown(session, link, still, glass, title)}");
		// Who wants more contrast gets the system's color, for which the app has none.
		session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.HighContrast));
		session.sync();
		Console.print(f"more contrast: {shown(session, link, still, glass, title)}");
		// A theme in which something can't be read changes nothing.
		for theme in [
			Theme().accent(light = Color.hex(0xFF9D5CFF), dark = Color.hex(0xFF9D5CFF)),
			Theme().accent(light = Color.hex(0xB4430EFF), dark = Color.hex(0xFF9D5CFF)).color(Ink.AccentForeground, Color.white, Color.white),
			Theme().color(Ink.Canvas, Color.white, Color.hex(0x777777FF)),
			Theme().color(Ink.TextPrimary, Color.black.withAlpha(0x60), Color.white)
		] {
			try { session.useTheme(theme); } catch (InvalidArgumentError error) { Console.print(error.message()); }
		}
		session.sync();
		Console.print(f"still: {shown(session, link, still, glass, title)}");
		session.useTheme(null);
		session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Dark));
		session.sync();
		Console.print(f"without: {shown(session, link, still, glass, title)}");
	} finally { session.close(); }
}
"""

RUNNING = test_ui_contract.WINDOWS[:test_ui_contract.WINDOWS.index("struct Kept")] + WARM + """
void main() {
	Quiet system = Quiet(null);
	useApplication(system);
	State<bool> isWarm = State(true);
	system.person = (quiet) => {
		UISession? first = quiet.backends[0].session;
		UISession? second = quiet.backends[1].session;
		if (first == null || second == null) { return; }
		Function<string()> corners = () => f"{first.host.look.view.mediumCorner} {second.host.look.view.mediumCorner}";
		Console.print(f"at the start: {corners()}");
		isWarm.value = false;
		first.sync();
		second.sync();
		Console.print(f"another one: {corners()}");
	};
	UI.run((_commands) => [UI.window("1", 300, 300), UI.window("2", 300, 300)], theme = isWarm.value ? warm() : null);
	system.person = null;
	try {
		UI.run((_commands) => [UI.window("1", 300, 300)], theme = Theme().accent(Color.white, Color.white));
	} catch (IError error) { Console.print(error.message()); }
}
"""

# A system with one wide family, whose texts are twice as large as the others.
MEASURED = test_ui_contract.RENEWED[:test_ui_contract.RENEWED.index("void main()")].replace("class Told", """import Library.UI.Items.ItemLayout;
import Library.UI.Layout.TextLines;

TextExtent drawnAs(string text, TextFont font) {
	return drawnTextExtent(text, font.family == "Wide" ? font.size * 2.0 : font.size);
}

class Families implements ITextMeasurer {
	public Families() {}
	@ui public f64 textScale { get => 1.0; }
	@ui public Size sizeOfControl(ViewTree tree, Handle<View> control) { return desktopControlSize(tree, control, (text, font) => drawnAs(text, font)); }
	@ui public TextExtent measure(Handle<View> _label, string text, TextFont font) { return drawnAs(text, font); }
	@ui public f64? baselineOf(ViewTree _tree, Handle<View> _control, f64 _height) { return null; }
	@ui public i64 countLines(Handle<View> _label, string text, TextFont font, f64 width) {
		return countTextLines(text, i64(width / drawnAs("a", font).width + 0.001));
	}
}

class Told""", 1).replace("get => DrawnTextMeasurer();", "get => Families();") + """
/// Whether the layout has the room for what the backend draws, and how large that is.
string roomFor(UISession session, Handle<View> node, bool isBroken) {
	ViewTree tree = session.tree;
	Rect place = session.host.layout.frame.rectOf(tree, node) || Rect();
	string text = tree.kindOf(node) == ControlKind.Button ? tree.titleOf(node) : tree.textOf(node);
	TextExtent drawn = drawnAs(text, tree.fontOf(node));
	i64 lines = isBroken ? countTextLines(text, i64(place.width / drawnAs("a", tree.fontOf(node)).width + 0.001)) : drawn.lines;
	bool fits = (isBroken || place.width >= drawn.width) && place.height >= drawn.heightOf(lines);
	return f"{fits} {place.width} x {place.height}";
}

void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 500.0, 600.0, 60.0);
	try {
		Command press = session.commands.action("press", "Press this", () => {});
		StateList<string> songs = StateList<string>(["one", "two\\nlines", "three"]);
		Vector<View> rows = [];
		View title = UI.label("Large title").font(Font.LargeTitle).align(LayoutAlign.Start);
		View body = UI.label("a text of some words that takes more than one line in the window").width(300.0);
		View button = UI.button(press).align(LayoutAlign.Start);
		View list = UI.items<string>(songs, (song) => {
			View row = UI.label(song.value);
			rows.push(row);
			return row;
		}, ItemLayout.FittedRows(20.0)).height(300.0);
		UI.window("Texts", 500.0, 600.0).body(UI.column([title, body, button, list])).mount(session.host);
		for name in ["the system's", "wide", "the system's again"] {
			session.useTheme(name == "wide" ? Theme().family("Wide") : null);
			session.sync();
			Rect second = session.host.layout.frame.rectOf(session.tree, rows[1].handle) || Rect();
			Rect third = session.host.layout.frame.rectOf(session.tree, rows[2].handle) || Rect();
			Console.print(f"{name}: title {roomFor(session, title.handle, false)}, text {roomFor(session, body.handle, true)}, button {roomFor(session, button.handle, false)}, rows {roomFor(session, rows[0].handle, false)}, {roomFor(session, rows[1].handle, false)}, below each other {third.y >= second.y + second.height}");
		}
	} finally { session.close(); }
}
"""

# A system whose person can switch high contrast on for all apps.
CONTRAST = test_ui_contract.RENEWED[:test_ui_contract.RENEWED.index("void main()")].replace(
    "public Told() {}", "public bool isStrong = false;\n\tpublic ThemeMode mode = ThemeMode.Light;\n\tpublic Told() {}").replace(
    "Person person { get => Person(); }", "Person person { get => Person(moreContrast = self.isStrong); }").replace(
    "public void setThemeMode(ThemeMode _mode) {}", "public void setThemeMode(ThemeMode mode) { self.mode = mode; }").replace(
    "themeColor(ThemeMode.Dark, ink)", "self.theme?.colorOf(ink, self.mode) || themeColor(self.mode, ink)").replace(
    "public void useTheme(Theme? _theme) {}", "Theme? theme = null;\n\tpublic void useTheme(Theme? theme) { self.theme = theme; }") + WARM + """
/// Prints the mode of the session, whether the system was told the same, and the color of `link`.
void tell(UISession session, Told system, View link, string after) {
	session.sync();
	Console.print(f"{after}: {session.themeMode}, {system.mode == session.themeMode}, {session.tree.foregroundOf(link.handle) || Color.transparent}");
}

void main() {
	for isAtStart in [true, false] {
		Told system = Told();
		system.isStrong = isAtStart;
		UISession session = UISession.withBackend(system, 200.0, 200.0, 60.0, theme = ThemeMode.Light);
		try {
			session.useTheme(warm());
			View link = UI.label("a link").color(Ink.Accent);
			UI.window("Contrast", 200.0, 200.0).body(link).mount(session.host);
			tell(session, system, link, isAtStart ? "on at the start" : "off at the start");
			session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Dark));
			tell(session, system, link, "dark is asked for");
			system.isStrong = !isAtStart;
			session.followPerson();
			tell(session, system, link, "switched");
			session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Light));
			tell(session, system, link, "light is asked for");
			system.isStrong = isAtStart;
			session.followPerson();
			tell(session, system, link, "switched again");
		} finally { session.close(); }
	}
}
"""


def unreadable(ink: str, ground: str, mode: str, text: str, contrast: float, behind: str, better: str) -> str:
    return (f"Ink.{ink} can't be read on Ink.{ground} in the mode ThemeMode.{mode}: {text} has a contrast of {contrast} to {behind}, "
            f"and a text needs 4.5. {better} has it")


class Themes(test_stdlib_ui.UiProgram):
    def test_what_the_views_of_an_app_with_a_theme_have(self):
        """What the theme gives comes without an `Ink`, so a backend shows just that color. For more contrast it has none, and then it's the
        system's again."""
        fonts = "Didot 34 FontWeight.Bold for null, Avenir Next 13 FontWeight.Regular for Font.Body"
        self.assertEqual(self._run_ui_prog(VIEWS), [
            f"dark: #FF9D5C for null, Ink.TextSecondary, corner 14, {fonts}, Avenir Next 20 FontWeight.Regular for null",
            "#FF9D5C, on it #000000, selected #FF9D5C40, true",
            f"light: #B4430E for null, Ink.TextSecondary, corner 14, {fonts}",
            f"more contrast: #78C8FF for Ink.Accent, Ink.TextSecondary, corner 14, {fonts}",
            unreadable("Accent", "Surface", "Light", "#FF9D5C", 1.9, "#F8F9FB", "#A0633A"),
            unreadable("AccentForeground", "Accent", "Dark", "#FFFFFF", 2.1, "#FF9D5C", "#444444"),
            unreadable("TextPrimary", "Canvas", "Dark", "#F2F4F8", 4.1, "#777777", "#040404"),
            unreadable("TextPrimary", "Surface", "Light", "#00000060", 2.6, "#F8F9FB", "#000000"),
            f"still: #78C8FF for Ink.Accent, Ink.TextSecondary, corner 14, {fonts}",
            "without: #4C9AFF for Ink.Accent, Ink.TextSecondary, corner 8, the system's 28 FontWeight.Bold for Font.LargeTitle, "
            "the system's 13 FontWeight.Regular for Font.Body"])

    def test_high_contrast_wins_over_every_mode_and_theme(self):
        """While the person has it on for all apps, whoever asks for a light or a dark window gets it when that ends, and not before."""
        strong, light, dark = ("ThemeMode.HighContrast, true, #78C8FF", "ThemeMode.Light, true, #B4430E", "ThemeMode.Dark, true, #FF9D5C")
        self.assertEqual(self._run_ui_prog(CONTRAST), [
            f"on at the start: {strong}", f"dark is asked for: {strong}", f"switched: {dark}", f"light is asked for: {light}",
            f"switched again: {strong}",
            f"off at the start: {light}", f"dark is asked for: {dark}", f"switched: {strong}", f"light is asked for: {strong}",
            f"switched again: {light}"])

    def test_a_text_has_the_room_that_its_family_needs(self):
        """The layout measures each text in the font that the theme gives it, before and after another theme, also in the rows of a list."""
        said = self._run_ui_prog(MEASURED)
        self.assertEqual(len(said), 3)
        self.assertEqual([line.count("true") for line in said], [6, 6, 6], said)
        self.assertEqual(said[0].split(": ")[1], said[2].split(": ")[1])
        self.assertNotEqual(said[0].split(": ")[1], said[1].split(": ")[1])

    def test_all_windows_of_an_app_follow_its_theme(self):
        """From their first picture on. An app whose theme has a text that can't be read doesn't start."""
        self.assertEqual(self._run_ui_prog(RUNNING), [
            "at the start: 14 14", "another one: 8 8", unreadable("Accent", "Surface", "Light", "#FFFFFF", 1.1, "#F8F9FB", "#707070")])


if __name__ == "__main__":
    unittest.main()
