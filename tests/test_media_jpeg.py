"""JPEGs of every kind against the pixels of libjpeg, reduced sizes, and files that would take too long.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_media_jpeg
"""

import base64
import math
import struct
import unittest
from itertools import product
from pathlib import Path

from jpeg_files import FILES
from test_media_color import (
    D50_XYZ, D65, SRGB, _MediaTestCase, adapt, adobe, apply, dct_jpeg, fixed, inverse, jpeg_profile, segment, srgb_encode, to_xyz, xyz)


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


class JpegThreads(_MediaTestCase):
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
		return f"{image.width} x {image.height}, {sum}";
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
			errors += alone.startsWith("JPEG: ") ? 1 : 0;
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


def ink_table(kind: str, sizes: tuple[int, ...], node) -> bytes:
    """The table of an ICC profile that says what color four inks give: `mft1`, `mft2` or `mAB `. `node` gives the three stored
    values from 0 to 1 for inks from 0 to 1. The first ink goes through a curve before that, its square, and in a `mAB ` the
    stored values go through the curve of 1.5, the matrix 0.8 v + 0.1 and the curve of 1.25."""
    values = [v for at in product(*(range(n) for n in sizes)) for v in node(*(i / (n - 1) for i, n in zip(at, sizes)))]
    if kind == "mAB ":
        gamma = lambda g: b"para" + struct.pack(">IHH", 0, 0, 0) + fixed(g)
        curves = [gamma(g) * 3 for g in (1.25, 1.5)]
        matrix = b"".join(fixed(v) for v in (0.8, 0, 0, 0, 0.8, 0, 0, 0, 0.8, 0.1, 0.1, 0.1))
        grid = bytes(sizes) + bytes(12) + b"\2\0\0\0" + struct.pack(f">{len(values)}H", *(round(65535 * v) for v in values))
        parts, offsets, at = [curves[0], matrix, curves[1], grid + bytes(-len(grid) % 4), gamma(2) + gamma(1) * 3], [], 32
        for part in parts:
            offsets.append(at)
            at += len(part)
        return b"mAB \0\0\0\0\4\3\0\0" + struct.pack(">5I", *offsets) + b"".join(parts)
    head = kind.encode() + bytes([0, 0, 0, 0, 4, 3, sizes[0], 0]) + b"".join(fixed(v) for v in (1, 0, 0, 0, 1, 0, 0, 0, 1))
    if kind == "mft1":
        line = bytes(range(256))
        return head + bytes(round(i * i / 255) for i in range(256)) + line * 3 + bytes(round(255 * v) for v in values) + line * 3
    square = [round(65535 * (i / 255) ** 2) for i in range(256)]
    line = [i * 257 for i in range(256)]
    return head + struct.pack(">HH", 256, 2) + struct.pack(">1024H", *square, *line * 3) + struct.pack(
        f">{len(values)}H", *(round(65535 * v) for v in values)) + struct.pack(">6H", *(0, 65535) * 3)


def ink_profile(table: bytes, version: int, tag: bytes = b"A2B0", connection: bytes = b"Lab ") -> bytes:
    body = struct.pack(">I4sII", 1, tag, 144, len(table)) + table
    return (struct.pack(">I4sI4s4s4s6H4s", 128 + len(body), bytes(4), version << 24, b"prtr", b"CMYK", connection, 2026, 1, 1, 0, 0, 0,
                        b"acsp") + bytes(28) + b"".join(fixed(v) for v in D50_XYZ) + bytes(48) + body)


class InkColors(_MediaTestCase):
    INKS = [(0, 0, 0, 0), (255, 0, 0, 0), (0, 255, 0, 0), (0, 0, 255, 0), (0, 0, 0, 255), (255, 255, 255, 255),
            (100, 0, 0, 0), (30, 200, 90, 40), (128, 128, 128, 128), (77, 11, 201, 95), (250, 240, 3, 17), (15, 30, 45, 200)]

    def lab(self, c, m, y, k) -> tuple[float, float, float]:
        """The color of inks from 0 to 1, after the curve of the first one."""
        return 100 - 25 * c - 22 * m - 9 * y - 40 * k, -30 * c + 45 * m - 6 * y, -28 * c + 4 * m + 50 * y

    def expected(self, color, black: float) -> tuple[int, ...]:
        """The sRGB color of L*, a* and b*. The light of `black` becomes 0."""
        light, a, b = color
        f = (light + 16) / 116
        point = [white * (v ** 3 if v > 6 / 29 else 3 * (6 / 29) ** 2 * (v - 4 / 29))
                 for v, white in zip((f + a / 500, f, f - b / 200), D50_XYZ)]
        point = [(v - black * white) / (1 - black) for v, white in zip(point, D50_XYZ)]
        return tuple(round(255 * srgb_encode(v)) for v in apply(inverse(to_xyz(SRGB)), apply(adapt(D50_XYZ, xyz(D65)), point)))

    @unittest.expectedFailure  # A profile for CMYK is not used, and the colors are `C * K / 255` of the inverted values.
    def test_inks_have_the_colors_of_the_profile(self):
        def squared(inks):
            c, m, y, k = (v / 255 for v in inks)
            return c * c, m, y, k

        def stored(scale, *inks):  # `scale` is that of the numbers from 0 to 1 which stand for L*, and a* and b* go with it.
            light, a, b = self.lab(*inks)
            return light / 100 * scale, (a + 128) / 255 * scale, (b + 128) / 255 * scale

        old = 65280 / 65535
        half = [tuple(v * (0.5 if i < 3 else 1) for i, v in enumerate(inks)) for inks in map(squared, self.INKS)]
        through = [tuple((0.8 * v ** 1.5 + 0.1) ** 1.25 for v in stored(1, *inks)) for inks in half]
        curved = [(100 * v[0], 255 * v[1] - 128, 255 * v[2] - 128) for v in through]
        plain = [self.lab(*squared(inks)) for inks in self.INKS]
        profiles = {
            "mft1": (ink_profile(ink_table("mft1", (2,) * 4, lambda *i: stored(1, *i)), 2), plain, 0),
            "mft2": (ink_profile(ink_table("mft2", (3,) * 4, lambda *i: (self.lab(*i)[0] / 100 * old, *(
                (v + 128) * 256 / 65535 for v in self.lab(*i)[1:]))), 2), plain, 0),
            "colorimetric": (ink_profile(ink_table("mft2", (2,) * 4, lambda *i: (self.lab(*i)[0] / 100 * old, *(
                (v + 128) * 256 / 65535 for v in self.lab(*i)[1:]))), 4, b"A2B1"), plain, 0),
            "mab": (ink_profile(ink_table("mAB ", (2, 3, 2, 5), lambda c, m, y, k: stored(1, c / 2, m / 2, y / 2, k)), 4), curved, 0.0034731),
        }
        want = {}
        for name, (profile, colors, black) in profiles.items():
            planes = [[[255 - inks[i] for inks in self.INKS for _ in range(8)]] * 8 for i in range(4)]
            self.path(f"{name}.jpg", dct_jpeg(planes, [(1, 1)] * 4, adobe(0), jpeg_profile(profile), ids=(1, 2, 3, 4)))
            want[name] = [self.expected(color, black) for color in colors]
        # YCCK has the inks as YCbCr, and black as it is.
        rows = [[], [], [], []]
        for c, m, y, k in self.INKS:
            light = 0.299 * c + 0.587 * m + 0.114 * y
            for row, v in zip(rows, (light, 128 + (y - light) / 1.772, 128 + (c - light) / 1.402, 255 - k)):
                row += [min(255, round(v))] * 8
        self.path("ycck.jpg", dct_jpeg([[row] * 8 for row in rows], [(1, 1)] * 4, adobe(2), jpeg_profile(profiles["mft2"][0]), ids=(1, 2, 3, 4)))
        want["ycck"] = want["mft2"]
        # Profiles that can't be used leave the usual formula.
        whole = profiles["mft2"][0]
        for name, profile in {"cut": whole[:300], "other": whole.replace(b"CMYK", b"CMY ", 1), "empty": ink_profile(b"mft2" + bytes(60), 2)}.items():
            self.path(f"{name}.jpg", dct_jpeg(planes, [(1, 1)] * 4, adobe(0), jpeg_profile(profile), ids=(1, 2, 3, 4)))
            want[name] = [tuple(round((255 - v) * (255 - inks[3]) / 255) for v in inks[:3]) for inks in self.INKS]
        lines = self.run_media("""
void main() {
	for name in [NAMES] {
		ImageBuffer image = JpegCodec.decode(File.readBytes(f"DIR/{name}.jpg"));
		string line = space(image);
		for (i64 at = 0; at < 12; at += 1) { line = f"{line},{pixel(image, at * 8 + 4)}"; }
		Console.print(line);
	}
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in want)).replace("DIR", self._tmp.name))
        self.assertEqual(len(lines), len(want))
        for name, line in zip(want, lines):
            space, *pixels = line.split(",")
            self.assertEqual(space, "sRGB")
            for inks, pixel, color in zip(self.INKS, pixels, want[name]):
                got = tuple(map(int, pixel.split()))
                far = max(abs(a - b) for a, b in zip(got, color))
                self.assertLessEqual(far, {"mft1": 3, "ycck": 3}.get(name, 1), f"{name} {inks}: {got}, not {color}")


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
