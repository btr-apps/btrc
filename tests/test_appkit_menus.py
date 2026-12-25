"""What AppKit does with a menu of commands. The program asks the `NSMenu` itself, through a binding of its own, and shows nothing."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from native_macos import live_session
from test_stdlib_ui_native import UI_DEPS, manifest

BINDING = """[[native.bindings]]
module = "SystemMenu.Menus"
conventions = "apple"
sdk-header = [
	"AppKit/NSApplication.h", "AppKit/NSMenu.h", "AppKit/NSMenuItem.h", "AppKit/NSEvent.h", "Foundation/NSString.h",
	"Foundation/NSValue.h", "CoreGraphics/CGGeometry.h",
]
symbols = [
	"NSApplication.sharedApplication", "NSApplication.mainMenu", "NSMenu.update", "NSMenu.itemAtIndex:", "NSMenu.numberOfItems",
	"NSMenu.performKeyEquivalent:", "NSMenu.delegate", "NSMenuDelegate.menuNeedsUpdate:", "NSMenuItem.submenu",
	"NSMenuItem.isEnabled", "NSMenuItem.state", "NSNumber.numberWithInteger:", "NSNumber.stringValue",
	"NSEvent.keyEventWithType:location:modifierFlags:timestamp:windowNumber:context:characters:charactersIgnoringModifiers:isARepeat:keyCode:",
]

[native.bindings.resources]
NSApplication = { types = ["NSApplication"] }
NSMenu = { types = ["NSMenu"] }
NSMenuItem = { types = ["NSMenuItem"] }
NSEvent = { types = ["NSEvent"] }
NSMenuDelegate = { types = ["NSMenuDelegate"] }
NSString = { types = ["NSString"] }
NSNumber = { types = ["NSNumber"] }

[native.bindings.overrides]
"NSMenu.delegate" = { result = "nullable_handle:NSMenuDelegate" }

[[native.bindings.records]]
name = "CgPoint"
c-type = "CGPoint"
by-value = true
fields = [
	{ name = "x", btrc = "x", type = "f64", c-type = "CGFloat" },
	{ name = "y", btrc = "y", type = "f64", c-type = "CGFloat" },
]
"""

PROGRAM = """import Library.Commands.Commands;
import Library.UI.Services.Menu;
import SystemMenu.Menus;

/// What the system's menu shows of the first menu's items: e for enabled, + for a mark.
string shownBy(NSMenu menu) {
	string all = f"{NSMenu_numberOfItems(menu)}:";
	for (i64 at = 0; at < NSMenu_numberOfItems(menu); at += 1) {
		NSMenuItem? item = NSMenu_itemAtIndex(menu, at);
		if (item != null) { all += (NSMenuItem_isEnabled(item) ? "e" : "x") + (NSMenuItem_state(item) == 1 ? "+" : "-"); }
	}
	return all;
}

void main() {
	Commands commands = Commands();
	bool hasPhoto = false;
	i64 ran = 0;
	commands.action("photo.trash", "Move to Trash", () => { ran += 1; hasPhoto = false; }, "Primary+7", "Photo",
		isEnabled = () => hasPhoto);
	commands.flag("view.grid", "Show Grid", menu = "Photo");
	MenuBar bar = MenuBar(commands);
	try {
		bar.install();
		NSApplication? app = NSApplication_sharedApplication();
		NSMenu? shown = app != null ? NSApplication_mainMenu(app) : null;
		NSMenuItem? first = shown != null ? NSMenu_itemAtIndex(shown, 0) : null;
		NSMenu? photo = first != null ? NSMenuItem_submenu(first) : null;
		if (shown == null || photo == null) { Console.print("no menu"); return; }
		NSNumber? seven = NSNumber_numberWithInteger(7);
		NSString? text = seven != null ? NSNumber_stringValue(seven) : null;
		NSEvent? key = text == null ? null : NSEvent_keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode(
			10, CgPoint(0.0, 0.0), 1 << 20, 0.0, 0, null, text, text, false, 26);
		if (key == null) { Console.print("no key"); return; }
		bool early = NSMenu_performKeyEquivalent(shown, key);
		Console.print(f"{early}, ran {ran}");
		hasPhoto = true;
		commands.press("view.grid");
		bool taken = NSMenu_performKeyEquivalent(shown, key);
		Console.print(f"{taken}, ran {ran}");
		bool again = NSMenu_performKeyEquivalent(shown, key);
		Console.print(f"{again}, ran {ran}");
		NSMenu_update(photo);
		string without = shownBy(photo);
		hasPhoto = true;
		NSMenu_update(photo);
		Console.print(f"{without}, {shownBy(photo)}");
		commands.action("help.about", "About", () => {}, "", "Help");
		NSMenuDelegate? bars = NSMenu_delegate(shown);
		if (bars != null) { NSMenuDelegate_menuNeedsUpdate(bars, shown); }
		Console.print(f"{NSMenu_numberOfItems(shown)} menus");
	} finally { bar.close(); }
}
"""


class AppKitMenus(unittest.TestCase):
    @live_session
    def test_a_menu_that_never_opened_knows_what_its_commands_can_do(self):
        """A key runs its command as soon as that can run, and not when it can't. The items show which can and which are on."""
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "SystemMenu"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("SystemMenu", *UI_DEPS) + "\n" + BINDING)
            (program / "Main.btrc").write_text(PROGRAM)
            result = build(program, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        # AppKit takes a key that one of its items has, whether or not the command can run.
        self.assertEqual((done.stdout.splitlines(), done.returncode),
                         (["true, ran 0", "true, ran 1", "true, ran 1", "2:x-e+, 2:e-e+", "2 menus"], 0), done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
