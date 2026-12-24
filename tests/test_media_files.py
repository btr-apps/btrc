"""Files that are damaged, made to cost too much, or stored sideways, and what the readers say about them.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_media_files
"""

import math
import random
import struct
import unittest
import zlib

from test_media_color import _MediaTestCase, chunk, dct_jpeg, icc, png, png_of_kind, png_profile, segment, solid_jpeg, tiff


def exif(*entries: tuple[int, int, int, bytes], after: bytes = b"", next_directory: int = 0) -> bytes:
    """A little-endian EXIF block of one directory. `after` starts at `8 + 2 + 12 * len(entries) + 4`."""
    table = b"".join(struct.pack("<HHI", tag, kind, count) + value.ljust(4, b"\0") for tag, kind, count, value in entries)
    return b"II*\0" + struct.pack("<IH", 8, len(entries)) + table + struct.pack("<I", next_directory) + after


def oriented(value: int) -> bytes:
    return exif((0x0112, 3, 1, struct.pack("<H", value)))


class HostileFiles(_MediaTestCase):
    def test_only_one_description_of_a_profile_is_read(self):
        profile = icc("Wide", ((0.68, 0.32), (0.265, 0.69), (0.15, 0.06)), 2.2)
        count = struct.unpack(">I", profile[128:132])[0]
        entry = profile[132:144]
        for tags in (2, 400):
            # The same tag again and again. The other tags and the data move back by what that takes.
            moved = 12 * tags
            table = b"".join(profile[at:at + 4] + struct.pack(">II", struct.unpack(">I", profile[at + 4:at + 8])[0] + moved, struct.unpack(">I", profile[at + 8:at + 12])[0])
                             for at in range(132, 132 + 12 * count, 12))
            self.assertEqual(entry[:4], b"desc")
            body = struct.pack(">I", count + tags) + table[:12] * tags + table + profile[132 + 12 * count:]
            self.path(f"{tags}.icc", struct.pack(">I", 128 + len(body)) + profile[4:128] + body)
        lines = self.run_media("""
import Library.Core.Runtime;
import Library.Media.IccProfile;

i64 allocations(MemoryRange<u8> file) {
	i64 before = Runtime.allocationCount();
	IccProfile.parse(file);
	return Runtime.allocationCount() - before;
}

void main() {
	MemoryRange<u8> many = File.readBytes("DIR/400.icc");
	Console.print(allocations(many) - allocations(File.readBytes("DIR/2.icc")));
	IccProfile profile = IccProfile.parse(many);
	Console.print(f"{profile.tagCount} tags, {profile.description}");
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["0", f"{count + 400} tags, Wide"])

    def test_a_tiff_is_unpacked_only_as_far_as_its_image_goes(self):
        pixels = [(x * 7 % 256,) for x in range(3 * 40)]
        whole = tiff(3, 40, pixels, 8, 1, compression=8, tile=(16, 64))
        # The image needs 40 of the tile's 64 rows, and the data stops in the middle of the others.
        rows = b"".join(bytes(p[0] for p in pixels[y * 3:y * 3 + 3]) + bytes(13) for y in range(40))
        cut = zlib.compress(rows + random.Random(1).randbytes(24 * 16))[:-200]
        self.path("cut.tif", self.single_block(whole, cut))
        # 30 tiles of 100,000,000 columns and one row, for an image with one column.
        tall = tiff(1, 30, [(9,)] * 30, 8, 1, compression=8, tile=(16, 1))
        packer = zlib.compressobj()
        zeros = b"".join(packer.compress(bytes(1000000)) for _ in range(100)) + packer.flush()
        wide = self.single_block(tall, zeros)
        at = wide.index(struct.pack("<HHIHH", 322, 3, 1, 16, 0))
        self.path("wide.tif", wide[:at] + struct.pack("<HHII", 322, 4, 1, 100000000) + wide[at + 12:])
        lines = self.run_media("""
import Library.Media.TiffCodec;

void main() {
	ImageBuffer image = TiffCodec.decode(File.readBytes("DIR/cut.tif"));
	bool same = true;
	for (i64 i = 0; i < 120; i += 1) { if (image.bytes[i] != u8(i * 7 % 256)) { same = false; } }
	Console.print(f"{image.width} x {image.height} {same}");
	try {
		TiffCodec.decode(File.readBytes("DIR/wide.tif"));
	} catch (FormatError error) {
		Console.print(error.message());
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["3 x 40 true", "TIFF: its strips and tiles unpack to more than 268435456 bytes"])

    @staticmethod
    def single_block(file: bytes, data: bytes) -> bytes:
        """The TIFF with every strip or tile taken from `data`, which is added at its end."""
        directory = struct.unpack("<I", file[4:8])[0]
        out = bytearray(file + data)
        for n in range(struct.unpack("<H", file[directory:directory + 2])[0]):
            at = directory + 2 + 12 * n
            tag, _, count = struct.unpack("<HHI", file[at:at + 8])
            if tag in (324, 325):
                place = at + 8 if count == 1 else struct.unpack("<I", file[at + 8:at + 12])[0]
                out[place:place + 4 * count] = struct.pack("<I", len(file) if tag == 324 else len(data)) * count
        return bytes(out)

    def test_the_predictor_of_a_tiff_is_read_once(self):
        pixels = [(x % 256,) for x in range(4 * 200)]
        self.path("one.tif", tiff(4, 200, pixels, 8, 1, compression=5, rows=100))
        self.path("many.tif", tiff(4, 200, pixels, 8, 1, compression=5, rows=1))
        self.path("plain.tif", tiff(4, 200, pixels, 8, 1, compression=32773, rows=1))
        lines = self.run_media("""
import Library.Core.Runtime;
import Library.Media.TiffCodec;

i64 allocations(string name) {
	MemoryRange<u8> file = File.readBytes(f"DIR/{name}.tif");
	i64 before = Runtime.allocationCount();
	TiffCodec.decode(file);
	return Runtime.allocationCount() - before;
}

void main() {
	i64 more = allocations("many") - allocations("one");
	// LZW needs two tables. PackBits has no predictor, and allocates only what every strip needs.
	Console.print(f"{(more - allocations("plain") + allocations("one")) / 198 <= 2}");
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["true"])

    def test_a_size_that_no_image_can_have_is_an_error_of_the_file(self):
        self.path("wide.qoi", b"qoif" + struct.pack(">IIBB", 70000, 1, 4, 0) + bytes(30) + bytes(7) + b"\x01")
        self.path("tall.qoi", b"qoif" + struct.pack(">IIBB", 1, 4000000000, 3, 0) + bytes(30) + bytes(7) + b"\x01")
        self.path("wide.png", png(70000, 0, [bytes(70000)]))
        self.path("wide.tif", tiff(70000 % 65536, 1, [(0,)] * (70000 % 65536), 8, 1).replace(struct.pack("<HHIHH", 256, 3, 1, 4464, 0), struct.pack("<HHII", 256, 4, 1, 70000)))
        lines = self.run_media("""
import Library.Media.TiffCodec;

void main() {
	for name in ["wide.qoi", "tall.qoi", "wide.png", "wide.tif"] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}");
		try {
			ImageBuffer image = name.endsWith("qoi") ? QoiCodec.decode(file) : (name.endsWith("png") ? PngCodec.decode(file) : TiffCodec.decode(file));
			Console.print(image.width);
		} catch (FormatError error) {
			Console.print(f"{name}: error in the file");
		} catch (Error error) {
			Console.print(f"{name}: {error.message()}");
		}
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, [f"{name}: error in the file" for name in ("wide.qoi", "tall.qoi", "wide.png", "wide.tif")])

    def test_a_png_photo_is_read_with_the_default_limit(self):
        self.path("large.png", png(4200, 6, [bytes(4200 * 4)] * 4200))
        lines = self.run_media("""
void main() {
	try {
		Console.print(PngCodec.decode(File.readBytes("PATH")).byteLength);
	} catch (OutOfMemory error) {
		Console.print("too large");
	}
}
""".replace("PATH", self.path("large.png")))
        self.assertEqual(lines, [str(4200 * 4200 * 4)])


class DamagedExif(_MediaTestCase):
    def test_what_is_whole_is_read_and_the_rest_is_named(self):
        turn = (0x0112, 3, 1, struct.pack("<H", 6))
        make = (0x010F, 2, 6, struct.pack("<I", 50))
        name = b"Canon\0"
        files = {
            "value": exif((0x010F, 2, 400, struct.pack("<I", 90000)), turn, (0x0110, 2, 3, b"M1\0")),
            "count": exif(turn, (0x9999, 3, 4000000000, bytes(4))),
            "next": exif(make, turn, after=bytes(12) + name, next_directory=90000),
            "loop": exif(make, turn, after=bytes(12) + name, next_directory=8),
            "low": exif(turn, next_directory=3),
            "gps": exif(turn, (0x8825, 4, 1, struct.pack("<I", 90000))),
            "short": exif(turn, (0x8825, 4, 1, struct.pack("<I", 38)), after=struct.pack("<H", 40) + bytes(12)),
            "whole": oriented(6),
            "nothing": exif((0x010F, 2, 400, struct.pack("<I", 90000))),
        }
        for name, content in files.items():
            self.path(f"{name}.exif", content)
        lines = self.run_media("""
void main() {
	for name in [NAMES] {
		try {
			ExifDocument exif = ExifReader.parse(File.readBytes(f"DIR/{name}.exif"));
			Console.print(f"{name}: {exif.orientation} {exif.getString(ExifTag.Make) || "-"} {exif.getString(ExifTag.Model) || "-"} {exif.problems.length}");
		} catch (FormatError error) {
			Console.print(f"{name}: {error.message()}");
		}
	}
}
""".replace("DIR", self._tmp.name).replace("NAMES", ", ".join(f'"{name}"' for name in files)))
        self.assertEqual(lines, [
            "value: 6 - M1 1", "count: 6 - - 1", "next: 6 Canon - 1", "loop: 6 Canon - 1", "low: 6 - - 1", "gps: 6 - - 1",
            "short: 6 - - 1", "whole: 6 - - 0", "nothing: EXIF: the value of tag 271 is outside the data"])


class DamagedPictures(_MediaTestCase):
    """A file that was cut off or damaged after its beginning gives the picture as far as it goes, and says so."""

    def compared(self, files: dict[str, tuple[bytes, bytes]]) -> dict[str, str]:
        """For each file, whole and damaged, what the picture of the second is against that of the first."""
        for name, (whole, damaged) in files.items():
            self.path(f"whole-{name}", whole)
            self.path(f"damaged-{name}", damaged)
        lines = self.run_media("""
import Library.Media.TiffCodec;

ImageBuffer decode(string name) {
	MemoryRange<u8> file = File.readBytes(name);
	return name.endsWith("jpg") ? JpegCodec.decode(file) : (name.endsWith("png") ? PngCodec.decode(file) : (name.endsWith("qoi") ? QoiCodec.decode(file) : TiffCodec.decode(file)));
}

void main() {
	for name in [NAMES] {
		ImageBuffer whole = decode(f"DIR/whole-{name}");
		try {
			ImageBuffer image = decode(f"DIR/damaged-{name}");
			string? problem = image.problem;
			i64 end = image.completeRows * image.strideBytes;
			i64 wrong = 0;
			for (i64 at = 0; at < end; at += 1) { wrong += image.bytes[at] == whole.bytes[at] ? 0 : 1; }
			i64 more = 0;
			i64 far = 0;
			for (i64 at = end; at < image.bytes.length; at += 1) {
				more += image.bytes[at] == 0 ? 0 : 1;
				far = Math.max(far, Math.abs(i64(image.bytes[at]) - i64(whole.bytes[at])));
			}
			string rest = more == 0 ? "then nothing" : (far < 90 ? "then less detail" : "then something else");
			Console.print(f"{image.completeRows} rows{wrong == 0 ? "" : " with errors"}, {rest}: {problem == null ? "whole" : problem}");
		} catch (FormatError error) {
			Console.print(error.message());
		}
	}
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in files)).replace("DIR", self._tmp.name))
        self.assertEqual(len(lines), len(files))
        return dict(zip(files, lines))

    @unittest.expectedFailure  # Each of them throws, and there is no picture.
    def test_jpegs(self):
        width, height = 48, 96
        light = [[round(128 + 40 * math.sin(x / 5) + 30 * math.cos(y / 7)) for x in range(width)] for y in range(height)]
        small = [[round(128 + 30 * math.sin((x + y) / 7)) for x in range(width // 2)] for y in range(height // 2)]

        def cut(file: bytes, marker: int, more: int = 9) -> bytes:
            """The file up to a few bytes after its restart marker number `marker`."""
            at = -1
            for _ in range(marker):
                at = next(i for i in range(at + 1, len(file)) if file[i] == 0xFF and 0xD0 <= file[i + 1] <= 0xD7)
            return file[:at + 2 + more]

        gray = dct_jpeg([light], [(1, 1)], restart=6)
        color = dct_jpeg([light, small, small], [(2, 2), (1, 1), (1, 1)], restart=3)
        fine = dct_jpeg([light], [(1, 1)], progressive=True, restart=6)
        scans = [i for i in range(len(fine)) if fine[i:i + 2] == b"\xff\xda"]
        soft = dct_jpeg([light, small, small], [(2, 2), (1, 1), (1, 1)], progressive=True)
        second = [i for i in range(len(soft)) if soft[i:i + 2] == b"\xff\xda"][1]
        ends = lambda rows: f"JPEG: the data of a scan ends too early, so only {rows} of 96 rows are whole"
        got = self.compared({
            "gray.jpg": (gray, cut(gray, 4)),
            # The last row of what is there would be mixed with the one after it.
            "color.jpg": (color, cut(color, 3)),
            "swapped.jpg": (gray, gray.replace(b"\xff\xd5", b"\xff\xd1", 1)),
            "start.jpg": (gray, gray[:gray.index(b"\xff\xda") + 14]),
            "end.jpg": (gray, gray[:-2]),
            "fine.jpg": (fine, cut(fine, 11 + 5)),
            "fine-start.jpg": (fine, cut(fine, 4)),
            "fine-end.jpg": (fine, fine[:-2]),
            "fine-header.jpg": (fine, fine[:scans[1]] + b"\xff\xda\0\3\1" + fine[scans[1] + 5:]),
            "soft.jpg": (soft, soft[:second + 60]),
        })
        self.assertEqual(got, {
            "gray.jpg": f"32 rows, then nothing: {ends(32)}",
            "color.jpg": f"47 rows, then nothing: {ends(47)}",
            "swapped.jpg": "48 rows, then nothing: JPEG: mismatched restart marker sequence, so only 48 of 96 rows are whole",
            "start.jpg": "JPEG: the data of a scan ends too early",
            "end.jpg": "96 rows, then nothing: whole",
            "fine.jpg": f"40 rows, then less detail: {ends(40)}",
            "fine-start.jpg": "JPEG: the data of a scan ends too early",
            "fine-end.jpg": "96 rows, then nothing: whole",
            "fine-header.jpg": "0 rows, then less detail: JPEG: truncated SOS header, so only 0 of 96 rows are whole",
            "soft.jpg": f"0 rows, then less detail: {ends(0)}",
        })

    @unittest.expectedFailure  # Each of them throws, and there is no picture.
    def test_pngs(self):
        width, height = 40, 30
        rows = [bytes(random.Random(y).randbytes(width * 3)) for y in range(height)]
        data = zlib.compress(b"".join(b"\0" + row for row in rows), 0)  # stored, so byte n of a row is byte n + 7 of the data
        start = png(width, 2, rows)
        start = start[:start.index(b"IDAT") - 4]
        end = chunk(b"IEND", b"")
        parts = [data[at:at + 700] for at in range(0, len(data), 700)]
        whole = start + b"".join(chunk(b"IDAT", part) for part in parts) + end
        third = start + b"".join(chunk(b"IDAT", part) for part in parts[:2])
        flipped = bytearray(whole)
        flipped[len(third) + 100] ^= 1
        one = start + chunk(b"IDAT", data) + end
        sums = start + chunk(b"IDAT", data[:-1] + bytes([data[-1] ^ 1])) + end
        smooth = [[(x * 3 + y * 2) % 256 for x in range(width) for _ in range(3)] for y in range(height)]
        passes = png_of_kind(width, smooth, 2, 8, 1)
        got = self.compared({
            "chunk.png": (whole, bytes(flipped)),
            "missing.png": (whole, third),
            "cut.png": (one, one[:len(start) + 8 + 7 + 121 * 12 + 50]),
            "start.png": (one, one[:len(start) + 8 + 7 + 50]),
            "end.png": (one, one[:-12]),
            "sum.png": (one, sums),
            "passes.png": (passes, passes[:-150]),
            "header.png": (one, one[:20]),
        })
        early = "PNG: its data ends before the image does"
        found = got.pop("passes.png")
        self.assertRegex(found, "^\\d+ rows, then less detail: PNG: .*, so only \\d+ of 30 rows are whole$")
        self.assertRegex(got.pop("header.png"), "^PNG: |^PngIhdr")
        self.assertEqual(got, {
            "chunk.png": f"{(1400 - 7) // 121} rows, then nothing: PNG: chunk CRC-32 mismatch, so only {(1400 - 7) // 121} of 30 rows are whole",
            "missing.png": f"{(1400 - 7) // 121} rows, then nothing: {early}, so only {(1400 - 7) // 121} of 30 rows are whole",
            "cut.png": f"12 rows, then nothing: {early}, so only 12 of 30 rows are whole",
            "start.png": early,
            "end.png": "30 rows, then nothing: PNG: the file ends without an end chunk (IEND)",
            "sum.png": "0 rows, then less detail: PNG: Zlib Adler-32 checksum mismatch, so only 0 of 30 rows are whole",
        })

    @unittest.expectedFailure  # Each of them throws, and there is no picture.
    def test_tiffs_and_qois(self):
        width, height = 20, 48
        pixels = [tuple(random.Random(y * width + x).randbytes(3)) for y in range(height) for x in range(width)]
        files = {}
        for name, options, rows in (("plain", {}, 48), ("strips", {"rows": 8}, 8), ("lzw", {"compression": 5, "rows": 16}, 16),
                                    ("deflate", {"compression": 8, "predictor": 2}, 48), ("bits", {"compression": 32773, "rows": 8}, 8),
                                    ("tiles", {"tile": (16, 16), "compression": 8}, 16), ("planes", {"rows": 8, "planar": True}, 8)):
            file = tiff(width, height, pixels, 8, 2, **options)
            # The file has all of a plane before the next one.
            files[f"{name}.tif"] = (file, self.with_end(file, 0.9 if name == "planes" else 0.7))
        header = b"qoif" + struct.pack(">IIBB", width, height, 3, 0)
        qoi = header + b"".join(b"\xfe" + bytes(p) for p in pixels) + bytes(7) + b"\1"
        files["cut.qoi"] = (qoi, qoi[:14 + 80 * 30 + 33])
        files["marker.qoi"] = (qoi, qoi[:-8])
        got = self.compared(files)
        self.assertEqual({name: line for name, line in got.items() if name.endswith("qoi")}, {
            "cut.qoi": "30 rows, then nothing: QOI: the file ends without its end marker, so only 30 of 48 rows are whole",
            "marker.qoi": "48 rows, then nothing: QOI: the file ends without its end marker",
        })
        for name, line in got.items():
            if name.endswith("tif"):
                self.assertRegex(line, "^\\d+ rows, then nothing: TIFF: .*, so only \\d+ of 48 rows are whole$", name)
                count = int(line.split()[0])
                self.assertGreaterEqual(count, 16, name)
                self.assertLess(count, 48, name)

    @staticmethod
    def with_end(file: bytes, share: float) -> bytes:
        """The TIFF, whose directory is at its end, with only a part of the pixels' data: the rest of it is beyond the end."""
        directory = struct.unpack("<I", file[4:8])[0]
        kept = 8 + int((directory - 8) * share)
        out = bytearray(file[directory:])
        back = lambda at: at if at < 8 else at - directory + 8
        count = struct.unpack("<H", out[:2])[0]
        for n in range(count):
            at = 2 + 12 * n
            tag, kind, length = struct.unpack("<HHI", out[at:at + 8])
            size = {3: 2, 4: 4, 7: 1}[kind] * length
            place = at + 8
            if size > 4:
                place = struct.unpack("<I", out[at + 8:at + 12])[0] - directory
                out[at + 8:at + 12] = struct.pack("<I", back(place + directory))
            if tag in (273, 324):
                # The directory comes first now, and the data after it.
                for i in range(length):
                    offset = struct.unpack("<I", out[place + 4 * i:place + 4 * i + 4])[0]
                    out[place + 4 * i:place + 4 * i + 4] = struct.pack("<I", offset + len(out))
        return file[:4] + struct.pack("<I", 8) + bytes(out) + file[8:kept]


class Orientation(_MediaTestCase):
    def test_a_decoded_picture_says_how_to_turn_it(self):
        w, h = 3, 2
        shown = [[(40 * x + 10, 90 * y + 20, 7) for x in range(w)] for y in range(h)]
        stored = {
            1: lambda x, y: shown[y][x], 2: lambda x, y: shown[y][w - 1 - x],
            3: lambda x, y: shown[h - 1 - y][w - 1 - x], 4: lambda x, y: shown[h - 1 - y][x],
            5: lambda x, y: shown[x][y], 6: lambda x, y: shown[x][w - 1 - y],
            7: lambda x, y: shown[h - 1 - x][w - 1 - y], 8: lambda x, y: shown[h - 1 - x][y]}
        for turn, at in stored.items():
            across, down = (h, w) if turn > 4 else (w, h)
            rows = [bytes(v for x in range(across) for v in at(x, y)) for y in range(down)]
            self.path(f"{turn}.png", png(across, 2, rows, (b"eXIf", oriented(turn))))
            file = tiff(across, down, [at(x, y) for y in range(down) for x in range(across)], 8, 2)
            place = file.index(struct.pack("<HHI", 262, 3, 1))
            count = struct.unpack("<H", file[struct.unpack("<I", file[4:8])[0]:][:2])[0]
            # The orientation takes the place of the planar configuration, whose default is what the file has.
            planar = file.index(struct.pack("<HHI", 284, 3, 1))
            self.assertLess(place, planar)
            directory = [file[at:at + 12] for at in range(struct.unpack("<I", file[4:8])[0] + 2, struct.unpack("<I", file[4:8])[0] + 2 + 12 * count, 12)]
            directory = sorted((e for e in directory if e[:2] != struct.pack("<H", 284)), key=lambda e: struct.unpack("<H", e[:2])[0])
            directory.append(struct.pack("<HHIHH", 274, 3, 1, turn, 0))
            directory.sort(key=lambda e: struct.unpack("<H", e[:2])[0])
            start = struct.unpack("<I", file[4:8])[0] + 2
            self.path(f"{turn}.tif", file[:start] + b"".join(directory) + file[start + 12 * count:])
        self.path("none.png", png(w, 2, [bytes(v for p in row for v in p) for row in shown]))
        self.path("6.jpg", solid_jpeg((90, 100, 110), segment(0xE1, b"Exif\0\0" + oriented(6))))
        lines = self.run_media("""
import Library.Media.TiffCodec;

string pixels(ImageBuffer image) {
	StringBuilder out = StringBuilder();
	for (i64 y = 0; y < image.height; y += 1) {
		for (i64 x = 0; x < image.width; x += 1) {
			var (r, g, b, _) = image.getPixelRGBA8(x, y);
			out.append(f"{r},{g},{b} ");
		}
	}
	return out.toString();
}

void main() {
	string shown = pixels(PngCodec.decode(File.readBytes("DIR/none.png")));
	for (i64 turn = 1; turn <= 8; turn += 1) {
		MemoryRange<u8> file = File.readBytes(f"DIR/{turn}.png");
		ImageBuffer image = PngCodec.decode(file);
		ImageBuffer upright = image.upright();
		ImageBuffer other = TiffCodec.decode(File.readBytes(f"DIR/{turn}.tif"));
		// What is written is upright too, since none of these files says how to turn it.
		ImageBuffer again = PngCodec.decode(PngCodec.encode(image));
		ImageBuffer tiff = TiffCodec.decode(TiffCodec.encode(image.toRGBA16()));
		ImageBuffer qoi = QoiCodec.decode(QoiCodec.encode(image));
		Console.print(f"{image.orientation} {PngCodec.readInfo(file).orientation} {other.orientation} {upright.orientation} {upright.width} x {upright.height} {pixels(upright) == shown} {pixels(other.upright()) == shown} {pixels(again) == shown} {pixels(tiff) == shown} {pixels(qoi) == shown}");
	}
	MemoryRange<u8> photo = File.readBytes("DIR/6.jpg");
	var (image, meta) = JpegCodec.decodeWithMetadata(photo);
	Console.print(f"{image.orientation} {JpegCodec.decodeScaled(photo, 1, 1).orientation} {JpegCodec.readInfo(photo).orientation} {image.toRGBA32F().orientation}");
	// The EXIF that goes with a decoded picture into a new file says how that is stored.
	Console.print(JpegCodec.decode(JpegCodec.encode(image, 90, false, meta.exifPayload)).orientation);
	Console.print(JpegCodec.decode(JpegCodec.encode(image.upright(), 90, false, meta.exifPayload)).orientation);
	Console.print(JpegCodec.decode(JpegCodec.encode(image)).orientation);
	// Nobody said how an image made here is stored, so its EXIF is taken as it is.
	Console.print(JpegCodec.decode(JpegCodec.encode(ImageBuffer.allocateRGBA8(2, 2), 90, false, meta.exifPayload)).orientation);
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines[:8], [f"{turn} {turn} {turn} 1 3 x 2 true true true true true" for turn in range(1, 9)])
        self.assertEqual(lines[8:], ["6 6 6 6", "6", "1", "1", "6"])


if __name__ == "__main__":
    unittest.main()
