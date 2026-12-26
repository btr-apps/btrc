"""Text of any bytes on its way to macOS and back: a NUL inside it, and parts that are no UTF-8.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_apple_text.py
"""

from __future__ import annotations

import unittest

from native_macos import live_macos, live_session
from test_testing_tools import UI, Programs

# Half of a character, as a slice through text can leave it, and how it is shown.
BROKEN = """string half() { return "é".slice(0, 1) + "b"; }
string shown(string? text) { return text == null ? "none" : text.replace("\\0", "<0>"); }
"""


class AppleText(Programs):
    @live_macos
    def test_a_string_of_foundation_holds_any_text(self):
        self.assertEqual(self.lines("""import Library.Interop.Apple.CoreFoundation;
import Library.Interop.Apple.Foundation;
import Library.Interop.Apple.{PowerAssertion, RawCore};
""" + BROKEN + """
void main() {
	for text in ["plain", "", "a\\0b", half(), "日本 🎧"] {
		var made = createNSString(text);
		Console.print(f"{shown(nsStringToUTF8(made))} {NSString_length(made)} {CFStringGetLength(createCFString(text))}");
	}
	PowerAssertion awake = PowerAssertion.preventDisplaySleep("a\\0b");
	awake.close();
}
""", ("Library.Core", "Library.Interop.Apple")), ["plain 5 5", " 0 0", "a<0>b 3 3", "\ufffdb 2 2", "日本 🎧 5 5"])

    @live_macos
    def test_a_control_shows_any_text(self):
        self.assertEqual(self.lines("""import Library.Core.Collections.Handle;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.View.View;
""" + BROKEN + """
void main() {
	AppKitWindow win = AppKitWindow.create("a\\0b", ThemeMode.Dark);
	try {
		win.setContentSize(320.0, 200.0);
		AppKitBackend be = AppKitBackend(ThemeMode.Dark);
		try {
			be.attachWindow(win);
			UISession session = UISession.withBackend(be, 320.0, 200.0, 120.0, be, ThemeMode.Dark, 2.0, 128, true);
			try {
				be.attachSession(session);
				Handle<View> root = session.host.createNode(ControlKind.Window, "window");
				Handle<View> label = session.host.createNode(ControlKind.Label, "label");
				Handle<View> button = session.host.createNode(ControlKind.Button, "button");
				Handle<View> field = session.host.createNode(ControlKind.TextField, "field");
				Handle<View> picker = session.host.createNode(ControlKind.Picker, "picker");
				for node in [label, button, field, picker] { session.host.appendChild(root, node); }
				session.host.onTextChanged(field, (Handle<View> _node, string text) => { Console.print(f"the field has {shown(text)}"); });
				for text in ["a\\0b", half(), "日本 🎧"] {
					session.tree.setTitle(root, text);
					session.tree.setText(label, text);
					session.tree.setTitle(button, text);
					session.tree.setText(field, text + "!");
					session.tree.setPlaceholder(field, text);
					session.tree.setOptions(picker, [text]);
					session.sync();
					Console.print(f"it shows {shown(be.shown.textOf(field) || "")}");
					be.typeText(field, text);
				}
			} finally { session.close(); }
		} finally { be.close(); }
	} finally { win.close(); }
}
""", UI), ["it shows a<0>b!", "the field has a<0>b", "it shows \ufffdb!", "the field has \ufffdb", "it shows 日本 🎧!", "the field has 日本 🎧"])

    @live_session
    def test_the_clipboard_and_a_menu_hold_any_text(self):
        self.assertEqual(self.lines("""import Library.Commands.Commands;
import Library.Core.Concurrency.MainQueue;
import Library.UI.Services.Clipboard;
import Library.UI.Services.Menu;
""" + BROKEN + """
/// Waits for the answer, which iOS gives in the background.
string? readFrom(string board) {
	string? copied = null;
	bool isRead = false;
	Clipboard.readTextNamed(board, (found) => { copied = found; isRead = true; });
	while (!isRead) { MainThread.waitForValues(1000000000); }
	return copied;
}

void main() {
	string board = "com.btrc.ui.test.text";
	for text in ["a\\0b", half(), "日本 🎧"] {
		Clipboard.writeTextNamed(board, text);
		string? copied = readFrom(board);
		Commands commands = Commands();
		Menu menu = Menu(text, [commands.action("one", text, () => {})], commands);
		try {
			Console.print(f"{shown(copied)}, {shown(menu.title)}");
		} finally { menu.close(); }
	}
	Clipboard.clearNamed(board);
	Console.print(shown(readFrom(board)));
}
""", UI), ["a<0>b, a<0>b", "\ufffdb, \ufffdb", "日本 🎧, 日本 🎧", "none"])


if __name__ == "__main__":
    unittest.main()
