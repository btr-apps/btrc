"""The question of a window on macOS: a sheet with AppKit's own alert, which a person, a key or a driver answers."""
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
module = "Asks.Sheets"
conventions = "apple"
sdk-header = [
	"AppKit/NSApplication.h", "AppKit/NSWindow.h", "AppKit/NSView.h", "AppKit/NSControl.h", "AppKit/NSButton.h", "AppKit/NSTextField.h", "AppKit/NSEvent.h",
	"Foundation/NSArray.h", "Foundation/NSString.h", "Foundation/NSData.h", "CoreGraphics/CGGeometry.h",
]
symbols = [
	"NSApplication.sharedApplication", "NSApplication.windows", "NSApplication.postEvent:atStart:", "NSWindow.attachedSheet", "NSWindow.becomeKeyWindow", "NSWindow.contentView",
	"NSWindow.windowNumber", "NSView.subviews", "NSView.className", "NSControl.stringValue", "NSControl.performClick:", "NSButton.title", "NSButton.keyEquivalent",
	"NSButton.hasDestructiveAction", "NSArray.count", "NSArray.objectAtIndex:", "NSString.dataUsingEncoding:allowLossyConversion:", "NSData.length", "NSData.getBytes:length:", "NSString.stringWithCharacters:length:",
	"NSEvent.keyEventWithType:location:modifierFlags:timestamp:windowNumber:context:characters:charactersIgnoringModifiers:isARepeat:keyCode:",
]

[native.bindings.resources]
NSApplication = { types = ["NSApplication"] }
NSEvent = { types = ["NSEvent"] }
NSString = { types = ["NSString"] }
NSData = { types = ["NSData"] }
NSView = { types = ["NSView", "NSWindow", "NSControl", "NSButton", "NSTextField"] }
NSArray = { types = ["NSArray"] }

[native.bindings.overrides]
"NSArray.objectAtIndex:" = { result = "nullable_handle:NSView" }
"NSControl.performClick:" = { parameters = { sender = "nullable_handle:NSView" } }
"""

PROGRAM = """import Library.Commands.Command;
import Library.Core.Data.JSON;
import Library.Core.Reactive.State;
import Library.Core.Text.UTF8;
import Library.Core.Time.Clock;
import Library.Image.{Image, PixelFormat, PNGCodec};
import Library.System.{Env, File};
import Library.Testing.UI.QuestionCheck;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};
import Asks.Sheets;

string textOf(NSString? from) {
	NSData? data = from != null ? NSString_dataUsingEncoding_allowLossyConversion(from, 4, true) : null;
	if (data == null || NSData_length(data) == 0) { return ""; }
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(i64(NSData_length(data)));
	NSData_getBytes_length(data, bytes);
	return string.fromBytes(bytes).replace("\\u{1b}", "Escape").replace("\\u{0d}", "Return");
}

/// The sheet of the window of this program, or null.
NSView? sheet() {
	NSApplication? app = NSApplication_sharedApplication();
	NSArray? windows = app != null ? NSApplication_windows(app) : null;
	for (u64 at = 0; windows != null && at < NSArray_count(windows); at += 1) {
		NSView? window = NSArray_objectAtIndex(windows, at);
		NSView? sheet = window != null ? NSWindow_attachedSheet(window) : null;
		if (sheet != null) { return sheet; }
	}
	return null;
}

void collect(NSView? view, string part, Vector<NSView> found) {
	if (view == null) { return; }
	NSString? name = NSView_className(view);
	if (name != null && textOf(name).contains(part)) { found.push(view); }
	NSArray? views = NSView_subviews(view);
	for (u64 at = 0; views != null && at < NSArray_count(views); at += 1) { collect(NSArray_objectAtIndex(views, at), part, found); }
}

Vector<NSView> inSheet(string part) {
	Vector<NSView> found = [];
	NSView? window = sheet();
	if (window != null) { collect(NSWindow_contentView(window), part, found); }
	return found;
}

/// What the sheet says and offers.
string shown() {
	if (sheet() == null) { return "no sheet"; }
	Vector<string> parts = [];
	for label in inSheet("TextField") {
		string text = textOf(NSControl_stringValue(label));
		if (!text.isEmpty && !parts.contains(text)) { parts.push(text); }
	}
	Vector<string> buttons = inSheet("NSAlertButton").map<string>((button) => {
		return f"{textOf(NSButton_title(button))}({textOf(NSButton_keyEquivalent(button))}{NSButton_hasDestructiveAction(button) ? " destroys" : ""})";
	});
	buttons.sort();
	parts.extend(buttons);
	return string.join(parts, " | ");
}

void click(string title) {
	for button in inSheet("NSAlertButton") {
		if (textOf(NSButton_title(button)) == title) { NSControl_performClick(button, null); return; }
	}
	Console.print(f"no button {title}");
}

/// Gives the program itself a key, as AppKit would.
void press(string key, u16 code) {
	NSApplication? app = NSApplication_sharedApplication();
	NSView? window = sheet();
	if (app == null || window == null) { return; }
	NSString text = NSString_stringWithCharacters_length(UTF8.encodeUTF16Units(key));
	NSEvent? event = NSEvent_keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode(
		10, CGPoint(0.0, 0.0), 0, f64(Clock.monotonicNanos()) / 1.0e9, NSWindow_windowNumber(window), null, text, text, false, code);
	if (event != null) { NSApplication_postEvent_atStart(app, event, false); }
}

/// How often the commands have run.
class Ran {
	i64 cleared = 0;
	i64 restarted = 0;
}

/// Lets AppKit work until a sheet has come or gone. A program in the background has no window with the keys, and AppKit takes Return from
/// a sheet without them. So the sheet hears here what it hears when a person uses the app.
void settle(AppKitBackend backend) {
	i64 end = Clock.monotonicNanos() + 900000000;
	while (Clock.monotonicNanos() < end) {
		backend.pumpEvents();
		Clock.sleepNanos(4000000);
	}
	NSView? shown = sheet();
	if (shown != null) { NSWindow_becomeKeyWindow(shown); }
}

/// Tells what the window shows some time after `what` has happened.
void tell(AppKitBackend backend, UISession session, Ran ran, string what) {
	settle(backend);
	session.sync();
	Console.print(f"{what}: {shown()}; asks {session.question != null}, cleared {ran.cleared}, restarted {ran.restarted}, focus {session.host.focusedHandle == session.tree.findByTag("search")}");
}

void use(AppKitWindow window, AppKitBackend backend, UISession session, Ran ran) {
	session.commands.register(Command("songs.clear", "Delete All Songs", "This can't be undone.", destructive = true, needsConfirmation = true), (_args) => {
		ran.cleared += 1;
		return JSONValue.Null;
	});
	session.commands.register(Command("songs.restart", "Restart", needsConfirmation = true), (_args) => {
		ran.restarted += 1;
		throw StateError("the server is gone");
		return JSONValue.Null;
	});
	UI.window("Songs", 480, 320).body(UI.column([UI.label("Songs"), UI.textField(State("jazz")).id("search"), UI.toggle(State(true)).id("all")])).mount(session.host);
	session.sync();
	window.show();
	session.host.setFocus(session.tree.findByTag("search"));
	settle(backend);
	FrameBuffer before = FrameBuffer();
	session.captureFrame(before);
	session.commands.press("songs.clear");
	tell(backend, session, ran, "asked");
	FrameBuffer picture = FrameBuffer();
	session.captureFrame(picture);
	i64 other = 0;
	for (i64 y = 0; y < picture.height; y += 1) {
		for (i64 x = 0; x < picture.width; x += 1) { other += picture.surface.pixelAt(x, y) != before.surface.pixelAt(x, y) ? 1 : 0; }
	}
	Console.print(f"in the picture: {other > picture.width * picture.height / 20}");
	string? path = Env.get("BTRC_QUESTION_PICTURE");
	if (path != null) { File.writeBytes(path, PNGCodec.encode(Image(picture.width, picture.height, PixelFormat.RGBA8, picture.pixels()).forDisplay(2.0))); }
	press("\\u{0d}", 36);
	tell(backend, session, ran, "Return");
	press("\\u{1b}", 53);
	tell(backend, session, ran, "Escape");
	session.commands.press("songs.clear");
	settle(backend);
	click("Delete All Songs");
	tell(backend, session, ran, "a click");
	session.commands.press("songs.clear");
	settle(backend);
	session.dispatchEvent(UISyntheticEvent.Answer(1));
	tell(backend, session, ran, "the driver");
	session.commands.press("songs.clear");
	settle(backend);
	press("\\u{1b}", 53);
	session.dispatchEvent(UISyntheticEvent.Answer(1));
	tell(backend, session, ran, "a key and the driver");
	session.commands.press("songs.clear");
	session.dispatchEvent(UISyntheticEvent.KeyPress("Escape"));
	tell(backend, session, ran, "a key at once");
	session.commands.press("songs.restart");
	tell(backend, session, ran, "another");
	press("\\u{0d}", 36);
	tell(backend, session, ran, "and what failed");
	press("\\u{0d}", 36);
	tell(backend, session, ran, "read");
	QuestionCheck check = QuestionCheck((question) => { session.ask(question); }, (label) => { click(label); });
	while (check.step()) { settle(backend); }
	Console.print(f"each answer: {check.said}");
	session.commands.press("songs.clear");
	settle(backend);
}

void main() {
	Ran ran = Ran();
	AppKitWindow window = AppKitWindow.create("Songs", ThemeMode.Light);
	try {
		window.setContentSize(480.0, 320.0);
		AppKitBackend backend = AppKitBackend(ThemeMode.Light);
		try {
			backend.attachWindow(window);
			UISession session = UISession.withBackend(backend, 480.0, 320.0, 60.0, backend, ThemeMode.Light, 2.0, 128, true);
			try {
				backend.attachSession(session);
				use(window, backend, session, ran);
			} finally { session.close(); }
			settle(backend);
			Console.print(f"closed: {shown()}, cleared {ran.cleared}");
		} finally { backend.close(); }
	} finally { window.close(); }
}
"""


class AppKitQuestions(unittest.TestCase):
    @live_session
    def test_a_question_is_a_sheet_of_its_window(self):
        """Its answers have the keys of macOS: Escape leaves it, and Return never destroys anything."""
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "Asks"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Asks", *UI_DEPS, "Library.Testing.UI") + "\n" + BINDING)
            (program / "Main.btrc").write_text(PROGRAM)
            result = build(program, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        asks = "Delete All Songs? | This can't be undone. | Cancel(Escape) | Delete All Songs( destroys)"
        self.assertEqual(done.stdout.splitlines(), [
            f"asked: {asks}; asks true, cleared 0, restarted 0, focus false",
            "in the picture: true",
            f"Return: {asks}; asks true, cleared 0, restarted 0, focus false",
            "Escape: no sheet; asks false, cleared 0, restarted 0, focus true",
            "a click: no sheet; asks false, cleared 1, restarted 0, focus true",
            "the driver: no sheet; asks false, cleared 2, restarted 0, focus true",
            "a key and the driver: no sheet; asks false, cleared 3, restarted 0, focus true",
            "a key at once: no sheet; asks false, cleared 3, restarted 0, focus true",
            "another: Restart? | Cancel(Escape) | Restart(Return); asks true, cleared 3, restarted 0, focus false",
            "and what failed: Restart didn't work | the server is gone | OK(Return); asks true, cleared 3, restarted 1, focus false",
            "read: no sheet; asks false, cleared 3, restarted 1, focus true",
            "each answer: Don't Save 0, Cancel 1, Save 2",
            "closed: no sheet, cleared 3",
        ])


if __name__ == "__main__":
    unittest.main()
