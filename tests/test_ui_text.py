"""Labels break their text at words, to the width that their parent gives them, and the painter breaks it where the layout did.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_ui_text.py
"""

from __future__ import annotations

import functools
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import test_stdlib_ui
from native_macos import live_session

# What AppKit's own label says, for the same texts, sizes and widths.
ORACLE = """#import <AppKit/AppKit.h>
int main(int count, char **names) { @autoreleasepool {
	[NSApplication sharedApplication];
	NSArray *texts = [NSJSONSerialization JSONObjectWithData:[NSData dataWithContentsOfFile:@(names[1])] options:0 error:nil];
	double sizes[] = {11, 13, 17, 28};
	for (NSString *text in texts) for (int s = 0; s < 4; s++) {
		NSTextField *label = [NSTextField labelWithString:text];
		label.font = [NSFont systemFontOfSize:sizes[s]];
		label.lineBreakMode = NSLineBreakByWordWrapping;
		for (double width = 60; width <= 400; width += 7) {
			printf("%g ", [label.cell cellSizeForBounds:NSMakeRect(0, 0, width, 1e6)].height);
		}
		printf("\\n");
	}
} }
"""

TEXTS = ["The quick brown fox jumps over the lazy dog, and runs away.", "Donaudampfschifffahrtsgesellschaft und mehr",
         "吾輩は猫である。名前はまだ無い。どこで生れたかとんと見当がつかぬ。", "ภาษาไทยเป็นภาษาที่มีระดับเสียงของคำแน่นอน",
         "الخط العربي هو فن وتصميم الكتابة في مختلف اللغات", "हिन्दी विश्व की एक प्रमुख भाषा है और भारत की राजभाषा है",
         "smile 😀 and 👨‍👩‍👧 family with words after it", "one\ntwo\n\nthree four five\n",
         "Mixed 日本語 and English-hyphenated words; e.g. https://example.com/a/very/long/path?x=1"]

APPKIT = """import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.System.{Env, File};
import Library.UI.Backends.AppKitBackend;
import Library.UI.Layout.TextMeasurer;
import Library.UI.ThemeCatalog;
import Library.UI.View.View;

void main() {
	AppKitBackend backend = AppKitBackend();
	try {
		ITextMeasurer texts = backend.texts;
		Vector<f64> sizes = [11.0, 13.0, 17.0, 28.0];
		for text in JSON.asArray(JSON.parse(File.readText(Env.getOr("TEXTS", "")))) || [] {
			string shown = JSON.asString(text) || "";
			for size in sizes {
				TextExtent whole = texts.measure(Handle(1), shown, TextFont(size));
				string heights = "";
				for (f64 width = 60.0; width <= 400.0; width += 7.0) {
					// A label has 2 points of room on each side of its text.
					i64 lines = width - 4.0 < whole.width ? texts.countLines(Handle(1), shown, TextFont(size), width - 4.0) : whole.lines;
					heights = f"{heights}{whole.heightOf(lines)} ";
				}
				Console.print(heights);
			}
		}
	} finally { backend.close(); }
}
"""

# The values that a screen reader hears: from the tree, and from the controls of AppKit where `ASK` reads those.
VALUES = """import Library.Commands.{Commands, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.State;
IMPORTS
import Library.UI.ThemeCatalog;
import Library.UI.Tree.{Session, ValueText};
import Library.UI.View.{UI, View};

void main() {
	Commands commands = Commands();
	Parameter gain = commands.number("gain", "Gain", -6.0, min = -60.0, max = 12.0, unit = Unit.Decibels);
	State<f64> size = State(12.0);
	State<f64> share = State(0.5);
	OPEN
	try {
		ATTACHED
		Vector<View> values = [UI.slider(gain), UI.slider(size, 8.0, 40.0), UI.slider(share)];
		UI.window("Values", 300, 200).body(UI.column([values[0], values[1], values[2]])).mount(session.host);
		session.sync();
		string first = "";
		for each in values { first = f"{first}[{ASK}]"; }
		Console.print(first);
		session.host.dispatchSlider(values[0].handle, 1.0, true);
		size.value = 20.0;
		share.value = 0.75;
		session.sync();
		string then = "";
		for each in values { then = f"{then}[{ASK}]"; }
		Console.print(then);
	} finally { session.close(); }
	END
}
"""


class Text(test_stdlib_ui.UiProgram):
    def values(self, imports: str, opened: str, ask: str, attached: str = "", end: str = "") -> list[str]:
        words = {"IMPORTS": imports, "OPEN": opened, "ATTACHED": attached, "ASK": ask, "END": end}
        return self._run_ui_prog(functools.reduce(lambda text, word: text.replace(word, words[word]), words, VALUES))

    @live_session
    def test_appkit_breaks_where_the_layout_does(self):
        """The system's label is asked for the same texts by a program of its own."""
        with TemporaryDirectory() as folder:
            texts, source, oracle = Path(folder) / "texts.json", Path(folder) / "oracle.m", Path(folder) / "oracle"
            texts.write_text(json.dumps(TEXTS))
            source.write_text(ORACLE)
            subprocess.run(["/usr/bin/env", "-u", "SDKROOT", "-u", "DEVELOPER_DIR", "/usr/bin/clang", "-fobjc-arc", "-framework",
                            "AppKit", source, "-o", oracle], check=True)
            system = subprocess.run([oracle, texts], check=True, capture_output=True, text=True, timeout=60).stdout.splitlines()
            ours = self._run_ui_prog(APPKIT, env_extra={"TEXTS": str(texts)})
        self.assertEqual(len(system), 4 * len(TEXTS))
        self.assertEqual(ours, system)


if __name__ == "__main__":
    unittest.main()
