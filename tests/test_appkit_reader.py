"""What a screen reader gets from an app on macOS. A second program asks for it as VoiceOver does, so it's what the system hands out and not
what the app has written down."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from native_macos import live_session
from test_stdlib_ui_native import UI_DEPS, manifest

PROGRAM = """import Library.Commands.{Commands, Parameter};
import Library.Core.Concurrency.{MainQueue, Task};
import Library.System.Terminal;
import Library.UI.View.{UI, Window};

void main() {
	MainQueue<string>? kept = null;
	UI.run((commands) => {
		Parameter gain = commands.number("gain", "Gain", -6.0, min = -60.0, max = 0.0, unit = Unit.Decibels);
		Parameter share = commands.number("share", "Share", 0.5, unit = Unit.Percent);
		Window window = UI.window("Values", 300, 200).body(UI.column([UI.slider(gain), UI.slider(share)]));
		MainQueue<string> steps = MainQueue<string>((step) => {
			if (step == "end") {
				window.close();
			} else {
				gain.value = -12.5;
				share.value = 0.25;
			}
			Console.print(step);
		});
		kept = steps;
		MainSender<string> sender = steps.sender;
		VoidTask reading = spawn(() => {
			string line = Stdio.readStdin().trim();
			while (!line.isEmpty) {
				sender.send(line);
				line = Stdio.readStdin().trim();
			}
		});
		reading.detach();
		return [window];
	});
}
"""

# Prints the sliders of the program with the number that it gets: their names, values and what is said for the value.
READER = """#import <AppKit/AppKit.h>
static id ask(AXUIElementRef of, CFStringRef what) {
	CFTypeRef found = NULL;
	return AXUIElementCopyAttributeValue(of, what, &found) == kAXErrorSuccess ? CFBridgingRelease(found) : nil;
}
static void look(AXUIElementRef at) {
	if ([ask(at, kAXRoleAttribute) isEqual:@"AXSlider"]) {
		printf("%s: %s\\n", [[ask(at, kAXDescriptionAttribute) description] UTF8String], [[ask(at, kAXValueDescriptionAttribute) description] UTF8String]);
	}
	for (id each in ask(at, kAXChildrenAttribute)) look((__bridge AXUIElementRef)each);
}
int main(int count, char **names) { @autoreleasepool {
	if (!AXIsProcessTrusted()) return 3;
	id app = CFBridgingRelease(AXUIElementCreateApplication(atoi(names[1])));
	for (int tries = 0; tries < 100 && [ask((__bridge AXUIElementRef)app, kAXWindowsAttribute) count] == 0; tries++) usleep(100000);
	for (id each in ask((__bridge AXUIElementRef)app, kAXWindowsAttribute)) look((__bridge AXUIElementRef)each);
	return 0;
} }
"""


class ScreenReader(unittest.TestCase):
    @live_session
    def test_it_says_the_value_of_a_slider_as_a_person_reads_it(self):
        """-6 dB is 90 percent of the way, and nobody wants to hear that."""
        with tempfile.TemporaryDirectory() as folder:
            program, source, reader = Path(folder) / "Values", Path(folder) / "reader.m", Path(folder) / "reader"
            source.write_text(READER)
            subprocess.run(["/usr/bin/env", "-u", "SDKROOT", "-u", "DEVELOPER_DIR", "/usr/bin/clang", "-fobjc-arc", "-framework", "AppKit",
                            source, "-o", reader], check=True)
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Values", *UI_DEPS))
            (program / "Main.btrc").write_text(PROGRAM)
            result = build(program, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            app = subprocess.Popen([result.executable], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                   env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
            try:
                heard = []
                for step in ("shown", "changed", "end"):
                    asked = subprocess.run([reader, str(app.pid)], capture_output=True, text=True, timeout=60)
                    if asked.returncode == 3:
                        self.skipTest("the system lets this program ask nothing: Accessibility in the settings of the Mac allows it")
                    heard.append(asked.stdout.splitlines())
                    app.stdin.write(f"{step}\n")
                    app.stdin.flush()
                    self.assertEqual(app.stdout.readline(), f"{step}\n")
                app.wait(timeout=30)
            finally:
                app.kill()
                app.communicate()
        self.assertEqual(heard, [["Gain: -6 dB", "Share: 50%"], ["Gain: -12.5 dB", "Share: 25%"], ["Gain: -12.5 dB", "Share: 25%"]])


if __name__ == "__main__":
    unittest.main()
