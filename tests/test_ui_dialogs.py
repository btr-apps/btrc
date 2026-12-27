"""What a dialog or a popover does with the keyboard and the focus while it is open, and what it gives back when it closes.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_dialogs.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui
from test_ui_screens import HEAD

DIALOGS = HEAD + """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Geometry.Point;
import Library.UI.ControlCatalog;
import Library.UI.Input.Pointer;

/// The tag of the node with the focus, or the title of a button without one.
string focus(UISession session) {
	Handle<View> node = session.host.focusedHandle;
	if (node.isNone) { return "none"; }
	string tag = session.tree.tagOf(node);
	return !tag.isEmpty ? tag : session.tree.titleOf(node);
}

/// Presses a key so often, and tells where the focus is after each time.
void keys(UISession session, string chord, i64 times = 1) {
	string line = f"{chord}:";
	for (i64 i = 0; i < times; i += 1) {
		session.dispatchEvent(UISyntheticEvent.KeyPress(chord));
		session.sync();
		line = f"{line} {focus(session)}";
	}
	Console.print(line);
}

void state(UISession session, string what, i64 saved, i64 exported, bool isExporting, string name) {
	session.sync();
	Console.print(f"{what}: focus {focus(session)}, saved {saved}, exported {exported}, exporting {isExporting}, name {name}");
}

void main() {
	UISession session = UISession.headless(800, 600, 120.0);
	try {
		Commands commands = session.commands;
		i64 saved = 0;
		i64 exported = 0;
		State<bool> exporting = State(false);
		State<bool> naming = State(false);
		State<bool> showing = State(false);
		State<string> name = State("song");
		Command save = commands.action("song.save", "Save", () => {
			saved += 1;
			commands.record(() => { saved -= 1; }, () => { saved += 1; });
		}, "Primary+S");
		Command write = commands.action("song.write", "Write", () => { exported += 1; }, "Primary+E");
		commands.register(Command("song.clear", "Clear", needsConfirmation = true), (_args) => JSONValue.Null);
		View form = UI.column([UI.label("Export"), UI.textField(name).id("name"), UI.button(write).id("write"), UI.popover(UI.toggle(State(true)).id("more"), showing)]);
		View second = UI.dialog(UI.textField(State("")).id("second"), naming);
		View page = UI.column([UI.button(save).id("save"), UI.textField(State("title")).id("title")]);
		UI.window("Song", 800, 600).body(UI.layers([page, UI.dialog(form, exporting), second])).mount(session.host);
		session.sync();
		session.host.setFocus(session.tree.findByTag("title"));
		keys(session, "Primary+S");
		state(session, "before", saved, exported, exporting.value, name.value);

		exporting.value = true;
		state(session, "the dialog opens", saved, exported, exporting.value, name.value);
		keys(session, "Tab", 3);
		keys(session, "Shift+Tab", 2);
		keys(session, "Primary+S");
		keys(session, "Primary+Z");
		state(session, "no command runs", saved, exported, exporting.value, name.value);
		session.host.setFocus(session.tree.findByTag("write"));
		keys(session, "Return");
		state(session, "its own button does", saved, exported, exporting.value, name.value);
		Console.print(f"behind it: focus {session.host.setFocus(session.tree.findByTag("title"))}, click {session.dispatchEvent(UISyntheticEvent.Click(session.tree.findByTag("save")))}, press {session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(20.0, 20.0), 1)))}");

		showing.value = true;
		state(session, "a popover in it", saved, exported, exporting.value, name.value);
		session.host.setFocus(session.tree.findByTag("more"));
		keys(session, "Escape");
		state(session, "the popover closes alone", saved, exported, exporting.value, name.value);

		naming.value = true;
		state(session, "a second dialog", saved, exported, exporting.value, name.value);
		keys(session, "Tab", 2);
		keys(session, "Escape");
		commands.press("song.clear");
		state(session, "a question", saved, exported, exporting.value, name.value);
		keys(session, "Tab", 2);
		keys(session, "Escape");

		session.host.dispatchSetText(session.tree.findByTag("name"), "waltz");
		session.host.setFocus(session.tree.findByTag("name"));
		state(session, "typed", saved, exported, exporting.value, name.value);
		keys(session, "Escape");
		state(session, "Escape takes the text back and closes", saved, exported, exporting.value, name.value);
		keys(session, "Primary+Z");
		state(session, "the keys work again", saved, exported, exporting.value, name.value);

		exporting.value = true;
		session.sync();
		naming.value = true;
		session.sync();
		exporting.value = false;
		state(session, "the lower one closes first", saved, exported, exporting.value, name.value);
		naming.value = false;
		state(session, "then the upper one", saved, exported, exporting.value, name.value);

		exporting.value = true;
		session.sync();
		session.host.destroySubtree(session.tree.findByTag("title"));
		exporting.value = false;
		state(session, "what had the focus is gone", saved, exported, exporting.value, name.value);
	} finally {
		session.close();
	}
}
"""

MENU_BAR = HEAD + """
import Library.UI.Services.Menu;

void main() {
	UISession session = UISession.headless(400, 300, 120.0);
	try {
		State<bool> isOpen = State(false);
		i64 saved = 0;
		session.commands.action("song.save", "Save", () => { saved += 1; }, "Primary+S", "File/Song");
		UI.window("Song", 400, 300).body(UI.layers([UI.label("Song"), UI.dialog(UI.label("Wait"), isOpen)])).mount(session.host);
		MenuBar bar = MenuBar(session.commands);
		try {
			for step in [true, false] {
				bool before = bar.triggerItem("song.save");
				isOpen.value = step;
				session.sync();
				Console.print(f"{before} {bar.triggerItem("song.save")} {saved}");
			}
		} finally {
			bar.close();
		}
	} finally {
		session.close();
	}
}
"""

PLACES = HEAD + """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.UI.ControlCatalog;

string place(UISession session, Handle<View> node) {
	Rect? at = session.host.layout.frame.rectOf(session.tree, node);
	return at != null ? f"{i64(at.x)} {i64(at.y)} {i64(at.width)} {i64(at.height)}" : "none";
}

/// Tells where the layer of an open dialog is, and how the dialog lies in it.
void tell(UISession session, string what, Handle<View> dialog, i64 bars) {
	Handle<View> layer = session.tree.parentOf(dialog);
	Rect around = session.host.layout.frame.rectOf(session.tree, layer) || Rect();
	Rect at = session.host.layout.frame.rectOf(session.tree, dialog) || Rect();
	bool isInTheMiddle = Math.abs(at.x + at.width / 2.0 - around.width / 2.0) <= 1.0;
	Console.print(f"{what}: dims {place(session, layer)}, {i64(at.x)} from the edge, {i64(at.width)} wide, in the middle {isInTheMiddle}, off the bars {at.y >= f64(bars)}");
}

void main() {
	Vector<i64> widths = [800, 375];
	for width in widths {
		UISession session = UISession.headless(width, 700, 120.0);
		try {
			Commands commands = session.commands;
			commands.register(Command("songs.clear", "Clear All Songs", description = "This takes every song from the list, and the files stay where they are.", needsConfirmation = true), (_args) => JSONValue.Null);
			State<bool> isOpen = State(true);
			View own = UI.dialog(UI.label("Export").width(600.0), isOpen);
			View body = UI.column([UI.label("Songs"), UI.layers([UI.label("a list").height(100.0), own])]);
			UI.window("Songs", f64(width), 700).toolbar([UI.label("tools").height(30.0)]).body(body).mount(session.host);
			session.followWindow(Size(f64(width), 700.0), null, null, Insets(0.0, 50.0, 0.0, 30.0));
			session.sync();
			tell(session, f"{width}, the app's dialog", session.tree.firstChildOf(own.handle), 50);
			isOpen.value = false;
			session.sync();
			Console.print(f"closed: list {place(session, session.tree.firstChildOf(session.tree.parentOf(own.handle)))}");
			commands.press("songs.clear");
			session.sync();
			Handle<View> asked = session.host.focusedHandle;
			while (session.tree.kindOf(asked) != ControlKind.Dialog) { asked = session.tree.parentOf(asked); }
			tell(session, f"{width}, a question", asked, 50);
		} finally { session.close(); }
	}
}
"""

ANSWERS = PLACES[:PLACES.index("/// Tells where the layer")] + """
import Library.UI.Layout.TextMeasurer;

void main() {
	Vector<(string, i64)> asked = [("Clear All Songs", 800), ("Clear All Songs", 375), ("Clear", 375), ("Clear", 200), ("Remove All Rows From the List", 800), ("Remove All Rows From the List", 375)];
	for each in asked {
		var (title, width) = each;
		UISession session = UISession.headless(width, 700, 120.0);
		try {
			Commands commands = session.commands;
			commands.register(Command("songs.clear", title, needsConfirmation = true, destructive = true), (_args) => JSONValue.Null);
			UI.window("Songs", f64(width), 700).body(UI.label("Songs")).mount(session.host);
			session.sync();
			commands.press("songs.clear");
			session.sync();
			Handle<View> no = session.host.focusedHandle;
			Handle<View> yes = session.tree.nextSiblingOf(no);
			Rect first = session.host.layout.frame.rectOf(session.tree, no) || Rect();
			Rect then = session.host.layout.frame.rectOf(session.tree, yes) || Rect();
			f64 wanted = desktopControlSize(session.tree, yes, (text, font) => drawnTextExtent(text, font.size)).width;
			string way = first.y == then.y ? "beside" : then.bottom <= first.y ? "above" : "below";
			Console.print(f"{title}, {width}: {way} {session.tree.titleOf(no)}, {i64(then.width)} and {i64(first.width)} wide, whole {then.width >= wanted}");
		} finally { session.close(); }
	}
}
"""


class Dialogs(test_stdlib_ui.UiProgram):
    def test_the_answers_of_a_question_are_never_cut_off(self):
        """They stand beside each other while both titles have room, and else above each other, with the one that runs the command on top."""
        self.assertEqual(self._run_ui_prog(ANSWERS), [
            "Clear All Songs, 800: beside Cancel, 174 and 174 wide, whole true", "Clear All Songs, 375: beside Cancel, 159 and 160 wide, whole true",
            "Clear, 375: beside Cancel, 159 and 160 wide, whole true", "Clear, 200: above Cancel, 152 and 152 wide, whole true",
            "Remove All Rows From the List, 800: above Cancel, 356 and 356 wide, whole true",
            "Remove All Rows From the List, 375: above Cancel, 327 and 327 wide, whole true"])

    def test_a_dialog_dims_the_whole_window_and_keeps_off_its_edges(self):
        """The layer behind it goes under the tool bar and over the safe area. The dialog is as wide as it wants, if there is room for it."""
        self.assertEqual(self._run_ui_prog(PLACES), [
            "800, the app's dialog: dims 0 0 800 700, 100 from the edge, 600 wide, in the middle true, off the bars true",
            "closed: list 0 122 800 100", "800, a question: dims 0 0 800 700, 210 from the edge, 380 wide, in the middle true, off the bars true",
            "375, the app's dialog: dims 0 0 375 700, 12 from the edge, 351 wide, in the middle true, off the bars true",
            "closed: list 0 122 375 100", "375, a question: dims 0 0 375 700, 12 from the edge, 351 wide, in the middle true, off the bars true"])

    def test_a_dialog_keeps_the_keyboard_and_gives_the_focus_back(self):
        self.assertEqual(self._run_ui_prog(DIALOGS), [
            "Primary+S: title", "before: focus title, saved 1, exported 0, exporting false, name song",
            "the dialog opens: focus name, saved 1, exported 0, exporting true, name song",
            "Tab: write name write", "Shift+Tab: name write", "Primary+S: write", "Primary+Z: write",
            "no command runs: focus write, saved 1, exported 0, exporting true, name song", "Return: write",
            "its own button does: focus write, saved 1, exported 1, exporting true, name song",
            "behind it: focus false, click false, press false",
            "a popover in it: focus write, saved 1, exported 1, exporting true, name song", "Escape: write",
            "the popover closes alone: focus write, saved 1, exported 1, exporting true, name song",
            "a second dialog: focus second, saved 1, exported 1, exporting true, name song", "Tab: second second",
            "Escape: write", "a question: focus Clear, saved 1, exported 1, exporting true, name song", "Tab: Cancel Clear",
            "Escape: write", "typed: focus name, saved 1, exported 1, exporting true, name waltz", "Escape: title",
            "Escape takes the text back and closes: focus title, saved 1, exported 1, exporting false, name song",
            "Primary+Z: title", "the keys work again: focus title, saved 0, exported 1, exporting false, name song",
            "the lower one closes first: focus second, saved 0, exported 1, exporting false, name song",
            "then the upper one: focus title, saved 0, exported 1, exporting false, name song",
            "what had the focus is gone: focus none, saved 0, exported 1, exporting false, name song"])

    def test_the_menu_bar_waits_for_a_dialog(self):
        self.assertEqual(self._run_ui_prog(MENU_BAR), ["true false 1", "false true 2"])


if __name__ == "__main__":
    unittest.main()
