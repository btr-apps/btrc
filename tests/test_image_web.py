"""Image codecs and resize give way between pictures in a single-threaded Chrome page.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_image_web
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from tests.test_ui_web import PICTURES, WindowTest  # noqa: E402

IMAGE_WORK = """import Library.Commands.Commands;
import Library.Core.Concurrency.{JobQueue, Thread};
import Library.Image.{CFAPattern, ColorSpace, Image, JPEGCodec, PixelFormat, PNGCodec, QOICodec, RawImage, Resize, TIFFCodec, TIFFCompression};
import Library.UI.View.{UI, Window};

/// Builds a varied RGBA8 image so codecs cannot collapse it to trivial runs.
@send Image makePhoto(i64 width, i64 height) {
	Image img = Image.allocate(width, height, PixelFormat.RGBA8, ColorSpace.SRGB);
	MemoryRange<u8> bytes = img.bytes;
	i64 stride = img.strideBytes;
	for (i64 y = 0; y < height; y += 1) {
		i64 row = y * stride;
		for (i64 x = 0; x < width; x += 1) {
			i64 at = row + x * 4;
			u32 mix = u32((x * 37 + y * 17) ^ ((x * y) >> 3));
			bytes[at] = u8(mix & 255);
			bytes[at + 1] = u8((mix >> 3) & 255);
			bytes[at + 2] = u8((mix >> 6) & 255);
			bytes[at + 3] = 255;
		}
		Thread.giveWay();
	}
	return img;
}

void main() {
	JobGroup group = JobGroup(8, 2);
	JobQueue<string> jobs = JobQueue<string>(group, 8, (string name, RunningJob _running) => {
		Console.print(f"{name} begins");
		if (name == "png") {
			Image img = makePhoto(1024, 1024);
			MemoryRange<u8> encoded = PNGCodec.encode(img);
			Image decoded = PNGCodec.decode(encoded);
			Console.print(f"{name} {decoded.width}x{decoded.height}");
		} else if (name == "jpeg") {
			Image img = makePhoto(2048, 1536);
			MemoryRange<u8> encoded = JPEGCodec.encode(img, 85, true);
			Image decoded = JPEGCodec.decode(encoded);
			Console.print(f"{name} {decoded.width}x{decoded.height}");
		} else if (name == "resize") {
			Image img = makePhoto(2048, 1536);
			Image small = img.resized(400, 300, ResizeFilter.Lanczos3);
			Console.print(f"{name} {small.width}x{small.height}");
		} else if (name == "tiff") {
			Image img = makePhoto(1024, 1024);
			MemoryRange<u8> encoded = TIFFCodec.encode(img, TIFFCompression.Deflate);
			Image decoded = TIFFCodec.decode(encoded);
			Console.print(f"{name} {decoded.width}x{decoded.height}");
		} else if (name == "qoi") {
			Image img = makePhoto(1536, 1536);
			MemoryRange<u8> encoded = QOICodec.encode(img);
			Image decoded = QOICodec.decode(encoded);
			Console.print(f"{name} {decoded.width}x{decoded.height}");
		} else if (name == "raw") {
			MemoryRange<u16> samples = MemoryRange.allocate<u16>(1024 * 1024);
			for (i64 y = 0; y < 1024; y += 1) {
				for (i64 x = 0; x < 1024; x += 1) {
					samples[y * 1024 + x] = u16(((x * 131 + y * 97) * 257) & 65535);
				}
				Thread.giveWay();
			}
			const MemoryRange<u16> read = samples;
			Image out = RawImage(1024, 1024, CFAPattern.RGGB, read, CameraColorProfile.linearSRGB()).demosaic();
			Console.print(f"{name} {out.width}x{out.height}");
		}
		Console.print(f"{name} is done");
	});
	UI.run((commands) => {
		return [UI.window("ImageWork", 420, 300).body(UI.column([
			UI.button(commands.action("png", "PNG", () => { jobs.add("png", JobPriority.Background); })),
			UI.button(commands.action("jpeg", "JPEG", () => { jobs.add("jpeg", JobPriority.Background); })),
			UI.button(commands.action("resize", "Resize", () => { jobs.add("resize", JobPriority.Background); })),
			UI.button(commands.action("tiff", "TIFF", () => { jobs.add("tiff", JobPriority.Background); })),
			UI.button(commands.action("qoi", "QOI", () => { jobs.add("qoi", JobPriority.Background); })),
			UI.button(commands.action("raw", "RAW", () => { jobs.add("raw", JobPriority.Background); })),
		]))];
	});
}
"""


class ImageWebTest(WindowTest):
    def test_image_jobs_give_way_between_pictures_in_a_page(self):
        """Large image decode, encode, resize, and demosaic jobs yield to browser frames on one thread."""
        program = self.program("ImageWork", IMAGE_WORK, "Library.Commands", "Library.Image", "Library.UI")
        browser = self.open(program, script=PICTURES)
        browser.wait_for("document.querySelectorAll('#n0 button').length > 0", 120)
        cases = (
            ("PNG", "png 1024x1024", 3),
            ("JPEG", "jpeg 2048x1536", 3),
            ("Resize", "resize 400x300", 3),
            ("TIFF", "tiff 1024x1024", 3),
            ("QOI", "qoi 1536x1536", 1),
            ("RAW", "raw 1024x1024", 3),
        )
        for button, expected, min_frames in cases:
            with self.subTest(button=button):
                browser.ask("pictures.length = 0")
                self.press(browser, button)
                browser.wait_lines(3, seconds=120)
                lines = list(browser.lines)
                browser.lines.clear()
                key = button.lower()
                self.assertEqual(lines, [f"{key} begins", expected, f"{key} is done"], browser.told())
                seen = browser.ask("pictures.length")
                longest = browser.ask("pictures.length ? Math.max(...pictures) : 0")
                print(f"{button}: {seen} pictures, longest wait {longest:.0f} ms", file=sys.stderr)
                self.assertGreaterEqual(seen, min_frames, f"{button} froze the page: only {seen} frames")
        self.assertEqual(browser.errors, [])


if __name__ == "__main__":
    unittest.main()
