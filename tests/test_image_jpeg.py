"""JPEGs of every kind against the pixels of libjpeg, reduced sizes, and files that would take too long.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_image_jpeg
"""

import base64
import math
import struct
import unittest
from pathlib import Path

from jpeg_files import FILES
from test_image_color import _ImageTestCase, adobe, dct_jpeg, segment


class JpegFiles(_ImageTestCase):
    def decode(self, files: dict[str, bytes], call: str = "JPEGCodec.decode(file)") -> dict[str, str]:
        """Check the RGB bytes against libjpeg and the alpha channel that btrc adds to each pixel."""
        for name, content in files.items():
            self.path(f"{name}.jpg", content)
        lines = self.run_media("""
import Library.Core.Bytes.CRC32;

void main() {
	for name in [NAMES] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}.jpg");
		try {
			Image image = CALL;
			CRC32 sum = CRC32();
			bool opaque = image.bytes.length == image.width * image.height * 4;
			for (i64 at = 0; at < image.bytes.length; at += 1) {
				if (at % 4 != 3) {
					sum.updateByte(image.bytes[at]);
				} else if (image.bytes[at] != 255) {
					opaque = false;
				}
			}
			string? problem = image.problem;
			Console.print(problem == null ? f"{image.width} x {image.height}, {sum.finish()}, {image.format.name}, opaque={opaque}" : problem);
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
                         {name: f"{width} x {height}, {crc}, RGBA8, opaque=true" for name, width, height, crc, _ in FILES})

    def test_scans_that_go_over_the_image_too_often_are_refused(self):
        flat = [[128] * 16 for _ in range(16)]
        file = dct_jpeg([flat], [(1, 1)], progressive=True)
        again = segment(0xDA, bytes([1, 1, 0, 0, 0, 0x10])) + b"\x0f"
        got = self.decode({"few": file[:-2] + again * 500 + file[-2:], "many": file[:-2] + again * 1100 + file[-2:]})
        self.assertEqual(got["few"], "JPEG: a scan comes again, so only 0 of 16 rows are whole")
        self.assertEqual(got["many"], "JPEG: its scans go over more than 4096 blocks of the image")

    def test_a_component_without_a_scan_is_an_error(self):
        flat = [[128] * 16 for _ in range(16)]
        file = dct_jpeg([flat, flat, flat], [(1, 1)] * 3)
        at = file.index(b"\xff\xda")
        only = file[:at] + segment(0xDA, bytes([1, 1, 0, 0, 63, 0])) + bytes(6) + b"\xff\xd9"
        self.assertEqual(self.decode({"one": only}), {"one": "JPEG: there is no scan for component 2 of 3"})

    def test_the_coefficients_count_against_the_limit(self):
        flat = [[128] * 64 for _ in range(64)]
        self.path("one.jpg", dct_jpeg([flat] * 3, [(1, 1)] * 3))
        self.path("many.jpg", dct_jpeg([flat] * 3, [(1, 1)] * 3, progressive=True))
        lines = self.run_media("""
void decode(string name, i64 most) {
	try {
		Console.print(JPEGCodec.decode(File.readBytes(f"DIR/{name}.jpg"), most).bytes.length);
	} catch (OutOfMemory error) {
		Console.print("too large");
	}
}

void main() {
	decode("one", 16384);
	decode("many", 16384);
	decode("many", 32768);
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["16384", "too large", "16384"])

    def test_an_error_names_the_kind_of_jpeg(self):
        whole = dct_jpeg([[[128] * 8 for _ in range(8)]], [(1, 1)])
        got = self.decode({name: whole.replace(b"\xff\xc0", bytes([0xFF, marker])) for name, marker in {
            "arithmetic": 0xC9, "progressive": 0xCA, "differences": 0xCD, "layers": 0xC5}.items()})
        self.assertEqual(got, {**dict.fromkeys(["arithmetic", "progressive", "differences"], "JPEG: arithmetic coding isn't supported"),
                               "layers": "JPEG: hierarchical images aren't supported"})

    def test_damaged_files_say_so(self):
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


class DamagedJpegs(_ImageTestCase):
    WIDTH, HEIGHT = 48, 96  # 6 x 12 blocks
    maxDiff = None

    def wrong_blocks(self, files: dict[str, tuple[bytes, bytes]]) -> dict[str, tuple[str, list[int]]]:
        """For each file, whole and damaged, what the decoder says about the second, and which of its blocks don't look like the first's."""
        for name, (whole, damaged) in files.items():
            self.path(f"whole-{name}.jpg", whole)
            self.path(f"damaged-{name}.jpg", damaged)
        lines = self.run_media("""
void main() {
	for name in [NAMES] {
		Image whole = JPEGCodec.decode(File.readBytes(f"DIR/whole-{name}.jpg"));
		try {
			Image image = JPEGCodec.decode(File.readBytes(f"DIR/damaged-{name}.jpg"));
			string line = f"{image.completeRows} rows, {image.problem || "whole"}|";
			for (i64 block = 0; block < image.width * image.height / 64; block += 1) {
				i64 wrong = 0;
				for (i64 i = 0; i < 64; i += 1) {
					Color atGot = image.colorAt(block * 8 % image.width + i % 8, block * 8 / image.width * 8 + i / 8); u8 got = atGot.r;
					Color atWant = whole.colorAt(block * 8 % image.width + i % 8, block * 8 / image.width * 8 + i / 8); u8 want = atWant.r;
					wrong += got == want ? 0 : 1;
				}
				if (wrong > 0) { line = f"{line} {block}"; }
			}
			Console.print(line);
		} catch (FormatError error) {
			Console.print(f"{error.message()}|");
		}
	}
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in files)).replace("DIR", self._tmp.name))
        self.assertEqual(len(lines), len(files))
        parts = [line.split("|") for line in lines]
        return {name: (said, [int(n) for n in blocks.split()]) for name, (said, blocks) in zip(files, parts)}

    def test_a_missing_restart_marker_costs_one_interval(self):
        light = [[round(128 + 40 * math.sin(x / 5) + 30 * math.cos(y / 7)) for x in range(self.WIDTH)] for y in range(self.HEIGHT)]
        files, wanted = {}, {}

        def add(name: str, restart: int, first: int, lost: range | list, change, problem="mismatched restart marker sequence", progressive=False):
            """Interval `first` is the first one that can't be told to be right, and `lost` ones have other pixels. If a marker is
            missing, that is the interval before it: some of its data can be gone too."""
            whole = dct_jpeg([light], [(1, 1)], restart=restart, progressive=progressive)
            starts = [0] + [i + 2 for i in range(len(whole)) if whole[i] == 0xFF and 0xD0 <= whole[i + 1] <= 0xD7]
            files[name] = whole, change(whole, starts)
            rows = first * restart // 6 * 8
            wanted[name] = (f"{rows} rows, JPEG: {problem}, so only {rows} of 96 rows are whole",
                            [block for n in lost for block in range(n * restart, min((n + 1) * restart, 72))])

        def without(*markers):
            return lambda file, starts: b"".join(file[a:b - 2 if n + 1 in markers else b] for n, (a, b) in enumerate(zip(starts, starts[1:] + [len(file)])))

        early = "expected restart marker"
        add("one", 6, 4, [5], without(5), early)
        add("short", 4, 6, [7], without(7), early)
        add("long", 9, 2, [3], without(3), early)
        add("first", 6, 0, [1], without(1), early)
        add("two", 6, 4, [5, 6], without(5, 6), early)
        add("apart", 6, 1, [2, 9], without(2, 9), early)
        add("last", 4, 16, [17], without(17), early)
        add("end", 6, 10, [11], without(11), early)
        add("number", 6, 5, [], lambda file, starts: file[:starts[5] - 1] + b"\xd1" + file[starts[5]:])
        add("fine", 6, 4, [5], without(5), early, True)
        got = self.wrong_blocks(files)
        self.assertEqual(got, wanted)
        # An interval whose own data is damaged costs no other one.
        whole = dct_jpeg([light], [(1, 1)], restart=6)
        markers = [i for i in range(len(whole)) if whole[i] == 0xFF and 0xD0 <= whole[i + 1] <= 0xD7]
        for number, damage in enumerate((b"\xfe\xfe\xfe", b"", bytes(40), b"\xff\xd7")):
            damaged = whole[:markers[2] + 8] + damage + whole[markers[3] - (6 if damage else 0):]
            said, blocks = self.wrong_blocks({f"inside{number}": (whole, damaged)})[f"inside{number}"]
            self.assertRegex(said, "^24 rows, JPEG: .*, so only 24 of 96 rows are whole$")
            self.assertTrue(blocks and set(blocks) <= set(range(18, 24)), blocks)

    def test_damage_counts_from_where_it_can_have_begun(self):
        light = [[round(128 + 40 * math.sin(x / 5) + 30 * math.cos(y / 7)) for x in range(self.WIDTH)] for y in range(self.HEIGHT)]
        plain = dct_jpeg([light], [(1, 1)])
        marked = dct_jpeg([light], [(1, 1)], restart=6)
        fine = dct_jpeg([light], [(1, 1)], progressive=True)
        begin = plain.index(b"\xff\xda") + 10
        middle = (begin + len(plain)) // 2
        starts = [0] + [i + 2 for i in range(len(marked)) if marked[i] == 0xFF and 0xD0 <= marked[i + 1] <= 0xD7]
        scans = [i for i in range(len(fine)) if fine[i:i + 2] == b"\xff\xda"]
        end = b"\xff\xd9"
        more = "JPEG: a scan has more data than the image"
        unsure = lambda problem, shown: f"0 rows, {problem}, so only 0 of 96 rows are whole, and no checksum confirms {shown} others that are shown"
        got = self.wrong_blocks({
            # A few bytes are missing in the middle: they can be missing anywhere before the place where the data ends.
            "gone": (plain, plain[:middle] + plain[middle + 9:]),
            "more": (plain, plain[:-2] + bytes(9) + end),
            "more-marked": (marked, marked[:-2] + bytes(9) + end),
            "again": (marked, marked[:-2] + marked[starts[-1] - 2:]),
            "no-end": (plain, plain[:-2]),
            "no-end-marked": (marked, marked[:-2]),
            "no-end-fine": (fine, fine[:-2]),
            "no-scan": (fine, fine[:scans[-2]] + fine[scans[-1]:]),
        })
        self.assertRegex(got["gone"][0], "^0 rows, JPEG: .*, so only 0 of 96 rows are whole, and no checksum confirms [1-9][0-9]* others that are shown$")
        self.assertTrue(got["gone"][1], got["gone"])
        whole = lambda problem: (f"96 rows, {problem}", [])
        self.assertEqual({name: said for name, said in got.items() if name not in ("gone", "no-scan")}, {
            "more": (unsure(more, 96), []),
            "more-marked": (f"88 rows, {more}, so only 88 of 96 rows are whole", []),
            "again": (f"88 rows, {more}, so only 88 of 96 rows are whole", []),
            **dict.fromkeys(["no-end", "no-end-marked", "no-end-fine"], whole("JPEG: the file ends without an end marker (EOI)")),
        })
        self.assertEqual(got["no-scan"][0], "0 rows, JPEG: a scan is missing, so only 0 of 96 rows are whole")
        # The sixth scan has the last bits of the coefficients whose bits before these are in the fourth.
        file = next(base64.b64decode(data) for name, _, _, _, data in FILES if name == "progressive gray")
        scans = [i for i in range(len(file)) if file[i:i + 2] == b"\xff\xda"]
        self.path("no-bits.jpg", file[:scans[3]] + file[scans[4]:])
        self.assertEqual(self.run_media("""
void main() { Image image = JPEGCodec.decode(File.readBytes("DIR/no-bits.jpg")); Console.print(image.problem || "whole"); }
""".replace("DIR", self._tmp.name)), ["JPEG: a scan is missing, so only 0 of 27 rows are whole"])


class WrittenJpegs(_ImageTestCase):
    def test_quality_100_gives_back_noise_and_the_largest_coefficients(self):
        """All divisors are 1 there, so what a picture loses is only the rounding of its coefficients and colors."""
        lines = self.run_media("""
i64 worst(Image image) {
	Image again = JPEGCodec.decode(JPEGCodec.encode(image, 100));
	i64 most = 0;
	for (i64 y = 0; y < image.height; y += 1) {
		for (i64 x = 0; x < image.width; x += 1) {
			Color a = image.colorAt(x, y);
			Color b = again.colorAt(x, y);
			most = Math.max(most, Math.max(Math.abs(i64(a.r) - i64(b.r)), Math.max(Math.abs(i64(a.g) - i64(b.g)), Math.abs(i64(a.b) - i64(b.b)))));
		}
	}
	return most;
}

/// A block for each frequency, with `low` where its cosines are negative and `high` elsewhere.
Image waves(Color low, Color high, PixelFormat format) {
	Image image = Image.allocate(64, 64, format);
	for (i64 y = 0; y < 64; y += 1) {
		for (i64 x = 0; x < 64; x += 1) {
			f64 across = Math.cos(f64((x % 8 * 2 + 1) * (x / 8)) * Math.pi() / 16.0);
			f64 down = Math.cos(f64((y % 8 * 2 + 1) * (y / 8)) * Math.pi() / 16.0);
			image.setColorAt(x, y, across * down < 0.0 ? low : high);
		}
	}
	return image;
}

void main() {
	Image noise = Image.allocate(37, 29);
	u32 random = 1;
	for (i64 i = 0; i < noise.bytes.length; i += 1) {
		random = random * 1664525 + 1013904223;
		noise.bytes[i] = i % 4 == 3 ? 255 : u8(random >> 24);
	}
	Console.print(worst(noise));
	Console.print(worst(noise.toFormat(PixelFormat.Gray8)));
	Console.print(worst(waves(Color(0, 0, 0), Color(255, 255, 255), PixelFormat.Gray8)));
	Console.print(worst(waves(Color(0, 0, 255), Color(255, 255, 0), PixelFormat.RGBA8)));
	Console.print(worst(waves(Color(255, 0, 0), Color(0, 255, 255), PixelFormat.RGBA8)));
}
""")
        for name, most, line in zip(["noise", "gray noise", "black and white", "blue and yellow", "red and cyan"], [3, 1, 1, 1, 1], lines, strict=True):
            self.assertLessEqual(int(line), most, name)


class JpegThreads(_ImageTestCase):
    # Not tested: several threads that decode from the same bytes at once. They can't share them until there is a read-only range.
    def test_several_threads_give_the_same_pixels_and_errors(self):
        # With 67200 pixels all processors decode an image. Its first 408 of 420 rows are 65280, which one does.
        width, height, fewer = 160, 420, 408
        light = [[round(128 + 60 * math.sin(x / 11) + 50 * math.cos(y / 9)) for x in range(width)] for y in range(height)]
        names = []

        def store(name, change=lambda file: file):
            names.append(name)
            self.path(f"{name}.jpg", change(whole))
            self.path(f"{name}-fewer.jpg", change(start))

        for h, v in ((1, 1), (2, 1), (1, 2), (2, 2)):
            small = [[[round(128 + sign * 80 * math.sin((x + y) / 7)) for x in range(-(-width // h))] for y in range(-(-height // v))]
                     for sign in (1, -1)]
            columns = -(-width // (8 * h))
            for kind, options in {"plain": {}, "row": {"restart": columns}, "half": {"restart": 5}, "rows": {"restart": 3 * columns},
                                  "odd": {"restart": 7 * columns + 1}, "progressive": {"progressive": True, "restart": 5}}.items():
                name = f"{h}{v}{kind}"
                sampling = [(h, v), (1, 1), (1, 1)]
                whole = dct_jpeg([light, *small], sampling, **options)
                start = dct_jpeg([light[:fewer], *(plane[:-(-fewer // v)] for plane in small)], sampling, **options)
                store(name)
                if kind in ("plain", "row"):
                    # Two thirds of the data, and one restart marker out of order.
                    end = len(whole) * 2 // 3
                    store(f"{name}cut", lambda file: file[:end])
                    store(f"{name}swapped", lambda file: file.replace(b"\xff\xd3", b"\xff\xd5", 1))
        lines = self.run_media("""
/// The first 384 of the rows, all from blocks that are whole in both files, and what is wrong with them.
string decode(string name, i64 least) {
	Image image = JPEGCodec.decodeScaled(File.readBytes(f"DIR/{name}.jpg"), least, 1);
	i64 rows = image.width * 12 / 5;
	u64 sum = 0;
	for (i64 at = 0; at < rows * image.width * 4; at += 1) { sum = sum * 31 + u64(image.bytes[at]); }
	string? problem = image.problem;
	return f"{image.width}, {rows} rows, {sum}{problem == null ? "" : f", {problem.split(", so only")[0]}, {Math.min(image.completeRows, rows)}"}";
}

void main() {
	i64 same = 0;
	i64 errors = 0;
	for name in [NAMES] {
		Vector<i64> sizes = [1000, 60, 1];
		for least in sizes {
			string alone = decode(f"{name}-fewer", least);
			errors += alone.contains("JPEG: ") ? 1 : 0;
			for (i64 again = 0; again < 5; again += 1) {
				string together = decode(name, least);
				if (alone == together) { same += 1; } else { Console.print(f"{name} {least}: {together}, not {alone}"); }
			}
		}
	}
	Console.print(f"{same} the same, {errors} errors");
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in names)).replace("DIR", self._tmp.name))
        self.assertEqual(lines, [f"{len(names) * 15} the same, 36 errors"])


def smoothed(plane, x: int, y: int) -> float:
    """The value at a pixel of a plane of half the size: three quarters of the nearest sample and one of the next, on each side."""
    def along(row):
        near, far = x // 2, x // 2 + (1 if x % 2 else -1)
        return (3 * row[near] + row[max(0, min(len(row) - 1, far))]) / 4
    near, far = y // 2, y // 2 + (1 if y % 2 else -1)
    return (3 * along(plane[near]) + along(plane[max(0, min(len(plane) - 1, far))])) / 4


class ReducedSizes(_ImageTestCase):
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
			Image image = JPEGCodec.decodeScaled(file, least, 1);
			File.writeBytes(f"DIR/{name}-{image.width}.rgba", image.bytes);
			Console.print(f"{name} {least}: {image.width} x {image.height} {image.format.name}");
		}
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, [f"{name} {least}: {size} RGBA8" for name in ("baseline", "restarts", "progressive") for least, size in (
            (1, "7 x 5"), (13, "13 x 9"), (14, "26 x 18"), (27, "52 x 36"), (1000, "52 x 36"))])
        for name in ("baseline", "restarts", "progressive"):
            for step, w in ((8, 7), (4, 13), (2, 26), (1, 52)):
                pixels = Path(self.path(f"{name}-{w}.rgba")).read_bytes()
                # The final partial blocks also produce opaque pixels.
                rows = (height + step - 1) // step
                self.assertEqual(pixels[3::4], b"\xff" * (w * rows), (name, step))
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
	Image image = JPEGCodec.decodeScaled(File.readBytes("DIR/stripes.jpg"), 16, 8);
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
	Image wide = JPEGCodec.decodeScaled(File.readBytes("DIR/wide.jpg"), 16, 8);
	Console.print(f"{wide.width} x {wide.height}: {pixel(wide, 4)}, {pixel(wide, 5)}");
	Image tall = JPEGCodec.decodeScaled(File.readBytes("DIR/tall.jpg"), 8, 16);
	Color atAbove = tall.colorAt(3, 4); u8 above = atAbove.g;
	Color atBelow = tall.colorAt(3, 5); u8 below = atBelow.g;
	Console.print(f"{tall.width} x {tall.height}: {above}, {below}");
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["16 x 8: 128 60 128 255, 128 200 128 255", "8 x 16: 60, 200"])


if __name__ == "__main__":
    unittest.main()
