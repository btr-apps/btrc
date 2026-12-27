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

BREAKS = """import Library.Core.Text.Unicode;
import Library.UI.Layout.TextLines;

string broken(string text, i64 columns) {
	string shown = "";
	i64 at = 0;
	while (at >= 0) {
		TextLine line = textLineAt(text, at, columns);
		shown = f"{shown}{at == 0 ? "" : "|"}{text.slice(line.start, line.end)}";
		at = line.next;
	}
	return f"{columns}: {shown}, {countTextLines(text, columns)}";
}

/// What is wrong with the lines of `text`, or an empty text: letters are lost, a line is too wide, or it ends within a letter.
string faults(string text, i64 columns) {
	Vector<i64> letters = Unicode.graphemeBoundaries(text);
	i64 at = 0;
	i64 seen = 0;
	while (at >= 0) {
		TextLine line = textLineAt(text, at, columns);
		if (line.start != at || line.end < at || (line.next >= 0 && line.next <= at)) { return f"{columns}: the line at {at} goes from {line.start} to {line.end} and on to {line.next}"; }
		if (!text.slice(seen, line.start).trim().isEmpty) { return f"{columns}: lost before {at}"; }
		i64 from = -1;
		i64 to = -1;
		for (i64 i = 0; i < letters.length; i += 1) {
			from = letters[i] == line.start ? i : from;
			to = letters[i] == line.end ? i : to;
		}
		if (to < 0) { return f"{columns}: ends within a letter at {line.end}"; }
		if (line.columns > columns && to - from > 1) { return f"{columns}: {line.columns} wide at {at}"; }
		seen = line.end;
		at = line.next;
	}
	return text.slice(seen, text.length).trim().isEmpty ? "" : f"{columns}: lost at the end";
}

void main() {
	Vector<(string, i64)> cases = [
		("The quick brown fox", 100), ("The quick brown fox", 10), ("The quick brown fox", 9), ("The quick brown fox", 8),
		("a Donaudampfschiff", 6), ("吾輩は猫である。名前", 8), ("吾輩は猫である。名前", 14), ("「猫」「犬」", 6), ("ちょっと", 2), ("한국어 텍스트", 8),
		("Tokyo 東京 is", 8), ("well-known -x", 6), ("https://a.example/b/c", 10), ("one\\n\\ntwo\\n", 10), ("a   b  ", 2), ("", 5), ("abc", 0)
	];
	for pair in cases {
		var (text, columns) = pair;
		Console.print(broken(text, columns));
	}
	Vector<string> texts = [
		"The quick brown fox jumps over the lazy dog, and runs away.", "吾輩は猫である。名前はまだ無い。どこで生れたかとんと見当がつかぬ。", "ภาษาไทยเป็นภาษาที่มีระดับเสียง",
		"الخط العربي هو فن وتصميم الكتابة", "हिन्दी विश्व की एक प्रमुख भाषा है", "👨‍👩‍👧👨‍👩‍👧 family 🇩🇪🇫🇷🇯🇵 e\\u{301}e\\u{301}e\\u{301}", "  two  spaces \\t and a tab\\r\\nand a line "
	];
	i64 checked = 0;
	for text in texts {
		for (i64 columns = 0; columns <= 80; columns += 1) {
			string fault = faults(text, columns);
			if (!fault.isEmpty) { Console.print(f"{text}: {fault}"); }
			checked += 1;
		}
	}
	Console.print(f"{checked} checked");
}
"""

LABELS = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateList};
import Library.Geometry.Rect;
import Library.Image.Image;
import Library.Testing.Measure;
import Library.UI.ControlCatalog;
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.Items.ItemLayout;
import Library.UI.Layout.{GridTrack, LayoutAlign, LayoutEngine, TextMeasurer};
import Library.UI.ThemeCatalog;
import Library.UI.Tree.{Session, ViewTree};
import Library.UI.View.{UI, View};

const string WORDS = "The quick brown fox jumps over the lazy dog";

Rect frameOf(UISession session, View view) {
	return session.host.layout.frame.rectOf(session.tree, view.handle) || Rect(0.0, 0.0, 0.0, 0.0);
}

/// How many lines of ink the picture has within `area`, and whether there's ink outside of it. `empty` has no text.
(i64, bool) inkLines(FrameBuffer picture, FrameBuffer empty, Rect area) {
	Image image = picture.surface;
	i64 lines = 0;
	bool wasInk = false;
	bool isOutside = false;
	for (i64 y = 0; y < image.height; y += 1) {
		bool isInk = false;
		for (i64 x = 0; x < image.width; x += 1) {
			if (image.pixelAt(x, y) != empty.surface.pixelAt(x, y)) {
				bool isInside = f64(x) >= area.x && f64(x) < area.right && f64(y) >= area.y && f64(y) < area.bottom;
				isInk = isInk || isInside;
				isOutside = isOutside || !isInside;
			}
		}
		lines += isInk && !wasInk ? 1 : 0;
		wasInk = isInk;
	}
	return (lines, isOutside);
}

/// Counts what the layout asks.
class Counted implements ITextMeasurer {
	public i64 measured = 0;
	public i64 counted = 0;
	const DrawnTextMeasurer drawn = DrawnTextMeasurer();
	public Counted() {}
	@ui public f64 textScale { get => 1.0; }
	@ui public Size sizeOfControl(ViewTree tree, Handle<View> control) { return self.drawn.sizeOfControl(tree, control); }
	@ui public TextExtent measure(Handle<View> label, string text, TextFont font) { self.measured += 1; return self.drawn.measure(label, text, font); }
	@ui public f64? baselineOf(ViewTree tree, Handle<View> control, f64 height) { return self.drawn.baselineOf(tree, control, height); }
	@ui public i64 countLines(Handle<View> label, string text, TextFont font, f64 width) { self.counted += 1; return self.drawn.countLines(label, text, font, width); }
}

void asked() {
	Counted texts = Counted();
	ViewTree tree = ViewTree(8);
	LayoutEngine layout = LayoutEngine(8, texts);
	Handle<View> root = tree.createNode(ControlKind.Grid);
	Vector<Handle<View>> labels = [];
	for (i64 i = 0; i < 3; i += 1) {
		Handle<View> label = tree.createNode(ControlKind.Label);
		tree.setText(label, WORDS);
		tree.appendChild(root, label);
		labels.push(label);
	}
	Vector<(string, @ui Function<f64()>)> steps = [
		("first", () => 200.0), ("the same", () => 200.0), ("narrower", () => 150.0), ("wide enough", () => 600.0), ("wider", () => 700.0), ("as before", () => 150.0),
		("another text", () => { tree.setText(labels[1], "Short"); return 150.0; }), ("another font", () => { tree.setFont(labels[0], TextFont(20.0)); return 150.0; }),
		("a limit", () => { tree.setMostLines(labels[0], 1); return 150.0; }), ("another color", () => { tree.setOpacity(labels[0], 0.5); return 150.0; })
	];
	string told = "";
	for step in steps {
		var (name, change) = step;
		f64 width = change();
		i64 measured = texts.measured;
		i64 counted = texts.counted;
		layout.solve(tree, root, width, 400.0);
		told = f"{told}{name} {texts.measured - measured}+{texts.counted - counted}, ";
	}
	Console.print(told);
}

/// Shows `content` in a window of `width` and prints the frames of `views`.
void place(string name, View content, f64 width, Vector<View> views) {
	UISession session = UISession.headless(1000, 300, 60.0);
	try {
		UI.window("Text", 1000, 300).body(content).mount(session.host);
		session.dispatchEvent(UISyntheticEvent.Resize(width, 300.0));
		session.sync();
		string told = "";
		for view in views {
			Rect at = frameOf(session, view);
			told = f"{told} {at.x},{at.y} {at.width}x{at.height}";
		}
		Console.print(f"{name}:{told}");
	} finally { session.close(); }
}

void main() {
	View words = UI.label(WORDS);
	View after = UI.label("After");
	UISession session = UISession.headless(400, 300, 60.0);
	try {
		UI.window("Text", 400, 300).body(UI.column([words, after])).mount(session.host);
		Vector<f64> widths = [400.0, 300.0, 200.0, 100.0, 60.0, 4.0, 1.0, 400.0];
		for width in widths {
			session.dispatchEvent(UISyntheticEvent.Resize(width, 300.0));
			session.sync();
			Rect at = frameOf(session, words);
			Console.print(f"{width}: {at.width} x {at.height}, then {frameOf(session, after).y}");
		}
		i64 before = Measure.allocations();
		for (i64 i = 0; i < 200; i += 1) {
			session.dispatchEvent(UISyntheticEvent.Resize(f64(60 + i), 300.0));
			session.sync();
		}
		Console.print(f"{Measure.allocations() - before} allocations in 200 sizes");
	} finally { session.close(); }

	// What is painted has as many lines as were measured, also when they're cut.
	FrameBuffer picture = FrameBuffer();
	FrameBuffer empty = FrameBuffer();
	Vector<(f64, i64)> cuts = [(200.0, 0), (120.0, 0), (120.0, 2), (120.0, 1), (60.0, 3)];
	for cut in cuts {
		var (width, most) = cut;
		UISession one = UISession.headless(300, 240, 60.0);
		try {
			State<string> text = State(WORDS);
			View label = UI.label(text.value).width(width).align(LayoutAlign.Start);
			if (most > 0) { label.lines(most); }
			UI.window("Text", 300, 240).body(UI.column([label])).mount(one.host);
			one.sync();
			one.captureFrame(picture);
			Rect at = frameOf(one, label);
			text.value = "";
			one.sync();
			one.captureFrame(empty);
			var (lines, isOutside) = inkLines(picture, empty, at);
			Console.print(f"{at.width} wide, most {most}: {at.height} high, {lines} lines of ink, outside {isOutside}");
		} finally { one.close(); }
	}

	// Labels of a row share its room, and what isn't text keeps its width.
	View short = UI.label("Name");
	View long = UI.label(WORDS);
	View other = UI.label("Another text of this row");
	View button = UI.progress(0.5);
	place("a wide row", UI.row([short, long, button]), 600.0, [short, long, button]);
	short = UI.label("Name");
	long = UI.label(WORDS);
	button = UI.progress(0.5);
	place("a narrow row", UI.row([short, long, button]), 300.0, [short, long, button]);
	short = UI.label("Name");
	long = UI.label(WORDS);
	place("two texts in columns", UI.row([UI.column([short, long]), UI.column([other])]), 300.0, [short, long, other]);
	short = UI.label("Name");
	long = UI.label(WORDS);
	place("a grid", UI.grid([GridTrack.auto(), GridTrack.auto(), GridTrack.fr(1.0)], [short, long]), 200.0, [short, long]);
	asked();
	rows();
}

/// Rows as high as their text, in a list that gets narrower.
void rows() {
	StateList<string> notes = StateList<string>();
	for (i64 i = 0; i < 1000; i += 1) { notes.add(i % 2 == 0 ? f"Note {i}" : f"Note {i}: {WORDS}"); }
	UISession session = UISession.headless(500, 200, 60.0);
	try {
		UI.window("Notes", 500, 200).body(UI.items<string>(notes, (note) => UI.label(note.value), ItemLayout.FittedRows(20.0), margin = 0.0)).mount(session.host);
		Vector<f64> widths = [500.0, 200.0, 120.0, 500.0];
		for width in widths {
			session.dispatchEvent(UISyntheticEvent.Resize(width, 200.0));
			session.sync();
			string told = "";
			i64 shown = 0;
			for node in session.inspectTree() {
				if (node.kind == ControlKind.Label && shown < 4) { told = f"{told} {node.frame.y}+{node.frame.height}"; shown += 1; }
			}
			Console.print(f"notes {width} wide:{told}");
		}
	} finally { session.close(); }
}
"""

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

# AppKit's label is only as wide as its longest line, unless something fills all of its place, such as a menu. Both look the same.
SAME = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.State;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// Pictures of the texts of `changes`, one after the other, each at all `widths`.
Vector<FrameBuffer> shown(bool hasMenu, Vector<string> changes, Vector<f64> widths) {
	Vector<FrameBuffer> pictures = [];
	State<string> text = State(changes[0]);
	AppKitWindow window = AppKitWindow.create("Text", ThemeMode.Dark);
	try {
		window.setContentSize(400.0, 300.0);
		window.show();
		AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
		try {
			backend.attachWindow(window);
			UISession session = UISession.withBackend(backend, 400.0, 300.0, 60.0, backend, ThemeMode.Dark, 1.0, 128, true);
			try {
				backend.attachSession(session);
				Vector<View> labels = [UI.label(text.value), UI.label(text.value).lines(2), UI.label(text.value).font(Font.Title).height(50.0), UI.row([UI.label("Name"), UI.label(text.value)])];
				if (hasMenu) { for label in labels { label.menu(() => []); } }
				UI.window("Text", 400, 300).body(UI.column(labels)).mount(session.host);
				for change in changes {
					text.value = change;
					for width in widths {
						window.setContentSize(width, 300.0);
						session.sync();
						FrameBuffer picture = FrameBuffer();
						session.captureFrame(picture);
						pictures.push(picture);
					}
				}
			} finally { session.close(); }
		} finally { backend.close(); }
	} finally { window.close(); }
	return pictures;
}

void main() {
	Vector<string> changes = ["The quick brown fox jumps over the lazy dog, and runs away.", "吾輩は猫である。名前はまだ無い。どこで生れたかとんと見当がつかぬ。", "Short", "الخط العربي هو فن وتصميم الكتابة في مختلف اللغات"];
	Vector<f64> widths = [400.0, 260.0, 255.0, 180.0, 90.0, 300.0];
	Vector<FrameBuffer> narrow = shown(false, changes, widths);
	Vector<FrameBuffer> whole = shown(true, changes, widths);
	i64 inked = 0;
	for (i64 i = 0; i < narrow.length; i += 1) {
		i64 other = 0;
		bool hasInk = false;
		for (i64 y = 0; y < narrow[i].height; y += 1) {
			for (i64 x = 0; x < narrow[i].width; x += 1) {
				other += narrow[i].surface.pixelAt(x, y) != whole[i].surface.pixelAt(x, y) ? 1 : 0;
				hasInk = hasInk || narrow[i].surface.pixelAt(x, y) != narrow[i].surface.pixelAt(0, narrow[i].height - 1);
			}
		}
		inked += hasInk ? 1 : 0;
		if (other > 0 || narrow[i].width != whole[i].width) { Console.print(f"{changes[i / widths.length]} at {widths[i % widths.length]}: {other} pixels differ"); }
	}
	Console.print(f"{narrow.length} pictures, {inked} with text");
}
"""

ALIGNED = """import Library.Core.Collections.Handle;
import Library.Geometry.Rect;
import Library.Image.Image;
import Library.UI.FrameBuffer;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.{Session, TextParts};
import Library.UI.View.{UI, View};

/// Where the first and the last line of the text in `area` lie.
string room(Image image, Rect area) {
	i64 above = i64(area.y);
	i64 below = i64(area.bottom);
	i64 middle = (above + below) / 2;
	return f"{sides(image, area, above, middle)}, {sides(image, area, middle, below)}";
}

string sides(Image image, Rect area, i64 top, i64 bottom) {
	i64 first = -1;
	i64 last = -1;
	for (i64 x = i64(area.x); x < i64(area.right); x += 1) {
		for (i64 y = top; y < bottom; y += 1) {
			if (image.pixelAt(x, y) != image.pixelAt(0, 0)) {
				first = first < 0 ? x : first;
				last = x;
			}
		}
	}
	i64 left = first - i64(area.x);
	i64 right = i64(area.right) - 1 - last;
	return Math.abs(left - right) <= 8 ? "middle" : left < right ? "start" : "end";
}

void main() {
	UISession session = UISession.headless(300, 300, 60.0);
	try {
		string text = "The quick brown fox jumps lazily";
		Vector<View> labels = [UI.label(text), UI.label(text).textAlign(TextAlign.Center), UI.label(text).textAlign(TextAlign.End)];
		for label in labels { label.width(220.0).height(44.0); }
		View level = UI.label("80%").font(Font.Caption).equalDigits().textAlign(TextAlign.End).width(100.0);
		View title = UI.label("Songs").heading();
		UI.window("Texts", 300, 300).body(UI.column([labels[0], labels[1], labels[2], level, title])).mount(session.host);
		session.sync();
		FrameBuffer picture = FrameBuffer();
		session.captureFrame(picture);
		for label in labels { Console.print(room(picture.surface, session.host.layout.frame.rectOf(session.tree, label.handle) || Rect())); }
		Console.print(room(picture.surface, session.host.layout.frame.rectOf(session.tree, level.handle) || Rect()));
		TextAlign? unsaid = textAlignOf(session.tree, labels[0].handle);
		Console.print(f"said {unsaid != null}, {textAlignOf(session.tree, level.handle) == TextAlign.End}");
		Console.print(f"digits {session.tree.fontOf(level.handle).hasEqualDigits}, others {session.tree.fontOf(title.handle).hasEqualDigits}");
		Console.print(f"heading {isHeading(session.tree, title.handle)}, others {isHeading(session.tree, level.handle)}");
	} finally { session.close(); }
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
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_where_a_text_breaks(self):
        self.assertEqual(self._run_ui_prog(BREAKS), [
            "100: The quick brown fox, 1", "10: The quick|brown fox, 2", "9: The quick|brown fox, 2", "8: The|quick|brown|fox, 4",
            "6: a|Donaud|ampfsc|hiff, 4", "8: 吾輩は猫|である。|名前, 3", "14: 吾輩は猫であ|る。名前, 2", "6: 「猫」|「犬」, 2",
            "2: ち|ょ|っ|と, 4", "8: 한국어|텍스트, 2", "8: Tokyo 東|京 is, 2", "6: well-|known|-x, 3",
            "10: https://|a.example/|b/c, 3", "10: one||two|, 4", "2: a|b, 2", "5: , 1", "0: a|b|c, 3", "567 checked"])

    def test_labels_are_as_high_as_their_lines(self):
        self.assertEqual(self._run_ui_prog(LABELS), [
            "400: 400 x 18, then 26", "300: 300 x 36, then 44", "200: 200 x 36, then 44", "100: 100 x 71, then 79",
            "60: 60 x 158, then 166", "4: 4 x 615, then 623", "1: 1 x 615, then 623", "400: 400 x 18, then 26",
            "0 allocations in 200 sizes",
            "200 wide, most 0: 36 high, 2 lines of ink, outside false", "120 wide, most 0: 71 high, 4 lines of ink, outside false",
            "120 wide, most 2: 36 high, 2 lines of ink, outside false", "120 wide, most 1: 18 high, 1 lines of ink, outside false",
            "60 wide, most 3: 53 high, 3 lines of ink, outside false",
            "a wide row: 0,141 33x18 41,141 347x18 396,143 140x14", "a narrow row: 0,141 33x18 41,115 111x71 160,143 140x14",
            "two texts in columns: 0,111 146x18 0,137 146x53 154,132 146x36", "a grid: 0,0 33x53 41,0 151x53",
            # Measured texts, and lines counted for a width.
            "first 3+3, the same 0+0, narrower 0+3, wide enough 0+0, wider 0+0, as before 0+0, another text 1+0, "
            "another font 1+1, a limit 0+0, another color 0+0, ",
            "notes 500 wide: 0+18 18+18 36+18 54+18", "notes 200 wide: 0+18 18+53 71+18 89+53",
            "notes 120 wide: 0+18 18+71 89+18 107+71", "notes 500 wide: 0+18 18+18 36+18 54+18"])

    def test_a_text_lies_where_the_app_says(self):
        """The lines begin at the start, lie in the middle or end at the end of the label."""
        self.assertEqual(self._run_ui_prog(ALIGNED), [
            "start, start", "middle, middle", "end, end", "end, end", "said false, true", "digits true, others false", "heading true, others false"])

    def values(self, imports: str, opened: str, ask: str, attached: str = "", end: str = "") -> list[str]:
        words = {"IMPORTS": imports, "OPEN": opened, "ATTACHED": attached, "ASK": ask, "END": end}
        return self._run_ui_prog(functools.reduce(lambda text, word: text.replace(word, words[word]), words, VALUES))

    def test_a_slider_says_its_value_as_a_person_reads_it(self):
        """A command's number with its unit, another one as the number that it is, and one from 0 to 1 as the system does."""
        said = self.values("import Library.UI.Inspection;", "UISession session = UISession.headless(300, 200, 60.0);",
                           "valueTextOf(session.host, each.handle)")
        self.assertEqual(said, ["[-6 dB][12][]", "[12 dB][20][]"])

    @live_session
    def test_voiceover_hears_what_a_slider_says(self):
        said = self.values("import Library.UI.Backends.{AppKitBackend, AppKitReader};",
                           "AppKitBackend backend = AppKitBackend(ThemeMode.Dark);\n\ttry {\n"
                           "\tUISession session = UISession.withBackend(backend, 300.0, 200.0, 60.0);",
                           'backend.shown.valueTextOf(each.handle) || ""', "backend.attachSession(session);", "} finally { backend.close(); }")
        self.assertEqual(said, ["[-6 dB][12][]", "[12 dB][20][]"])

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

    @live_session
    def test_a_label_of_appkit_is_as_wide_as_its_longest_line(self):
        self.assertEqual(self._run_ui_prog(SAME), ["24 pictures, 24 with text"])


if __name__ == "__main__":
    unittest.main()
