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
	"AppKit/NSApplication.h", "AppKit/NSWindow.h", "AppKit/NSView.h", "AppKit/NSMenu.h", "AppKit/NSMenuItem.h", "AppKit/NSEvent.h",
	"Foundation/NSArray.h", "Foundation/NSString.h", "Foundation/NSValue.h", "CoreGraphics/CGGeometry.h",
]
symbols = [
	"NSApplication.sharedApplication", "NSApplication.mainMenu", "NSMenu.update", "NSMenu.itemAtIndex:", "NSMenu.numberOfItems",
	"NSMenu.performKeyEquivalent:", "NSMenu.delegate", "NSMenuDelegate.menuNeedsUpdate:", "NSMenuItem.submenu",
	"NSMenuItem.isEnabled", "NSMenuItem.state", "NSNumber.numberWithInteger:", "NSNumber.stringValue",
	"NSApplication.windows", "NSWindow.contentView", "NSView.subviews", "NSView.menuForEvent:", "NSArray.count", "NSArray.objectAtIndex:",
	"NSEvent.mouseEventWithType:location:modifierFlags:timestamp:windowNumber:context:eventNumber:clickCount:pressure:",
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
NSView = { types = ["NSView", "NSWindow"] }
NSArray = { types = ["NSArray"] }

[native.bindings.overrides]
"NSMenu.delegate" = { result = "nullable_handle:NSMenuDelegate" }
"NSArray.objectAtIndex:" = { result = "nullable_handle:NSView" }

[[native.bindings.records]]
name = "CgPoint"
c-type = "CGPoint"
by-value = true
fields = [
	{ name = "x", btrc = "x", type = "f64", c-type = "CGFloat" },
	{ name = "y", btrc = "y", type = "f64", c-type = "CGFloat" },
]
"""

SHOWN = """
/// What the system's menu shows of the first menu's items: e for enabled, + for a mark.
string shownBy(NSMenu menu) {
	string all = f"{NSMenu_numberOfItems(menu)}:";
	for (i64 at = 0; at < NSMenu_numberOfItems(menu); at += 1) {
		NSMenuItem? item = NSMenu_itemAtIndex(menu, at);
		if (item != null) { all += (NSMenuItem_isEnabled(item) ? "e" : "x") + (NSMenuItem_state(item) == 1 ? "+" : "-"); }
	}
	return all;
}
"""

BAR = """import Library.Commands.Commands;
import Library.UI.Services.Menu;
import SystemMenu.Menus;
""" + SHOWN + """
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

VIEW = """import Library.Commands.Command;
import Library.Core.Collections.Handle;
import Library.UI.Backends.AppKitBackend;
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.View;
import SystemMenu.Menus;
""" + SHOWN + """
/// The menu that AppKit opens for a right click on `view`, or on the first view in it that has one.
NSMenu? menuIn(NSView view, NSEvent click) {
	NSMenu? own = NSView_menuForEvent(view, click);
	if (own != null) { return own; }
	NSArray? views = NSView_subviews(view);
	for (u64 at = 0; views != null && at < NSArray_count(views); at += 1) {
		NSView? inner = NSArray_objectAtIndex(views, at);
		NSMenu? found = inner != null ? menuIn(inner, click) : null;
		if (found != null) { return found; }
	}
	return null;
}

/// What a right click shows, or "none".
string opened() {
	NSEvent? click = NSEvent_mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure(
		3, CgPoint(1.0, 1.0), 0, 0.0, 0, null, 0, 1, 1.0);
	NSApplication? app = NSApplication_sharedApplication();
	NSArray? windows = app != null ? NSApplication_windows(app) : null;
	if (click == null || windows == null) { return "no window"; }
	for (u64 at = 0; at < NSArray_count(windows); at += 1) {
		NSView? window = NSArray_objectAtIndex(windows, at);
		NSView? content = window != null ? NSWindow_contentView(window) : null;
		NSMenu? menu = content != null ? menuIn(content, click) : null;
		if (menu != null) {
			NSMenuDelegate? asks = NSMenu_delegate(menu);
			if (asks != null) { NSMenuDelegate_menuNeedsUpdate(asks, menu); }
			NSMenu_update(menu);
			return shownBy(menu);
		}
	}
	return "none";
}

void use(AppKitBackend backend) {
	UiSession session = UiSession.withBackend(backend, 200.0, 160.0, 120.0, backend);
	try {
		backend.attachHost(session.host);
		string selected = "first";
		Command open = session.commands.action("row.open", "Open", () => {});
		Command trash = session.commands.action("row.trash", "Move to Trash", () => {}, isEnabled = () => selected == "second");
		Handle<View> root = session.host.createNode(ControlKind.Window, "root");
		Handle<View> row = session.host.createNode(ControlKind.Grid, "second");
		session.host.appendChild(root, row);
		session.sync();
		Console.print(opened());
		session.host.setMenu(row, () => { selected = "second"; return [open, trash]; });
		Console.print(f"{selected}, {opened()}, {selected}");
		session.host.setMenu(row, () => [trash]);
		Console.print(opened());
		session.host.setMenu(row, () => { if (selected != "") { throw StateError("no list"); } return [open]; });
		Console.print(opened());
		session.host.setMenu(row, null);
		Console.print(opened());
		session.host.setMenu(row, () => [open]);
		string before = opened();
		session.host.destroySubtree(row);
		Console.print(f"{before}, {opened()}");
	} finally { session.close(); }
}

void main() {
	AppKitWindow window = AppKitWindow.create("Hidden", ThemeMode.Dark);
	try {
		AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
		try { backend.attachWindow(window); use(backend); } finally { backend.close(); }
	} finally { window.close(); }
}
"""


class AppKitMenus(unittest.TestCase):
    def lines(self, text: str) -> list[str]:
        """Builds and runs a program that has the binding."""
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "SystemMenu"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("SystemMenu", *UI_DEPS) + "\n" + BINDING)
            (program / "Main.btrc").write_text(text)
            result = build(program, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.splitlines()

    @live_session
    def test_a_menu_that_never_opened_knows_what_its_commands_can_do(self):
        """A key runs its command as soon as that can run, and not when it can't. The items show which can and which are on."""
        # AppKit takes a key that one of its items has, whether or not the command can run.
        self.assertEqual(self.lines(BAR), ["true, ran 0", "true, ran 1", "true, ran 1", "2:x-e+, 2:e-e+", "2 menus"])

    @live_session
    def test_the_menu_of_a_view(self):
        """`shown` runs right before the menu opens and before the items are asked, so it can select the row first. After an
        error in it, the menu has no items. The menu goes with the node."""
        self.assertEqual(self.lines(VIEW), ["none", "first, 2:e-e-, second", "1:e-", "0:", "none", "1:e-, none"])


if __name__ == "__main__":
    unittest.main()
