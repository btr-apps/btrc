"""The shapes of a canvas and the places of a picture, pixel by pixel in the software painter.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_canvas.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui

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


class Painting(test_stdlib_ui.UiProgram):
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


if __name__ == "__main__":
    unittest.main()
