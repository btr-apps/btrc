"""A settings window as macOS shows it: groups, lines, the system's colors and fonts, and controls in their own sizes.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_ui_form.py

The program saves a picture of the window in both appearances if it gets a folder.
"""

from __future__ import annotations

import os
import subprocess
import unittest

import test_stdlib_ui
from native_macos import live_macos

SETTINGS = """import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Memory.Runtime;
import Library.Geometry.Rect;
import Library.Image.{Color, Image, PNGCodec};
import Library.System.File;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View, Window};

class Sound {
	public const Choice device;
	public const Parameter volume;
	public const Flag muted;
	public const Text name;
	public const Command reset;

	public Sound(Commands commands, Vector<string> devices) {
		Parameter volume = commands.number("sound.volume", "Volume", 0.8, unit = Unit.Percent);
		Flag muted = commands.flag("sound.muted", "Start Muted", true);
		self.device = commands.choice("sound.device", "Output Device", devices);
		self.volume = volume;
		self.muted = muted;
		self.name = commands.text("sound.name", "Name", "Studio");
		self.reset = commands.action("sound.reset", "Reset Sound", () => {
			volume.reset();
			muted.reset();
		}, shortcut = "Primary+R", menu = "Sound");
	}
}

View sliderWithValue(Parameter value) {
	return UI.row([UI.slider(value).grow(), UI.label(value.text).width(40.0)]).labeled(value.label);
}

/// Whether both are the same color to one step. Core Graphics rounds in another place.
bool isLike(Color a, Color b) {
	return Math.abs(i64(a.r) - i64(b.r)) <= 1 && Math.abs(i64(a.g) - i64(b.g)) <= 1 && Math.abs(i64(a.b) - i64(b.b)) <= 1;
}

Rect placeOf(UISession session, Handle<View> node) {
	return session.host.layout.frame.rectOf(session.tree, node) || Rect();
}

void look(UISession session, AppKitBackend backend, View device, View volume, View muted, View name, string saveTo) {
	session.sync();
	backend.pumpEvents();
	FrameBuffer frame = FrameBuffer();
	session.captureFrame(frame);
	Image seen = frame.copy();
	if (!saveTo.isEmpty) { File.writeBytes(saveTo, PNGCodec.encode(seen)); }
	f64 scale = f64(seen.width) / 480.0;
	Rect first = placeOf(session, session.tree.parentOf(device.handle));
	Rect next = placeOf(session, session.tree.parentOf(volume.handle));
	@ui Function<Color(f64, f64)> at = (x, y) => seen.colorAt(i64(x * scale), i64(y * scale));
	Color window = backend.colorOf(Ink.Canvas);
	Color group = backend.colorOf(Ink.Elevated);
	Color inGroup = at(first.x + 4.0, first.center.y);
	Color line = at(next.x + 60.0, next.y - 0.5);
	Console.print(f"window {isLike(at(4.0, 4.0), window)}, group {isLike(inGroup, group)} and another color {inGroup != window}, round {isLike(at(first.x + 1.0, first.y + 1.0), window)}");
	Console.print(f"line between two rows {line != inGroup}, up to {isLike(at(next.x + 4.0, next.y - 0.5), group)}, none above the first {isLike(at(first.x + 60.0, first.y + 0.5), group)}");
	Console.printError(f"window {window}, group {group} seen {inGroup}, line {line}, accent {backend.colorOf(Ink.Accent)}, text {backend.colorOf(Ink.TextPrimary)} {backend.colorOf(Ink.TextSecondary)}");
	Console.printError(f"rows {first} {next}, switch {placeOf(session, muted.handle)}, picker {placeOf(session, device.handle)}, field {placeOf(session, name.handle)}");
}

void main() {
	Commands commands = Commands();
	Sound sound = Sound(commands, ["Speakers", "Headphones", "Studio Monitors"]);
	View device = UI.picker(sound.device);
	View volume = sliderWithValue(sound.volume);
	View muted = UI.toggle(sound.muted);
	View name = UI.textField(sound.name, "Name");
	Window settings = UI.window("Sound", 480.0, 400.0).body(UI.form([
		UI.section("Output", [device, volume]),
		UI.section("Input", [name, muted]),
		UI.button(sound.reset)
	]));
	Vector<string> words = Runtime.args();
	string folder = words.length > 1 ? words[1] : "";
	AppKitWindow window = AppKitWindow.create("Sound", ThemeMode.Light);
	try {
		window.setContentSize(480.0, 400.0);
		window.show();
		AppKitBackend backend = AppKitBackend(ThemeMode.Light);
		try {
			backend.attachWindow(window);
			UISession session = UISession.withBackend(backend, 480.0, 400.0, 60.0, backend, ThemeMode.Light, 2.0, isApple = true, commands = commands);
			try {
				settings.mount(session.host);
				session.sync();
				backend.attachSession(session);
				look(session, backend, device, volume, muted, name, folder.isEmpty ? "" : f"{folder}/settings-light.png");
				session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Dark));
				look(session, backend, device, volume, muted, name, folder.isEmpty ? "" : f"{folder}/settings-dark.png");
			} finally { session.close(); }
		} finally { backend.close(); }
	} finally { window.close(); }
}
"""


class Form(test_stdlib_ui.UiProgram):
    @live_macos
    def test_a_form_looks_as_in_the_settings_of_macos(self):
        folder, made = self._build_ui_prog(SETTINGS)
        self.addCleanup(folder.cleanup)
        self.assertEqual(made.diagnostics, [])
        done = subprocess.run([made.executable], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            "window true, group true and another color true, round true",
            "line between two rows true, up to true, none above the first true"] * 2)


if __name__ == "__main__":
    unittest.main()
