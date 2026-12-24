"""ICC profiles that say with a table what color the values of an image are, or that connect through L*a*b*.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_media_profiles
"""

import struct
import unittest
from itertools import product

from test_media_color import (
    COLOR, D50_XYZ, D65, P3, SRGB, _MediaTestCase, adapt, adobe, apply, as_srgb, dct_jpeg, fixed, icc, inverse, jpeg_profile, png,
    png_profile, segment, solid_jpeg, srgb_encode, to_xyz, xyz)


def color_table(kind: str, sizes: tuple[int, ...], node) -> bytes:
    """The table of an ICC profile that says what color some inputs give: `mft1`, `mft2` or `mAB `. `node` gives the three stored
    values from 0 to 1 for inputs from 0 to 1. The first input goes through a curve before that, its square, and in a `mAB ` the
    stored values go through the curve of 1.5, the matrix 0.8 v + 0.1 and the curve of 1.25."""
    inputs = len(sizes)
    values = [v for at in product(*(range(n) for n in sizes)) for v in node(*(i / (n - 1) for i, n in zip(at, sizes)))]
    if kind == "mAB ":
        gamma = lambda g: b"para" + struct.pack(">IHH", 0, 0, 0) + fixed(g)
        curves = [gamma(g) * 3 for g in (1.25, 1.5)]
        matrix = b"".join(fixed(v) for v in (0.8, 0, 0, 0, 0.8, 0, 0, 0, 0.8, 0.1, 0.1, 0.1))
        grid = bytes(sizes) + bytes(16 - inputs) + b"\2\0\0\0" + struct.pack(f">{len(values)}H", *(round(65535 * v) for v in values))
        parts, offsets, at = [curves[0], matrix, curves[1], grid + bytes(-len(grid) % 4), gamma(2) + gamma(1) * (inputs - 1)], [], 32
        for part in parts:
            offsets.append(at)
            at += len(part)
        return b"mAB \0\0\0\0" + bytes([inputs, 3, 0, 0]) + struct.pack(">5I", *offsets) + b"".join(parts)
    head = kind.encode() + bytes([0, 0, 0, 0, inputs, 3, sizes[0], 0]) + b"".join(fixed(v) for v in (1, 0, 0, 0, 1, 0, 0, 0, 1))
    if kind == "mft1":
        line = bytes(range(256))
        return head + bytes(round(i * i / 255) for i in range(256)) + line * (inputs - 1) + bytes(round(255 * v) for v in values) + line * 3
    square = [round(65535 * (i / 255) ** 2) for i in range(256)]
    line = [i * 257 for i in range(256)]
    return head + struct.pack(">HH", 256, 2) + struct.pack(f">{256 * inputs}H", *square, *line * (inputs - 1)) + struct.pack(
        f">{len(values)}H", *(round(65535 * v) for v in values)) + struct.pack(">6H", *(0, 65535) * 3)


def srgb_of_lab(color, black: float = 0) -> tuple[int, ...]:
    """The sRGB color of L*, a* and b*. The light of `black` becomes 0."""
    light, a, b = color
    f = (light + 16) / 116
    point = [white * (v ** 3 if v > 6 / 29 else 3 * (6 / 29) ** 2 * (v - 4 / 29))
             for v, white in zip((f + a / 500, f, f - b / 200), D50_XYZ)]
    point = [(v - black * white) / (1 - black) for v, white in zip(point, D50_XYZ)]
    return tuple(round(255 * srgb_encode(v)) for v in apply(inverse(to_xyz(SRGB)), apply(adapt(D50_XYZ, xyz(D65)), point)))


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
            "mft1": (ink_profile(color_table("mft1", (2,) * 4, lambda *i: stored(1, *i)), 2), plain, 0),
            "mft2": (ink_profile(color_table("mft2", (3,) * 4, lambda *i: (self.lab(*i)[0] / 100 * old, *(
                (v + 128) * 256 / 65535 for v in self.lab(*i)[1:]))), 2), plain, 0),
            "colorimetric": (ink_profile(color_table("mft2", (2,) * 4, lambda *i: (self.lab(*i)[0] / 100 * old, *(
                (v + 128) * 256 / 65535 for v in self.lab(*i)[1:]))), 4, b"A2B1"), plain, 0),
            "mab": (ink_profile(color_table("mAB ", (2, 3, 2, 5), lambda c, m, y, k: stored(1, c / 2, m / 2, y / 2, k)), 4), curved, 0.0034731),
        }
        want = {}
        for name, (profile, colors, black) in profiles.items():
            planes = [[[255 - inks[i] for inks in self.INKS for _ in range(8)]] * 8 for i in range(4)]
            self.path(f"{name}.jpg", dct_jpeg(planes, [(1, 1)] * 4, adobe(0), jpeg_profile(profile), ids=(1, 2, 3, 4)))
            want[name] = [srgb_of_lab(color, black) for color in colors]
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

    # Today the memory isn't counted, and the colors of this small image take 14 MB for a moment.
    @unittest.expectedFailure
    def test_the_colors_of_inks_count_against_the_limit(self):
        profile = ink_profile(color_table("mAB ", (2, 2, 2, 200), lambda c, m, y, k: (1 - (c + m + y + k) / 4, 0.5, 0.5)), 4)
        self.path("inks.jpg", solid_jpeg((200, 100, 50, 220), adobe(0), jpeg_profile(profile), ids=(1, 2, 3, 4)))
        lines = self.run_media("""
void main() {
	MemoryRange<u8> file = File.readBytes("DIR/inks.jpg");
	i64 needed = 0;
	for most in [8192, 600000, 1000000] {
		try {
			ImageBuffer image = JpegCodec.decode(file, needed > 0 ? needed : most);
			Console.print(f"{needed} {image.problem || "whole"}");
			return;
		} catch (OutOfMemory error) {
			Console.print(error.message());
			needed = most == 8192 ? 0 : error.requested;
		}
	}
}
""".replace("DIR", self._tmp.name))
        # 18 values of each ink give a color of 6 bytes, and the grid of the profile has 4800 numbers.
        table, both = 18 ** 4 * 6, 18 ** 4 * 6 + 4800 * 4
        work = lambda bytes, most: f"JPEG: decoding takes {bytes} bytes besides the image, and maxBytes allows {most}"
        self.assertEqual(lines, [work(4800 * 4, 8192), work(both, 600000), f"{both} whole"])
        self.assertLess(both - table, 20000)


class ConnectedColors(_MediaTestCase):
    def converted(self, files: dict[str, bytes]) -> dict[str, str]:
        """For each PNG its first pixels as sRGB, or why they can't be converted."""
        for name, content in files.items():
            self.path(f"{name}.png", content)
        lines = self.run_media("""
void main() {
	for name in [NAMES] {
		ImageBuffer image = PngCodec.decode(File.readBytes(f"DIR/{name}.png"));
		try {
			ImageBuffer shown = Color.convertColorSpace(image, ColorSpace.SRGB);
			string line = pixel(shown);
			for (i64 x = 1; x < image.width; x += 1) { line = f"{line}, {pixel(shown, x)}"; }
			string? problem = shown.problem;
			Console.print(problem == null ? line : f"{line}: {problem}");
		} catch (FormatError error) {
			Console.print(error.message());
		}
	}
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in files)).replace("DIR", self._tmp.name))
        self.assertEqual(len(lines), len(files))
        return dict(zip(files, lines))

    def test_the_curve_of_a_gray_profile_can_give_lightness(self):
        values = (0, 5, 60, 128, 200, 255)
        gray = lambda connection, curve: icc("Gray", SRGB, curve, kind=b"GRAY", connection=connection)
        file = lambda profile: png(len(values), 0, [bytes(values)], png_profile(profile))
        got = self.converted({"light": file(gray(b"XYZ ", 1.8)), "lightness": file(gray(b"Lab ", [0, 65535])),
                              "curved": file(gray(b"Lab ", 1.8)), "other": file(gray(b"Luv ", 1.8)),
                              "matrix": png(1, 2, [bytes(COLOR)], png_profile(icc("Matrix", P3, 2.2, connection=b"Luv ")))})
        shown = lambda colors: ", ".join(" ".join(map(str, (*color, 255))) for color in colors)
        gamma = round(1.8 * 256) / 256
        self.assertEqual(got, {
            "light": shown([(round(255 * srgb_encode((v / 255) ** gamma)),) * 3 for v in values]),
            "lightness": shown([srgb_of_lab((100 * v / 255, 0, 0)) for v in values]),
            "curved": shown([srgb_of_lab((100 * (v / 255) ** gamma, 0, 0)) for v in values]),
            "other": "the profile can't be read: it connects through Luv, not XYZ or Lab",
            "matrix": "the profile can't be read: it connects through Luv, not XYZ or Lab",
        })

    def test_the_table_of_a_profile_counts_and_not_its_matrix(self):
        colors = [(0, 0, 0), (255, 255, 255), (204, 100, 50), (10, 200, 90), (77, 11, 201), (128, 128, 128)]

        def lab(r, g, b):  # The first value goes through its curve before.
            return 8 + 20 * r + 60 * g + 10 * b, 40 * r - 50 * g + 9 * b, 25 * r + 20 * g - 45 * b

        def stored(scale, *values):
            light, a, b = lab(*values)
            return light / 100 * scale, (a + 128) / 255 * scale, (b + 128) / 255 * scale

        old = 65280 / 65535
        wide = lambda *v: (lab(*v)[0] / 100 * old, *((x + 128) * 256 / 65535 for x in lab(*v)[1:]))
        straight = [lab((r / 255) ** 2, g / 255, b / 255) for r, g, b in colors]
        through = [tuple((0.8 * v ** 1.5 + 0.1) ** 1.25 for v in stored(1, (r / 255) ** 2, g / 255, b / 255)) for r, g, b in colors]
        curved = [(100 * v[0], 255 * v[1] - 128, 255 * v[2] - 128) for v in through]
        tables = {
            "mft1": (2, b"A2B0", color_table("mft1", (2, 2, 2), lambda *v: stored(1, *v)), straight, 0),
            "mft2": (2, b"A2B0", color_table("mft2", (5, 5, 5), wide), straight, 0),
            "mab": (4, b"A2B0", color_table("mAB ", (2, 3, 2), lambda *v: stored(1, *v)), curved, 0.0034731),
        }
        files = {name: png(len(colors), 2, [bytes(v for color in colors for v in color)], png_profile(
            icc(name, P3, 2.2, version, connection=b"Lab ", tables=[(tag, table)]))) for name, (version, tag, table, _, _) in tables.items()}
        # A gray one has a table of one input.
        shades = (0, 60, 128, 255)
        ramp = color_table("mft2", (2,), lambda v: (v * old, 128 * 256 / 65535, 128 * 256 / 65535))
        files["gray"] = png(len(shades), 0, [bytes(shades)], png_profile(icc("Gray", P3, 2.2, 2, b"GRAY", b"Lab ", [(b"A2B0", ramp)])))
        # A table of how the colors measure only counts if there are no curves.
        measured = [(b"A2B1", tables["mft2"][2])]
        beside = icc("Beside", P3, 2.2, connection=b"Lab ", tables=measured)
        files["beside"] = png(1, 2, [bytes(COLOR)], png_profile(beside))
        files["measured"] = png(len(colors), 2, [bytes(v for color in colors for v in color)], png_profile(
            beside.replace(b"rTRC", b"none").replace(b"rXYZ", b"nada")))
        files["cut"] = png(1, 2, [bytes(COLOR)], png_profile(icc("Cut", P3, 2.2, connection=b"Lab ", tables=[(b"A2B0", tables["mab"][2][:60])])))
        got = self.converted(files)
        self.assertRegex(got.pop("cut"), "^the profile can't be read: .*(cut off|truncated)")
        want = {name: [srgb_of_lab(color, black) for color in expected] for name, (_, _, _, expected, black) in tables.items()}
        want["measured"] = want["mft2"]
        want["beside"] = [as_srgb(COLOR, P3, lambda v: v ** (round(2.2 * 256) / 256))]
        want["gray"] = [srgb_of_lab((100 * (v / 255) ** 2, 0, 0)) for v in shades]
        for name, line in got.items():
            for color, pixel in zip(want[name], line.split(", ")):
                far = max(abs(a - b) for a, b in zip(map(int, pixel.split()), color))
                self.assertLessEqual(far, {"mft1": 3}.get(name, 1), f"{name}: {line}, not {want[name]}")

    # Today a table without a grid makes a profile useless, and so does a damaged table beside a good matrix.
    @unittest.expectedFailure
    def test_a_profile_is_used_as_far_as_it_is_good(self):
        colors = [(0, 0, 0), (255, 255, 255), (204, 100, 50), (10, 200, 90)]
        table = color_table("mAB ", (2, 2, 2), lambda *v: v)
        # The positions of the grid and of the curves before it are 0 if there are none.
        bare = table[:24] + bytes(8) + table[32:]
        file = lambda profile: png(len(colors), 2, [bytes(v for color in colors for v in color)], png_profile(profile))
        profile = lambda content, **options: icc("P", P3, 2.2, connection=b"Lab ", tables=[(b"A2B0", content)], **options)
        cut = profile(table[:60])
        shades = (0, 60, 255)
        got = self.converted({
            "bare": file(profile(bare)), "cut": file(cut), "alone": file(cut.replace(b"rTRC", b"none").replace(b"rXYZ", b"nada")),
            "gray": png(len(shades), 0, [bytes(shades)], png_profile(profile(table[:60], kind=b"GRAY")))})
        self.assertRegex(got.pop("alone"), "^the profile can't be read: .*cut off$")
        through = [tuple((0.8 * (v / 255) ** 1.5 + 0.1) ** 1.25 for v in color) for color in colors]
        gamma = round(2.2 * 256) / 256
        want = {
            "bare": ([srgb_of_lab((100 * v[0], 255 * v[1] - 128, 255 * v[2] - 128), 0.0034731) for v in through], None),
            "cut": ([as_srgb(color, P3, lambda v: v ** gamma) for color in colors], "the table of the profile can't be used: .*cut off"),
            "gray": ([srgb_of_lab((100 * (v / 255) ** gamma, 0, 0)) for v in shades], "the table of the profile can't be used: .*"),
        }
        for name, (expected, problem) in want.items():
            line, _, said = got[name].partition(": ")
            self.assertRegex(said, f"^{problem or ''}$", name)
            pixels = [tuple(map(int, pixel.split()))[:3] for pixel in line.split(", ")]
            self.assertEqual(len(pixels), len(expected))
            far = max(abs(a - b) for pixel, color in zip(pixels, expected) for a, b in zip(pixel, color))
            self.assertLessEqual(far, 1, f"{name}: {line}, not {expected}")


class ProfilesInPieces(_MediaTestCase):
    SPACE = """
string spaceOf(ImageInfo info) {
	ColorSpace? space = info.colorSpace;
	return space == null ? "none" : colorSpaceName(space);
}
"""

    def test_a_photo_with_a_damaged_profile_is_shown(self):
        profile = icc("P3", P3, 2.2)
        piece = lambda number, count, content: segment(0xE2, b"ICC_PROFILE\0" + bytes([number, count]) + content)
        first, second = profile[:200], profile[200:]
        files = {
            "whole": [piece(2, 2, second), piece(1, 2, first)],
            "missing": [piece(1, 2, first)],
            "repeated": [piece(1, 2, first), piece(1, 2, first), piece(2, 2, second)],
            "beyond": [piece(1, 2, first), piece(3, 2, second)],
            "counts": [piece(1, 2, first), piece(2, 3, second)],
        }
        for name, pieces in files.items():
            self.path(f"{name}.jpg", solid_jpeg(COLOR, adobe(0), *pieces))
        lines = self.run_media(self.SPACE + """
void main() {
	for name in ["whole", "missing", "repeated", "beyond", "counts"] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}.jpg");
		try {
			ImageBuffer image = JpegCodec.decode(file);
			string? problem = image.problem;
			string converted = "";
			try { converted = pixel(Color.convertColorSpace(image, ColorSpace.SRGB)); } catch (FormatError error) { converted = error.message(); }
			Console.print(f"{name}: {pixel(image)}, {space(image)}, {converted}, {problem == null ? "whole" : problem}, {spaceOf(JpegCodec.readInfo(file))}");
		} catch (FormatError error) {
			Console.print(f"{name}: {error.message()}");
		}
	}
}
""".replace("DIR", self._tmp.name))
        shown = " ".join(map(str, as_srgb(COLOR, P3, lambda v: v ** (round(2.2 * 256) / 256))))
        said = lambda why: f"204 100 50 255, none, the profile can't be read: {why}, the profile can't be read: {why}, none"
        self.assertEqual(lines, [
            f"whole: 204 100 50 255, none, {shown} 255, whole, none",
            "missing: " + said("a piece of it is missing"),
            "repeated: " + said("a piece of it is there twice"),
            "beyond: " + said("its pieces are numbered wrongly"),
            "counts: " + said("its pieces are numbered wrongly"),
        ])

    def test_decode_and_read_info_say_the_same_about_inks(self):
        inks = ink_profile(color_table("mft2", (2,) * 4, lambda c, m, y, k: (1 - (c + m + y + k) / 4, 0.5, 0.5)), 2)
        solid = lambda *segments: solid_jpeg((200, 100, 50, 220), adobe(0), *segments, ids=(1, 2, 3, 4))
        for name, file in {"table": solid(jpeg_profile(inks)), "plain": solid(), "cut": solid(jpeg_profile(inks[:300]))}.items():
            self.path(f"{name}.jpg", file)
        lines = self.run_media(self.SPACE + """
void main() {
	for name in ["table", "plain", "cut"] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}.jpg");
		ImageBuffer image = JpegCodec.decode(file);
		ImageInfo info = JpegCodec.readInfo(file);
		string? problem = image.problem;
		Console.print(f"{name}: {space(image)}, {spaceOf(info)}, {info.profile == null && image.profile == null}, {problem == null ? "whole" : problem}");
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["table: sRGB, sRGB, true, whole", "plain: sRGB, sRGB, true, whole",
                                 "cut: sRGB, sRGB, true, the profile can't be read: ICC profile size mismatch or truncated"])


if __name__ == "__main__":
    unittest.main()
