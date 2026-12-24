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
			string? problem = image.problem;
			Console.print(problem == null ? f"{image.width} x {image.height}, {sum.finish()}" : problem);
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

    def test_the_coefficients_count_against_the_limit(self):
        flat = [[128] * 64 for _ in range(64)]
        self.path("one.jpg", dct_jpeg([flat], [(1, 1)]))
        self.path("many.jpg", dct_jpeg([flat], [(1, 1)], progressive=True))
        lines = self.run_media("""
void decode(string name, i64 most) {
	try {
		Console.print(JpegCodec.decode(File.readBytes(f"DIR/{name}.jpg"), most).byteLength);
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


class DamagedJpegs(_MediaTestCase):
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
		ImageBuffer whole = JpegCodec.decode(File.readBytes(f"DIR/whole-{name}.jpg"));
		try {
			ImageBuffer image = JpegCodec.decode(File.readBytes(f"DIR/damaged-{name}.jpg"));
			string line = f"{image.completeRows} rows, {image.problem || "whole"}|";
			for (i64 block = 0; block < image.pixelCount / 64; block += 1) {
				i64 wrong = 0;
				for (i64 i = 0; i < 64; i += 1) {
					var (got, _, _, _) = image.getPixelRGBA8(block * 8 % image.width + i % 8, block * 8 / image.width * 8 + i / 8);
					var (want, _, _, _) = whole.getPixelRGBA8(block * 8 % image.width + i % 8, block * 8 / image.width * 8 + i / 8);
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

    # Today everything after a missing marker is lost, and a picture whose first row has one is refused.
    @unittest.expectedFailure
    def test_a_missing_restart_marker_costs_one_interval(self):
        light = [[round(128 + 40 * math.sin(x / 5) + 30 * math.cos(y / 7)) for x in range(self.WIDTH)] for y in range(self.HEIGHT)]
        files, wanted = {}, {}

        def add(name: str, restart: int, first: int, lost: range | list, change, problem="mismatched restart marker sequence", progressive=False):
            """Interval `first` is the first one that can't be told to be right, and `lost` ones have other pixels."""
            whole = dct_jpeg([light], [(1, 1)], restart=restart, progressive=progressive)
            starts = [0] + [i + 2 for i in range(len(whole)) if whole[i] == 0xFF and 0xD0 <= whole[i + 1] <= 0xD7]
            files[name] = whole, change(whole, starts)
            rows = first * restart // 6 * 8
            wanted[name] = (f"{rows} rows, JPEG: {problem}, so only {rows} of 96 rows are whole",
                            [block for n in lost for block in range(n * restart, min((n + 1) * restart, 72))])

        def without(*markers):
            return lambda file, starts: b"".join(file[a:b - 2 if n + 1 in markers else b] for n, (a, b) in enumerate(zip(starts, starts[1:] + [len(file)])))

        early = "expected restart marker"
        add("one", 6, 5, [5], without(5), early)
        add("short", 4, 7, [7], without(7), early)
        add("long", 9, 3, [3], without(3), early)
        add("first", 6, 1, [1], without(1), early)
        add("two", 6, 5, [5, 6], without(5, 6), early)
        add("apart", 6, 2, [2, 9], without(2, 9), early)
        add("number", 6, 5, [], lambda file, starts: file[:starts[5] - 1] + b"\xd1" + file[starts[5]:])
        add("fine", 6, 5, [5], without(5), early, True)
        got = self.wrong_blocks(files)
        self.assertEqual(got, wanted)
        # An interval whose own data is damaged costs no other one.
        whole = dct_jpeg([light], [(1, 1)], restart=6)
        markers = [i for i in range(len(whole)) if whole[i] == 0xFF and 0xD0 <= whole[i + 1] <= 0xD7]
        for number, damage in enumerate((b"\xfe\xfe\xfe", b"", bytes(40))):
            damaged = whole[:markers[2] + 8] + damage + whole[markers[3] - (6 if damage else 0):]
            said, blocks = self.wrong_blocks({f"inside{number}": (whole, damaged)})[f"inside{number}"]
            self.assertRegex(said, "^24 rows, JPEG: .*, so only 24 of 96 rows are whole$")
            self.assertTrue(blocks and set(blocks) <= set(range(18, 24)), blocks)


class JpegThreads(_MediaTestCase):
    # Not tested: several threads that decode from the same bytes at once. They can't share them until there is a read-only range.
    def test_several_threads_give_the_same_pixels_and_errors(self):
        width, height = 160, 420
        light = [[round(128 + 60 * math.sin(x / 11) + 50 * math.cos(y / 9)) for x in range(width)] for y in range(height)]
        names = []
        self.path("icon.jpg", dct_jpeg([[row[:128] for row in light[:128]]], [(1, 1)]))
        for h, v in ((1, 1), (2, 1), (1, 2), (2, 2)):
            small = [[[round(128 + sign * 80 * math.sin((x + y) / 7)) for x in range(-(-width // h))] for y in range(-(-height // v))]
                     for sign in (1, -1)]
            columns = -(-width // (8 * h))
            for kind, options in {"plain": {}, "row": {"restart": columns}, "half": {"restart": 5}, "rows": {"restart": 3 * columns},
                                  "odd": {"restart": 7 * columns + 1}, "progressive": {"progressive": True, "restart": 5}}.items():
                names.append(f"{h}{v}{kind}")
                file = dct_jpeg([light, *small], [(h, v), (1, 1), (1, 1)], **options)
                self.path(f"{names[-1]}.jpg", file)
                if kind in ("plain", "row"):
                    # Two thirds of the data, and one restart marker out of order.
                    self.path(f"{names[-1]}cut.jpg", file[:len(file) * 2 // 3])
                    self.path(f"{names[-1]}swapped.jpg", file.replace(b"\xff\xd3", b"\xff\xd5", 1))
                    names += [f"{names[-1]}cut", f"{names[-1]}swapped"]
        lines = self.run_media("""
import Library.System.WorkScheduler;

string decode(MemoryRange<u8> file, i64 least, WorkScheduler? workers) {
	try {
		ImageBuffer image = workers == null ? JpegCodec.decodeScaled(file, least, 1) : JpegCodec.decodeWith(workers, file, least, 1);
		u64 sum = 0;
		for (i64 at = 0; at < image.bytes.length; at += 1) { sum = sum * 31 + u64(image.bytes[at]); }
		string? problem = image.problem;
		return f"{image.width} x {image.height}, {sum}{problem == null ? "" : f", {problem}"}";
	} catch (FormatError error) {
		return error.message();
	}
}

void compare(WorkScheduler four, WorkScheduler one) {
	// An icon needs no other threads.
	JpegCodec.decodeWith(four, File.readBytes("DIR/icon.jpg"));
	Console.print(f"{four.completedCount + four.pendingCount} jobs");
	JpegCodec.decodeWith(four, File.readBytes("DIR/11plain.jpg"));
	Console.print(f"{four.completedCount + four.pendingCount > 0}");
	i64 same = 0;
	i64 errors = 0;
	for name in [NAMES] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}.jpg");
		Vector<i64> sizes = [1000, 60, 1];
		for least in sizes {
			string alone = decode(file, least, null);
			errors += alone.contains("JPEG: ") ? 1 : 0;
			for (i64 again = 0; again < 5; again += 1) {
				string together = decode(file, least, again % 2 == 0 ? four : one);
				if (alone == together) { same += 1; } else { Console.print(f"{name} {least}: {together}, not {alone}"); }
			}
		}
	}
	// It doesn't wait for a thread that is busy with something else.
	Atomic<bool> decoded = Atomic<bool>(false);
	one.submit(WorkPriority.Critical, () => {
		while (!decoded.get()) {}
	});
	Console.print(f"{decode(File.readBytes("DIR/22plain.jpg"), 1000, one)} while busy");
	decoded.set(true);
	Console.print(f"{same} the same, {errors} errors");
}

void main() {
	WorkScheduler four = WorkScheduler(4);
	try {
		WorkScheduler one = WorkScheduler(1);
		try {
			compare(four, one);
		} finally {
			one.close();
		}
	} finally {
		four.close();
	}
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in names)).replace("DIR", self._tmp.name))
        self.assertEqual(lines[:2], ["0 jobs", "true"])
        self.assertRegex(lines[2], r"^160 x 420, \d+ while busy$")
        self.assertEqual(lines[3:], [f"{len(names) * 15} the same, 36 errors"])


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
