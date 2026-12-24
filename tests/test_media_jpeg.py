"""JPEGs of every kind against the pixels of libjpeg, reduced sizes, and files that would take too long.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_media_jpeg
"""

import base64
import struct
import unittest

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

    @unittest.expectedFailure  # Colors are repeated instead of smoothed, and SOF1, several scans and CMYK are refused.
    def test_the_pixels_are_those_of_libjpeg(self):
        files = {f"file{n}": base64.b64decode(file[4]) for n, file in enumerate(FILES)}
        got = self.decode(files)
        self.assertEqual({file[0]: got[f"file{n}"] for n, file in enumerate(FILES)},
                         {name: f"{width} x {height}, {crc}" for name, width, height, crc, _ in FILES})

    @unittest.expectedFailure  # Both sides of a block get the same reduced size, and half of the colors are lost.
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

    @unittest.expectedFailure  # All scans are decoded, however many there are.
    def test_scans_that_go_over_the_image_too_often_are_refused(self):
        flat = [[128] * 16 for _ in range(16)]
        file = dct_jpeg([flat], [(1, 1)], progressive=True)
        again = segment(0xDA, bytes([1, 1, 0, 0, 0, 0x10])) + b"\x0f"
        got = self.decode({"few": file[:-2] + again * 500 + file[-2:], "many": file[:-2] + again * 1100 + file[-2:]})
        self.assertRegex(got["few"], "^16 x 16, ")
        self.assertEqual(got["many"], "JPEG: its scans go over more than 4096 blocks of the image")

    @unittest.expectedFailure  # Several scans are refused as such.
    def test_a_component_without_a_scan_is_an_error(self):
        flat = [[128] * 16 for _ in range(16)]
        file = dct_jpeg([flat, flat, flat], [(1, 1)] * 3)
        at = file.index(b"\xff\xda")
        only = file[:at] + segment(0xDA, bytes([1, 1, 0, 0, 63, 0])) + bytes([0b00001010, 0b00001010, 0b00001010, 0b00001010]) + b"\xff\xd9"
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


if __name__ == "__main__":
    unittest.main()
