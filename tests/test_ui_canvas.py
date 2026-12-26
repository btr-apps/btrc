"""The shapes of a canvas and the places of a picture, pixel by pixel in the software painter, and on AppKit beside it.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_canvas.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui
from native_macos import live_macos

HEAD = """import Library.Core.Reactive.State;
import Library.Geometry.{Point, Rect};
import Library.Image.{Color, Image};
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{Canvas, ImageFit, UI, View};

/// The picture of the window, a sign for each pixel: `.` where the color behind is seen, `#` for `ink`, and `+` for a mix.
void draw(string name, UISession session, Color ink) {
	FrameBuffer frame = FrameBuffer();
	session.sync();
	session.captureFrame(frame);
	Image seen = frame.copy();
	Color behind = themeColor(ThemeMode.Dark, Ink.Canvas);
	Console.print(name);
	for (i64 y = 0; y < seen.height; y += 1) {
		string line = "";
		for (i64 x = 0; x < seen.width; x += 1) {
			Color now = seen.colorAt(x, y);
			line += now == behind ? "." : now == ink ? "#" : "+";
		}
		Console.print(line);
	}
}
"""

SHAPES = HEAD + """
void show(string name, i64 width, i64 height, @ui Function<void(Canvas)> paint, f64 scale = 1.0) {
	UISession session = UISession.headless(width, height, 120.0, backingScale = scale);
	try {
		UI.window("Canvas", f64(width), f64(height)).body(UI.canvas(paint)).mount(session.host);
		draw(name, session, themeColor(ThemeMode.Dark, Ink.Accent));
	} finally { session.close(); }
}

void main() {
	show("box", 8, 5, (canvas) => { canvas.fill(Rect(1.0, 1.0, 5.0, 3.0), Ink.Accent); });
	show("outline", 8, 5, (canvas) => { canvas.outline(Rect(1.0, 0.0, 6.0, 5.0), Ink.Accent); });
	show("round", 8, 8, (canvas) => { canvas.fill(canvas.bounds, Ink.Accent, radius = 4.0); });
	show("lines", 8, 6, (canvas) => {
		canvas.line(Point(1.0, 1.5), Point(7.0, 1.5), Ink.Accent);
		canvas.line(Point(3.0, 3.0), Point(3.0, 6.0), Ink.Accent, 2.0);
	});
	show("slanted", 8, 8, (canvas) => { canvas.line(Point(0.0, 0.0), Point(8.0, 8.0), Ink.Accent, 3.0); });
	show("cut off", 6, 3, (canvas) => { canvas.fill(Rect(-5.0, 1.0, 100.0, 100.0), Ink.Accent); });
	MemoryRange<f32> peaks = MemoryRange.allocate<f32>(16);
	peaks[4] = 0.5;
	peaks[9] = -1.0;
	show("wave", 8, 8, (canvas) => { canvas.wave(peaks, canvas.bounds, Ink.Accent); });
	show("wave at two pixels for a point", 4, 4, (canvas) => { canvas.wave(peaks, canvas.bounds, Ink.Accent); }, 2.0);
	show("text", 12, 9, (canvas) => { canvas.text("HH", Rect(0.0, 1.0, 9.0, 7.0), Ink.Accent); });
}
"""

FITS = HEAD + """
void main() {
	// Two red pixels beside each other.
	Color red = Color(255, 0, 0, 255);
	Image picture = Image.allocate(2, 1);
	picture.fillRect(0, 0, 2, 1, red);
	for fit in [ImageFit.Fit, ImageFit.Fill, ImageFit.Stretch, ImageFit.Pixels] {
		UISession session = UISession.headless(7, 6, 120.0);
		try {
			UI.window("Picture", 7, 6).body(UI.image(picture, fit).grow()).mount(session.host);
			draw(f"{fit}", session, red);
		} finally { session.close(); }
	}
	// A red pixel and a transparent one, four times as large, over a color.
	picture.fillRect(1, 0, 1, 1, Color(0, 0, 0, 0));
	UISession session = UISession.headless(8, 4, 120.0);
	try {
		UI.window("Picture", 8, 4).body(UI.image(picture, ImageFit.Pixels).background(Ink.Accent).grow()).mount(session.host);
		draw("one pixel stays one, and the background is seen", session, red);
	} finally { session.close(); }
}
"""

# The same window on AppKit and in the software painter, at two pixels for a point. Each blends the edges in its own way, so a
# pixel is compared if those around it have its color, and a text by where it has ink. macOS smooths every picture in a capture,
# also one with ImageFit.Pixels, so of that one only the place is checked here, and not that it has hard edges on the screen.
APPKIT = HEAD + """import Library.Testing.Measure;
import Library.UI.Backends.{AppKitBackend, AppKitWindow};
import Library.UI.Theme;

const f64 WIDE = 96.0;
const f64 HIGH = 64.0;
/// How far around a pixel others have to have its color.
const i64 NEAR = 2;

i64 apart(Color a, Color b) {
	return Math.max(Math.max(Math.abs(i64(a.r) - i64(b.r)), Math.abs(i64(a.g) - i64(b.g))), Math.abs(i64(a.b) - i64(b.b)));
}

/// The painter's own colors for both, since AppKit has those of the system without it.
Theme same() {
	Theme theme = Theme();
	for ink in [Ink.Canvas, Ink.Surface, Ink.Elevated, Ink.TextPrimary, Ink.TextSecondary, Ink.Accent, Ink.Border, Ink.Danger, Ink.Warning, Ink.Success] {
		theme.color(ink, themeColor(ThemeMode.Light, ink), themeColor(ThemeMode.Dark, ink));
	}
	return theme;
}

/// Says how many pixels of AppKit's window have another color than the painter's.
void compare(string name, @ui Function<View()> body, @ui Function<void(UISession)> then) {
	FrameBuffer expected = FrameBuffer();
	FrameBuffer seen = FrameBuffer();
	UISession painted = UISession.headless(i64(WIDE), i64(HIGH), 120.0, backingScale = 2.0);
	try {
		UI.window(name, WIDE, HIGH).body(body()).mount(painted.host);
		painted.sync();
		then(painted);
		painted.captureFrame(expected);
	} finally { painted.close(); }
	onAppKit(name, body(), (session) => {
		then(session);
		session.captureFrame(seen);
	});
	i64 compared = 0;
	i64 wrong = 0;
	string first = "";
	for (i64 y = NEAR; y < expected.surface.height - NEAR; y += 1) {
		for (i64 x = NEAR; x < expected.surface.width - NEAR; x += 1) {
			if (!isEven(expected.surface, x, y)) {
				continue;
			}
			compared += 1;
			if (apart(expected.surface.colorAt(x, y), seen.surface.colorAt(x, y)) > 3) {
				wrong += 1;
				first = first.isEmpty ? f", first at {x} {y}: {expected.surface.colorAt(x, y)} is {seen.surface.colorAt(x, y)}" : first;
			}
		}
	}
	Console.print(f"{name}: {wrong} wrong{first}, most compared {compared > 192 * 128 / 2}");
}

/// Whether a pixel has the color of those around it.
bool isEven(Image image, i64 x, i64 y) {
	Color here = image.colorAt(x, y);
	for (i64 row = y - NEAR; row <= y + NEAR; row += 1) {
		for (i64 column = x - NEAR; column <= x + NEAR; column += 1) {
			if (image.colorAt(column, row) != here) {
				return false;
			}
		}
	}
	return true;
}

void onAppKit(string name, View body, @ui Function<void(UISession)> use) {
	AppKitWindow window = AppKitWindow.create(name, ThemeMode.Dark);
	try {
		window.setContentSize(WIDE, HIGH);
		AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
		try {
			backend.attachWindow(window);
			UISession session = UISession.withBackend(backend, WIDE, HIGH, 120.0, backend, ThemeMode.Dark, 2.0, 128, true);
			try {
				backend.attachSession(session);
				session.useTheme(same());
				UI.window(name, WIDE, HIGH).body(body).mount(session.host);
				session.sync();
				use(session);
			} finally { session.close(); }
		} finally { backend.close(); }
	} finally { window.close(); }
}

/// How many pixels between two rows aren't the background's.
i64 inkIn(FrameBuffer frame, i64 top, i64 bottom) {
	Color behind = themeColor(ThemeMode.Dark, Ink.Canvas);
	i64 count = 0;
	for (i64 y = top; y < bottom; y += 1) {
		for (i64 x = 0; x < frame.surface.width; x += 1) {
			count += apart(frame.surface.colorAt(x, y), behind) > 64 ? 1 : 0;
		}
	}
	return count;
}

void main() {
	MemoryRange<f32> peaks = MemoryRange.allocate<f32>(64);
	peaks[4] = 0.5;
	peaks[40] = -1.0;
	// Red over green, and blue at the right, so that one that is turned over is seen.
	Image picture = Image.allocate(40, 20);
	picture.fillRect(0, 0, 40, 10, Color(255, 0, 0, 255));
	picture.fillRect(0, 10, 40, 10, Color(0, 160, 0, 255));
	picture.fillRect(30, 0, 10, 20, Color(0, 0, 255, 255));

	compare("shapes", () => UI.canvas((canvas) => {
		canvas.fill(Rect(2.0, 2.0, 20.0, 9.0), Ink.Accent);
		canvas.fill(Rect(26.0, 2.0, 20.0, 12.0), Ink.Danger, radius = 5.0);
		canvas.fill(Rect(50.0, 2.0, 12.0, 12.0), Ink.Success, radius = 40.0);
		canvas.outline(Rect(2.0, 20.0, 20.0, 9.0), Ink.Accent, 2.0);
		canvas.outline(Rect(26.0, 20.0, 20.0, 12.0), Ink.Border, 1.5, 5.0);
		canvas.line(Point(50.0, 20.0), Point(90.0, 20.0), Ink.Warning, 1.0);
		canvas.line(Point(50.0, 24.0), Point(90.0, 40.0), Ink.Warning, 3.0);
		canvas.wave(peaks, Rect(2.0, 40.0, 44.0, 20.0), Ink.Accent);
		canvas.fill(Rect(80.0, 50.0, 400.0, 400.0), Ink.Success);
	}), (_session) => {});
	for fit in [ImageFit.Fit, ImageFit.Fill, ImageFit.Stretch, ImageFit.Pixels] {
		compare(f"{fit}", () => UI.image(picture, fit).grow(), (_session) => {});
	}
	State<Image?> shown = State(null);
	compare("another picture, and a wider view", () => UI.image(shown.value, ImageFit.Fit).grow(), (session) => {
		shown.value = null;
		session.sync();
		shown.value = picture;
		session.sync();
	});

	compare("a picture and a line on another display", () => UI.canvas((canvas) => {
		canvas.picture(picture, Rect(4.0, 4.0, 60.0, 30.0));
		canvas.line(Point(0.0, 50.0), Point(96.0, 50.0), Ink.Accent, 5.0);
	}), (session) => { session.dispatchEvent(UISyntheticEvent.SetScale(3.0)); });

	State<string> word = State("LLL");
	onAppKit("text", UI.canvas((canvas) => { canvas.text(word.value, Rect(4.0, 10.0, 60.0, 40.0), Ink.TextPrimary, Font.LargeTitle); }), (session) => {
		FrameBuffer frame = FrameBuffer();
		session.captureFrame(frame);
		// The feet of an L are at the bottom, and its letters are in the middle of the area.
		i64 upper = inkIn(frame, 0, 60);
		i64 lower = inkIn(frame, 60, 128);
		Console.print(f"text: upright {upper > 0 && lower > upper}, above {inkIn(frame, 0, 20)}, below {inkIn(frame, 100, 128)}");
		word.value = "";
		session.sync();
		session.captureFrame(frame);
		Console.print(f"no text: {inkIn(frame, 0, 128)}");
	});

	State<f64> at = State(0.0);
	View moving = UI.canvas((canvas) => {
		for (f64 y = 0.0; y < 64.0; y += 0.25) { canvas.fill(Rect(at.value, y, 1.0, 1.0), Ink.Accent); }
		canvas.text("Volume", Rect(4.0, 4.0, 50.0, 20.0));
		canvas.text("Pan", Rect(4.0, 24.0, 50.0, 20.0));
		canvas.picture(picture, Rect(60.0, 4.0, 20.0, 20.0));
	});
	onAppKit("moving", moving, (session) => {
		FrameBuffer frame = FrameBuffer();
		i64 made = 0;
		for (f64 x = 1.0; x < 42.0; x += 1.0) {
			i64 before = Measure.allocations();
			at.value = x;
			session.sync();
			session.captureFrame(frame);
			made = Measure.allocations() - before;
		}
		i64 before = Measure.allocations();
		session.captureFrame(frame);
		made -= Measure.allocations() - before;
		Console.print(f"a line that moves: {made} allocations, {frame.surface.colorAt(83, 60) == themeColor(ThemeMode.Dark, Ink.Accent)}");
	});
}
"""


class Painting(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def pictures(self, code: str) -> dict[str, list[str]]:
        """The lines of each picture under its name."""
        found: dict[str, list[str]] = {}
        for line in self._run_ui_prog(code):
            if set(line) <= set(".#+"):
                found[name].append(line)
            else:
                name = line
                found[name] = []
        return found

    def test_the_shapes_of_a_canvas(self):
        self.maxDiff = None
        self.assertEqual(self.pictures(SHAPES), {
            "box": ["........", ".#####..", ".#####..", ".#####..", "........"],
            "outline": [".######.", ".#....#.", ".#....#.", ".#....#.", ".######."],
            "round": [".++++++.", "++####++", "+######+", "+######+", "+######+", "+######+", "++####++", ".++++++."],
            "lines": ["........", ".######.", "........", "..##....", "..##....", "..##...."],
            "slanted": ["##+.....", "###+....", "+###+...", ".+###+..", "..+###+.", "...+###+", "....+###", ".....+##"],
            "cut off": ["......", "######", "######"],
            # The peaks are in the middle of 16, so one is half as high as the view and one as high. Silence is one pixel high.
            "wave": ["....#...", "....#...", "..#.#...", "++#+#+++", "++#+#+++", "..#.#...", "....#...", "....#..."],
            "wave at two pixels for a point": [
                "....#...", "....#...", "..#.#...", "++#+#+++", "++#+#+++", "..#.#...", "....#...", "....#..."],
            "text": ["............", "#...#.#.....", "#...#.#.....", "#...#.#.....", "#####.###...", "#...#.#.....", "#...#.#.....",
                     "#...#.#.....", "............"],
        })

    def test_a_picture_goes_where_its_fit_says(self):
        self.maxDiff = None
        self.assertEqual(self.pictures(FITS), {
            "ImageFit.Fit": ["......."] + ["#######"] * 4 + ["......."],
            "ImageFit.Fill": ["#######"] * 6,
            "ImageFit.Stretch": ["#######"] * 6,
            "ImageFit.Pixels": ["......."] * 2 + [".######"] * 3 + ["......."],
            "one pixel stays one, and the background is seen": ["####++++"] * 4,
        })

    @live_macos
    def test_appkit_shows_the_same(self):
        self.maxDiff = None
        self.assertEqual(self._run_ui_prog(APPKIT), [
            # A drawing makes one object, however many shapes it has: that of the binding for the context which Core Animation gives.
            f"{name}: 0 wrong, most compared true" for name in (
                "shapes", "ImageFit.Fit", "ImageFit.Fill", "ImageFit.Stretch", "ImageFit.Pixels", "another picture, and a wider view",
                "a picture and a line on another display")
        ] + ["text: upright true, above 0, below 0", "no text: 0", "a line that moves: 1 allocations, true"])


if __name__ == "__main__":
    unittest.main()
