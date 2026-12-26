"""What a person does in a window of AppKit reaches its session. The program posts events to its own queue, so nothing on the
screen or in another program hears of them."""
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
module = "SystemInput.Events"
conventions = "apple"
sdk-header = [
	"AppKit/NSApplication.h", "AppKit/NSWindow.h", "AppKit/NSEvent.h", "Foundation/NSArray.h", "Foundation/NSString.h",
	"CoreGraphics/CGGeometry.h", "CoreGraphics/CGEvent.h", "CoreGraphics/CGEventTypes.h", "CoreGraphics/CGDirectDisplay.h",
]
symbols = [
	"CGEventCreateMouseEvent", "CGEventCreateScrollWheelEvent2", "CGEventSetLocation", "CGEventSetIntegerValueField", "CGEventSetDoubleValueField",
	"CGMainDisplayID", "CGDisplayBounds", "NSEvent.eventWithCGEvent:", "NSEvent.windowNumber", "NSEvent.type", "NSWindow.frame",
	"NSApplication.sharedApplication", "NSApplication.windows", "NSApplication.postEvent:atStart:", "NSWindow.windowNumber",
	"NSArray.count", "NSArray.objectAtIndex:", "NSString.stringWithCharacters:length:",
	"NSEvent.mouseEventWithType:location:modifierFlags:timestamp:windowNumber:context:eventNumber:clickCount:pressure:",
	"NSEvent.keyEventWithType:location:modifierFlags:timestamp:windowNumber:context:characters:charactersIgnoringModifiers:isARepeat:keyCode:",
]

[native.bindings.resources]
NSApplication = { types = ["NSApplication"] }
NSEvent = { types = ["NSEvent"] }
NSString = { types = ["NSString"] }
NSWindow = { types = ["NSWindow"] }
NSArray = { types = ["NSArray"] }
CGEvent = { types = ["CGEventRef"], retain = "CFRetain", release = "CFRelease" }
CGEventSource = { types = ["CGEventSourceRef"], retain = "CFRetain", release = "CFRelease" }

[native.bindings.overrides]
"NSArray.objectAtIndex:" = { result = "nullable_handle:NSWindow" }
"""

HEAD = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateList};
import Library.Core.Text.UTF8;
import Library.Core.Time.Clock;
import Library.Core.Math;
import Library.Geometry.{PanZoom, Point, Rect};
import Library.UI.Backends.AppKitBackend;
import Library.UI.Backends.AppKitWindow;
import Library.UI.ControlCatalog;
import Library.UI.Input.{Drag, Pointer};
import Library.UI.Items.ItemLayout;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.{ControlHost, Session};
import Library.UI.View.UI;
import Library.UI.View.View;
import SystemInput.Events;

const f64 WIDTH = 320.0;
const f64 HEIGHT = 200.0;
const u64 SHIFT = 0x20000;
const u64 CONTROL = 0x40000;
const u64 COMMAND = 0x100000;

void post(NSEvent? event) {
	NSApplication? app = NSApplication_sharedApplication();
	if (app == null || event == null) { throw StateError("no event"); }
	NSApplication_postEvent_atStart(app, event, false);
}

/// The program's window.
NSWindow ownWindow() {
	NSApplication? app = NSApplication_sharedApplication();
	NSArray? windows = app != null ? NSApplication_windows(app) : null;
	NSWindow? first = windows != null && NSArray_count(windows) > 0 ? NSArray_objectAtIndex(windows, 0) : null;
	if (first == null) { throw StateError("no window"); }
	return first;
}

/// The number of the program's window.
i64 window() { return NSWindow_windowNumber(ownWindow()); }

f64 now() { return f64(Clock.monotonicNanos()) / 1.0e9; }

/// A press (1), a release (2) or a drag (6) at a point from the top left.
void mouse(u64 kind, f64 x, f64 y, u64 flags = 0) {
	post(NSEvent_mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure(
		kind, CGPoint(x, HEIGHT - y), flags, now(), window(), null, 0, 1, 1.0));
}

void key(i32 character, u16 code = 0, u64 flags = 0) {
	NSString? text = NSString_stringWithCharacters_length(UTF8.encodeUTF16Units(UTF8.fromCodePoints([character])));
	if (text == null) { return; }
	post(NSEvent_keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode(
		10, CGPoint(0.0, 0.0), flags, now(), window(), null, text, text, false, code));
}

void main() {
	AppKitWindow window = AppKitWindow.create("Input", ThemeMode.Dark);
	try {
		window.setContentSize(WIDTH, HEIGHT);
		window.show();
		AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
		try {
			backend.attachWindow(window);
			UISession session = UISession.withBackend(backend, WIDTH, HEIGHT, 120.0, backend, ThemeMode.Dark, window.backingScaleFactor, 128, true);
			try {
				backend.attachSession(session);
				use(backend, session);
			} finally { session.close(); }
		} finally { backend.close(); }
	} finally { window.close(); }
}

/// Where a point from the top left of the content is on the main display, as CoreGraphics counts it.
CGPoint onDisplay(f64 x, f64 y) {
	CGRect frame = NSWindow_frame(ownWindow());
	return CGPoint(frame.origin.x + x, CGDisplayBounds(CGMainDisplayID()).size.height - frame.origin.y - HEIGHT + y);
}

/// Puts an event of CoreGraphics into the program's own queue. No other program gets it. The fields are the window that the event is for,
/// the one under the pointer, and the one under the pointer that takes the event. AppKit doesn't say which it reads for which event.
void postOwn(CGEvent? event) {
	if (event == null) { throw StateError("no event"); }
	Vector<u32> fields = [51, 91, 92];
	for field in fields { CGEventSetIntegerValueField(event, field, window()); }
	NSEvent? made = NSEvent_eventWithCGEvent(event);
	if (made == null || NSEvent_windowNumber(made) != window()) {
		Console.print(f"an event of the kind {made != null ? NSEvent_type(made) : 0} is for the window {made != null ? NSEvent_windowNumber(made) : 0}, not {window()}");
	}
	post(made);
}

/// Moves the pointer without a press.
void moveTo(f64 x, f64 y) {
	post(NSEvent_mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure(
		5, CGPoint(x, HEIGHT - y), 0, now(), window(), null, 0, 0, 0.0));
}

/// An event of the mouse with the button of this number, and how many clicks it makes.
CGEvent? pressed(u32 kind, f64 x, f64 y, u32 button, i64 clicks) {
	CGEvent? event = CGEventCreateMouseEvent(null, kind, onDisplay(x, y), button);
	if (event != null) {
		CGEventSetIntegerValueField(event, 3, i64(button));
		CGEventSetIntegerValueField(event, 1, clicks);
	}
	return event;
}

/// Lets AppKit handle what was posted, and shows what has changed.
void go(AppKitBackend backend, UISession session) {
	backend.pumpEvents(64);
	session.sync();
}
"""

POINTER = """
void use(AppKitBackend backend, UISession session) {
	Handle<View> root = session.host.createNode(ControlKind.Window, "window");
	Handle<View> pad = session.host.createNode(ControlKind.Grid, "pad");
	session.tree.setPreferredSize(pad, 200.0, 100.0);
	session.host.appendChild(root, pad);
	session.host.onDragged(pad, (_node, drag) => {
		Console.print(f"{drag.phase} {drag.at.x - drag.start.x} {drag.at.y - drag.start.y} shift {drag.held.shift}");
	});
	session.host.onClick(pad, (_node) => { Console.print(f"click cmd {session.host.held.meta}"); });
	session.sync();
	mouse(1, 20.0, 20.0);
	mouse(6, 40.0, 30.0);
	mouse(6, 50.0, 30.0, SHIFT);
	mouse(2, 50.0, 30.0, SHIFT);
	go(backend, session);
	mouse(1, 20.0, 20.0, COMMAND);
	mouse(2, 20.0, 20.0, COMMAND);
	go(backend, session);
	mouse(1, 20.0, 20.0);
	mouse(6, 60.0, 20.0);
	key(0x1B, 53);
	go(backend, session);
	mouse(2, 60.0, 20.0);
	go(backend, session);
}
"""

# Each kind of event that AppKit makes of a mouse, a wheel and a pen.
KINDS = """
void tell(string what, UISession session) {
	Pointer now = session.pointer;
	Point tilt = Point(Math.round(now.tilt.x), Math.round(now.tilt.y));
	string pen = f"pressure {Math.round(now.pressure * 100.0)}, tilt {tilt.x} {tilt.y}";
	Console.print(f"{what}: {now.kind} {now.button}, {now.clicks} clicks, {pen}");
}

void use(AppKitBackend backend, UISession session) {
	Handle<View> root = session.host.createNode(ControlKind.Window, "window");
	Handle<View> pad = session.host.createNode(ControlKind.Grid, "pad");
	// An event that a program makes with CoreGraphics is at the corner of the window for AppKit, over the title bar, so the view begins above it.
	session.tree.setPreferredSize(pad, 310.0, 280.0);
	session.tree.setLocalPosition(pad, -10.0, -100.0);
	session.host.appendChild(root, pad);
	session.host.onDragged(pad, (_node, _drag) => {});
	session.host.onHovered(pad, (pointer) => { Console.print(pointer != null ? f"over {pointer.at.x} {pointer.at.y}" : "left"); });
	session.host.onWheel(pad, (_pointer, x, y) => { Console.print(f"wheel {x} {y}"); });
	session.sync();
	moveTo(30.0, 40.0);
	// AppKit gave this event only in a later round than the one that asked first, so the program waits for it as the loop of an app does.
	for (i64 round = 0; round < 100 && session.pointer.at.x != 30.0; round += 1) { backend.pumpEvents(64, 0.01); }
	tell("moved", session);
	postOwn(pressed(1, 30.0, 40.0, 0, 1));
	postOwn(pressed(2, 30.0, 40.0, 0, 1));
	postOwn(pressed(1, 31.0, 40.0, 0, 2));
	go(backend, session);
	tell("second press", session);
	postOwn(pressed(2, 31.0, 40.0, 0, 2));
	go(backend, session);
	Vector<u32> buttons = [2, 3, 4];
	for button in buttons {
		postOwn(pressed(25, 50.0, 60.0, button, 1));
		go(backend, session);
		tell(f"button {button}", session);
		postOwn(pressed(26, 50.0, 60.0, button, 1));
		go(backend, session);
	}
	// A wheel counts lines, and two fingers on a touchpad points.
	for (u32 unit = 0; unit < 2; unit += 1) {
		CGEvent? turn = CGEventCreateScrollWheelEvent2(null, unit == 0 ? 1 : 0, 2, -3, 2, 0);
		CGEventSetLocation(turn, onDisplay(70.0, 80.0));
		postOwn(turn);
		go(backend, session);
	}
	CGEvent? pen = pressed(1, 90.0, 100.0, 0, 1);
	CGEventSetIntegerValueField(pen, 7, 1);
	CGEventSetDoubleValueField(pen, 19, 0.25);
	CGEventSetDoubleValueField(pen, 2, 0.25);
	CGEventSetDoubleValueField(pen, 20, 0.5);
	CGEventSetDoubleValueField(pen, 21, 0.1);
	postOwn(pen);
	go(backend, session);
	tell("pen", session);
	postOwn(pressed(2, 90.0, 100.0, 0, 1));
	go(backend, session);
}
"""

TYPING = """
void typed(string text) {
	for code in UTF8.toCodePoints(text) { key(code); }
}

void use(AppKitBackend backend, UISession session) {
	Handle<View> root = session.host.createNode(ControlKind.Window, "window");
	Handle<View> name = session.host.createNode(ControlKind.TextField, "name");
	Handle<View> city = session.host.createNode(ControlKind.TextField, "city");
	for field in [name, city] {
		session.tree.setPreferredSize(field, 200.0, 24.0);
		session.host.appendChild(root, field);
		string tag = session.tree.tagOf(field);
		session.host.onTextChanged(field, (_node, text) => { Console.print(f"{tag}: {text}"); });
		session.host.onTextEnded(field, (_node, text, isKept) => { Console.print(f"{tag} ended {text} kept {isKept}"); });
	}
	session.commands.action("open", "Open", () => { Console.print("opened"); }, "Primary+K");
	session.sync();
	session.host.setFocus(name);
	session.sync();
	typed("hé");
	go(backend, session);
	key(0x9, 48);
	go(backend, session);
	Console.print(f"the focus is on {session.tree.tagOf(session.host.focusedHandle)}");
	typed("Rom");
	key(0x1B, 53);
	go(backend, session);
	Console.print(f"shown: {backend.shown.textOf(name) || "none"}, {backend.shown.textOf(city) || "none"}");
	typed("Bern");
	key(0xD, 36);
	key(i32('k'), 40, COMMAND);
	go(backend, session);
	typed("Oslo");
	go(backend, session);
	Console.print(f"shown: {backend.shown.textOf(city) || "none"}");
}
"""

QUICK = """
/// Lets AppKit handle events until `isDone`, or for ten seconds. Right after they were posted, AppKit can answer that there are none. There's no
/// `session.sync()` here, since that would show what a key has changed before the next one comes.
void handleUntil(AppKitBackend backend, Function<bool()> isDone) {
	f64 end = now() + 10.0;
	while (!isDone() && now() < end) { backend.pumpEvents(64); }
}

void use(AppKitBackend backend, UISession session) {
	State<string> name = State("");
	State<string> city = State("");
	State<bool> isOpen = State(false);
	State<string> search = State("");
	session.commands.action("find", "Find", () => { isOpen.value = true; }, "Primary+K");
	View first = UI.textField(name, "Name");
	View all = UI.layers([UI.column([first, UI.textField(city, "City")]), UI.dialog(UI.textField(search, "Search"), isOpen)]);
	UI.window("Songs", WIDTH, HEIGHT).body(all).mount(session.host);
	session.sync();
	session.host.setFocus(first.handle);
	session.sync();
	key(i32('a'));
	key(0x9, 48);
	key(i32('b'));
	key(i32('k'), 40, COMMAND);
	key(i32('c'));
	i64 handled = 0;
	f64 end = now() + 10.0;
	while (handled < 5 && now() < end) { handled += backend.pumpEvents(64); }
	Console.print(f"name {name.value}, city {city.value}, search {search.value}");
}
"""

# What a control of AppKit has handled by itself, the session hears of only from the control.
HANDLED = QUICK[:QUICK.index("void use(")] + """
void use(AppKitBackend backend, UISession session) {
	State<string> name = State("");
	State<string> city = State("");
	State<string> search = State("");
	State<bool> isOpen = State(false);
	View first = UI.textField(name, "Name");
	View second = UI.textField(city, "City");
	View find = UI.button(session.commands.action("find", "Find", () => { isOpen.value = true; }));
	UI.window("Songs", WIDTH, HEIGHT).body(UI.layers([UI.column([first, second, find]), UI.dialog(UI.textField(search, "Search"), isOpen)])).mount(session.host);
	// The first field takes two letters, and then the next one goes on.
	ControlHost host = session.host;
	Handle<View> next = second.handle;
	host.onTextChanged(first.handle, (_node, text) => {
		name.value = text;
		if (text.length == 2) { @weak(host)?.setFocus(next); }
	});
	session.sync();
	host.setFocus(first.handle);
	session.sync();
	key(i32('a'));
	key(i32('b'));
	key(i32('c'));
	handleUntil(backend, () => name.value.length + city.value.length == 3);
	Console.print(f"name {name.value}, city {city.value}");
	Rect place = host.layout.frame.rectOf(session.tree, find.handle) || Rect();
	mouse(1, place.centerX, place.centerY);
	mouse(2, place.centerX, place.centerY);
	key(i32('d'));
	handleUntil(backend, () => name.value.length + city.value.length + search.value.length == 4);
	Console.print(f"open {isOpen.value}, city {city.value}, search {search.value}");
}
"""

SCROLLING = """
void use(AppKitBackend backend, UISession session) {
	Handle<View> root = session.host.createNode(ControlKind.Window, "window");
	Vector<string> songs = Vector<string>();
	for (i64 i = 0; i < 100000; i += 1) { songs.push(f"Song {i}"); }
	StateList<string> list = StateList<string>(songs);
	Handle<View> view = UI.items<string>(list, (song) => UI.label(song.value), ItemLayout.Rows(40.0)).mount(session.host, root);
	session.sync();
	f64 total = 0.0;
	session.host.onScroll(view, (_node, _x, y) => { total += y; });
	Rect? seen = backend.shown.visibleRectOf(view);
	if (seen == null) { Console.print("nothing is seen"); return; }
	// AppKit scrolls a little, as with two fingers.
	for (i64 i = 1; i <= 50; i += 1) {
		backend.shown.scrollTo(view, 0.0, f64(i) * 40.0);
		go(backend, session);
	}
	Console.print(f"at {session.tree.viewportScrollYOf(view)}, moved {total}");
	// The program goes to the middle of the list, and the person scrolls on from there.
	session.tree.setViewportCamera(view, 0.0, 2000000.0, 1.0);
	session.sync();
	go(backend, session);
	Rect at = backend.shown.visibleRectOf(view) || seen;
	backend.shown.scrollTo(view, 0.0, at.y + 40.0);
	go(backend, session);
	Console.print(f"at {session.tree.viewportScrollYOf(view)}, the document is short: {at.y < 1000000.0}");
	backend.shown.scrollTo(view, 0.0, 0.0);
	go(backend, session);
	Console.print(f"at {session.tree.viewportScrollYOf(view)}");
}
"""


def lines_of(text: str, binding: str = BINDING) -> list[str]:
    """Builds and runs a program that has the binding, and returns what it prints."""
    with tempfile.TemporaryDirectory() as folder:
        program = Path(folder) / "SystemInput"
        program.mkdir()
        (program / "btrc.toml").write_text(manifest("SystemInput", *UI_DEPS) + "\n" + binding)
        (program / "Main.btrc").write_text(HEAD + text)
        result = build(program, Path(folder) / "store", jobs=2)
        if result.diagnostics:
            raise AssertionError("\n".join(result.diagnostics))
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
    if done.returncode != 0:
        raise AssertionError(done.stdout + done.stderr)
    return done.stdout.splitlines()


class AppKitInput(unittest.TestCase):
    def lines(self, text: str) -> list[str]:
        return lines_of(text)

    @live_session
    def test_a_drag_and_a_click_with_modifier_keys(self):
        """A view that AppKit has no control for gets presses and drags with the keys that were held, and Escape ends a drag."""
        self.assertEqual(self.lines(POINTER), [
            "DragPhase.Move 20 10 shift false", "DragPhase.Move 30 10 shift true", "DragPhase.End 30 10 shift true", "click cmd true",
            "DragPhase.Move 40 0 shift false", "DragPhase.Cancel 0 0 shift false"])

    @live_session
    def test_what_appkit_says_of_a_mouse_a_wheel_and_a_pen(self):
        """The session has the button, the clicks as macOS counts them, and a pen's pressure and tilt. A wheel moves by ten points for a line."""
        mouse = "PointerKind.Mouse MouseButton."
        self.assertEqual(self.lines(KINDS), [
            "over 30 40", f"moved: {mouse}Primary, 0 clicks, pressure 0, tilt 0 0",
            f"second press: {mouse}Primary, 2 clicks, pressure 100, tilt 0 0",
            f"button 2: {mouse}Middle, 1 clicks, pressure 100, tilt 0 0",
            f"button 3: {mouse}Back, 1 clicks, pressure 100, tilt 0 0",
            f"button 4: {mouse}Forward, 1 clicks, pressure 100, tilt 0 0",
            "wheel -20 30", "wheel -2 3",
            "pen: PointerKind.Pen MouseButton.Primary, 1 clicks, pressure 25, tilt 45 -9"])

    @live_session
    def test_typing_tab_escape_and_return(self):
        """AppKit edits the text, and the session has it after each key. Tab goes to the next field, Escape gives the old text
        back, Return ends the change and a shortcut works while a field has the focus."""
        self.assertEqual(self.lines(TYPING), [
            "name: h", "name: hé", "name ended hé kept true", "the focus is on city",
            "city: R", "city: Ro", "city: Rom", "city ended  kept false", "shown: hé, ",
            "city: B", "city: Be", "city: Ber", "city: Bern", "city ended Bern kept true", "opened",
            "city: O", "city: Os", "city: Osl", "city: Oslo", "shown: Oslo"])

    @live_session
    def test_keys_that_come_before_the_next_picture(self):
        """AppKit gives a letter to its own field, so that has to have changed right after Tab and after a dialog has opened."""
        self.assertEqual(self.lines(QUICK), ["name a, city b, search c"])

    @live_session
    def test_a_key_after_what_a_control_of_appkit_has_done(self):
        """A field that is full gives the focus to the next one, and a click on a button opens a dialog. The next letter goes there."""
        self.assertEqual(self.lines(HANDLED), ["name ab, city c", "open true, city c, search d"])

    @live_session
    def test_a_long_list_scrolls_with_the_fingers(self):
        """The session follows AppKit's own scrolling, point for point, also in a list that is longer than AppKit's document."""
        self.assertEqual(self.lines(SCROLLING), [
            "at 2000, moved 2000", "at 2000040, the document is short: true", "at 0"])


if __name__ == "__main__":
    unittest.main()
