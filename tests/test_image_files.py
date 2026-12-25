"""Files that are damaged, made to cost too much, or stored sideways, and what the readers say about them.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_image_files
"""

import math
import random
import struct
import unittest
import zlib
from pathlib import Path

from test_image_color import ADAM7, _ImageTestCase, chunk, dct_jpeg, icc, png, png_of_kind, png_profile, segment, solid_jpeg, tiff


def exif(*entries: tuple[int, int, int, bytes], after: bytes = b"", next_directory: int = 0) -> bytes:
    """A little-endian EXIF block of one directory. `after` starts at `8 + 2 + 12 * len(entries) + 4`."""
    table = b"".join(struct.pack("<HHI", tag, kind, count) + value.ljust(4, b"\0") for tag, kind, count, value in entries)
    return b"II*\0" + struct.pack("<IH", 8, len(entries)) + table + struct.pack("<I", next_directory) + after


def oriented(value: int) -> bytes:
    return exif((0x0112, 3, 1, struct.pack("<H", value)))


def with_blocks(file: bytes, *blocks: bytes) -> bytes:
    """The little-endian TIFF with other strips or tiles, which are added at its end. The last one is there as often as needed."""
    directory = struct.unpack("<I", file[4:8])[0]
    out = bytearray(file + b"".join(blocks))
    starts = [len(file) + sum(map(len, blocks[:n])) for n in range(len(blocks))]
    for n in range(struct.unpack("<H", file[directory:directory + 2])[0]):
        at = directory + 2 + 12 * n
        tag, _, count = struct.unpack("<HHI", file[at:at + 8])
        if tag in (273, 279, 324, 325):
            values = starts if tag in (273, 324) else [len(block) for block in blocks]
            values += values[-1:] * (count - len(values))
            place = at + 8 if count == 1 else struct.unpack("<I", file[at + 8:at + 12])[0]
            out[place:place + 4 * count] = struct.pack(f"<{count}I", *values)
    return bytes(out)


class HostileFiles(_ImageTestCase):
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
import Library.Core.Memory.Runtime;
import Library.Image.ICCProfile;

i64 allocations(MemoryRange<u8> file) {
	i64 before = Runtime.allocationCount();
	ICCProfile.parse(file);
	return Runtime.allocationCount() - before;
}

void main() {
	MemoryRange<u8> many = File.readBytes("DIR/400.icc");
	Console.print(allocations(many) - allocations(File.readBytes("DIR/2.icc")));
	ICCProfile profile = ICCProfile.parse(many);
	Console.print(f"{profile.header.tagCount} tags, {profile.description}");
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["0", f"{count + 400} tags, Wide"])

    def test_a_tiff_is_unpacked_only_as_far_as_its_image_goes(self):
        pixels = [(x * 7 % 256,) for x in range(3 * 40)]
        whole = tiff(3, 40, pixels, 8, 1, compression=8, tile=(16, 64))
        # The image needs 40 of the tile's 64 rows, and the data stops in the middle of the others.
        rows = b"".join(bytes(p[0] for p in pixels[y * 3:y * 3 + 3]) + bytes(13) for y in range(40))
        cut = zlib.compress(rows + random.Random(1).randbytes(24 * 16))[:-200]
        self.path("cut.tif", with_blocks(whole, cut))
        # 30 tiles of 100,000,000 columns and one row, for an image with one column.
        tall = tiff(1, 30, [(9,)] * 30, 8, 1, compression=8, tile=(16, 1))
        packer = zlib.compressobj()
        zeros = b"".join(packer.compress(bytes(1000000)) for _ in range(100)) + packer.flush()
        wide = with_blocks(tall, zeros)
        at = wide.index(struct.pack("<HHIHH", 322, 3, 1, 16, 0))
        self.path("wide.tif", wide[:at] + struct.pack("<HHII", 322, 4, 1, 100000000) + wide[at + 12:])
        lines = self.run_media("""
import Library.Image.TIFFCodec;

void main() {
	Image image = TIFFCodec.decode(File.readBytes("DIR/cut.tif"));
	bool same = true;
	for (i64 i = 0; i < 120; i += 1) { if (image.bytes[i] != u8(i * 7 % 256)) { same = false; } }
	Console.print(f"{image.width} x {image.height} {same}");
	try {
		TIFFCodec.decode(File.readBytes("DIR/wide.tif"));
	} catch (FormatError error) {
		Console.print(error.message());
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["3 x 40 true", "TIFF: its strips and tiles unpack to more than 268435456 bytes"])

    def test_the_predictor_of_a_tiff_is_read_once(self):
        pixels = [(x % 256,) for x in range(4 * 200)]
        self.path("one.tif", tiff(4, 200, pixels, 8, 1, compression=5, rows=100))
        self.path("many.tif", tiff(4, 200, pixels, 8, 1, compression=5, rows=1))
        self.path("plain.tif", tiff(4, 200, pixels, 8, 1, compression=32773, rows=1))
        lines = self.run_media("""
import Library.Core.Memory.Runtime;
import Library.Image.TIFFCodec;

i64 allocations(string name) {
	MemoryRange<u8> file = File.readBytes(f"DIR/{name}.tif");
	i64 before = Runtime.allocationCount();
	TIFFCodec.decode(file);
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
import Library.Image.TIFFCodec;

void main() {
	for name in ["wide.qoi", "tall.qoi", "wide.png", "wide.tif"] {
		MemoryRange<u8> file = File.readBytes(f"DIR/{name}");
		try {
			Image image = name.endsWith("qoi") ? QOICodec.decode(file) : (name.endsWith("png") ? PNGCodec.decode(file) : TIFFCodec.decode(file));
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
		Console.print(PNGCodec.decode(File.readBytes("PATH")).bytes.length);
	} catch (OutOfMemory error) {
		Console.print("too large");
	}
}
""".replace("PATH", self.path("large.png")))
        self.assertEqual(lines, [str(4200 * 4200 * 4)])


    def test_a_cut_interlaced_png_costs_less_than_a_whole_one(self):
        size = 3000
        head = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 1, 0, 0, 0, 1))
        first = 375 * 48
        self.path("whole.png", head + chunk(b"IDAT", zlib.compress(bytes(first + 375 * 48 + 375 * 95 + 750 * 95 + 750 * 189 + 1500 * 189 + 1500 * 376)))
                  + chunk(b"IEND", b""))
        self.path("cut.png", head + chunk(b"IDAT", zlib.compress(bytes(first))))
        lines = self.run_media("""
import Library.Core.Time.Clock;

i64 fastest(string name) {
	MemoryRange<u8> file = File.readBytes(f"DIR/{name}.png");
	i64 best = I64_MAX;
	for (i64 again = 0; again < 5; again += 1) {
		i64 start = Clock.monotonicNanos();
		Image image = PNGCodec.decode(file);
		best = Math.min(best, Clock.monotonicNanos() - start);
		if ((image.problem == null) != (name == "whole")) { Console.print(f"{name}: {image.problem || "whole"}"); }
	}
	return best;
}

void main() {
	Console.print(fastest("cut") < fastest("whole"));
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["true"])

    def test_a_cut_interlaced_png_is_filled_from_the_left_and_above(self):
        width, height = 13, 19
        rows = [random.Random(y).randbytes(width) for y in range(height)]
        lines = [(n, y, range(x0, width, dx)) for n, (x0, y0, dx, dy) in enumerate(ADAM7) for y in range(y0, height, dy)]
        head = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 1))
        data = zlib.compress(b"".join(b"\0" + bytes(rows[y][x] for x in columns) for _, y, columns in lines), 0)
        wanted = []
        for count in range(1, len(lines)):
            # A stored block begins after 7 bytes, and the cut is in the middle of a row.
            end = 7 + sum(1 + len(columns) for _, _, columns in lines[:count]) + 1
            self.path(f"{count}.png", head + chunk(b"IDAT", data)[:8 + end])
            shown = [[None] * width for _ in range(height)]
            for _, y, columns in lines[:count]:
                for x in columns:
                    shown[y][x] = rows[y][x]
            for n, y, columns in lines[count:]:
                x0, y0, _, _ = ADAM7[n]
                for x in columns:
                    if n > 0:
                        shown[y][x] = shown[y - y0][x - x0]
            wanted.append(" ".join(str(v or 0) for row in shown for v in row))
        got = self.run_media("""
void main() {
	for (i64 count = 1; count < COUNT; count += 1) {
		Image image = PNGCodec.decode(File.readBytes(f"DIR/{count}.png"));
		StringBuilder line = StringBuilder();
		for (i64 at = 0; at < image.width * image.height; at += 1) {
			Color atV = image.colorAt(at % image.width, at / image.width); u8 v = atV.r;
			line.append(at == 0 ? f"{v}" : f" {v}");
		}
		Console.print(line.toString());
	}
}
""".replace("COUNT", str(len(lines))).replace("DIR", self._tmp.name))
        self.assertEqual(got, wanted)

    def test_an_error_names_the_limit_and_what_was_needed(self):
        flat = [[128] * 64 for _ in range(64)]
        self.path("one.jpg", dct_jpeg([flat] * 3, [(1, 1)] * 3))
        self.path("many.jpg", dct_jpeg([flat] * 3, [(1, 1)] * 3, progressive=True))
        self.path("a.png", png(64, 0, [bytes(64)] * 64))
        self.path("a.tif", tiff(64, 64, [(1,)] * 4096, 8, 1))
        self.path("tiles.tif", tiff(20, 20, [(1,)] * 400, 8, 1, tile=(64, 16)))
        self.path("a.qoi", b"qoif" + struct.pack(">IIBB", 64, 64, 4, 0) + b"\xfd" * 66 + b"\xc3" + bytes(7) + b"\1")
        lines = self.run_media("""
import Library.Image.TIFFCodec;

void decode(string name, i64 most) {
	MemoryRange<u8> file = File.readBytes(f"DIR/{name}");
	try {
		Image image = name.endsWith("jpg") ? JPEGCodec.decode(file, most) : (name.endsWith("png") ? PNGCodec.decode(file, most) : (name.endsWith("qoi") ? QOICodec.decode(file, most) : TIFFCodec.decode(file, most)));
		Console.print(f"{name}: {image.problem || "whole"}");
	} catch (OutOfMemory error) {
		Console.print(f"{error.message()} ({error.requested})");
	} catch (InvalidArgumentError error) {
		Console.print(error.message());
	}
}

void main() {
	for (i64 most = 0; most >= -1; most -= 1) {
		for name in ["one.jpg", "many.jpg", "a.png", "a.tif", "a.qoi"] { decode(name, most); }
		try { JPEGCodec.decodeLossless(File.readBytes("DIR/one.jpg"), most); } catch (InvalidArgumentError error) { Console.print(error.message()); }
	}
	for name in ["one.jpg", "many.jpg", "a.png", "a.tif", "a.qoi"] { decode(name, 4095); }
	decode("one.jpg", 16384);
	decode("many.jpg", 26111);
	decode("many.jpg", 26112);
	decode("a.png", 4096);
	decode("a.tif", 4096);
	decode("a.qoi", 16384);
	decode("tiles.tif", 1023);
	decode("tiles.tif", 1024);
}
""".replace("DIR", self._tmp.name))
        image = lambda kind, size: f"{kind}: the image takes {size} bytes, and maxBytes allows 4095"
        work = lambda kind, size: f"{kind}: decoding takes {size} bytes besides the image, and maxBytes allows {size - 1} ({size})"
        self.assertEqual(lines, ["maxBytes must be positive"] * 12 + [
            f"{image('JPEG', 16384)} (16384)", f"{image('JPEG', 16384)} (16384)", f"{image('PNG', 4096)} (4096)", f"{image('TIFF', 4096)} (4096)", f"{image('QOI', 16384)} (16384)",
            "one.jpg: whole", work("JPEG", 26112), "many.jpg: whole", "a.png: whole", "a.tif: whole", "a.qoi: whole", work("TIFF", 1024), "tiles.tif: whole"])


class DamagedExif(_ImageTestCase):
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


class DamagedPictures(_ImageTestCase):
    """A file that was cut off or damaged after its beginning gives the picture as far as it goes, and says so."""

    maxDiff = None

    def compared(self, files: dict[str, tuple[bytes, bytes]]) -> dict[str, str]:
        """For each file, whole and damaged, what the picture of the second is against that of the first."""
        for name, (whole, damaged) in files.items():
            self.path(f"whole-{name}", whole)
            self.path(f"damaged-{name}", damaged)
        lines = self.run_media("""
import Library.Image.TIFFCodec;

Image decode(string name) {
	MemoryRange<u8> file = File.readBytes(name);
	return name.endsWith("jpg") ? JPEGCodec.decode(file) : (name.endsWith("png") ? PNGCodec.decode(file) : (name.endsWith("qoi") ? QOICodec.decode(file) : TIFFCodec.decode(file)));
}

void main() {
	for name in [NAMES] {
		Image whole = decode(f"DIR/whole-{name}");
		try {
			Image image = decode(f"DIR/damaged-{name}");
			string? problem = image.problem;
			i64 end = image.completeRows * image.strideBytes;
			i64 wrong = 0;
			for (i64 at = 0; at < end; at += 1) { wrong += image.bytes[at] == whole.bytes[at] ? 0 : 1; }
			i64 shown = image.bytes.length;
			while (shown > end && image.bytes[shown - 1] == 0) { shown -= 1; }
			i64 more = (shown + image.strideBytes - 1) / image.strideBytes - image.completeRows;
			i64 far = 0;
			for (i64 at = end; at < shown; at += 1) { far = Math.max(far, Math.abs(i64(image.bytes[at]) - i64(whole.bytes[at]))); }
			string rest = more == 0 ? "then nothing" : (far == 0 ? f"then {more} more" : (far < 90 ? "then less detail" : "then something else"));
			Console.print(f"{image.completeRows} rows{wrong == 0 ? "" : " with errors"}, {rest}: {problem == null ? "whole" : problem}");
		} catch (FormatError error) {
			Console.print(error.message());
		}
	}
}
""".replace("NAMES", ", ".join(f'"{name}"' for name in files)).replace("DIR", self._tmp.name))
        self.assertEqual(len(lines), len(files))
        return dict(zip(files, lines))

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
            "fine-start.jpg": (fine, cut(fine, 4, 1)),
            "fine-end.jpg": (fine, fine[:-2]),
            "fine-header.jpg": (fine, fine[:scans[1]] + b"\xff\xda\0\3\1" + fine[scans[1] + 5:]),
            "soft.jpg": (soft, soft[:second + 60]),
        })
        self.assertEqual(got, {
            "gray.jpg": f"32 rows, then nothing: {ends(32)}",
            "color.jpg": f"47 rows, then nothing: {ends(47)}",
            "swapped.jpg": "48 rows, then 48 more: JPEG: mismatched restart marker sequence, so only 48 of 96 rows are whole",
            "start.jpg": "JPEG: the data of a scan ends too early",
            "end.jpg": "96 rows, then nothing: JPEG: the file ends without an end marker (EOI)",
            "fine.jpg": f"40 rows, then less detail: {ends(40)}",
            "fine-start.jpg": f"0 rows, then less detail: {ends(0)}",
            "fine-end.jpg": "96 rows, then nothing: JPEG: the file ends without an end marker (EOI)",
            "fine-header.jpg": "0 rows, then less detail: JPEG: truncated SOS header, so only 0 of 96 rows are whole",
            "soft.jpg": f"0 rows, then less detail: {ends(0)}",
        })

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
            "sum-end.png": (one, sums[:-12]),
            "passes.png": (passes, passes[:-150]),
            "header.png": (one, one[:20]),
        })
        early = "PNG: its data ends before the image does"
        shown = lambda whole, others: f"so only {whole} of 30 rows are whole, and no checksum confirms {others} others that are shown"
        found = got.pop("passes.png")
        self.assertRegex(found, "^\\d+ rows, then less detail: PNG: .*, so only 0 of 30 rows are whole, and no checksum confirms 30 others that are shown$")
        self.assertRegex(got.pop("header.png"), "^PNG: |^PNGHeader")
        self.assertEqual(got, {
            "chunk.png": f"11 rows, then less detail: PNG: chunk CRC-32 mismatch, {shown(11, 19)}",
            "missing.png": f"11 rows, then nothing: {early}, so only 11 of 30 rows are whole",
            "cut.png": f"0 rows, then 12 more: {early}, {shown(0, 12)}",
            "start.png": early,
            "end.png": "30 rows, then nothing: PNG: the file ends without an end chunk (IEND)",
            **dict.fromkeys(["sum.png", "sum-end.png"], f"0 rows, then 30 more: PNG: Zlib Adler-32 checksum mismatch, {shown(0, 30)}"),
        })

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
                # Deflate has a checksum at its end. A cut also leaves rows that are whole on the left only, or lack a color.
                hasSum = name in ("deflate.tif", "tiles.tif")
                rest = {"deflate.tif": "\\d+ more", "tiles.tif": "\\d+ more", "planes.tif": "something else"}.get(name, "nothing")
                self.assertRegex(line, f"^\\d+ rows, then {rest}: TIFF: the file ends before the data of its pixels does, so only \\d+ of 48 rows are whole"
                                 f"{', and no checksum confirms [0-9]+ others that are shown' if hasSum else ''}$", name)
                count = int(line.split()[0])
                self.assertGreaterEqual(count, 0 if name == "deflate.tif" else 16, name)
                self.assertLess(count, 1 if name == "deflate.tif" else 48, name)

    def test_a_tiff_counts_no_row_that_its_checksum_does_not_confirm(self):
        width, height = 16, 24
        pixels = random.Random(3).randbytes(width * height)
        rows = [pixels[at:at + width] for at in range(0, len(pixels), width)]

        def stored(content: bytes, *, change: int = -1) -> bytes:
            """A Zlib stream that has the content as it is, with a byte of it changed."""
            out = bytearray(zlib.compress(content, 0))
            if change >= 0:
                out[7 + change] ^= 1
            return bytes(out)

        def file(tile=None) -> bytes:
            return tiff(width, height, [(v,) for v in pixels], 8, 1, compression=8, tile=tile, rows=None if tile else 16)

        first, second = b"".join(rows[:16]), b"".join(rows[16:])
        strips, tiles = file(), file((16, 16))
        below = random.Random(4).randbytes(8 * width)
        # A block of 5 rows, and then one of a kind that Deflate doesn't have. The last of these rows isn't given any more.
        broken = stored(b"".join(rows[:5]))[:-4]
        broken = broken[:2] + b"\0" + broken[3:] + b"\7" * 40
        got = self.compared({
            "below.tif": (tiles, with_blocks(tiles, stored(first), stored(second + below, change=100))),
            "far-below.tif": (tiles, with_blocks(tiles, stored(first), stored(second + below, change=250))),
            "more.tif": (strips, with_blocks(strips, stored(first), stored(second + b"\1", change=100))),
            "middle.tif": (strips, with_blocks(strips, broken, stored(second))),
            "cut.tif": (tiles, with_blocks(tiles, stored(first), stored(second + below)[:-200])),
        })
        self.assertEqual(got, {
            **dict.fromkeys(["below.tif", "more.tif"], "16 rows, then less detail: TIFF: Zlib Adler-32 checksum mismatch, so only 16 of 24 rows are whole, "
                            "and no checksum confirms 8 others that are shown"),
            "far-below.tif": "16 rows, then 8 more: TIFF: Zlib Adler-32 checksum mismatch, so only 16 of 24 rows are whole, "
                             "and no checksum confirms 8 others that are shown",
            "middle.tif": "0 rows, then something else: TIFF: reserved Deflate block type 3, so only 0 of 24 rows are whole, "
                          "and no checksum confirms 4 others that are shown",
            "cut.tif": "16 rows, then 3 more: TIFF: unexpected end of byte-aligned stream, so only 16 of 24 rows are whole, "
                       "and no checksum confirms 3 others that are shown",
        })

    def test_a_png_counts_no_row_from_a_chunk_that_its_checksum_does_not_confirm(self):
        width, height = 40, 30
        rows = [random.Random(y).randbytes(width * 3) for y in range(height)]
        data = zlib.compress(b"".join(b"\0" + row for row in rows), 0)
        start = png(width, 2, rows)
        start = start[:start.index(b"IDAT") - 4]
        parts = [chunk(b"IDAT", data[at:at + 700]) for at in range(0, len(data), 700)]
        whole = start + b"".join(parts) + chunk(b"IEND", b"")
        long = start + parts[0] + b"\0\1" + parts[1][2:] + b"".join(parts[2:]) + chunk(b"IEND", b"")
        got = self.compared({"long-more.png": (whole, long + b"\n"), "long.png": (whole, long), "more.png": (whole, whole + b"\n")})
        self.assertEqual(got, {
            **dict.fromkeys(["long-more.png", "long.png"], "5 rows, then something else: PNG: a chunk is longer than the file, so only 5 of 30 rows are whole, "
                            "and no checksum confirms 7 others that are shown"),
            "more.png": "30 rows, then nothing: whole",
        })

    def test_images_made_from_a_damaged_one_say_so(self):
        gray = dct_jpeg([[[100 + x + y for x in range(40)] for y in range(48)]], [(1, 1)], segment(0xE1, b"Exif\0\0" + oriented(6)), restart=5)
        self.path("cut.jpg", gray[:gray.index(b"\xff\xd3")])
        lines = self.run_media("""
import Library.Image.{ColorProfile, ColorSpace, Resize, TIFFCodec};

void main() {
	Image image = JPEGCodec.decode(File.readBytes("DIR/cut.jpg"));
	ColorProfile? profile = ColorProfile.of(ColorSpace.DisplayP3);
	Vector<Image> all = [image, image.toColorSpace(ColorSpace.DisplayP3), image.toColorSpace(ColorSpace.SRGB), image.toFormat(PixelFormat.RGBA16),
		image.toFormat(PixelFormat.RGBA8), image.flipHorizontal(), image.crop(3, 9, 10, 30), image.crop(3, 9, 10, 20), image.crop(0, 40, 5, 5), image.flipVertical(),
		image.rotate180(), image.rotate90CW(), image.resized(20, 24, ResizeFilter.Bilinear), image.resized(20, 24), image.generateMipmaps()[1]];
	if (profile != null) { all.push(image.tagged(profile)); }
	string problem = image.problem || "whole";
	for one in all { Console.print(f"{one.completeRows} of {one.height}, {one.orientation}, {(one.problem || "whole") == problem}"); }
	Console.print(f"{image.upright().completeRows} {image.upright().orientation} {problem}");
}
""".replace("DIR", self._tmp.name))
        kept = "32 of 48, 6, true"
        self.assertEqual(lines, [kept, kept, kept, kept, kept, kept, "23 of 30, 6, true", "20 of 20, 6, true", "0 of 5, 6, true", "0 of 48, 6, true",
                                 "0 of 48, 6, true", "0 of 40, 6, true", *["0 of 24, 6, true"] * 3, kept,
                                 "0 1 JPEG: the data of a scan ends too early, so only 32 of 48 rows are whole"])

    def test_what_is_wrong_around_a_picture_does_not_hide_it(self):
        rows = [random.Random(y).randbytes(8 * 3) for y in range(8)]
        whole = png(8, 2, rows)
        data, end = whole.index(b"IDAT") - 4, len(whole) - 12
        wrong = lambda kind, content: chunk(kind, content)[:-1] + bytes([chunk(kind, content)[-1] ^ 1])
        packed = lambda extra: chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in rows) + extra))
        before = lambda *chunks: whole[:data] + b"".join(chunks) + whole[data:]
        after = lambda *chunks: whole[:end] + b"".join(chunks) + whole[end:]
        header = b"qoif" + struct.pack(">IIBB", 8, 8, 3, 0)
        qoi = header + b"".join(b"\xfe" + row[x * 3:x * 3 + 3] for row in rows for x in range(8))
        marker = bytes(7) + b"\1"
        files = {
            "more.png": whole[:data] + packed(b"\1") + whole[end:],
            "end.png": whole[:end] + chunk(b"IEND", b"end"),
            "end-sum.png": whole[:end] + wrong(b"IEND", b""),
            "late.png": after(chunk(b"tRNS", bytes(6))),
            "text.png": before(wrong(b"tEXt", b"Title\0A")),
            "text-late.png": after(wrong(b"tEXt", b"Title\0A")),
            "gamma.png": before(wrong(b"gAMA", struct.pack(">I", 100000))),
            "more.qoi": qoi + b"\xc0" + marker,
            "behind.png": whole + b"\n",
        }
        got = self.compared({name: (qoi + marker if name.endswith("qoi") else whole, file) for name, file in files.items()})
        self.assertEqual(got, {
            "more.png": "8 rows, then nothing: PNG: its data has more bytes than the image",
            "end.png": "8 rows, then nothing: PNG: the end chunk (IEND) isn't empty",
            "end-sum.png": "8 rows, then nothing: PNG: the end chunk (IEND) has a wrong checksum",
            "late.png": "8 rows, then nothing: PNG: transparency (tRNS) after the image isn't used",
            **dict.fromkeys(["text.png", "text-late.png"], "8 rows, then nothing: PNG: a chunk (tEXt) with a wrong checksum isn't used"),
            "gamma.png": "8 rows, then nothing: PNG: a chunk (gAMA) with a wrong checksum isn't used",
            "more.qoi": "0 rows, then 8 more: QOI: its data has more bytes than the image, so only 0 of 8 rows are whole, "
                        "and no checksum confirms 8 others that are shown",
            "behind.png": "8 rows, then nothing: whole",
        })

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


def filtered(raw: bytes, stride: int, step: int, mode: int | None) -> bytes:
    """The rows of a PNG as its format defines them: with the filter `mode`, or for each row the one that leaves the least."""
    out, above = b"", bytes(stride)
    for at in range(0, len(raw), stride):
        row = raw[at:at + stride]
        guesses = [[], [], [], [], []]
        for i, b in enumerate(above):
            a, c = (row[i - step], above[i - step]) if i >= step else (0, 0)
            nearest = min((a, b, c), key=lambda value: abs(a + b - c - value))
            for into, guess in zip(guesses, (0, a, b, (a + b) // 2, nearest)):
                into.append(guess)
        tried = [bytes((x - guess) % 256 for x, guess in zip(row, each)) for each in guesses]
        used = mode if mode is not None else min(range(5), key=lambda n: sum(min(x, 256 - x) for x in tried[n]))
        out += bytes([used]) + tried[used]
        above = row
    return out


class WrittenPictures(_ImageTestCase):
    def test_each_row_of_a_png_has_the_filter_that_the_format_defines(self):
        rng = random.Random(3)
        cases = [(name, step, width) for name, step in (("Gray8", 1), ("RGB8", 3), ("RGBA8", 4), ("RGBA16", 8)) for width in (1, 5, 43)]
        pictures = []
        for n, (_, step, width) in enumerate(cases):
            stride = step * width
            across = bytes((i // step * 9 + i % step * 50) % 256 for i in range(stride))
            noise = bytes(rng.randrange(256) for _ in range(stride))
            slope = [bytes((i // step * 7 + y * 11 + rng.randrange(3)) % 256 for i in range(stride)) for y in range(4)]
            soft = [bytes(128 + (above + rng.randrange(-40, 40)) // 2 % 100 for above in noise) for _ in range(3)]
            pictures.append(b"".join([bytes(stride), across, across, noise, noise, *slope, *soft, bytes(rng.choice((0, 1, 255)) for _ in range(stride))]))
            self.path(f"{n}.raw", pictures[-1])
        calls = "\n".join(f'\tshow("DIR/{n}", {width}, PixelFormat.{name});' for n, (name, _, width) in enumerate(cases))
        self.run_media(("""
void show(string path, i64 width, PixelFormat format) {
	MemoryRange<u8> raw = File.readBytes(f"{path}.raw");
	Image image = Image.allocate(width, 13, format);
	image.bytes.copyFrom(raw);
	Vector<PNGFilterMode> modes = [PNGFilterMode.None, PNGFilterMode.Sub, PNGFilterMode.Up, PNGFilterMode.Average, PNGFilterMode.Paeth, PNGFilterMode.Adaptive];
	for (i64 n = 0; n < modes.length; n += 1) {
		File.writeBytes(f"{path}-{n}.png", PNGCodec.encode(image, modes[n]));
	}
}

void main() {
""" + calls + "\n}\n").replace("DIR", self._tmp.name))
        chosen = set()
        for n, ((name, step, width), raw) in enumerate(zip(cases, pictures)):
            # A PNG has the high byte of a sample first.
            raw = bytes(raw[i ^ 1] for i in range(len(raw))) if name == "RGBA16" else raw
            for mode in range(6):
                with self.subTest(format=name, width=width, mode=mode):
                    file = Path(self._tmp.name, f"{n}-{mode}.png").read_bytes()
                    data, at = b"", 8
                    while at < len(file):
                        size = struct.unpack(">I", file[at:at + 4])[0]
                        data += file[at + 8:at + 8 + size] if file[at + 4:at + 8] == b"IDAT" else b""
                        at += 12 + size
                    rows = zlib.decompress(data)
                    self.assertEqual(rows, filtered(raw, step * width, step, mode if mode < 5 else None))
                    if mode == 5:
                        chosen.update(rows[::step * width + 1])
        self.assertEqual(chosen, {0, 1, 2, 3, 4})


class Orientation(_ImageTestCase):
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
import Library.Image.TIFFCodec;

string pixels(Image image) {
	StringBuilder out = StringBuilder();
	for (i64 y = 0; y < image.height; y += 1) {
		for (i64 x = 0; x < image.width; x += 1) {
			Color atR = image.colorAt(x, y); u8 r = atR.r; u8 g = atR.g; u8 b = atR.b;
			out.append(f"{r},{g},{b} ");
		}
	}
	return out.toString();
}

void main() {
	string shown = pixels(PNGCodec.decode(File.readBytes("DIR/none.png")));
	for (i64 turn = 1; turn <= 8; turn += 1) {
		MemoryRange<u8> file = File.readBytes(f"DIR/{turn}.png");
		Image image = PNGCodec.decode(file);
		Image upright = image.upright();
		Image other = TIFFCodec.decode(File.readBytes(f"DIR/{turn}.tif"));
		// What is written is upright too, since none of these files says how to turn it.
		Image again = PNGCodec.decode(PNGCodec.encode(image));
		Image tiff = TIFFCodec.decode(TIFFCodec.encode(image.toFormat(PixelFormat.RGBA16)));
		Image qoi = QOICodec.decode(QOICodec.encode(image));
		Console.print(f"{image.orientation} {PNGCodec.readInfo(file).orientation} {other.orientation} {upright.orientation} {upright.width} x {upright.height} {pixels(upright) == shown} {pixels(other.upright()) == shown} {pixels(again) == shown} {pixels(tiff) == shown} {pixels(qoi) == shown}");
	}
	MemoryRange<u8> photo = File.readBytes("DIR/6.jpg");
	var (image, meta) = JPEGCodec.decodeWithMetadata(photo);
	Console.print(f"{image.orientation} {JPEGCodec.decodeScaled(photo, 1, 1).orientation} {JPEGCodec.readInfo(photo).orientation} {image.toFormat(PixelFormat.RGBA32F).orientation}");
	// The EXIF that goes with a decoded picture into a new file says how that is stored.
	Console.print(JPEGCodec.decode(JPEGCodec.encode(image, 90, false, meta.exifPayload)).orientation);
	Console.print(JPEGCodec.decode(JPEGCodec.encode(image.upright(), 90, false, meta.exifPayload)).orientation);
	Console.print(JPEGCodec.decode(JPEGCodec.encode(image)).orientation);
	// Nobody said how an image made here is stored, so its EXIF is taken as it is.
	Console.print(JPEGCodec.decode(JPEGCodec.encode(Image.allocate(2, 2), 90, false, meta.exifPayload)).orientation);
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines[:8], [f"{turn} {turn} {turn} 1 3 x 2 true true true true true" for turn in range(1, 9)])
        self.assertEqual(lines[8:], ["6 6 6 6", "6", "1", "1", "6"])


if __name__ == "__main__":
    unittest.main()
