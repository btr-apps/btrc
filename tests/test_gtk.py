"""The backend of GTK 4 with real widgets, in a display of the test's own: weston without a screen. Nobody's desktop is touched.

From the repository root on Linux, in a shell that also has `weston`, and GTK 4 and libadwaita for `pkg-config`:
    env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_gtk.py
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import time
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import native_sdks
import test_stdlib_ui
import test_ui_run

WIDGETS = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.State;
import Library.Core.Time.Clock;
import Library.Geometry.Rect;
import Library.Testing.UI.ValueEnds;
import Library.UI.Backends.{GtkBackend, GtkWindow};
import Library.UI.FrameBuffer;
import Library.UI.Services.{Clipboard, Menu};
import Library.UI.Theme;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View, Window};

void wait(GtkBackend backend, f64 seconds) {
	i64 end = Clock.monotonicNanos() + i64(seconds * 1.0e9);
	while (Clock.monotonicNanos() < end) {
		backend.pumpEvents(64);
		Clock.sleepMillis(2);
	}
}

/// How many nodes GTK shows, and whether each is where the layout has put it.
string places(GtkBackend backend, UISession session) {
	i64 count = 0;
	string wrong = "";
	for node in session.inspectTree() {
		Rect? there = backend.shown.frameOf(node.handle);
		if (there != null && ["text", "button", "slider", "switch"].contains(node.role)) {
			count += 1;
			Rect ours = node.frame;
			if (Math.abs(ours.x - there.x) + Math.abs(ours.y - there.y) + Math.abs(ours.width - there.width) + Math.abs(ours.height - there.height) > 0.01) {
				wrong += f" {node.role} '{node.shownText}': {ours.x} {ours.y} {ours.width} {ours.height}, not {there.x} {there.y} {there.width} {there.height}";
			}
		}
	}
	return f"{count > 4}, wrong:{wrong}";
}

/// What `session` shows now.
FrameBuffer pictureOf(UISession session) {
	FrameBuffer frame = FrameBuffer();
	session.captureFrame(frame);
	return frame;
}

/// The rows of the form whose values are seen, and whether all values end at one edge.
string endsOf(UISession session) {
	f64 least = Math.inf();
	f64 most = 0.0;
	string rows = "";
	for end in valueEndsOf(session) {
		rows += f"{end.label}, ";
		least = Math.min(least, end.room);
		most = Math.max(most, end.room);
	}
	return rows + (most - least <= 2.0 ? "one edge" : f"from {least} to {most}");
}

/// The labels that a screen reader calls headings.
string headingsOf(GtkBackend backend, UISession session) {
	return string.join(session.inspectTree().filter((node) => backend.shown.speaksHeading(node.handle)).map<string>((node) => node.shownText), ", ");
}

/// Shows a form in `window`, and uses it as a person does.
void use(GtkWindow window, GtkBackend backend) {
	Commands commands = Commands();
	State<i64> count = State(0);
	Parameter volume = commands.number("sound.volume", "Volume", 0.5, unit = Unit.Percent);
	Parameter gain = commands.number("sound.gain", "Gain", -6.0, -60.0, 0.0, Unit.Decibels);
	Field<bool> muted = commands.flag("sound.muted", "Start Muted", false);
	Command add = commands.action("count.add", "Add One", () => { count.value += 1; }, "Primary+J", "Count");
	Command never = commands.action("count.never", "Not Now", () => { count.value += 100; }, "", "Count", isEnabled = () => false);
	Field<string> name = commands.text("sound.name", "Name", "Studio");
	Choice device = commands.choice("sound.device", "Output Device", ["Speakers", "Headphones"]);
	window.setContentSize(420.0, 480.0);
	backend.attachWindow(window);
	var (_rate, scale) = window.display;
	UISession session = UISession.withBackend(backend, 420.0, 480.0, 1.0, backend, ThemeMode.Light, scale || 1.0, isApple = false, commands = commands);
	try {
		MenuBar bar = MenuBar(commands);
		try {
			View slider = UI.slider(volume);
			View level = UI.slider(gain);
			View label = UI.label(f"Pressed {count.value} times").menu([add, never]);
			View button = UI.button(add);
			View toggle = UI.toggle(muted);
			UI.window("Widgets", 420.0, 480.0).body(UI.form([
				UI.section("Count", [label, button]),
				UI.section("Sound", [slider.labeled("Volume"), UI.picker(device), UI.textField(name), toggle])
			])).mount(session.host);
			session.sync();
			backend.attachSession(session);
			bar.update();
			bar.install();
			FrameBuffer unseen = pictureOf(session);
			backend.showWindow();
			wait(backend, 1.0);
			Console.print(f"the picture before it's shown is the one after that: {unseen.surface.bytes == pictureOf(session).surface.bytes}");
			Console.print(f"a rate of its own: {session.displayRefreshHz > 1.0}");
			Console.print(f"places: {places(backend, session)}");
			Console.print(f"ends: {endsOf(session)}. Headings: {headingsOf(backend, session)}");
			Console.print(f"spoken: {backend.shown.speaks(slider.handle, "Volume")}, a wrong name: {backend.shown.speaks(slider.handle, "Something")}");
			backend.shown.click(toggle.handle);
			backend.shown.click(button.handle);
			wait(backend, 0.6);
			Console.print(f"muted {muted.value}, count {count.value}, shown '{backend.shown.textOf(label.handle)}'");
			i64 before = commands.undoCount;
			backend.shown.hold(slider.handle, true);
			for (i64 i = 0; i < 6; i += 1) {
				backend.shown.slide(slider.handle, 0.55 + 0.05 * f64(i));
				wait(backend, 0.05);
			}
			i64 held = commands.undoCount - before;
			backend.shown.hold(slider.handle, false);
			wait(backend, 0.3);
			Console.print(f"slider: {held} steps while it's held, {commands.undoCount - before} after, at {volume.value}");
			commands.undo();
			wait(backend, 0.3);
			Console.print(f"undone: {volume.value}, shown {backend.shown.valueOf(slider.handle)}, spoken as 50%: {backend.shown.speaksValue(slider.handle, "50%")}");
			Console.print(f"menu bar: {bar.triggerItem("count.add")}, a row that can't run: {bar.triggerItem("count.never")}, menu of the label: {backend.shown.openMenu(label.handle)}");
			wait(backend, 0.3);
			Console.print(f"count {count.value}, a finger that rests on the label: {backend.shown.rest(label.handle)}, on the button: {backend.shown.rest(button.handle)}");
			wait(backend, 0.3);
			Clipboard.writeText("½ of it");
			Clipboard.readText((text) => { Console.print(f"clipboard: {text || "nothing"}"); });
			wait(backend, 0.3);
			backend.shown.setTextScale(1.5);
			wait(backend, 0.5);
			Console.print(f"larger texts: {backend.texts.textScale}, places: {places(backend, session)}");
			session.useTheme(Theme().family("monospace"));
			wait(backend, 0.5);
			Console.print(f"a font of its own, places: {places(backend, session)}");
			session.useTheme(null);
			wait(backend, 0.5);
			Console.print(f"the system's again, places: {places(backend, session)}");
			FrameBuffer former = pictureOf(session);
			commands.press("count.add");
			FrameBuffer atOnce = pictureOf(session);
			wait(backend, 0.5);
			Console.print(f"a picture has the change at once: {atOnce.surface.bytes != former.surface.bytes}, and all of it: {atOnce.surface.bytes == pictureOf(session).surface.bytes}");
			backend.closeWindow();
			wait(backend, 0.1);
			Console.print(f"left {window.isLeft}");
		} finally { bar.close(); }
	} finally { session.close(); }
}

void main() {
	GtkWindow window = GtkWindow("Widgets");
	try {
		GtkBackend backend = GtkBackend(ThemeMode.Light);
		try {
			use(window, backend);
		} finally { backend.close(); }
	} finally { window.close(); }
}
"""

QUESTIONS = """import Library.Commands.{Command, Commands};
import Library.Core.Data.JSON;
import Library.Core.Reactive.State;
import Library.Core.Time.Clock;
import Library.Testing.UI.QuestionCheck;
import Library.UI.Backends.{GtkBackend, GtkWindow};
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.Question;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

void settle(GtkBackend backend) {
	i64 end = Clock.monotonicNanos() + 700000000;
	while (Clock.monotonicNanos() < end) {
		backend.pumpEvents(64);
		Clock.sleepMillis(2);
	}
}

/// How often each command has run.
class Runs {
	i64 cleared = 0;
	i64 restarted = 0;
}

/// What the window asks a moment later, and where the focus is.
void tell(string what, GtkBackend backend, UISession session, Runs runs, View search) {
	settle(backend);
	Console.print(f"{what}: {string.join(backend.shown.questionTexts, " | ")}; asks {session.question != null}, cleared {runs.cleared}, restarted {runs.restarted}, focus {session.host.focusedHandle == search.handle}");
}

/// Presses each button of a question once.
string eachAnswer(GtkBackend backend, UISession session) {
	QuestionCheck check = QuestionCheck((question) => { session.ask(question); }, (label) => { backend.shown.answer(label); });
	while (check.step()) { settle(backend); }
	return check.said;
}

/// Asks in `window`, and answers as a person and a driver do.
void use(GtkWindow window, GtkBackend backend) {
	Runs runs = Runs();
	Commands commands = Commands();
	commands.register(Command("songs.clear", "Delete All_Songs", "This can't be undone.", destructive = true, needsConfirmation = true), (_args) => {
		runs.cleared += 1;
		return JSONValue.Null;
	});
	commands.register(Command("songs.restart", "Restart", needsConfirmation = true), (_args) => {
		runs.restarted += 1;
		if (runs.restarted > 0) { throw StateError("the server is gone"); }
		return JSONValue.Null;
	});
	window.setContentSize(480.0, 320.0);
	backend.attachWindow(window);
	UISession session = UISession.withBackend(backend, 480.0, 320.0, 1.0, backend, ThemeMode.Light, 1.0, isApple = false, commands = commands);
	try {
		View search = UI.textField(State("jazz"));
		UI.window("Songs", 480.0, 320.0).body(UI.column([UI.label("Songs"), search, UI.toggle(State(true))])).mount(session.host);
		session.sync();
		backend.attachSession(session);
		backend.showWindow();
		session.host.setFocus(search.handle);
		settle(backend);
		FrameBuffer before = FrameBuffer();
		session.captureFrame(before);
		commands.press("songs.clear");
		tell("asked", backend, session, runs, search);
		FrameBuffer picture = FrameBuffer();
		session.captureFrame(picture);
		i64 other = 0;
		for (i64 y = 0; y < picture.height; y += 1) {
			for (i64 x = 0; x < picture.width; x += 1) { other += picture.surface.pixelAt(x, y) != before.surface.pixelAt(x, y) ? 1 : 0; }
		}
		Console.print(f"in the picture: {other > picture.width * picture.height / 20}");
		backend.shown.answer("Cancel");
		tell("left", backend, session, runs, search);
		commands.press("songs.clear");
		settle(backend);
		backend.shown.answer("Delete All__Songs");
		tell("a click", backend, session, runs, search);
		commands.press("songs.clear");
		settle(backend);
		session.dispatchEvent(UISyntheticEvent.Answer(1));
		tell("the driver", backend, session, runs, search);
		commands.press("songs.clear");
		session.dispatchEvent(UISyntheticEvent.KeyPress("Escape"));
		tell("a key at once", backend, session, runs, search);
		commands.press("songs.clear");
		settle(backend);
		Console.print(f"Return destroys: {backend.shown.returnsTo == "Delete All__Songs"}");
		backend.shown.answer("Delete All__Songs");
		session.dispatchEvent(UISyntheticEvent.Answer(1));
		tell("a click and the driver at once", backend, session, runs, search);
		i64 german = -1;
		session.ask(Question("Alles löschen?", "", [Answer("Löschen", AnswerRole.Destroys), Answer("Abbrechen", AnswerRole.Cancel)], (place) => { german = place; }));
		settle(backend);
		Console.print(f"Escape: {backend.shown.leaveQuestion()}");
		tell("in German", backend, session, runs, search);
		Console.print(f"the answer in German: {german}");
		commands.press("songs.restart");
		settle(backend);
		Console.print(f"Return: {backend.shown.returnsTo}");
		backend.shown.answer("Restart");
		tell("what failed", backend, session, runs, search);
		backend.shown.answer("OK");
		tell("read", backend, session, runs, search);
		Console.print(f"each answer: {eachAnswer(backend, session) == QuestionCheck.RIGHT}");
		commands.press("songs.clear");
		settle(backend);
	} finally { session.close(); }
	settle(backend);
	Console.print(f"closed: '{string.join(backend.shown.questionTexts, " | ")}', cleared {runs.cleared}");
}

void main() {
	GtkWindow window = GtkWindow("Songs");
	try {
		GtkBackend backend = GtkBackend(ThemeMode.Light);
		try {
			use(window, backend);
		} finally { backend.close(); }
	} finally { window.close(); }
}
"""

VALUES = """import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Reactive.State;
import Library.Core.Time.Clock;
import Library.UI.View.{UI, Window};

void main() {
	State<bool> isPopoverOpen = State(false);
	State<bool> isDialogOpen = State(false);
	MainQueue<i64>? kept = null;
	UI.run((_commands) => {
		Window first = UI.window("First", 420.0, 300.0);
		first.body(UI.layers([
			UI.column([UI.label("First"), UI.popover(UI.label("Popover"), isPopoverOpen)]),
			UI.dialog(UI.label("Dialog"), isDialogOpen)
		]));
		Window second = UI.window("Second", 420.0, 200.0);
		second.body(UI.label("Second"));
		MainQueue<i64> values = MainQueue<i64>((step) => {
			switch (step) {
				case 0:
					Console.print("sent before the loop");
				case 1:
					isPopoverOpen.value = true;
				case 2:
					Console.print(f"popover {isPopoverOpen.value}");
					isPopoverOpen.value = false;
					isDialogOpen.value = true;
				case 3:
					Console.print(f"dialog {isDialogOpen.value}");
					isDialogOpen.value = false;
				case 4:
					first.close();
				case 5:
					Console.print("after the first window has closed");
				default:
					second.close();
			}
		});
		kept = values;
		MainSender<i64> sender = values.sender;
		sender.send(0);
		VoidTask sending = spawn(() => {
			for (i64 i = 1; i < 7; i += 1) {
				Clock.sleepNanos(500000000);
				sender.send(i);
			}
		});
		sending.detach();
		return [first, second];
	}, () => { Console.print("ends"); });
}
"""

ALONE = """import Library.UI.View.{UI, Window};

void main() {
	UI.run((_commands) => [UI.window("Alone", 420.0, 300.0).body(UI.label("Alone"))]);
}
"""


ROWS = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Selection, StateList};
import Library.Core.Time.Clock;
import Library.UI.Backends.{GtkBackend, GtkWindow};
import Library.UI.Inspection;
import Library.UI.Items.{ItemLayout, ShownItem};
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View, Window};

/// Whether GTK says of each row that it's a row, and which one, after a second.
string places(GtkBackend backend, UISession session) {
	i64 end = Clock.monotonicNanos() + 1000000000;
	while (Clock.monotonicNanos() < end) {
		backend.pumpEvents(64);
		Clock.sleepMillis(2);
	}
	i64 rows = 0;
	i64 wrong = 0;
	for node in session.inspectTree() {
		ShownItem? item = shownItemOf(session.host, node.handle);
		if (item != null && node.visible) {
			rows += 1;
			wrong += backend.shown.speaksRow(node.handle) && backend.shown.speaksPlace(node.handle, item.index + 1, item.count) ? 0 : 1;
		}
	}
	return f"{rows > 5}, wrong {wrong}";
}

/// Which row has GTK's focus after the person has pressed `key` in the list, counted from 0. -1 for the list, and -2 for neither.
i64 reached(GtkBackend backend, UISession session, string key) {
	session.dispatchEvent(UISyntheticEvent.KeyPress(key));
	places(backend, session);
	for node in session.inspectTree() {
		if (backend.shown.hasFocus(node.handle)) {
			ShownItem? item = shownItemOf(session.host, node.handle);
			return item == null ? isListOf(session.host, node.handle) ? -1 : -2 : item.index;
		}
	}
	return -2;
}

void show(GtkWindow window, GtkBackend backend) {
	StateList<string> songs = StateList<string>([]);
	for (i64 i = 0; i < 1000; i += 1) { songs.add(f"Song {i}"); }
	window.setContentSize(360.0, 300.0);
	backend.attachWindow(window);
	UISession session = UISession.withBackend(backend, 360.0, 300.0, 1.0, null, ThemeMode.Light, 1.0, isApple = false);
	try {
		UI.window("Rows", 360.0, 300.0).body(UI.items<string>(songs, (song) => UI.label(song.value), ItemLayout.Rows(24.0), Selection()).grow()).mount(session.host);
		session.sync();
		backend.attachSession(session);
		backend.showWindow();
		Console.print(f"at first: {places(backend, session)}");
		songs.insert(0, "A new song");
		Console.print(f"with one more above: {places(backend, session)}");
		for node in session.inspectTree() {
			if (isListOf(session.host, node.handle)) { session.host.setFocus(node.handle); }
		}
		for key in ["F5", "Down", "Down", "End"] {
			Console.print(f"after {key} at {reached(backend, session, key)}");
		}
	} finally { session.close(); }
}

void main() {
	GtkWindow window = GtkWindow("Rows");
	try {
		GtkBackend backend = GtkBackend(ThemeMode.Light);
		try {
			show(window, backend);
		} finally { backend.close(); }
	} finally { window.close(); }
}
"""

MORE = """import Library.UI.View.{UI, Window};

Window made(i64 number) {
	Console.print(f"window {number}");
	return UI.window(f"Window {number}", 420.0, 300.0).body(UI.label("Songs"));
}

void main() {
	UI.run((_commands) => [made(1)], newWindow = (_commands) => made(2));
	Console.print("returned");
}
"""

SYMBOLS = """import Library.Commands.Commands;
import Library.Core.Time.Clock;
import Library.Geometry.Rect;
import Library.Image.Color;
import Library.UI.Backends.{GtkBackend, GtkWindow};
import Library.UI.FrameBuffer;
import Library.UI.IconCatalog;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// How dark each point in the middle of `view` is, line by line.
Vector<i64> pointsOf(UISession session, View view) {
	FrameBuffer frame = FrameBuffer();
	session.captureFrame(frame);
	Rect place = Rect();
	for each in session.inspectTree() {
		if (each.handle == view.handle) {
			place = each.frame;
			break;
		}
	}
	i64 left = i64(Math.round((place.x + place.width * 0.5) * frame.backingScale));
	i64 top = i64(Math.round((place.y + place.height * 0.5) * frame.backingScale));
	i64 half = i64(8.0 * frame.backingScale);
	Vector<i64> found = [];
	for (i64 y = top - half; y < top + half; y += 1) {
		for (i64 x = left - half; x < left + half; x += 1) {
			Color at = frame.surface.colorAt(x, y);
			found.push(i64(at.r) + i64(at.g) + i64(at.b));
		}
	}
	return found;
}

/// How far apart two pictures are at most, the second one from right to left if it's `mirrored`.
i64 apart(Vector<i64> one, Vector<i64> other, bool isMirrored) {
	i64 side = i64(Math.round(Math.sqrt(f64(one.length))));
	i64 most = 0;
	for (i64 i = 0; i < one.length; i += 1) {
		i64 row = i / side * side;
		most = Math.max(most, Math.abs(one[i] - other[isMirrored ? row + side - 1 - (i - row) : i]));
	}
	return most;
}

void tell(UISession session, View sidebar, View inspector, View export) {
	Vector<i64> left = pointsOf(session, sidebar);
	Vector<i64> right = pointsOf(session, inspector);
	i64 light = 0;
	i64 dark = 765;
	for each in left {
		light = Math.max(light, each);
		dark = Math.min(dark, each);
	}
	Console.print(f"in the mirror: {apart(left, right, true) < 60}, the same: {apart(left, right, false) < 60}, as Export: {apart(left, pointsOf(session, export), false) < 60}, the ground is light: {left[0] > 384}, seen: {light - dark > 300}");
}

void main() {
	GtkWindow window = GtkWindow("Symbols");
	try {
		GtkBackend backend = GtkBackend(ThemeMode.Light);
		try {
			window.setContentSize(300.0, 100.0);
			backend.attachWindow(window);
			Commands commands = Commands();
			UISession session = UISession.withBackend(backend, 300.0, 100.0, 60.0, backend, ThemeMode.Light, 1.0, isApple = false, commands = commands);
			try {
				View sidebar = UI.button(commands.action("sidebar", "Sidebar", () => {})).icon(IconKind.Sidebar).labeled("Sidebar").width(48.0).height(40.0);
				View inspector = UI.button(commands.action("inspector", "Inspector", () => {})).icon(IconKind.Inspector).labeled("Inspector").width(48.0).height(40.0);
				View export = UI.button(commands.action("export", "Export", () => {})).icon(IconKind.Export).labeled("Export").width(48.0).height(40.0);
				UI.window("Symbols", 300.0, 100.0).body(UI.row([sidebar, inspector, export])).mount(session.host);
				for view in [sidebar, inspector, export] {
					// Only the symbol, as in a bar.
					session.tree.setTitle(view.handle, "");
				}
				session.sync();
				backend.attachSession(session);
				backend.showWindow();
				for theme in [ThemeMode.Light, ThemeMode.Dark] {
					session.dispatchEvent(UISyntheticEvent.SetTheme(theme));
					i64 end = Clock.monotonicNanos() + 700000000;
					while (Clock.monotonicNanos() < end) {
						backend.pumpEvents(64);
						Clock.sleepMillis(2);
					}
					tell(session, sidebar, inspector, export);
				}
			} finally {
				session.close();
			}
		} finally {
			backend.close();
		}
	} finally {
		window.close();
	}
}
"""

# A bus that starts no programs, so that none of the computer's own services come up.
BUS = """<busconfig><type>session</type><listen>unix:path={path}</listen>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy></busconfig>"""


@unittest.skipUnless(sys.platform.startswith("linux"), "the backend of GTK is Linux's")
class GtkTests(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing", "Library.Testing.UI")

    @contextlib.contextmanager
    def display(self) -> Iterator[dict[str, str]]:
        """Runs a compositor without a screen, and gives the variables of a program that shows its windows there."""
        for program in ("weston", "pkg-config"):
            if shutil.which(program) is None:
                native_sdks._missing(self, program)
        asked = [subprocess.run(["pkg-config", "--variable=libdir", name], capture_output=True, text=True) for name in ("libadwaita-1", "gtk4")]
        if any(each.returncode for each in asked):
            native_sdks._missing(self, "GTK 4 and libadwaita for pkg-config")
        with TemporaryDirectory() as room, contextlib.ExitStack() as running:
            own = {name: value for name, value in os.environ.items() if name not in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
            own |= {"XDG_RUNTIME_DIR": room, "HOME": room, "XDG_CONFIG_HOME": room, "XDG_CACHE_HOME": room}
            self.serve(running, ["weston", "--backend=headless", "--renderer=pixman", "--socket=test", "--idle-time=0"], own, Path(room, "test"))
            yield own | {"WAYLAND_DISPLAY": "test", "GDK_BACKEND": "wayland", "LD_LIBRARY_PATH": ":".join(each.stdout.strip() for each in asked),
                         "GSETTINGS_BACKEND": "memory", "GTK_A11Y": "test", "GSK_RENDERER": "cairo", "BTRC_GUI_BACKGROUND": "1"}

    def serve(self, running: contextlib.ExitStack, command: list[str], environment: dict[str, str], socket: Path) -> None:
        """Runs a program until `running` ends, and waits for the socket on which it answers."""
        server = subprocess.Popen(command, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        running.callback(server.wait)
        running.callback(server.kill)
        self.wait(socket.exists)

    def wait(self, is_done: Callable[[], bool]) -> None:
        end = time.monotonic() + 20
        while not is_done():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.05)

    def program(self, text: str) -> str:
        folder, made = self._build_ui_prog(text)
        self.addCleanup(folder.cleanup)
        self.assertEqual(made.diagnostics, [])
        return made.executable

    def lines(self, text: str) -> list[str]:
        """What a program prints that shows its windows with GTK."""
        program = self.program(text)
        with self.display() as environment:
            done = subprocess.run([program], capture_output=True, text=True, timeout=60, env=environment)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.splitlines()

    def test_the_widgets_show_the_app_and_a_person_changes_it(self):
        self.assertEqual(self.lines(WIDGETS), [
            "the picture before it's shown is the one after that: true", "a rate of its own: true", "places: true, wrong:",
            "ends: Volume, Output Device, Name, Start Muted, one edge. Headings: Count, Sound", "spoken: true, a wrong name: false",
            "muted true, count 1, shown 'Pressed 1 times'", "slider: 0 steps while it's held, 1 after, at 0.8", "undone: 0.5, shown 0.5, spoken as 50%: true",
            "menu bar: true, a row that can't run: false, menu of the label: true",
            "count 2, a finger that rests on the label: true, on the button: false", "clipboard: ½ of it",
            "larger texts: 1.5, places: true, wrong:", "a font of its own, places: true, wrong:",
            "the system's again, places: true, wrong:", "a picture has the change at once: true, and all of it: true", "left true"])

    def test_a_question_is_the_dialog_of_libadwaita(self):
        """An underline in the name of a command is no mnemonic. The question that is open when the window closes gets no answer."""
        asks = "Delete All_Songs? | This can't be undone. | Cancel | Delete All_Songs"
        self.assertEqual(self.lines(QUESTIONS), [
            f"asked: {asks}; asks true, cleared 0, restarted 0, focus false", "in the picture: true",
            "left: ; asks false, cleared 0, restarted 0, focus true", "a click: ; asks false, cleared 1, restarted 0, focus true",
            "the driver: ; asks false, cleared 2, restarted 0, focus true", "a key at once: ; asks false, cleared 2, restarted 0, focus true",
            "Return destroys: false", "a click and the driver at once: ; asks false, cleared 3, restarted 0, focus true",
            "Escape: true", "in German: ; asks false, cleared 3, restarted 0, focus true", "the answer in German: 1", "Return: Restart",
            "what failed: Restart didn't work | the server is gone | OK; asks true, cleared 3, restarted 1, focus false",
            "read: ; asks false, cleared 3, restarted 1, focus true", "each answer: true", "closed: '', cleared 3"])

    def test_values_of_other_threads_arrive_whatever_is_open(self):
        self.assertEqual(self.lines(VALUES), [
            "sent before the loop", "popover true", "dialog true", "after the first window has closed", "ends"])

    def test_an_app_shows_a_picture_for_each_refresh_and_rests(self):
        self.assertEqual(self.lines(test_ui_run.APP), [
            "rests: true, read 1 times", "read 2 times, in a new picture: true", "a picture for each refresh: true, allocations: 0",
            "rests again: true", "ends", "returned"])

    def test_a_screen_reader_hears_which_rows_a_list_shows(self):
        self.assertEqual(self.lines(ROWS), ["at first: true, wrong 0", "with one more above: true, wrong 0",
                                            "after F5 at -1", "after Down at 0", "after Down at 1", "after End at 1000"])

    def test_symbols_that_the_theme_lacks_are_the_catalogs_and_have_the_color_of_the_text(self):
        """No theme of GNOME has these three. GTK would show the same picture of a missing one for all."""
        self.assertEqual(self.lines(SYMBOLS), [
            f"in the mirror: true, the same: false, as Export: false, the ground is light: {ground}, seen: true" for ground in ("true", "false")])

    def test_a_second_start_of_an_installed_app_opens_a_window_in_the_first(self):
        if shutil.which("dbus-daemon") is None:
            native_sdks._missing(self, "dbus-daemon")
        made = self.program(MORE)
        with self.display() as environment, TemporaryDirectory() as folder, contextlib.ExitStack() as running:
            home, bus, said = Path(folder), Path(folder, "bus"), Path(folder, "said")
            (home / "bin").mkdir()
            shutil.copy(made, home / "bin/songs")
            (home / "share/applications").mkdir(parents=True)
            (home / "share/applications/org.example.Songs.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Songs\nExec=songs\n"
                "Actions=new-window;\n[Desktop Action new-window]\nName=New Window\nExec=songs --new-window\n")
            (home / "bus.conf").write_text(BUS.format(path=bus))
            environment |= {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}", "ADW_DISABLE_PORTAL": "1"}
            self.serve(running, ["dbus-daemon", f"--config-file={home / 'bus.conf'}", "--nofork"], environment, bus)
            with said.open("w") as out:
                first = subprocess.Popen([home / "bin/songs"], env=environment, stdout=out)
            running.callback(first.wait)
            running.callback(first.kill)
            self.wait(lambda: said.read_text() == "window 1\n")
            second = subprocess.run([home / "bin/songs", "--new-window"], env=environment, capture_output=True, text=True, timeout=60)
            self.assertEqual((second.returncode, second.stdout), (0, "returned\n"), second.stderr)
            self.wait(lambda: said.read_text() == "window 1\nwindow 2\n")

    def test_without_gtk_the_app_says_so(self):
        done = subprocess.run([self.program(ALONE)], capture_output=True, text=True, timeout=60,
                              env={"PATH": os.environ["PATH"], "BTRC_GUI_BACKGROUND": "1"})
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("libgtk-4.so.1", done.stderr)


if __name__ == "__main__":
    unittest.main()
