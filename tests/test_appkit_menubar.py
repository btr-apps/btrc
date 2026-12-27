"""The menu bar of an app on a Mac: the menus that every app has, what Quit does, and whose step Undo takes back. The program asks AppKit's
own menu and gives itself keys, and shows nothing."""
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
module = "Bar.System"
conventions = "apple"
sdk-header = [
	"stdlib.h", "AppKit/NSApplication.h", "AppKit/NSWindow.h", "AppKit/NSView.h", "AppKit/NSControl.h", "AppKit/NSTextField.h", "AppKit/NSMenu.h", "AppKit/NSMenuItem.h",
	"AppKit/NSEvent.h", "Foundation/NSArray.h", "Foundation/NSString.h", "Foundation/NSData.h", "Foundation/NSAppleEventDescriptor.h",
	"CoreGraphics/CGGeometry.h",
]
symbols = [
	"exit", "NSApplication.sharedApplication", "NSApplication.mainMenu", "NSApplication.windows", "NSApplication.postEvent:atStart:", "NSApplication.windowsMenu",
	"NSApplication.servicesMenu", "NSApplication.delegate", "NSApplicationDelegate.applicationShouldTerminate:", "NSAppleEventDescriptor.currentProcessDescriptor",
	"NSAppleEventDescriptor.appleEventWithEventClass:eventID:targetDescriptor:returnID:transactionID:", "NSAppleEventDescriptor.descriptorWithEnumCode:",
	"NSAppleEventDescriptor.setAttributeDescriptor:forKeyword:", "NSAppleEventDescriptor.sendEventWithOptions:timeout:error:",
	"NSMenu.numberOfItems", "NSMenu.itemAtIndex:", "NSMenu.title", "NSMenu.update", "NSMenu.delegate", "NSMenuDelegate.menuNeedsUpdate:",
	"NSMenuItem.title", "NSMenuItem.keyEquivalent", "NSMenuItem.keyEquivalentModifierMask", "NSMenuItem.submenu", "NSMenuItem.isEnabled",
	"NSWindow.windowNumber", "NSWindow.contentView", "NSWindow.attachedSheet", "NSView.subviews", "NSView.className", "NSControl.stringValue",
	"NSArray.count", "NSArray.objectAtIndex:",
	"NSString.dataUsingEncoding:allowLossyConversion:", "NSData.length", "NSData.getBytes:length:", "NSString.stringWithCharacters:length:",
	"NSEvent.keyEventWithType:location:modifierFlags:timestamp:windowNumber:context:characters:charactersIgnoringModifiers:isARepeat:keyCode:",
]

[native.bindings.resources]
NSApplication = { types = ["NSApplication"] }
NSApplicationDelegate = { types = ["NSApplicationDelegate"] }
NSMenu = { types = ["NSMenu"] }
NSMenuItem = { types = ["NSMenuItem"] }
NSMenuDelegate = { types = ["NSMenuDelegate"] }
NSEvent = { types = ["NSEvent"] }
NSString = { types = ["NSString"] }
NSData = { types = ["NSData"] }
NSView = { types = ["NSView", "NSWindow", "NSControl", "NSTextField"] }
NSArray = { types = ["NSArray"] }
NSAppleEventDescriptor = { types = ["NSAppleEventDescriptor"] }

[native.bindings.overrides]
"NSArray.objectAtIndex:" = { result = "nullable_handle:NSView" }
"NSMenu.delegate" = { result = "nullable_handle:NSMenuDelegate" }
"NSApplication.delegate" = { result = "nullable_handle:NSApplicationDelegate" }
"""

ASKING = """//! Asks AppKit's own objects, and gives the program keys.

import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Text.UTF8;
import Library.Core.Time.Clock;
import Bar.System;

string textOf(NSString? from) {
	NSData? data = from != null ? NSString_dataUsingEncoding_allowLossyConversion(from, 4, true) : null;
	if (data == null || NSData_length(data) == 0) { return ""; }
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(i64(NSData_length(data)));
	NSData_getBytes_length(data, bytes);
	return string.fromBytes(bytes);
}

NSApplication application() {
	NSApplication? app = NSApplication_sharedApplication();
	if (app == null) { throw StateError("no application"); }
	return app;
}

NSView? window() {
	NSArray? windows = NSApplication_windows(application());
	return windows != null && NSArray_count(windows) > 0 ? NSArray_objectAtIndex(windows, 0) : null;
}

/// Lets a menu ask for its rows, as before it opens.
void refresh(NSMenu menu) {
	NSMenuDelegate? rows = NSMenu_delegate(menu);
	if (rows != null) { NSMenuDelegate_menuNeedsUpdate(rows, menu); }
	NSMenu_update(menu);
}

/// The rows of `menu` with their keys, a line for each menu in it. "-" is a line, and "x" stands before a row that can't be chosen.
void show(NSMenu menu, string name) {
	Vector<string> rows = [];
	Vector<NSMenu> inside = [];
	for (i64 at = 0; at < NSMenu_numberOfItems(menu); at += 1) {
		NSMenuItem? item = NSMenu_itemAtIndex(menu, at);
		if (item == null) { continue; }
		string title = textOf(NSMenuItem_title(item));
		string key = textOf(NSMenuItem_keyEquivalent(item));
		u64 held = NSMenuItem_keyEquivalentModifierMask(item);
		NSMenu? submenu = NSMenuItem_submenu(item);
		if (submenu != null) { inside.push(submenu); }
		string keys = key.isEmpty ? "" : f" ({(held & 0x20000) != 0 ? "Shift+" : ""}{(held & 0x80000) != 0 ? "Alt+" : ""}Cmd+{key.toUpperASCII()})";
		rows.push(title.isEmpty ? "-" : f"{submenu != null || NSMenuItem_isEnabled(item) ? "" : "x "}{title}{keys}");
	}
	Console.print(f"{name}: {string.join(rows, ", ")}");
	for submenu in inside {
		string title = textOf(NSMenu_title(submenu));
		if (title != "Services") { refresh(submenu); show(submenu, title); }
	}
}

void showBar() {
	NSMenu? bar = NSApplication_mainMenu(application());
	if (bar == null) { Console.print("no menu bar"); return; }
	refresh(bar);
	show(bar, "bar");
}

/// Gives the program a key, as the keyboard does.
void press(string key, u16 code, u64 held = 0) {
	NSView? to = window();
	NSString text = NSString_stringWithCharacters_length(UTF8.encodeUTF16Units(key));
	NSEvent? event = to == null ? null : NSEvent_keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode(
		10, CGPoint(0.0, 0.0), held, f64(Clock.monotonicNanos()) / 1.0e9, NSWindow_windowNumber(to), null, text, text, false, code);
	if (event != null) { NSApplication_postEvent_atStart(application(), event, false); }
}

/// Asks the delegate of the app whether it may end, and returns its answer: 0 for no, 1 for yes and 2 for later.
u64 askDelegate() {
	NSApplicationDelegate? asked = NSApplication_delegate(application());
	if (asked == null) { throw StateError("no delegate"); }
	return NSApplicationDelegate_applicationShouldTerminate(asked, application());
}

/// Sends the program itself the event with which the system asks an app to end since the person logs out.
void endSession() {
	NSAppleEventDescriptor? me = NSAppleEventDescriptor_currentProcessDescriptor();
	NSAppleEventDescriptor? event = NSAppleEventDescriptor_appleEventWithEventClass_eventID_targetDescriptor_returnID_transactionID(0x61657674, 0x71756974, me, -1, 0);
	NSAppleEventDescriptor? why = NSAppleEventDescriptor_descriptorWithEnumCode(0x726c676f);
	if (event == null || why == null) { throw StateError("no event"); }
	NSAppleEventDescriptor_setAttributeDescriptor_forKeyword(event, why, 0x7768793f);
	NSAppleEventDescriptor_sendEventWithOptions_timeout_error(event, 1, 1.0);
}

/// Ends the program, which should have ended by itself before.
void giveUp() {
	Console.print("still there");
	exit(1);
}

/// Runs a step each half second. AppKit's own loop has handled what the step before has posted by then.
MainQueue<i64> stepsOf(Vector<@ui Function<void()>> steps) {
	MainQueue<i64> values = MainQueue<i64>((step) => { steps[step](); });
	MainSender<i64> sender = values.sender;
	i64 count = steps.length;
	VoidTask sending = spawn(() => {
		for (i64 i = 0; i < count; i += 1) {
			Clock.sleepNanos(500000000);
			sender.send(i);
		}
	});
	sending.detach();
	return values;
}
"""

# "menus" shows the menu bar and presses Cmd+Q, and "own" does it with a command of the app for Copy. "quit" asks the app's delegate itself, as
# the menu does, while a question is open. "logout" and "closed" send the program itself the event with which the system asks an app at the end of
# a person's session, and no other program hears of it. "undo" types into a field.
PROGRAM = """import Library.Commands.Field;
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.MainQueue;
import Library.Core.Time.Clock;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.Question;
import Library.UI.Services.Menu;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View, Window};
import Bar.Asking;

void run(string mode) {
	MainQueue<i64>? steps = null;
	UI.run((commands) => {
		commands.action("song.open", "Open", () => {}, "Primary+O", "File");
		commands.action("song.play", "Play", () => {}, "", "Song");
		commands.action("window.mixer", "Mixer", () => {}, "Primary+M", "Window");
		commands.action("help.keys", "Keys", () => {}, "", "Help");
		if (mode == "own") { commands.action("edit.copy", "Copy Song", () => {}, "Primary+C", "Edit"); }
		Window window = UI.window("Songs", 300, 200).body(UI.label("Songs"));
		@ui Function<Question(string)> about = (title) => Question(title, "", [Answer("Cancel", AnswerRole.Cancel), Answer("Save")], (_place) => {});
		Question first = about("Save the first song?");
		Question second = about("Save the second song?");
		@ui Function<void()> askToQuit = mode == "quit" ? () => { Console.print(f"answers {askDelegate()}"); } : () => { endSession(); };
		if (mode == "menus" || mode == "own") {
			steps = stepsOf([() => { showBar(); }, () => { press("q", 12, 0x100000); }, () => { giveUp(); }]);
			return [window];
		}
		steps = stepsOf([
			() => { window.ask(first); },
			askToQuit,
			() => { Console.print(f"asks {first.isOpen}"); first.answer(0); },
			() => { Console.print("goes on after Cancel"); window.ask(second); },
			askToQuit,
			() => {
				Console.print(f"asks {second.isOpen}");
				if (mode == "closed") { window.close(); } else { second.answer(1); }
			},
			() => { giveUp(); },
		]);
		return [window];
	}, () => { Console.print("ends"); });
	Console.print("after it");
}

void type(AppKitWindow window, AppKitBackend backend, UISession session) {
	var name = session.commands.text("song.name", "Name", "Blue");
	UI.window("Song", 300, 200).body(UI.column([UI.textField(name).id("name")])).mount(session.host);
	session.sync();
	window.show();
	MenuBar bar = MenuBar(session.commands);
	try { bar.install(); typeInto(name, backend, session); } finally { bar.close(); }
}

void typeInto(Text name, AppKitBackend backend, UISession session) {
	Handle<View> field = session.tree.findByTag("name");
	Function<void(string)> tell = (what) => {
		i64 end = Clock.monotonicNanos() + 400000000;
		while (Clock.monotonicNanos() < end) { backend.pumpEvents(); Clock.sleepNanos(4000000); }
		session.sync();
		Console.print(f"{what}: {session.tree.textOf(field)}, steps {session.commands.undoCount}");
	};
	name.set("Green");
	session.host.setFocus(field);
	tell("a step of the app");
	press("s", 1);
	press("o", 31);
	tell("typed");
	press("z", 6, 0x100000);
	tell("undone");
	press("z", 6, 0x120000);
	tell("again");
	press("\\u{0d}", 36);
	tell("Return");
	press("z", 6, 0x100000);
	tell("the finished edit undone");
	press("z", 6, 0x100000);
	tell("the step before it");
}

void undo() {
	AppKitWindow window = AppKitWindow.create("Song", ThemeMode.Light);
	try {
		window.setContentSize(300.0, 200.0);
		AppKitBackend backend = AppKitBackend(ThemeMode.Light);
		try {
			backend.attachWindow(window);
			UISession session = UISession.withBackend(backend, 300.0, 200.0, 60.0, backend, ThemeMode.Light, 2.0, 128, true);
			try {
				backend.attachSession(session);
				type(window, backend, session);
			} finally { session.close(); }
		} finally { backend.close(); }
	} finally { window.close(); }
}

void main(Vector<string> words) {
	if (words[1] == "undo") { undo(); } else { run(words[1]); }
}
"""


class AppKitMenuBar(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.program = None

    def lines(self, mode: str) -> list[str]:
        """Runs a program that can ask AppKit. All tests use the same one."""
        if self.program is None:
            program = Path(self.folder.name) / "Bar"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Bar", *UI_DEPS) + "\n" + BINDING)
            (program / "Asking.btrc").write_text(ASKING)
            (program / "Main.btrc").write_text(PROGRAM)
            result = build(program, Path(self.folder.name) / "store", jobs=4)
            self.assertEqual(result.diagnostics, [])
            type(self).program = result.executable
        done = subprocess.run([self.program, mode], capture_output=True, text=True, timeout=60, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.splitlines()

    @live_session
    def test_an_app_has_the_menus_that_every_app_has(self):
        """It names none of them. The first one stands under the app's name, and Cmd+Q ends the app as closing its last window does. What the app
        has in Window stands before the rows of macOS, so Cmd+M is the app's here."""
        lines = [line for line in self.lines("menus") if not line.startswith(("Services: ", ": "))]
        shown = [line.replace("x ", "").replace(", Close All (Alt+Cmd+W)", "").partition(", -, AutoFill")[0] for line in lines]
        self.assertEqual(shown, [
            "bar: Bar, File, Edit, Song, Window, Help",
            "Bar: About Bar, -, Services, -, Hide Bar (Cmd+H), Hide Others (Alt+Cmd+H), Show All, -, Quit Bar (Cmd+Q)",
            "File: Open (Cmd+O), -, Close (Cmd+W)",
            "Edit: Undo (Cmd+Z), Redo (Shift+Cmd+Z), -, Cut (Cmd+X), Copy (Cmd+C), Paste (Cmd+V), Select All (Cmd+A)",
            "Song: Play",
            "Window: Mixer (Cmd+M), -, Minimize, Zoom, -, Bring All to Front, -, Songs",
            "Help: Keys",
            "ends", "after it",
        ])

    @live_session
    def test_a_command_of_the_app_stands_in_place_of_the_row_of_the_system(self):
        [edit] = [line for line in self.lines("own") if line.startswith("Edit: ")]
        self.assertEqual(edit.replace("x ", "").partition(", -, AutoFill")[0], "Edit: Undo (Cmd+Z), Redo (Shift+Cmd+Z), -, Copy Song (Cmd+C), -, "
                                                 "Cut (Cmd+X), Paste (Cmd+V), Select All (Cmd+A)")

    @live_session
    def test_quit_waits_for_an_open_question(self):
        """It goes on by itself after the answer, unless that is Cancel."""
        self.assertEqual(self.lines("quit"), ["answers 0", "asks true", "goes on after Cancel", "answers 0", "asks true", "ends", "after it"])

    @live_session
    def test_an_app_ends_properly_when_the_person_logs_out(self):
        """The system waits for the answer to an open question, and AppKit runs a loop of its own meanwhile, in which the steps of this program go
        on. It ends the program itself, so nothing after UI.run runs. The window with the question can also go away without an answer."""
        for way in ("logout", "closed"):
            with self.subTest(way):
                self.assertEqual(self.lines(way), ["asks true", "goes on after Cancel", "asks true", "ends"])

    @live_session
    def test_undo_takes_back_what_was_typed_before_the_steps_of_the_app(self):
        self.assertEqual(self.lines("undo"), [
            "a step of the app: Green, steps 1", "typed: so, steps 1", "undone: Green, steps 1", "again: so, steps 1", "Return: so, steps 2",
            "the finished edit undone: Green, steps 1", "the step before it: Blue, steps 0"])


if __name__ == "__main__":
    unittest.main()
