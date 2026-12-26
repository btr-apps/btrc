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

    def test_all_windows_of_an_app_follow_its_theme(self):
        """From their first picture on. An app whose theme has a text that can't be read doesn't start."""
        self.assertEqual(self._run_ui_prog(RUNNING), [
            "at the start: 14 14", "another one: 8 8", unreadable("Accent", "Surface", "Light", "#FFFFFF", 1.1, "#F8F9FB", "#707070")])


if __name__ == "__main__":
    unittest.main()
