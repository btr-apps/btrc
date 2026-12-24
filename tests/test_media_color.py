"""Colors, sizes and formats that Library.Media reads and writes, against files and values made here from the formats' rules.

The profiles, PNGs and JPEGs are built byte by byte in Python, and the expected colors are calculated here in double
precision. On macOS the profiles that btrc writes are also read by the system's own color management (`sips`).

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_media_color
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path
from random import Random

from test_stdlib_media_ml import _SharedStoreTestCase

SYSTEM_PROFILES = Path("/System/Library/ColorSync/Profiles")
DEPS = ["Library.Core", "Library.Media", "Library.System"]
IMPORTS = """
import Library.Media.{Color, ColorTables, Exif, ExifTables, Image, JpegCodec, PixelTables, PngCodec, QoiCodec};
import Library.System.File;

string space(ImageBuffer image) {
	ColorSpace? space = image.colorSpace;
	return space == null ? "none" : colorSpaceName(space);
}

string pixel(ImageBuffer image, i64 x = 0) {
	var (r, g, b, a) = image.getPixelRGBA8(x, 0);
	return f"{r} {g} {b} {a}";
}

"""

# Primaries and white points as x, y.
SRGB = ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06))
P3 = ((0.68, 0.32), (0.265, 0.69), (0.15, 0.06))
APPLE_RGB = ((0.625, 0.34), (0.28, 0.595), (0.155, 0.07))
D65 = (0.3127, 0.3290)
D50_XYZ = (0.9642, 1.0, 0.8249)
BRADFORD = ((0.8951, 0.2664, -0.1614), (-0.7502, 1.7135, 0.0367), (0.0389, -0.0685, 1.0296))
SRGB_PARAMETERS = (2.4, 1 / 1.055, 0.055 / 1.055, 1 / 12.92, 0.04045)


def multiply(a, b):
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(len(b[0]))) for i in range(3))


def apply(m, v):
    return tuple(sum(m[i][k] * v[k] for k in range(3)) for i in range(3))


def inverse(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return tuple(tuple(v / det for v in row) for row in (
        (e * i - f * h, c * h - b * i, b * f - c * e),
        (f * g - d * i, a * i - c * g, c * d - a * f),
        (d * h - e * g, b * g - a * h, a * e - b * d)))


def xyz(point):
    x, y = point
    return (x / y, 1.0, (1 - x - y) / y)


def adapt(source, target):
    ratio = [t / s for s, t in zip(apply(BRADFORD, source), apply(BRADFORD, target))]
    return multiply(inverse(BRADFORD), tuple(tuple(ratio[i] * v for v in BRADFORD[i]) for i in range(3)))


def to_xyz(primaries, white=D65):
    """Linear RGB to XYZ, for the white point itself."""
    columns = tuple(zip(*(xyz(p) for p in primaries)))
    scale = apply(inverse(columns), xyz(white))
    return tuple(tuple(columns[i][j] * scale[j] for j in range(3)) for i in range(3))


def srgb_encode(v):
    v = min(max(v, 0.0), 1.0)
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def srgb_decode(v):
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def as_srgb(rgb, primaries, decode, white=D65):
    """The 8-bit sRGB color of 8-bit values stored with other primaries and another curve."""
    linear = apply(to_xyz(primaries, white), [decode(v / 255) for v in rgb])
    linear = apply(adapt(xyz(white), xyz(D65)), linear)
    return tuple(round(255 * srgb_encode(v)) for v in apply(inverse(to_xyz(SRGB)), linear))


def fixed(v):
    return struct.pack(">i", round(v * 65536))


def icc(name, primaries, curve, version=4, kind=b"RGB "):
    """A matrix profile: `curve` is a gamma, a tuple of `para` type 3 parameters, or a list of table entries."""
    matrix = multiply(adapt(xyz(D65), D50_XYZ), to_xyz(primaries))
    if version == 4:
        raw = name.encode("utf-16-be")
        description = b"mluc" + struct.pack(">IIIHHII", 0, 1, 12, 0x656E, 0x5553, len(raw), 28) + raw
    else:
        description = b"desc" + struct.pack(">II", 0, len(name) + 1) + name.encode() + bytes(1 + 4 + 4 + 2 + 1 + 67)
    if isinstance(curve, tuple):
        tone = b"para" + struct.pack(">IHH", 0, 3, 0) + b"".join(fixed(v) for v in curve)
    elif isinstance(curve, list):
        tone = b"curv" + struct.pack(">II", 0, len(curve)) + struct.pack(f">{len(curve)}H", *curve)
    else:
        tone = b"curv" + struct.pack(">IIH", 0, 1, round(curve * 256))
    white = b"XYZ " + bytes(4) + b"".join(fixed(v) for v in D50_XYZ)
    tags = [(b"desc", description), (b"wtpt", white)]
    if kind == b"GRAY":
        tags.append((b"kTRC", tone))
    else:
        for j, channel in enumerate((b"r", b"g", b"b")):
            tags.append((channel + b"XYZ", b"XYZ " + bytes(4) + b"".join(fixed(matrix[i][j]) for i in range(3))))
            tags.append((channel + b"TRC", tone))
    table, data, start = b"", b"", 132 + 12 * len(tags)
    for signature, content in tags:
        table += signature + struct.pack(">II", start + len(data), len(content))
        data += content + bytes(-len(content) % 4)
    body = struct.pack(">I", len(tags)) + table + data
    head = struct.pack(">I4sI4s4s4s6H4s", 128 + len(body), bytes(4), version << 24, b"mntr", kind, b"XYZ ",
                       2026, 1, 1, 0, 0, 0, b"acsp") + bytes(28) + b"".join(fixed(v) for v in D50_XYZ) + bytes(48)
    return head + body


def chunk(kind: bytes, content: bytes) -> bytes:
    return struct.pack(">I", len(content)) + kind + content + struct.pack(">I", zlib.crc32(kind + content))


def png(width, color_type, rows: list[bytes], *chunks: tuple[bytes, bytes], depth=8) -> bytes:
    head = struct.pack(">IIBBBBB", width, len(rows), depth, color_type, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + b"".join(chunk(k, c) for k, c in chunks)
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in rows))) + chunk(b"IEND", b""))


def png_profile(profile: bytes) -> tuple[bytes, bytes]:
    return b"iCCP", b"profile\0\0" + zlib.compress(profile)


def segment(marker: int, content: bytes) -> bytes:
    return struct.pack(">BBH", 0xFF, marker, len(content) + 2) + content


JFIF = segment(0xE0, b"JFIF\0\1\1\0\0\1\0\1\0\0")


def adobe(transform: int) -> bytes:
    return segment(0xEE, b"Adobe" + struct.pack(">HHHB", 100, 0, 0, transform))


def jpeg_profile(profile: bytes) -> bytes:
    return segment(0xE2, b"ICC_PROFILE\0\1\1" + profile)


def solid_jpeg(components, *segments: bytes, ids=(1, 2, 3)) -> bytes:
    """An 8 x 8 baseline JPEG whose components are each one value."""
    return dct_jpeg([[[v] * 8] * 8 for v in components], [(1, 1)] * len(components), *segments, ids=ids)


ZIGZAG = sorted(range(64), key=lambda i: (i // 8 + i % 8, i // 8 if (i // 8 + i % 8) % 2 else i % 8))
COSINES = [[(math.sqrt(1 / 8) if u == 0 else 0.5) * math.cos((2 * x + 1) * u * math.pi / 16) for x in range(8)] for u in range(8)]
AC_SYMBOLS = [run << 4 for run in range(16)] + [run << 4 | size for run in range(16) for size in range(1, 11)]


def coefficients(plane, bx, by):
    """The coefficients of one 8 x 8 block in zigzag order, in steps of 1. Beyond the plane, its edges go on."""
    block = [[plane[min(by * 8 + y, len(plane) - 1)][min(bx * 8 + x, len(plane[0]) - 1)] - 128 for x in range(8)] for y in range(8)]
    rows = [[sum(row[x] * COSINES[u][x] for x in range(8)) for u in range(8)] for row in block]
    flat = [round(sum(rows[y][u] * COSINES[v][y] for y in range(8))) for v in range(8) for u in range(8)]
    return [flat[i] for i in ZIGZAG]


def signed_bits(v):
    size = abs(v).bit_length()
    return size, format(v if v > 0 else v + (1 << size) - 1, f"0{size}b") if size else ""


def ac_bits(block):
    bits, run = "", 0
    for v in block[1:]:
        if v == 0:
            run += 1
            continue
        while run > 15:
            bits, run = bits + format(AC_SYMBOLS.index(0xF0), "08b"), run - 16
        size, tail = signed_bits(v)
        bits, run = bits + format(AC_SYMBOLS.index(run << 4 | size), "08b") + tail, 0
    return bits + (format(0, "08b") if run else "")


def dct_jpeg(planes, sampling, *segments: bytes, progressive=False, restart=0, ids=(1, 2, 3)) -> bytes:
    """A JPEG of whole component values: baseline, or progressive with one scan of first coefficients and one of the others
    for each component. The first component has the image's size."""
    max_h, max_v = max(h for h, _ in sampling), max(v for _, v in sampling)
    height, width = len(planes[0]), len(planes[0][0])
    ids = ids[:len(planes)]

    def scan(units, header):
        out = b""
        step = restart or len(units)
        for n, start in enumerate(range(0, len(units), step)):
            last, bits = {}, ""
            for unit in units[start:start + step]:
                for c, bx, by, parts in unit:
                    block = coefficients(planes[c], bx, by)
                    if "dc" in parts:
                        size, tail = signed_bits(block[0] - last.get(c, 0))
                        last[c] = block[0]
                        bits += format(size, "04b") + tail
                    if "ac" in parts:
                        bits += ac_bits(block)
            bits += "1" * (-len(bits) % 8)
            out += (bytes([0xFF, 0xD0 + (n - 1) % 8]) if n else b"") + bytes(
                int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)).replace(b"\xff", b"\xff\0")
        return segment(0xDA, header) + out

    def interleaved(parts):
        return [[(c, mx * h + x, my * v + y, parts) for c, (h, v) in enumerate(sampling) for y in range(v) for x in range(h)]
                for my in range(-(-height // (8 * max_v))) for mx in range(-(-width // (8 * max_h)))]

    every = bytes([len(planes)]) + b"".join(bytes([i, 0]) for i in ids)
    if progressive:
        scans = scan(interleaved(["dc"]), every + b"\0\0\0")
        for c, plane in enumerate(planes):
            units = [[(c, bx, by, ["ac"])] for by in range(-(-len(plane) // 8)) for bx in range(-(-len(plane[0]) // 8))]
            scans += scan(units, bytes([1, ids[c], 0, 1, 63, 0]))
    else:
        scans = scan(interleaved(["dc", "ac"]), every + b"\0\x3f\0")
    frame = struct.pack(">BHHB", 8, height, width, len(planes)) + b"".join(
        bytes([i, h << 4 | v, 0]) for i, (h, v) in zip(ids, sampling))
    return (b"\xff\xd8" + b"".join(segments) + segment(0xDB, b"\0" + bytes([1] * 64))
            + segment(0xC2 if progressive else 0xC0, frame)
            + segment(0xC4, b"\x00" + bytes([0, 0, 0, 12] + [0] * 12) + bytes(range(12)))
            + segment(0xC4, b"\x10" + bytes([0] * 7 + [len(AC_SYMBOLS)] + [0] * 8) + bytes(AC_SYMBOLS))
            + (segment(0xDD, struct.pack(">H", restart)) if restart else b"") + scans + b"\xff\xd9")


# Converted from any profile here, each channel of this color is at least 0.1 away from where 8 bits round up or down.
COLOR = (204, 100, 50)


class _MediaTestCase(_SharedStoreTestCase):
    def path(self, name: str, content: bytes | None = None) -> str:
        path = Path(self._tmp.name) / name
        if content is not None:
            path.write_bytes(content)
        return str(path)

    def run_media(self, body: str) -> list[str]:
        extra = "import Library.Media.ColorProfile;\n" if "ColorProfile" in body else ""
        return self._run(DEPS, extra + IMPORTS + body)


class ProfilesRead(_MediaTestCase):
    FILES = {
        "p3-v4": icc("Display P3", P3, SRGB_PARAMETERS),
        "p3-v2": icc("P3 as a table", P3, [round(65535 * srgb_decode(i / 1023)) for i in range(1024)], version=2),
        "apple": icc("Apple RGB, sRGB in name only", APPLE_RGB, 1.8),
        "srgb": icc("Unnamed", SRGB, SRGB_PARAMETERS),
        "broken": icc("Broken", P3, 2.2)[:200],
    }

    def expected(self) -> list[str]:
        apple = as_srgb(COLOR, APPLE_RGB, lambda v: v ** (round(1.8 * 256) / 256))
        p3 = as_srgb(COLOR, P3, srgb_decode)
        return [
            f"p3-v4: Display P3, 204 100 50 255, {' '.join(map(str, p3))} 255",
            f"p3-v2: Display P3, 204 100 50 255, {' '.join(map(str, p3))} 255",
            f"apple: none, 204 100 50 255, {' '.join(map(str, apple))} 255",
            "srgb: sRGB, 204 100 50 255, 204 100 50 255",
            "broken: none, 204 100 50 255, the profile can't be read: ICC profile size mismatch or truncated",
        ]

    BODY = """
void main() {
	for name in ["p3-v4", "p3-v2", "apple", "srgb", "broken"] {
		ImageBuffer image = CODEC.decode(File.readBytes(f"DIR/{name}.EXT"));
		string converted = "";
		try { converted = pixel(Color.convertColorSpace(image, ColorSpace.SRGB)); } catch (FormatError e) { converted = e.message(); }
		Console.print(f"{name}: {space(image)}, {pixel(image)}, {converted}");
	}
}
"""

    def test_png_profiles_are_honored(self):
        for name, profile in self.FILES.items():
            self.path(f"{name}.png", png(1, 2, [bytes(COLOR)], png_profile(profile)))
        body = self.BODY.replace("CODEC", "PngCodec").replace("DIR", self._tmp.name).replace("EXT", "png")
        self.assertEqual(self.run_media(body), self.expected())

    def test_jpeg_profiles_are_honored(self):
        for name, profile in self.FILES.items():
            self.path(f"{name}.jpg", solid_jpeg(COLOR, adobe(0), jpeg_profile(profile)))
        body = self.BODY.replace("CODEC", "JpegCodec").replace("DIR", self._tmp.name).replace("EXT", "jpg")
        self.assertEqual(self.run_media(body), self.expected())

    def test_png_color_chunks_are_honored(self):
        chromaticities = b"".join(struct.pack(">I", round(v * 100000)) for point in (D65, *P3) for v in point)
        chunks = {
            "wide": [(b"gAMA", struct.pack(">I", 55556)), (b"cHRM", chromaticities)],
            "pq": [(b"cICP", bytes([9, 16, 0, 1])), png_profile(self.FILES["p3-v4"])],
            "p3": [(b"cICP", bytes([12, 13, 0, 1]))],
            "tagged": [(b"gAMA", struct.pack(">I", 45455)), (b"sRGB", b"\0")],
        }
        for name, extra in chunks.items():
            self.path(f"{name}.png", png(1, 2, [bytes(COLOR)], *extra))
        lines = self.run_media("""
void main() {
	for name in ["wide", "pq", "p3", "tagged"] {
		ImageBuffer image = PngCodec.decode(File.readBytes(f"DIR/{name}.png"));
		Console.print(f"{name}: {space(image)}, {name == "pq" ? "" : pixel(Color.convertColorSpace(image, ColorSpace.SRGB))}");
	}
}
""".replace("DIR", self._tmp.name))
        wide = as_srgb(COLOR, P3, lambda v: v ** (100000 / 55556))
        p3 = as_srgb(COLOR, P3, srgb_decode)
        self.assertEqual(lines, [f"wide: none, {' '.join(map(str, wide))} 255", "pq: Rec. 2020 PQ, ",
                                 f"p3: Display P3, {' '.join(map(str, p3))} 255", "tagged: sRGB, 204 100 50 255"])

    @unittest.skipUnless(SYSTEM_PROFILES.is_dir(), "needs macOS's own profiles")
    def test_the_profiles_of_macos_are_recognized(self):
        lines = self.run_media("""
void main() {
	for name in ["Display P3", "sRGB Profile", "AdobeRGB1998", "ITU-2020", "Generic RGB Profile", "Generic Gray Gamma 2.2 Profile", "Generic CMYK Profile"] {
		ColorProfile profile = ColorProfile.fromIcc(File.readBytes(f"DIR/{name}.icc"));
		ColorSpace? space = profile.colorSpace;
		string? problem = profile.problem;
		Console.print(f"{profile.name}: {space == null ? "none" : colorSpaceName(space)}, {problem == null ? "readable" : problem}");
	}
}
""".replace("DIR", str(SYSTEM_PROFILES)))
        self.assertEqual(lines[0], "Display P3: Display P3, readable")
        self.assertEqual([line.split(": ")[1] for line in lines[1:6]], [
            "sRGB, readable", "Adobe RGB (1998), readable", "Rec. 2020, readable", "none, readable",
            # Despite its name, this profile holds the sRGB curve, to within 0.00001.
            "sRGB, readable"])
        self.assertIn("none, the profile is for CMYK values", lines[6])


class ColorsWritten(_MediaTestCase):
    def test_encoders_convert_or_tag_every_color_space(self):
        lines = self.run_media("""
void main() {
	Vector<ColorSpace> spaces = [ColorSpace.LinearSRGB, ColorSpace.LinearDisplayP3, ColorSpace.DisplayP3, ColorSpace.AdobeRGB, ColorSpace.ProPhotoRGB, ColorSpace.Rec2020, ColorSpace.SRGB];
	for s in spaces {
		ImageBuffer image = ImageBuffer.allocate(8, 8, PixelFormat.RGB8, s);
		for (i64 y = 0; y < 8; y += 1) { for (i64 x = 0; x < 8; x += 1) { image.setPixelRGBA8(x, y, 128, 128, 128); } }
		ImageBuffer p = PngCodec.decode(PngCodec.encode(image));
		ImageBuffer j = JpegCodec.decode(JpegCodec.encode(image, 100));
		ImageBuffer q = QoiCodec.decode(QoiCodec.encode(image));
		Console.print(f"{colorSpaceName(s)}: {space(p)} {pixel(p)}, {space(j)} {pixel(j)}, {space(q)} {pixel(q)}");
	}
}
""")
        gray = {name: round(255 * srgb_encode(decode(128 / 255))) for name, decode in {
            "adobe": lambda v: v ** (563 / 256), "prophoto": lambda v: v ** 1.8,
            "rec2020": lambda v: ((v + 0.09929682680944) / 1.09929682680944) ** (1 / 0.45)}.items()}
        same, light = "128 128 128 255", "188 188 188 255"
        self.assertEqual(lines, [
            f"Linear sRGB: sRGB {light}, sRGB {light}, Linear sRGB {same}",
            f"Linear Display P3: Display P3 {light}, Display P3 {light}, sRGB {light}",
            f"Display P3: Display P3 {same}, Display P3 {same}, sRGB {same}",
            f"Adobe RGB (1998): Adobe RGB (1998) {same}, Adobe RGB (1998) {same}, sRGB {' '.join([str(gray['adobe'])] * 3)} 255",
            f"ProPhoto RGB: ProPhoto RGB {same}, ProPhoto RGB {same}, sRGB {' '.join([str(gray['prophoto'])] * 3)} 255",
            f"Rec. 2020: Rec. 2020 {same}, Rec. 2020 {same}, sRGB {' '.join([str(gray['rec2020'])] * 3)} 255",
            f"sRGB: sRGB {same}, sRGB {same}, sRGB {same}",
        ])

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("sips"), "needs macOS's sips")
    def test_macos_reads_the_profiles_that_btrc_writes(self):
        self.run_media("""
void main() {
	ImageBuffer image = ImageBuffer.allocate(8, 8, PixelFormat.RGB8, ColorSpace.DisplayP3);
	for (i64 y = 0; y < 8; y += 1) { for (i64 x = 0; x < 8; x += 1) { image.setPixelRGBA8(x, y, 204, 100, 50); } }
	File.writeBytes("DIR/p3.png", PngCodec.encode(image));
	File.writeBytes("DIR/p3.jpg", JpegCodec.encode(image, 100));
}
""".replace("DIR", self._tmp.name))
        for name in ("p3.png", "p3.jpg"):
            out = self.path(f"{name}.srgb.png")
            info = subprocess.run(["sips", "-g", "profile", self.path(name)], capture_output=True, text=True, check=True)
            self.assertIn("profile: Display P3", info.stdout)
            subprocess.run(["sips", "-s", "format", "png", "--matchTo", str(SYSTEM_PROFILES / "sRGB Profile.icc"),
                            self.path(name), "--out", out], capture_output=True, check=True)
            lines = self.run_media("void main() { Console.print(pixel(PngCodec.decode(File.readBytes(\"OUT\")))); }"
                                   .replace("OUT", out))
            read = [int(v) for v in lines[0].split()[:3]]
            for got, want in zip(read, as_srgb(COLOR, P3, srgb_decode)):
                self.assertAlmostEqual(got, want, delta=2)

    def test_a_profile_survives_editing_and_writing(self):
        profile = ProfilesRead.FILES["apple"]
        self.path("apple.png", png(1, 2, [bytes(COLOR)], png_profile(profile)))
        self.path("apple.icc", profile)
        lines = self.run_media("""
void main() {
	ImageBuffer image = PngCodec.decode(File.readBytes("DIR/apple.png"));
	ImageBuffer edited = image.toRGBA32F().resizeLanczos3(8, 8).flipHorizontal().toRGBA8();
	var (_, metadata) = JpegCodec.decodeWithMetadata(JpegCodec.encode(edited, 100));
	MemoryRange<u8>? written = metadata.iccProfile;
	Console.print(written != null && written == File.readBytes("DIR/apple.icc"));
	ColorProfile? again = PngCodec.decode(PngCodec.encode(edited)).profile;
	Console.print(again == null ? "no profile" : again.name);
	Console.print(pixel(Color.convertColorSpace(edited, ColorSpace.SRGB)));
}
""".replace("DIR", self._tmp.name))
        apple = as_srgb(COLOR, APPLE_RGB, lambda v: v ** (round(1.8 * 256) / 256))
        self.assertEqual(lines, ["true", "Apple RGB, sRGB in name only", f"{' '.join(map(str, apple))} 255"])


class JpegComponents(_MediaTestCase):
    def test_rgb_jpegs_keep_their_colors(self):
        self.path("adobe.jpg", solid_jpeg((254, 10, 20), adobe(0)))
        self.path("names.jpg", solid_jpeg((254, 10, 20), ids=(ord("R"), ord("G"), ord("B"))))
        self.path("ycc.jpg", solid_jpeg((76, 85, 255), adobe(1)))
        self.path("jfif.jpg", solid_jpeg((76, 85, 255), JFIF, adobe(0)))
        lines = self.run_media("""
void main() {
	for name in ["adobe", "names", "ycc", "jfif"] { Console.print(pixel(JpegCodec.decode(File.readBytes(f"DIR/{name}.jpg")))); }
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["254 10 20 255", "254 10 20 255", "254 0 0 255", "254 0 0 255"])

    def test_adobe_rgb_marked_in_exif_is_honored(self):
        for name, index in (("r03", b"R03\0"), ("r98", b"R98\0")):
            interop = struct.pack("<HHHI4sI", 1, 1, 2, 4, index, 0)
            exif = struct.pack("<HHHIIHHIII", 2, 0xA001, 3, 1, 0xFFFF, 0xA005, 4, 1, 56, 0)
            tiff = b"II*\0" + struct.pack("<I", 8) + struct.pack("<HHHIII", 1, 0x8769, 4, 1, 26, 0) + exif + interop
            self.path(f"{name}.jpg", solid_jpeg((128, 128, 128), segment(0xE1, b"Exif\0\0" + tiff)))
        lines = self.run_media("""
void main() {
	for name in ["r03", "r98"] { Console.print(space(JpegCodec.decode(File.readBytes(f"DIR/{name}.jpg")))); }
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["Adobe RGB (1998)", "sRGB"])


class PngTransparency(_MediaTestCase):
    def test_transparency_chunks_are_read(self):
        self.path("gray.png", png(2, 0, [bytes([7, 8])], (b"tRNS", b"\0\7")))
        self.path("rgb.png", png(2, 2, [bytes([1, 2, 3, 1, 2, 4])], (b"tRNS", b"\0\1\0\2\0\3")))
        self.path("palette.png", png(2, 3, [bytes([0, 1])], (b"PLTE", bytes([9, 8, 7, 6, 5, 4])), (b"tRNS", b"\x40")))
        lines = self.run_media("""
void main() {
	for name in ["gray", "rgb", "palette"] {
		ImageBuffer image = PngCodec.decode(File.readBytes(f"DIR/{name}.png"));
		Console.print(f"{pixel(image)}, {pixel(image, 1)}");
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["7 7 7 0, 8 8 8 255", "1 2 3 0, 1 2 4 255", "9 8 7 64, 6 5 4 255"])


class ExifArrays(_MediaTestCase):
    def test_gps_positions_have_minutes_and_seconds(self):
        def entry(tag, kind, count, value):
            return struct.pack(">HHI", tag, kind, count) + value

        gps = (struct.pack(">H", 4) + entry(1, 2, 2, b"N\0\0\0") + entry(2, 5, 3, struct.pack(">I", 80))
               + entry(3, 2, 2, b"W\0\0\0") + entry(4, 5, 3, struct.pack(">I", 104)) + bytes(4))
        rationals = struct.pack(">12I", 48, 1, 51, 1, 30, 1, 2, 1, 1740, 100, 0, 1)
        tiff = (b"MM\0*" + struct.pack(">I", 8) + struct.pack(">H", 1) + entry(0x8825, 4, 1, struct.pack(">I", 26))
                + bytes(4) + gps + rationals)
        self.path("gps.exif", tiff)
        lines = self.run_media("""
void main() {
	ExifDocument exif = ExifReader.parse(File.readBytes("PATH"));
	f64? latitude = exif.latitude;
	f64? longitude = exif.longitude;
	if (latitude != null && longitude != null) { Console.print(f"{Math.round(latitude * 1e6)} {Math.round(longitude * 1e6)}"); }
	Vector<f64>? parts = exif.getNumbers(ExifTag.GPSLatitude);
	if (parts != null) { Console.print(f"{parts.length}: {parts[0]} {parts[1]} {parts[2]}"); }
}
""".replace("PATH", self.path("gps.exif")))
        self.assertEqual(lines, [f"{round((48 + 51 / 60 + 30 / 3600) * 1e6)} {round(-(2 + 17.4 / 60) * 1e6)}",
                                 "3: 48 51 30"])


class ImageSizes(_MediaTestCase):
    def test_a_100_megapixel_float_image_fits_and_the_limit_is_a_parameter(self):
        lines = self.run_media("""
void main() {
	ImageBuffer image = ImageBuffer.allocateRGBA32F(12000, 8400);
	Console.print(image.byteLength);
	try { ImageBuffer.allocateRGBA32F(12000, 8400, ColorSpace.LinearSRGB, 1000000000); } catch (OutOfMemory e) { Console.print("refused"); }
	ImageBuffer small = ImageBuffer.allocateRGBA8(100, 100);
	try { small.toRGBA32F(159999); } catch (OutOfMemory e) { Console.print("refused"); }
	Console.print(small.toRGBA32F(160000).byteLength);
}
""")
        self.assertEqual(lines, ["1612800000", "refused", "refused", "160000"])

    def test_a_png_of_exactly_the_limit_is_read(self):
        self.path("limit.png", png(4, 6, [bytes(16)] * 4))
        lines = self.run_media("""
void main() {
	Console.print(PngCodec.decode(File.readBytes("PATH"), 64).byteLength);
	try { PngCodec.decode(File.readBytes("PATH"), 63); } catch (FormatError e) { Console.print("refused"); }
}
""".replace("PATH", self.path("limit.png")))
        self.assertEqual(lines, ["64", "refused"])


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
                                *(sum(p[j // 2][i // 2] for i, j in box) / len(box) for p in half)]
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

    def test_the_start_of_a_file_tells_its_size_and_colors(self):
        exif = segment(0xE1, b"Exif\0\0II*\0\x08\0\0\0\x01\0\x12\x01\x03\0\x01\0\0\0\x06\0\0\0\0\0\0\0")
        plane = [[128] * 40 for _ in range(24)]
        jpeg = dct_jpeg([plane], [(1, 1)], exif, jpeg_profile(ProfilesRead.FILES["p3-v4"]))
        self.path("start.jpg", jpeg[:jpeg.index(b"\xff\xda") + 10])
        whole = png(40, 2, [bytes(120)] * 24, png_profile(ProfilesRead.FILES["p3-v4"]), (b"eXIf", exif[10:]))
        self.path("start.png", whole[:whole.index(b"IDAT") + 4])
        lines = self.run_media("""
void show(ImageInfo info) {
	ColorSpace? space = info.colorSpace;
	MemoryRange<u8>? exif = info.exifPayload;
	i64 orientation = exif == null ? 0 : i64(ExifReader.parse(exif).orientation);
	Console.print(f"{info.width} x {info.height}, {space == null ? "none" : colorSpaceName(space)}, orientation {orientation}, {pixelFormatName(info.format)}");
}

void main() {
	show(JpegCodec.readInfo(File.readBytes("DIR/start.jpg")));
	show(PngCodec.readInfo(File.readBytes("DIR/start.png")));
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["40 x 24, Display P3, orientation 6, RGBA8", "40 x 24, Display P3, orientation 6, RGB8"])


ADAM7 = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]


def paeth(left, up, corner):
    return min((left, up, corner), key=lambda v: abs(left + up - corner - v))


def png_rows(samples, depth, channels):
    """One pass of an image, each row with the next of the five filters. `samples` has a list of numbers for each row."""
    out, above, step = b"", None, max(1, depth * channels // 8)
    for n, row in enumerate(samples):
        bits = "".join(format(v, f"0{depth}b") for v in row)
        raw = int(bits.ljust(-(-len(bits) // 8) * 8, "0"), 2).to_bytes(-(-len(bits) // 8), "big")
        above = above or bytes(len(raw))
        filtered = bytearray()
        for i, v in enumerate(raw):
            left, corner = (raw[i - step], above[i - step]) if i >= step else (0, 0)
            filtered.append((v - [0, left, above[i], (left + above[i]) // 2, paeth(left, above[i], corner)][n % 5]) & 255)
        out, above = out + bytes([n % 5]) + filtered, raw
    return out


def png_of_kind(width, samples, color_type, depth, interlaced, *chunks):
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    data = b""
    for x0, y0, dx, dy in ADAM7 if interlaced else [(0, 0, 1, 1)]:
        rows = [[v for x in range(x0, width, dx) for v in row[x * channels:(x + 1) * channels]] for row in samples[y0::dy]]
        if x0 < width:
            data += png_rows(rows, depth, channels)
    head = struct.pack(">IIBBBBB", width, len(samples), depth, color_type, 0, 0, interlaced)
    packed = zlib.compress(data)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + b"".join(chunk(k, c) for k, c in chunks)
            + chunk(b"IDAT", packed[:7]) + chunk(b"IDAT", packed[7:]) + chunk(b"IEND", b""))


class PngKinds(_MediaTestCase):
    def test_every_kind_of_png_is_read(self):
        kinds = [(0, d) for d in (1, 2, 4, 8, 16)] + [(3, d) for d in (1, 2, 4, 8)] + [(t, d) for t in (2, 4, 6) for d in (8, 16)]
        random = Random(7)
        wanted, names = {}, []
        for color_type, depth in kinds:
            for keyed in (False, True) if color_type in (0, 2, 3) else (False,):
                for interlaced in (0, 1):
                    for width, height in ((11, 9), (1, 1), (3, 2)):
                        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
                        top = (1 << depth) - 1
                        samples = [[random.randint(0, top) for _ in range(width * channels)] for _ in range(height)]
                        palette = [random.randbytes(3) for _ in range(1 << depth)] if color_type == 3 else []
                        chunks = [(b"PLTE", b"".join(palette))] if palette else []
                        first = samples[0][:channels]
                        alphas = random.randbytes(2) if palette else b""
                        if keyed:
                            chunks.append((b"tRNS", alphas if palette else struct.pack(f">{channels}H", *first)))
                        name = f"{color_type}-{depth}-{interlaced}-{int(keyed)}-{width}"
                        names.append(name)
                        self.path(f"{name}.png", png_of_kind(width, samples, color_type, depth, interlaced, *chunks))
                        pixels = []
                        for row in samples:
                            for x in range(width):
                                v = row[x * channels:(x + 1) * channels]
                                if palette:
                                    pixels.append((*palette[v[0]], alphas[v[0]] if keyed and v[0] < 2 else 255))
                                    continue
                                alpha = v[-1] if color_type in (4, 6) else 0 if keyed and v == first else top
                                rgb = v[:3] if color_type in (2, 6) else v[:1] * 3
                                scale = 255 // top if top < 255 else 1
                                pixels.append(tuple(c * scale for c in (*rgb, alpha)))
                        if depth == 16:
                            wanted[name] = "RGBA16", b"".join(struct.pack("<4H", *q) for q in pixels)
                        elif color_type == 0 and not keyed:
                            wanted[name] = "Gray8", bytes(q[0] for q in pixels)
                        elif color_type == 2 and not keyed:
                            wanted[name] = "RGB8", b"".join(bytes(q[:3]) for q in pixels)
                        else:
                            wanted[name] = "RGBA8", b"".join(bytes(q) for q in pixels)
        lines = self.run_media("""
void main() {
	for name in "NAMES".split(" ") {
		ImageBuffer image = PngCodec.decode(File.readBytes(f"DIR/{name}.png"));
		File.writeBytes(f"DIR/{name}.raw", image.bytes);
		Console.print(pixelFormatName(image.format));
	}
}
""".replace("DIR", self._tmp.name).replace("NAMES", " ".join(names)))
        self.assertEqual(len(names), 156)
        for name, line in zip(names, lines, strict=True):
            self.assertEqual((name, line, Path(self.path(f"{name}.raw")).read_bytes()), (name, *wanted[name]))

    def test_16_bits_are_written_whole(self):
        lines = self.run_media("""
void main() {
	ImageBuffer image = ImageBuffer.allocate(5, 3, PixelFormat.RGBA16, ColorSpace.LinearDisplayP3);
	for (i64 i = 0; i < image.bytes.length; i += 1) { image.bytes[i] = u8((i * 37 + i / 7) & 255); }
	MemoryRange<u8> file = PngCodec.encode(image);
	File.writeBytes("DIR/16.png", file);
	File.writeBytes("DIR/16.raw", image.bytes);
	ImageBuffer again = PngCodec.decode(file);
	Console.print(f"{space(again)}, {again.bytes == image.bytes}");
	ImageBuffer light = ImageBuffer.allocateRGBA32F(1, 1);
	light.setPixelF32(0, 0, f32x4(0.001, 0.5, 1.0, 1.0));
	f32x4 p = PngCodec.decode(PngCodec.encode(light.toRGBA16())).getPixelF32(0, 0);
	Console.print(f"{i64(Math.round(f64(p.r) * 65535.0))} {i64(Math.round(f64(p.g) * 65535.0))}");
	try { PngCodec.encode(light); } catch (InvalidArgumentError e) { Console.print(e.message()); }
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, [
            "Linear Display P3, true", "66 32768",
            "PngCodec.encode writes RGBA8, RGB8, Gray8 and RGBA16, not RGBA32F: convert the image with toRGBA8 or toRGBA16"])
        file = Path(self.path("16.png")).read_bytes()
        self.assertEqual(struct.unpack(">IIBB", file[16:26]), (5, 3, 16, 6))
        at = file.index(b"IDAT")
        raw = zlib.decompress(file[at + 4:at + 4 + int.from_bytes(file[at - 4:at], "big")])
        rows = []
        for y in range(3):
            kind, line, above = raw[y * 41], bytearray(raw[y * 41 + 1:(y + 1) * 41]), rows[-1] if rows else bytes(40)
            for i in range(40):
                left, corner = (line[i - 8], above[i - 8]) if i >= 8 else (0, 0)
                line[i] = (line[i] + [0, left, above[i], (left + above[i]) // 2, paeth(left, above[i], corner)][kind]) & 255
            rows.append(line)
        little = Path(self.path("16.raw")).read_bytes()
        self.assertEqual(struct.unpack(">60H", b"".join(rows)), struct.unpack("<60H", little))


class RowsAtATime(_MediaTestCase):
    def test_a_jpeg_written_in_strips_is_the_jpeg_of_the_whole_image(self):
        lines = self.run_media("""
import Library.Core.Bytes.Bytes;
import Library.Media.JpegWriter;

string attempt(Function<void()> body) {
	try { body(); } catch (InvalidArgumentError e) { return e.message(); }
	return "nothing";
}

void main() {
	Vector<PixelFormat> formats = [PixelFormat.RGBA8, PixelFormat.Gray8, PixelFormat.RGBA32F];
	for format in formats {
		ImageBuffer image = ImageBuffer.allocate(300, 211, format, ColorSpace.DisplayP3);
		for (i64 y = 0; y < 211; y += 1) { for (i64 x = 0; x < 300; x += 1) {
			image.setPixelF32(x, y, f32x4(f32((x * 7 + y) % 256) / 255.0, f32((y * 5) % 256) / 255.0, f32((x + y) % 256) / 255.0, 1.0));
		} }
		for half in [false, true] {
			ByteBuffer file = ByteBuffer();
			i64 largest = 0;
			JpegWriter writer = JpegWriter(300, 211, 90, half);
			i64 y = 0;
			i64 count = 1;
			while (y < 211) {
				i64 rows = Math.min(count, 211 - y);
				MemoryRange<u8> part = writer.write(image.crop(0, y, 300, rows));
				largest = Math.max(largest, part.length);
				file.writeBytes(part);
				y += rows;
				count += 13;
			}
			file.writeBytes(writer.finish());
			MemoryRange<u8> whole = JpegCodec.encode(image, 90, half);
			Console.print(f"{pixelFormatName(format)} {file.toMemoryRange() == whole}, parts under half: {largest < whole.length / 2}");
		}
	}
	JpegWriter writer = JpegWriter(4, 4);
	writer.write(ImageBuffer.allocateRGBA8(4, 1));
	Console.print(attempt(() => { writer.write(ImageBuffer.allocateRGBA8(4, 4)); }));
	Console.print(attempt(() => { writer.write(ImageBuffer.allocateRGBA8(4, 1, ColorSpace.DisplayP3)); }));
	Console.print(attempt(() => { writer.finish(); }));
}
""")
        self.assertEqual(lines, [f"{name} true, parts under half: true" for name in ("RGBA8", "Gray8", "RGBA32F") for _ in range(2)] + [
            "JPEG: 4 x 4 pixels don't fit into the 4 x 3 that are left of the image",
            "JPEG: these rows aren't gray or colored in the same way as the first ones",
            "JPEG: only 1 of the image's 4 rows were written"])


def lzw(data: bytes) -> bytes:
    table, bits, width, word = {bytes([i]): i for i in range(256)}, format(256, "09b"), 9, b""
    count = 258
    for v in data:
        if word + bytes([v]) in table:
            word += bytes([v])
            continue
        bits += format(table[word], f"0{width}b")
        table[word + bytes([v])] = count
        count, word = count + 1, bytes([v])
        if count == 4094:
            bits += format(256, f"0{width}b")
            table, width, count = {bytes([i]): i for i in range(256)}, 9, 258
        elif count == 1 << width:
            width += 1
    bits += (format(table[word], f"0{width}b") if word else "")
    count += 1
    bits += format(257, f"0{width + (count == 1 << width)}b")
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def pack_bits(data: bytes) -> bytes:
    out, i = b"\x80", 0
    while i < len(data):
        run = 1
        while run < 128 and data[i + run:i + run + 1] == data[i:i + 1]:
            run += 1
        out += struct.pack("bB", 1 - run, data[i]) if run > 1 else bytes([0, data[i]])
        i += run
    return out


def tiff(width, height, pixels, bits, photometric, *, real=False, order="<", compression=1, predictor=1, tile=None,
         rows=None, planar=False, extra=None, color_map=None, icc_profile=None) -> bytes:
    """A TIFF of the samples of each pixel, in reading order. `real` samples are floats."""
    samples = len(pixels[0])
    code = {8: "B", 16: "e" if real else "H", 32: "f"}.get(bits)
    block_w, block_h = tile or (width, rows or height)
    out, offsets, sizes = b"II*\0" if order == "<" else b"MM\0*", [], []
    out += bytes(4)
    for group in [[c] for c in range(samples)] if planar else [list(range(samples))]:
        for y0 in range(0, height, block_h):
            for x0 in range(0, width, block_w):
                data = b""
                for y in range(y0, y0 + block_h if tile else min(y0 + block_h, height)):
                    row = [pixels[y * width + x][c] if x < width and y < height else 0 for x in range(x0, x0 + block_w) for c in group]
                    if code is None:
                        text = "".join(format(v, f"0{bits}b") for v in row)
                        data += int(text.ljust(-(-len(text) // 8) * 8, "0"), 2).to_bytes(-(-len(text) // 8), "big")
                    elif predictor == 3:
                        whole = struct.pack(f">{len(row)}{code}", *row)
                        line = b"".join(whole[k::bits // 8] for k in range(bits // 8))
                        data += bytes((v - (line[i - len(group)] if i >= len(group) else 0)) & 255 for i, v in enumerate(line))
                    else:
                        if predictor == 2:
                            row = [(v - (row[i - len(group)] if i >= len(group) else 0)) % (1 << bits) for i, v in enumerate(row)]
                        data += struct.pack(f"{order}{len(row)}{code}", *row)
                data = {1: bytes, 5: lzw, 8: zlib.compress, 32773: pack_bits}[compression](data)
                offsets.append(len(out))
                sizes.append(len(data))
                out += data + bytes(len(data) % 2)
    tags = [(256, 3, [width]), (257, 3, [height]), (258, 3, [bits] * samples), (259, 3, [compression]), (262, 3, [photometric]),
            (277, 3, [samples]), (284, 3, [2 if planar else 1]), (317, 3, [predictor]), (339, 3, [3 if real else 1] * samples)]
    tags += [(322, 3, [block_w]), (323, 3, [block_h]), (324, 4, offsets), (325, 4, sizes)] if tile else [
        (273, 4, offsets), (278, 4, [block_h]), (279, 4, sizes)]
    tags += [(320, 3, color_map)] if color_map else []
    tags += [(338, 3, [extra])] if extra is not None else []
    tags += [(34675, 7, list(icc_profile))] if icc_profile else []
    table, values, start = b"", b"", len(out) + 2 + 12 * len(tags) + 4
    for tag, kind, numbers in sorted(tags):
        content = struct.pack(f"{order}{len(numbers)}{ {3: 'H', 4: 'I', 7: 'B'}[kind]}", *numbers)
        table += struct.pack(f"{order}HHI", tag, kind, len(numbers))
        if len(content) > 4:
            table += struct.pack(f"{order}I", start + len(values))
            values += content + bytes(len(content) % 2)
        else:
            table += content.ljust(4, b"\0")
    return out[:4] + struct.pack(f"{order}I", len(out)) + out[8:] + struct.pack(f"{order}H", len(tags)) + table + bytes(4) + values


class TiffFiles(_MediaTestCase):
    def test_every_kind_of_tiff_is_read(self):
        random = Random(11)
        width, height = 21, 13

        def noise(samples, top):
            return [tuple(random.randint(0, top) for _ in range(samples)) for _ in range(width * height)]

        def floats(samples):
            return [tuple(random.randint(-4096, 8192) / 1024 for _ in range(samples)) for _ in range(width * height)]

        smooth = [tuple((x * k + y * 3) % 251 for k in (1, 2, 5)) for y in range(90) for x in range(200)]
        shades = [random.randint(0, 65535) for _ in range(48)]
        full = 65535
        four, bit, rgb, deep, light, one = noise(1, 15), noise(1, 1), noise(3, 255), noise(3, full), floats(3), floats(1)
        clear, thick = noise(4, full), [(*(min(v, q[3]) for v in q[:3]), q[3]) for q in noise(4, 255)]
        rgb8 = "RGB8", b"".join(bytes(q) for q in rgb)
        rgba16 = "RGBA16", struct.pack(f"<{len(deep) * 4}H", *(v for q in deep for v in (*q, full)))
        rgba32 = "RGBA32F", struct.pack(f"<{len(light) * 4}f", *(v for q in light for v in (*q, 1.0)))
        cases = {
            "gray-1-white": (tiff(width, height, bit, 1, 0, rows=4), "Gray8", bytes(255 - 255 * q[0] for q in bit)),
            "gray-4": (tiff(width, height, four, 4, 1, compression=32773), "Gray8", bytes(17 * q[0] for q in four)),
            "palette": (tiff(width, height, four, 4, 3, color_map=shades), "RGB8",
                        bytes(round(shades[c * 16 + q[0]] / 257) for q in four for c in range(3))),
            "rgb-8": (tiff(width, height, rgb, 8, 2), *rgb8),
            "rgb-8-lzw": (tiff(width, height, rgb, 8, 2, compression=5, predictor=2, rows=5), *rgb8),
            "rgb-8-planes": (tiff(width, height, rgb, 8, 2, compression=32773, planar=True, rows=3), *rgb8),
            "rgb-8-tiles": (tiff(width, height, rgb, 8, 2, compression=8, predictor=2, tile=(16, 16)), *rgb8),
            "rgb-8-large": (tiff(200, 90, smooth, 8, 2, compression=5), "RGB8", b"".join(bytes(q) for q in smooth)),
            "rgb-16-big": (tiff(width, height, deep, 16, 2, order=">", compression=5, predictor=2), *rgba16),
            "rgb-16-little": (tiff(width, height, deep, 16, 2, compression=8, predictor=2, planar=True), *rgba16),
            "alpha-16": (tiff(width, height, clear, 16, 2, order=">", extra=2), "RGBA16",
                         struct.pack(f"<{len(clear) * 4}H", *(v for q in clear for v in q))),
            "premultiplied": (tiff(width, height, thick, 8, 2, extra=1), "RGBA8", bytes(
                v for q in thick for v in (*((round(255 * c / q[3]) if q[3] else c) for c in q[:3]), q[3]))),
            "float-32": (tiff(width, height, light, 32, 2, real=True, order=">", rows=2), *rgba32),
            "float-32-tiles": (tiff(width, height, light, 32, 2, real=True, compression=8, predictor=3, tile=(16, 16)), *rgba32),
            "float-16": (tiff(width, height, light, 16, 2, real=True, compression=5, predictor=3), "RGBA16F",
                         struct.pack(f"<{len(light) * 4}e", *(v for q in light for v in (*q, 1.0)))),
            "float-gray": (tiff(width, height, one, 32, 1, real=True), "R32F", struct.pack(f"<{len(one)}f", *(q[0] for q in one))),
        }
        for name, (file, _, _) in cases.items():
            self.path(f"{name}.tif", file)
        lines = self.run_media("""
import Library.Media.TiffCodec;

void main() {
	for name in "NAMES".split(" ") {
		ImageBuffer image = TiffCodec.decode(File.readBytes(f"DIR/{name}.tif"));
		File.writeBytes(f"DIR/{name}.raw", image.bytes);
		Console.print(pixelFormatName(image.format));
	}
}
""".replace("DIR", self._tmp.name).replace("NAMES", " ".join(cases)))
        for (name, (_, kind, want)), line in zip(cases.items(), lines, strict=True):
            self.assertEqual((name, line), (name, kind))
            got = Path(self.path(f"{name}.raw")).read_bytes()
            self.assertEqual(len(got), len(want), name)
            worst = max(abs(a - b) for a, b in zip(got, want))
            self.assertLessEqual(worst, 1 if name in ("palette", "premultiplied") else 0, name)

    def test_what_a_tiff_does_not_say_or_btrc_does_not_read(self):
        whole = tiff(2, 2, [(1, 2, 3)] * 4, 8, 2)
        self.path("p3.tif", tiff(2, 2, [(1, 2, 3)] * 4, 8, 2, icc_profile=ProfilesRead.FILES["p3-v4"]))
        self.path("plain.tif", whole)
        self.path("cmyk.tif", tiff(2, 2, [(1, 2, 3, 4)] * 4, 8, 5))
        self.path("short.tif", whole[:4] + struct.pack("<I", len(whole) + 9) + whole[8:])
        lines = self.run_media("""
import Library.Media.TiffCodec;

void main() {
	for name in ["p3", "plain", "cmyk", "short"] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}.tif");
		try {
			ImageBuffer image = TiffCodec.decode(file);
			ColorSpace? told = TiffCodec.readInfo(file).colorSpace;
			Console.print(f"{name}: {space(image)}, {(told == null ? "none" : colorSpaceName(told)) == space(image)}, {pixel(image)}");
			Color.convertColorSpace(image, ColorSpace.SRGB);
		} catch (FormatError e) { Console.print(e.message()); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, [
            "p3: Display P3, true, 1 2 3 255", "plain: none, true, 1 2 3 255",
            "the image's colors aren't known, so they can't be converted",
            "TIFF: only gray, RGB and palette images are supported, not color type 5",
            "TIFF: directory offset out of bounds"])

    def test_tiffs_are_written_whole_from_rows(self):
        formats = ("RGBA8", "RGB8", "Gray8", "RGBA16", "RGBA16F", "RGBA32F", "R32F")
        lines = self.run_media("""
import Library.Media.{TiffCodec, TiffTables, TiffWriter};

void main() {
	for format in [FORMATS] {
		ImageBuffer image = ImageBuffer.allocate(300, 211, format, ColorSpace.DisplayP3);
		for (i64 y = 0; y < 211; y += 1) { for (i64 x = 0; x < 300; x += 1) {
			image.setPixelF32(x, y, f32x4(f32((x * 7 + y) % 256) / 255.0, f32((y * 5) % 256) / 255.0, f32((x + y) % 256) / 255.0, f32(x) / 299.0));
		} }
		string line = pixelFormatName(format);
		for compression in [TiffCompression.None, TiffCompression.Deflate] {
			MemoryRange<u8> whole = TiffCodec.encode(image, compression);
			ImageBuffer again = TiffCodec.decode(whole);
			string name = compression == TiffCompression.None ? "plain" : "deflate";
			File.writeBytes(f"DIR/{pixelFormatName(format)}-{name}.tif", whole);
			TiffWriter writer = TiffWriter(300, 211, compression);
			File file = File.create("DIR/rows.tif");
			try {
				for (i64 y = 0; y < 211; y += 50) { file.writeAll(writer.write(image.crop(0, y, 300, Math.min(50, 211 - y)))); }
				file.writeAll(writer.finish());
				file.seek(0);
				file.writeAll(writer.header);
			} finally { file.close(); }
			line += f" {again.bytes == image.bytes && again.format == format && again.colorSpace == (pixelFormatChannels(format) == 1 ? ColorSpace.SRGB : ColorSpace.DisplayP3)} {File.readBytes("DIR/rows.tif") == whole}";
		}
		File.writeBytes(f"DIR/{pixelFormatName(format)}.png", PngCodec.encode(format == PixelFormat.RGBA8 || format == PixelFormat.RGB8 || format == PixelFormat.Gray8 ? image : image.toRGBA16()));
		Console.print(line);
	}
}
""".replace("DIR", self._tmp.name).replace("FORMATS", ", ".join(f"PixelFormat.{f}" for f in formats)))
        # Gray has no primaries, and Display P3 has sRGB's curve: as gray, they are the same.
        self.assertEqual(lines, [f"{f} true true true true" for f in formats])
        if not shutil.which("sips"):  # macOS reads what btrc writes, and btrc what macOS writes.
            return
        jobs = [(f"{f}-{c}.tif", f"{f}-{c}.png", f, ["png"]) for f in formats[:4] for c in ("plain", "deflate")]
        jobs += [(f"{f}.png", f"{f}-{c}.tiff", f, ["tiff", "-s", "formatOptions", c])
                 for f in ("RGB8", "RGBA16") for c in ("lzw", "packbits", "default")]
        for source, target, _, options in jobs:
            subprocess.run(["sips", "-s", "format", *options, self.path(source), "--out", self.path(target)], capture_output=True, check=True)
        pairs = [(target, f"{f}.png") for _, target, f, _ in jobs]
        lines = self.run_media("""
import Library.Media.TiffCodec;

ImageBuffer read(string name) {
	MemoryRange<u8> file = File.readBytes(f"DIR/{name}");
	return name.endsWith(".png") ? PngCodec.decode(file) : TiffCodec.decode(file);
}

void main() {
	for pair in "PAIRS".split(" ") {
		Vector<string> names = pair.split(":");
		ImageBuffer a = read(names[0]).toRGBA16();
		ImageBuffer b = read(names[1]).toRGBA16();
		i64 worst = 0;
		// Where alpha is low, a premultiplied file has few colors left, so those pixels say nothing about the format.
		for (i64 y = 0; y < b.height; y += 1) { for (i64 x = 200; x < b.width; x += 1) {
			f32x4 p = a.getPixelF32(x, y);
			f32x4 q = b.getPixelF32(x, y);
			for v in [p.r - q.r, p.g - q.g, p.b - q.b, p.a - q.a] { worst = Math.max(worst, i64(Math.round(Math.absFloat(f64(v)) * 255.0))); }
		} }
		Console.print(f"{pair} {space(a)} {worst}");
	}
}
""".replace("DIR", self._tmp.name).replace("PAIRS", " ".join(f"{a}:{b}" for a, b in pairs)))
        self.assertEqual(lines, [f"{a}:{b} {'sRGB' if 'Gray' in a else 'Display P3'} 0" for a, b in pairs])


if __name__ == "__main__":
    unittest.main()
