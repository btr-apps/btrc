"""JPEGs of every kind against the pixels of libjpeg, reduced sizes, and files that would take too long.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_media_jpeg
"""

import base64
import math
import struct
import unittest
from pathlib import Path

from jpeg_files import FILES
from test_media_color import _MediaTestCase, adobe, dct_jpeg, segment


class JpegFiles(_MediaTestCase):
    def decode(self, files: dict[str, bytes], call: str = "JpegCodec.decode(file)") -> dict[str, str]:
        """What the program says about each file: its size and the CRC-32 of its RGB bytes, or the error."""
        for name, content in files.items():
            self.path(f"{name}.jpg", content)
        lines = self.run_media("""
import Library.Core.Bytes.CRC32;

void main() {
	for name in [NAMES] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}.jpg");
		try {
			ImageBuffer image = CALL;
			CRC32 sum = CRC32();
			for (i64 at = 0; at < image.bytes.length; at += 1) {
				if (at % 4 != 3) {
					sum.updateByte(image.bytes[at]);
				}
			}
			Console.print(f"{image.width} x {image.height}, {sum.finish()}");
		} catch (FormatError error) {
			Console.print(error.message());
		}
	}
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in files)).replace("DIR", self._tmp.name).replace("CALL", call))
        self.assertEqual(len(lines), len(files))
        return dict(zip(files, lines))

    def test_the_pixels_are_those_of_libjpeg(self):
        files = {f"file{n}": base64.b64decode(file[4]) for n, file in enumerate(FILES)}
        got = self.decode(files)
        self.assertEqual({file[0]: got[f"file{n}"] for n, file in enumerate(FILES)},
                         {name: f"{width} x {height}, {crc}" for name, width, height, crc, _ in FILES})

    def test_scans_that_go_over_the_image_too_often_are_refused(self):
        flat = [[128] * 16 for _ in range(16)]
        file = dct_jpeg([flat], [(1, 1)], progressive=True)
        again = segment(0xDA, bytes([1, 1, 0, 0, 0, 0x10])) + b"\x0f"
        got = self.decode({"few": file[:-2] + again * 500 + file[-2:], "many": file[:-2] + again * 1100 + file[-2:]})
        self.assertRegex(got["few"], "^16 x 16, ")
        self.assertEqual(got["many"], "JPEG: its scans go over more than 4096 blocks of the image")

    def test_a_component_without_a_scan_is_an_error(self):
        flat = [[128] * 16 for _ in range(16)]
        file = dct_jpeg([flat, flat, flat], [(1, 1)] * 3)
        at = file.index(b"\xff\xda")
        only = file[:at] + segment(0xDA, bytes([1, 1, 0, 0, 63, 0])) + bytes(6) + b"\xff\xd9"
        self.assertEqual(self.decode({"one": only}), {"one": "JPEG: there is no scan for component 2 of 3"})

    def test_damaged_files_are_errors(self):
        whole = base64.b64decode(FILES[3][4])
        frame = whole.index(b"\xff\xc0")
        files = {
            "short": whole[:-40],
            "twelve bits": whole[:frame + 4] + b"\x0c" + whole[frame + 5:],
            "arithmetic": whole[:frame] + b"\xff\xc9" + whole[frame + 2:],
            "empty": whole[:frame + 5] + struct.pack(">HH", 0, 0) + whole[frame + 9:],
        }
        got = self.decode({name.replace(" ", ""): file for name, file in files.items()})
        self.assertEqual([line for line in got.values() if not line.startswith("JPEG: ")], [])


def smoothed(plane, x: int, y: int) -> float:
    """The value at a pixel of a plane of half the size: three quarters of the nearest sample and one of the next, on each side."""
    def along(row):
        near, far = x // 2, x // 2 + (1 if x % 2 else -1)
        return (3 * row[near] + row[max(0, min(len(row) - 1, far))]) / 4
    near, far = y // 2, y // 2 + (1 if y % 2 else -1)
    return (3 * along(plane[near]) + along(plane[max(0, min(len(plane) - 1, far))])) / 4


class ReducedSizes(_MediaTestCase):
    def test_a_jpeg_is_read_at_the_smallest_size_that_is_large_enough(self):
        width, height = 52, 36
        full = [[round(128 + 70 * math.sin(x / 11) + 40 * math.cos(y / 9)) for x in range(width)] for y in range(height)]
        half = [[[round(120 + sign * 60 * math.sin((x + y) / 7)) for x in range(width // 2)] for y in range(height // 2)]
                for sign in (1, -1)]
        # Components that are stored directly as red, green and blue, two of them at half the size.
        planes = [full, *half]
        for name, options in {"baseline": {}, "restarts": {"restart": 3}, "progressive": {"progressive": True, "restart": 5}}.items():
            self.path(f"{name}.jpg", dct_jpeg(planes, [(2, 2), (1, 1), (1, 1)], adobe(0), **options))
        lines = self.run_media("""
void main() {
	for name in ["baseline", "restarts", "progressive"] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}.jpg");
		Vector<i64> widths = [1, 13, 14, 27, 1000];
		for least in widths {
			ImageBuffer image = JpegCodec.decodeScaled(file, least, 1);
			File.writeBytes(f"DIR/{name}-{image.width}.rgba", image.bytes);
			Console.print(f"{name} {least}: {image.width} x {image.height}");
		}
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, [f"{name} {least}: {size}" for name in ("baseline", "restarts", "progressive") for least, size in (
            (1, "7 x 5"), (13, "13 x 9"), (14, "26 x 18"), (27, "52 x 36"), (1000, "52 x 36"))])
        for name in ("baseline", "restarts", "progressive"):
            for step, w in ((8, 7), (4, 13), (2, 26), (1, 52)):
                pixels = Path(self.path(f"{name}-{w}.rgba")).read_bytes()
                for y in range(height // step):
                    for x in range(width // step):
                        box = [(x * step + i, y * step + j) for i in range(step) for j in range(step)]
                        want = [sum(full[j][i] for i, j in box) / len(box),
                                *(smoothed(p, x, y) if step == 1 else sum(p[j // 2][i // 2] for i, j in box) / len(box) for p in half)]
                        got = pixels[(y * w + x) * 4:(y * w + x) * 4 + 3]
                        self.assertLessEqual(max(abs(a - b) for a, b in zip(got, want)), 2, (name, step, x, y, list(got), want))

    def test_a_reduced_jpeg_keeps_the_color_detail_of_the_file(self):
        # Red is stored for every second pixel, and changes with each: at half the size, that's from pixel to pixel.
        flat = [[128] * 32 for _ in range(16)]
        stripes = [[200 if x % 2 else 60 for x in range(16)] for _ in range(8)]
        self.path("stripes.jpg", dct_jpeg([flat, stripes, flat[:8]], [(2, 2), (1, 1), (1, 1)], adobe(0)))
        lines = self.run_media("""
void main() {
	ImageBuffer image = JpegCodec.decodeScaled(File.readBytes("DIR/stripes.jpg"), 16, 8);
	Console.print(f"{image.width}: {pixel(image, 4)}, {pixel(image, 5)}");
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["16: 128 60 128 255, 128 200 128 255"])

    def test_colors_stored_at_half_the_width_keep_their_detail_at_half_the_size(self):
        # Green is stored for every second column, and changes with each: at half the size, that's from pixel to pixel.
        flat = [[128] * 32 for _ in range(16)]
        stripes = [[200 if x % 2 else 60 for x in range(16)] for _ in range(16)]
        half = [row[:16] for row in flat]
        self.path("wide.jpg", dct_jpeg([flat, stripes, half], [(2, 1), (1, 1), (1, 1)], adobe(0)))
        tall = [[200 if y % 2 else 60] * 16 for y in range(16)]
        self.path("tall.jpg", dct_jpeg([[row[:16] for row in flat] * 2, tall, half], [(1, 2), (1, 1), (1, 1)], adobe(0)))
        lines = self.run_media("""
void main() {
	ImageBuffer wide = JpegCodec.decodeScaled(File.readBytes("DIR/wide.jpg"), 16, 8);
	Console.print(f"{wide.width} x {wide.height}: {pixel(wide, 4)}, {pixel(wide, 5)}");
	ImageBuffer tall = JpegCodec.decodeScaled(File.readBytes("DIR/tall.jpg"), 8, 16);
	var (_, above, _, _) = tall.getPixelRGBA8(3, 4);
	var (_, below, _, _) = tall.getPixelRGBA8(3, 5);
	Console.print(f"{tall.width} x {tall.height}: {above}, {below}");
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["16 x 8: 128 60 128 255, 128 200 128 255", "8 x 16: 60, 200"])


if __name__ == "__main__":
    unittest.main()
