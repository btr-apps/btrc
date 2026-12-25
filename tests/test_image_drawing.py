"""Drawing into a `Library.Image.Image` in every format, reading between its pixels, and opening a file of any kind.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests.test_image_drawing
"""

from __future__ import annotations

import unittest

from test_image_color import DEPS
from test_stdlib_media_ml import _SharedStoreTestCase

DRAWING = """
import Library.Core.Math.Random;
import Library.Image.{Color, Image, PixelFormat};

f64 distance(f32x4 a, f32x4 b) {
	f32x4 d = a - b;
	return Math.max(Math.max(Math.abs(f64(d.r)), Math.abs(f64(d.g))), Math.max(Math.abs(f64(d.b)), Math.abs(f64(d.a))));
}

/// A pixel as the image gives it after it was stored.
f32x4 stored(PixelFormat format, f32x4 color) {
	Image one = Image.allocate(1, 1, format);
	one.setPixelAt(0, 0, color);
	return one.pixelAt(0, 0);
}

/// What is there after `top` covers a part of `below`.
f32x4 over(f32x4 top, f32x4 below, f32 cover) {
	f32 under = below.a * (1.0 - cover);
	f32 total = cover + under;
	f32x3 mixed = (top.rgb * cover + below.rgb * under) / total;
	return f32x4(mixed.x, mixed.y, mixed.z, total);
}

/// Draws at random places, also outside of the image, and compares each pixel with the one before it.
void draws(PixelFormat format, Random random) {
	i64 wrongFills = 0;
	i64 wrongRuns = 0;
	i64 wrongSamples = 0;
	i64 touched = 0;
	// One step of 8 bits, as a color is given in them, and half of one for the format's own rounding.
	f64 step = 1.5 / 255.0;
	for (i64 turn = 0; turn < 60; turn += 1) {
		i64 width = random.nextRange(1, 30);
		i64 height = random.nextRange(1, 6);
		Image image = Image.allocate(width, height, format);
		bool opaque = turn % 3 == 0;
		for (i64 y = 0; y < height; y += 1) {
			for (i64 x = 0; x < width; x += 1) {
				u8 alpha = opaque ? 255 : u8(random.nextRange(0, 256));
				image.setColorAt(x, y, Color(u8(random.nextRange(0, 256)), u8(random.nextRange(0, 256)), u8(random.nextRange(0, 256)), alpha));
			}
		}
		Color color = Color(u8(random.nextRange(0, 256)), u8(random.nextRange(0, 256)), u8(random.nextRange(0, 256)), u8(random.nextRange(1, 256)));
		i64 left = random.nextRange(-5, width + 3);
		i64 top = random.nextRange(-3, height + 2);
		i64 across = random.nextRange(-1, 40);
		i64 down = random.nextRange(-1, 8);
		Image whole = Image.allocate(1, 1, format);
		whole.setColorAt(0, 0, color);
		Image filled = image.clone();
		filled.fillRect(left, top, across, down, color);
		f64 coverage = random.nextF64() * 1.2;
		f32 cover = f32(f64(color.a) / 255.0 * Math.min(coverage, 1.0));
		Image drawn = image.clone();
		drawn.blendRun(left, top, across, color, coverage);
		for (i64 y = 0; y < height; y += 1) {
			for (i64 x = 0; x < width; x += 1) {
				bool isIn = x >= left && x < left + across;
				f32x4 before = image.pixelAt(x, y);
				bool isFilled = isIn && y >= top && y < top + down;
				touched += isFilled ? 1 : 0;
				wrongFills += distance(filled.pixelAt(x, y), isFilled ? whole.pixelAt(0, 0) : before) == 0.0 ? 0 : 1;
				f32x4 mixed = isIn && y == top && cover > 0.001 ? stored(format, over(color.values, before, cover)) : before;
				wrongRuns += distance(drawn.pixelAt(x, y), mixed) <= step ? 0 : 1;
			}
		}
		f64 x = random.nextF64() * f64(width + 4) - 2.0;
		f64 y = random.nextF64() * f64(height + 4) - 2.0;
		f32x4 sum = f32x4(0.0);
		for (i64 corner = 0; corner < 4; corner += 1) {
			i64 atX = i64(Math.floor(x - 0.5)) + (corner & 1);
			i64 atY = i64(Math.floor(y - 0.5)) + (corner >> 1);
			f32 weight = f32((1.0 - Math.abs(x - 0.5 - f64(atX))) * (1.0 - Math.abs(y - 0.5 - f64(atY))));
			f32x4 pixel = image.pixelAt(Math.clamp(atX, 0, width - 1), Math.clamp(atY, 0, height - 1));
			sum += f32x4(pixel.r * pixel.a, pixel.g * pixel.a, pixel.b * pixel.a, pixel.a) * weight;
		}
		f32x4 between = sum.a > 0.0 ? f32x4(sum.r / sum.a, sum.g / sum.a, sum.b / sum.a, sum.a) : f32x4(0.0);
		wrongSamples += distance(image.sampleAt(x, y), between) < 0.001 ? 0 : 1;
	}
	Console.print(f"{format.name}: {wrongFills} {wrongRuns} {wrongSamples}, {touched > 200}");
}

void main() {
	Random random = Random(7);
	for format in [PixelFormat.RGBA8, PixelFormat.BGRA8, PixelFormat.RGB8, PixelFormat.Gray8, PixelFormat.RGBA16, PixelFormat.RGBA16F, PixelFormat.RGBA32F, PixelFormat.R32F, PixelFormat(2, 8), PixelFormat(2, 16)] {
		draws(format, random);
	}
}
"""


class Drawing(_SharedStoreTestCase):
    def test_fills_runs_and_samples_in_every_format(self):
        lines = self._run(DEPS, DRAWING)
        self.assertEqual([line.split(": ")[1] for line in lines], ["0 0 0, true"] * 10, lines)


class AnyFile(_SharedStoreTestCase):
    def test_a_file_is_opened_by_what_it_begins_with(self):
        lines = self._run(DEPS, """
import Library.Image.{Color, Image, JPEGCodec, PNGCodec, QOICodec, TIFFCodec};

void main() {
	Image image = Image.allocate(16, 8);
	image.fill(Color(200, 40, 90, 255));
	Vector<MemoryRange<u8>> files = [PNGCodec.encode(image), JPEGCodec.encode(image), QOICodec.encode(image), TIFFCodec.encode(image)];
	for file in files {
		Image again = Image.decode(file);
		Color color = again.colorAt(9, 5);
		bool near = Math.abs(i64(color.r) - 200) <= 3 && Math.abs(i64(color.g) - 40) <= 3 && Math.abs(i64(color.b) - 90) <= 3;
		string limit = "no limit";
		try { Image.decode(file, 100); } catch (OutOfMemory e) { limit = "limited"; } catch (FormatError e) { limit = "an error of the file"; }
		Console.print(f"{again.width} x {again.height}, {near}, {limit}");
	}
	for bytes in [MemoryRange.allocate<u8>(0), "G".toBytes(), "GIF89a....".toBytes()] {
		try { Image.decode(bytes); Console.print("accepted"); } catch (FormatError e) { Console.print(e.message()); }
	}
}
""")
        self.assertEqual(lines, ["16 x 8, true, an error of the file"] + ["16 x 8, true, limited"] * 3
                         + ["this is no picture that can be read: PNG, JPEG, QOI and TIFF files can"] * 3)


if __name__ == "__main__":
    unittest.main()
