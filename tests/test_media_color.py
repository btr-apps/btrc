"""Colors that Library.Media reads and writes, against files and values made here from the formats' own rules.

The profiles, PNGs and JPEGs are built byte by byte in Python, and the expected colors are calculated here in double
precision. On macOS the profiles that btrc writes are also read by the system's own color management (`sips`).

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_media_color
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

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


def solid_jpeg(components, *segments: bytes, ids=(1, 2, 3)) -> bytes:
    """An 8 x 8 baseline JPEG whose components are each one value: a DC coefficient in steps of 1 and no others."""
    dc = segment(0xC4, b"\x00" + bytes([0, 1, 5, 1, 1, 1, 1, 1] + [0] * 8) + bytes([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]))
    ac = segment(0xC4, b"\x10" + bytes([1] + [0] * 15) + b"\x00")
    codes = {0: "00", 1: "010", 2: "011", 3: "100", 4: "101", 5: "110", 6: "1110", 7: "11110", 8: "111110"}
    bits = ""
    for value in components:
        step = value - 128
        size = abs(step).bit_length()
        bits += codes[size] + (format(step if step > 0 else step + (1 << size) - 1, f"0{size}b") if size else "") + "0"
    bits += "1" * (-len(bits) % 8)
    scan = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)).replace(b"\xff", b"\xff\0")
    ids = ids[:len(components)]
    frame = struct.pack(">BHHB", 8, 8, 8, len(ids)) + b"".join(bytes([i, 0x11, 0]) for i in ids)
    start = bytes([len(ids)]) + b"".join(bytes([i, 0]) for i in ids) + b"\0\x3f\0"
    return (b"\xff\xd8" + b"".join(segments) + segment(0xDB, b"\0" + bytes([8] * 64)) + segment(0xC0, frame) + dc + ac
            + segment(0xDA, start) + scan + b"\xff\xd9")


JFIF = segment(0xE0, b"JFIF\0\1\1\0\0\1\0\1\0\0")


def adobe(transform: int) -> bytes:
    return segment(0xEE, b"Adobe" + struct.pack(">HHHB", 100, 0, 0, transform))


def jpeg_profile(profile: bytes) -> bytes:
    return segment(0xE2, b"ICC_PROFILE\0\1\1" + profile)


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
        apple = as_srgb((200, 100, 50), APPLE_RGB, lambda v: v ** (round(1.8 * 256) / 256))
        p3 = as_srgb((200, 100, 50), P3, srgb_decode)
        return [
            f"p3-v4: Display P3, 200 100 50 255, {' '.join(map(str, p3))} 255",
            f"p3-v2: Display P3, 200 100 50 255, {' '.join(map(str, p3))} 255",
            f"apple: none, 200 100 50 255, {' '.join(map(str, apple))} 255",
            "srgb: sRGB, 200 100 50 255, 200 100 50 255",
            "broken: none, 200 100 50 255, the profile can't be read: ICC profile size mismatch or truncated",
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

    # Today: every PNG is labeled sRGB, whatever its iCCP chunk says.
    @unittest.expectedFailure
    def test_png_profiles_are_honored(self):
        for name, profile in self.FILES.items():
            self.path(f"{name}.png", png(1, 2, [bytes([200, 100, 50])], png_profile(profile)))
        body = self.BODY.replace("CODEC", "PngCodec").replace("DIR", self._tmp.name).replace("EXT", "png")
        self.assertEqual(self.run_media(body), self.expected())

    # Today: every JPEG is labeled sRGB, with the profile's bytes beside it.
    @unittest.expectedFailure
    def test_jpeg_profiles_are_honored(self):
        for name, profile in self.FILES.items():
            self.path(f"{name}.jpg", solid_jpeg((200, 100, 50), adobe(0), jpeg_profile(profile)))
        body = self.BODY.replace("CODEC", "JpegCodec").replace("DIR", self._tmp.name).replace("EXT", "jpg")
        self.assertEqual(self.run_media(body), self.expected())

    # Today: cHRM, gAMA and cICP are skipped and the image is labeled sRGB.
    @unittest.expectedFailure
    def test_png_color_chunks_are_honored(self):
        chromaticities = b"".join(struct.pack(">I", round(v * 100000)) for point in (D65, *P3) for v in point)
        chunks = {
            "wide": [(b"gAMA", struct.pack(">I", 55556)), (b"cHRM", chromaticities)],
            "pq": [(b"cICP", bytes([9, 16, 0, 1])), png_profile(self.FILES["p3-v4"])],
            "p3": [(b"cICP", bytes([12, 13, 0, 1]))],
            "tagged": [(b"gAMA", struct.pack(">I", 45455)), (b"sRGB", b"\0")],
        }
        for name, extra in chunks.items():
            self.path(f"{name}.png", png(1, 2, [bytes([200, 100, 50])], *extra))
        lines = self.run_media("""
void main() {
	for name in ["wide", "pq", "p3", "tagged"] {
		ImageBuffer image = PngCodec.decode(File.readBytes(f"DIR/{name}.png"));
		Console.print(f"{name}: {space(image)}, {name == "pq" ? "" : pixel(Color.convertColorSpace(image, ColorSpace.SRGB))}");
	}
}
""".replace("DIR", self._tmp.name))
        wide = as_srgb((200, 100, 50), P3, lambda v: v ** (100000 / 55556))
        p3 = as_srgb((200, 100, 50), P3, srgb_decode)
        self.assertEqual(lines, [f"wide: none, {' '.join(map(str, wide))} 255", "pq: Rec. 2020 PQ, ",
                                 f"p3: Display P3, {' '.join(map(str, p3))} 255", "tagged: sRGB, 200 100 50 255"])

    # Today: only a version 2 description is read, and the color space is guessed from it.
    @unittest.expectedFailure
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
            "sRGB, readable", "Adobe RGB (1998), readable", "Rec. 2020, readable", "none, readable", "none, readable"])
        self.assertIn("none, the profile is for CMYK values", lines[6])


class ColorsWritten(_MediaTestCase):
    # Today: linear 0.5 is written as 128, and Display P3 loses its label.
    @unittest.expectedFailure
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

    # Today: the file carries no profile, so the system reads it as sRGB.
    @unittest.expectedFailure
    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("sips"), "needs macOS's sips")
    def test_macos_reads_the_profiles_that_btrc_writes(self):
        self.run_media("""
void main() {
	ImageBuffer image = ImageBuffer.allocate(8, 8, PixelFormat.RGB8, ColorSpace.DisplayP3);
	for (i64 y = 0; y < 8; y += 1) { for (i64 x = 0; x < 8; x += 1) { image.setPixelRGBA8(x, y, 200, 100, 50); } }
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
            for got, want in zip(read, as_srgb((200, 100, 50), P3, srgb_decode)):
                self.assertAlmostEqual(got, want, delta=2)

    # Today: a profile that a decoder read isn't kept with the image, so writing the image loses it.
    @unittest.expectedFailure
    def test_a_profile_survives_editing_and_writing(self):
        profile = ProfilesRead.FILES["apple"]
        self.path("apple.png", png(1, 2, [bytes([200, 100, 50])], png_profile(profile)))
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
        apple = as_srgb((200, 100, 50), APPLE_RGB, lambda v: v ** (round(1.8 * 256) / 256))
        self.assertEqual(lines, ["true", "Apple RGB, sRGB in name only", f"{' '.join(map(str, apple))} 255"])


class JpegComponents(_MediaTestCase):
    # Today: the Adobe marker and the component names are skipped, and RGB is converted as if it were YCbCr.
    @unittest.expectedFailure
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

    # Today: labeled sRGB. Cameras mark Adobe RGB this way and embed no profile.
    @unittest.expectedFailure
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
    # Today: every pixel of these files reads as opaque.
    @unittest.expectedFailure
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
    # Today: only the degrees are kept, so 48 degrees 51 minutes 30 seconds reads as 48.
    @unittest.expectedFailure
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
	Vector<f64>? parts = exif.getRationals(ExifTag.GPSLatitude);
	if (parts != null) { Console.print(f"{parts.length}: {parts[0]} {parts[1]} {parts[2]}"); }
}
""".replace("PATH", self.path("gps.exif")))
        self.assertEqual(lines, [f"{round((48 + 51 / 60 + 30 / 3600) * 1e6)} {round(-(2 + 17.4 / 60) * 1e6)}",
                                 "3: 48 51 30"])


class ImageSizes(_MediaTestCase):
    # Today: 512 MiB is the limit of every image, and nothing can raise it.
    @unittest.expectedFailure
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

    # Today: the filter byte of each row counts against the limit, which refuses 4096 x 4096 RGBA by default.
    @unittest.expectedFailure
    def test_a_png_of_exactly_the_limit_is_read(self):
        self.path("limit.png", png(4, 6, [bytes(16)] * 4))
        lines = self.run_media("""
void main() {
	Console.print(PngCodec.decode(File.readBytes("PATH"), 64).byteLength);
	try { PngCodec.decode(File.readBytes("PATH"), 63); } catch (FormatError e) { Console.print("refused"); }
}
""".replace("PATH", self.path("limit.png")))
        self.assertEqual(lines, ["64", "refused"])


if __name__ == "__main__":
    unittest.main()
