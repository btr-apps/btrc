"""The texts of a row stand on one line, on every display, and the backend is asked for that once."""

import unittest

import test_appkit_input
import test_stdlib_ui
import test_ui_contract
from native_macos import live_session

# A backend whose controls have their texts at other places than in the middle, and none of them on a whole pixel.
STATED = test_ui_contract.RENEWED[:test_ui_contract.RENEWED.index("void main()")].replace(
    "import Library.UI.Layout.{", "import Library.UI.Items.ItemLayout;\nimport Library.UI.Layout.{").replace(
    "ITextMeasurer texts { get => DrawnTextMeasurer(); }", "ITextMeasurer texts { get; private set; } = Stated();").replace("class Told", """class Stated implements ITextMeasurer {
	public i64 questions = 0;
	const DrawnTextMeasurer drawn = DrawnTextMeasurer();
	public Stated() {}
	@ui public f64 textScale { get => 1.0; }
	@ui public Size sizeOfControl(ViewTree tree, Handle<View> control) {
		ControlKind kind = tree.kindOf(control);
		return Size(60.0, kind == ControlKind.Button ? 28.0 : kind == ControlKind.TextField ? 22.0 : 25.0);
	}
	@ui public TextExtent measure(Handle<View> label, string text, TextFont font) { return self.drawn.measure(label, text, font); }
	@ui public f64? baselineOf(ViewTree tree, Handle<View> control, f64 height) {
		self.questions += 1;
		ControlKind kind = tree.kindOf(control);
		return kind == ControlKind.Label ? height * 0.77 : kind == ControlKind.Button ? 18.6 : kind == ControlKind.TextField ? 15.3 : null;
	}
	@ui public i64 countLines(Handle<View> label, string text, TextFont font, f64 width) { return self.drawn.countLines(label, text, font, width); }
}

class Told""", 1) + """
Rect placeOf(UISession session, View view) {
	return session.host.layout.frame.rectOf(session.tree, view.handle) || Rect();
}

/// Where the text of `view` stands in the window, or its middle when it has no such place.
f64 lineOf(UISession session, View view, f64 scale) {
	Rect place = placeOf(session, view);
	f64? told = session.host.layout.baselineOf(session.tree, view.handle);
	if (told == null && !session.tree.textOf(view.handle).contains("\\n")) {
		f64? raw = session.backend.texts.baselineOf(session.tree, view.handle, place.height);
		told = raw != null ? Math.round(raw * scale) / scale : null;
	}
	return place.y + (told || 0.5 * place.height);
}

"""

ROWS = STATED + """
void show(f64 scale, f64 height, LayoutAlign align) {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 600.0, 200.0, 60.0);
	try {
		session.dispatchEvent(UISyntheticEvent.SetScale(scale));
		State<string> text = State("");
		View name = UI.label("Name");
		View title = UI.label("Title").font(Font.LargeTitle);
		View field = UI.textField(text, "Name");
		View find = UI.button(session.commands.action("find", "Find", () => {}));
		View words = UI.label("two\\nlines");
		View row = UI.row([name, title, field, find, words], align = align);
		if (height > 0.0) {
			row.height(height);
		}
		UI.window("Rows", 600.0, 200.0).body(UI.column([row])).mount(session.host);
		session.sync();
		f64 pixel = 1.0 / scale;
		f64 line = lineOf(session, name, scale);
		bool isOne = true;
		for view in [title, field, find] {
			isOne = isOne && Math.abs(lineOf(session, view, scale) - line) < 0.001;
		}
		Rect whole = placeOf(session, row);
		bool isMiddle = Math.abs(lineOf(session, words, scale) - whole.centerY) <= pixel;
		bool isInside = true;
		for view in [name, title, field, find, words] {
			Rect place = placeOf(session, view);
			isInside = isInside && place.y >= whole.y - 0.001 && place.bottom <= whole.bottom + 0.001;
		}
		Console.print(f"{scale}: one line {isOne}, two lines in the middle {isMiddle}, inside {isInside}");
	} finally { session.close(); }
}

void main() {
	Vector<f64> scales = [1.0, 1.25, 1.5, 2.0, 3.0];
	for scale in scales {
		show(scale, 0.0, LayoutAlign.Baseline);
		show(scale, 61.0, LayoutAlign.Baseline);
	}
	show(2.0, 0.0, LayoutAlign.Center);
}
"""

LISTS = STATED + """
void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 300.0, 200.0, 60.0);
	try {
		StateList<string> songs = StateList<string>();
		for (i64 i = 0; i < 1000; i += 1) { songs.add(f"Song {i}"); }
		Command play = session.commands.action("play", "Play", () => {});
		View list = UI.items<string>(songs, (song) => UI.row([UI.label(song.value).grow(), UI.button(play)]), ItemLayout.Rows(40.0));
		UI.window("Songs", 300.0, 200.0).body(list).mount(session.host);
		session.sync();
		Stated? stated = backend.texts as Stated?;
		i64 first = stated != null ? stated.questions : -1;
		for (i64 i = 0; i < 100; i += 1) {
			session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, 40.0));
			session.sync();
		}
		i64 more = stated != null ? stated.questions - first : -1;
		// The person has larger texts now.
		session.measureAgain();
		session.sync();
		i64 again = stated != null ? stated.questions - first - more : -1;
		Console.print(f"asked {first} times, {more} while it scrolls, {again} for other fonts");
	} finally { session.close(); }
}
"""


# Where AppKit itself says that the texts of its views stand, in the window that it shows.
APPKIT_BINDING = test_appkit_input.BINDING.replace('sdk-header = [', 'sdk-header = [\n\t"AppKit/NSView.h", "AppKit/NSLayoutConstraint.h",').replace(
    'symbols = [', """symbols = [
	"NSWindow.contentView", "NSView.viewWithTag:", "NSView.superview", "NSView.frame", "NSView.convertRect:toView:", "NSView.alignmentRectForFrame:",
	"NSView.firstBaselineOffsetFromTop",""").replace("[native.bindings.resources]", """[native.bindings.resources]
NSView = { types = ["NSView"] }""")

APPKIT = """
void use(AppKitBackend backend, UISession session) {
	State<string> text = State("");
	View device = UI.picker(session.commands.choice("device", "Device", ["One", "Two"]));
	View find = UI.button(session.commands.action("find", "Find", () => {}));
	View row = UI.row([UI.label("Name"), UI.label("T").font(Font.LargeTitle), UI.textField(text, "Name").width(40.0), find, device]);
	UI.window("Rows", WIDTH, HEIGHT).body(UI.column([row])).mount(session.host);
	session.sync();
	NSApplication? app = NSApplication_sharedApplication();
	NSArray? windows = app != null ? NSApplication_windows(app) : null;
	NSWindow? first = windows != null && NSArray_count(windows) > 0 ? NSArray_objectAtIndex(windows, 0) : null;
	NSView? root = first != null ? NSWindow_contentView(first) : null;
	if (root == null) { throw StateError("no window"); }
	Vector<f64> lines = [];
	for (i64 tag = 1; tag < 40; tag += 1) {
		NSView? view = NSView_viewWithTag(root, tag);
		NSView? around = view != null ? NSView_superview(view) : null;
		f64 offset = view != null ? NSView_firstBaselineOffsetFromTop(view) : 0.0;
		if (view != null && around != null && offset > 0.0) {
			CGRect place = NSView_convertRect_toView(around, NSView_alignmentRectForFrame(view, NSView_frame(view)), null);
			lines.push(place.origin.y + place.size.height - offset);
		}
	}
	f64 least = Math.inf();
	f64 most = 0.0;
	for line in lines {
		least = Math.min(least, line);
		most = Math.max(most, line);
	}
	Console.print(f"{lines.length} texts, {most - least <= 0.5 ? "on one line" : f"at {lines}"}");
}
"""


class Baselines(test_stdlib_ui.UiProgram):
    def test_the_texts_of_a_row_stand_on_one_line(self):
        """Whatever is around them, at every scale and in a row that is higher. What has more lines is in the middle, and nothing leaves the row."""
        right = "one line true, two lines in the middle true, inside true"
        self.assertEqual(self._run_ui_prog(ROWS), [
            f"{scale}: {right}" for scale in ("1", "1.25", "1.5", "2", "3") for _ in range(2)] + ["2: one line false, two lines in the middle true, inside true"])

    def test_a_list_asks_once_for_each_kind_of_control(self):
        self.assertEqual(self._run_ui_prog(LISTS), ["asked 2 times, 0 while it scrolls, 2 for other fonts"])

    @live_session
    def test_appkits_own_texts_stand_on_one_line(self):
        self.assertEqual(test_appkit_input.lines_of(APPKIT, APPKIT_BINDING), ["5 texts, on one line"])


if __name__ == "__main__":
    unittest.main()
