"""Comprehensive tests for `Library.Image.JpegCodec` (Baseline DCT SOF0 encoder & decoder)
and `Image.rgba8BytesOrConvert()`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_jpeg.py
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from random import Random

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_build import run_program  # noqa: E402
from manifests import manifest  # noqa: E402


class TestStdlibJpeg(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="btrc-jpeg-")
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, code: str, extra_deps: tuple[str, ...] = ()) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"JpegTest_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        deps = ("Library.Core", "Library.Image", *extra_deps)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable, seconds=60, check=True)
        return proc.stdout.splitlines()

    def test_image_rgba8_bytes_or_convert(self):
        lines = self._run("""
import Library.Image.{Color, ColorSpace, Image, PixelFormat};

void main() {
	// 1. Zero-copy when already RGBA8 (mutation through returned range reflects in img.bytes)
	Image rgba = Image.allocate(4, 2);
	rgba.setColorAt(1, 0, Color(10, 20, 30, 40));
	MemoryRange<u8> direct = rgba.rgba8BytesOrConvert();
	direct[0] = 99;
	Console.print(rgba.bytes[0] == 99 && direct[4] == 10 && direct[5] == 20 && direct[6] == 30 && direct[7] == 40);

	// 2. Converts RGB8 -> RGBA8 with alpha = 255
	Image rgb = Image.allocate(2, 1, PixelFormat.RGB8);
	rgb.setColorAt(0, 0, Color(120, 140, 160));
	rgb.setColorAt(1, 0, Color(10, 20, 30));
	MemoryRange<u8> fromRgb = rgb.rgba8BytesOrConvert();
	Console.print(fromRgb.length == 8 && fromRgb[0] == 120 && fromRgb[1] == 140 && fromRgb[2] == 160 && fromRgb[3] == 255 && fromRgb[4] == 10);

	// 3. Converts Gray8 -> RGBA8
	Image gray = Image.allocate(2, 1, PixelFormat.Gray8);
	gray.setColorAt(0, 0, Color(77, 77, 77));
	gray.setColorAt(1, 0, Color(211, 211, 211));
	MemoryRange<u8> fromGray = gray.rgba8BytesOrConvert();
	Console.print(fromGray.length == 8 && fromGray[0] == 77 && fromGray[1] == 77 && fromGray[2] == 77 && fromGray[3] == 255 && fromGray[4] == 211);

	// 4. Converts BGRA8 -> RGBA8
	Image bgra = Image.allocate(1, 1, PixelFormat.BGRA8);
	bgra.setColorAt(0, 0, Color(200, 100, 50, 220));
	MemoryRange<u8> fromBgra = bgra.rgba8BytesOrConvert();
	Console.print(fromBgra.length == 4 && fromBgra[0] == 200 && fromBgra[1] == 100 && fromBgra[2] == 50 && fromBgra[3] == 220);
}
""")
        self.assertEqual(lines, ["true", "true", "true", "true"])

    def test_jpeg_roundtrip_444_420_grayscale_quality_psnr_and_odd_dims(self):
        lines = self._run("""
import Library.Image.{Color, ColorSpace, Image, ImageHeaders, JpegCodec, PixelFormat};

f64 computePsnr(Image a, Image b) {
	i64 n = a.width * a.height;
	f64 mse = 0.0;
	for (i64 y = 0; y < a.height; y += 1) {
		for (i64 x = 0; x < a.width; x += 1) {
			Color atR1 = a.colorAt(x, y); u8 r1 = atR1.r; u8 g1 = atR1.g; u8 b1 = atR1.b;
			Color atR2 = b.colorAt(x, y); u8 r2 = atR2.r; u8 g2 = atR2.g; u8 b2 = atR2.b;
			f64 dr = f64(i64(r1) - i64(r2));
			f64 dg = f64(i64(g1) - i64(g2));
			f64 db = f64(i64(b1) - i64(b2));
			mse += dr * dr + dg * dg + db * db;
		}
	}
	mse = mse / f64(n * 3);
	if (mse <= 1e-12) {
		return 100.0;
	}
	return 10.0 * Math.log(255.0 * 255.0 / mse) / Math.log(10.0);
}

void main() {
	// Smooth natural gradient image with non-multiple-of-8 odd dimensions (37x29)
	i64 w = 37;
	i64 h = 29;
	Image src = Image.allocate(w, h);
	for (i64 y = 0; y < h; y += 1) {
		for (i64 x = 0; x < w; x += 1) {
			u8 r = u8(20 + (x * 200) / w);
			u8 g = u8(30 + (y * 190) / h);
			u8 b = u8(220 - ((x + y) * 160) / (w + h));
			src.setColorAt(x, y, Color(r, g, b));
		}
	}

	// 1. 4:4:4 quality sensitivity: high quality (95) has larger byte size and higher PSNR than low quality (25)
	MemoryRange<u8> jpgHi = JpegCodec.encode(src, 95, false);
	MemoryRange<u8> jpgLo = JpegCodec.encode(src, 25, false);
	JpegJfifHeader app0 = jpgHi.read<JpegJfifHeader>(4);
	bool markersOk = jpgHi.length > 20
		&& jpgHi[0] == 0xFF && jpgHi[1] == 0xD8 && jpgHi[2] == 0xFF && jpgHi[3] == 0xE0 && app0.isValid
		&& app0.versionMajor == 1 && app0.versionMinor == 1 && app0.segmentLength == 16
		&& jpgHi[jpgHi.length - 2] == 0xFF && jpgHi[jpgHi.length - 1] == 0xD9;
	Image decHi = JpegCodec.decode(jpgHi);
	Image decLo = JpegCodec.decode(jpgLo);
	f64 psnrHi = computePsnr(src, decHi);
	f64 psnrLo = computePsnr(src, decLo);
	Console.print(markersOk && decHi.width == w && decHi.height == h && decHi.format == PixelFormat.RGBA8);
	Console.print(jpgHi.length > jpgLo.length && psnrHi > psnrLo && psnrHi >= 38.0 && psnrLo >= 28.0);

	// 2. 4:2:0 subsampling encode + decode round-trip on odd dimensions (37x29)
	MemoryRange<u8> jpg420 = JpegCodec.encode(src, 90, true);
	Image dec420 = JpegCodec.decode(jpg420);
	f64 psnr420 = computePsnr(src, dec420);
	Console.print(dec420.width == w && dec420.height == h && psnr420 >= 36.0 && jpg420.length < jpgHi.length);

	// 3. 1-component grayscale (Gray8) encode + decode round-trip
	Image gray = Image.allocate(33, 25, PixelFormat.Gray8);
	for (i64 y = 0; y < 25; y += 1) {
		for (i64 x = 0; x < 33; x += 1) {
			u8 v = u8(16 + (x * 110) / 33 + (y * 110) / 25);
			gray.setColorAt(x, y, Color(v, v, v));
		}
	}
	MemoryRange<u8> grayJpg = JpegCodec.encode(gray, 92);
	Image grayDec = JpegCodec.decode(grayJpg);
	Color atGr = grayDec.colorAt(16, 12); u8 gr = atGr.r; u8 gg = atGr.g; u8 gb = atGr.b; u8 ga = atGr.a;
	f64 grayPsnr = computePsnr(gray.toRGBA8(), grayDec);
	Console.print(grayDec.width == 33 && grayDec.height == 25 && gr == gg && gg == gb && ga == 255 && grayPsnr >= 38.0);

	// 4. High-frequency checkerboard (triggers 0xFF byte stuffing and AC ZRL/nonzero runs)
	Image hiFreq = Image.allocate(32, 32);
	for (i64 y = 0; y < 32; y += 1) {
		for (i64 x = 0; x < 32; x += 1) {
			bool hi = ((x / 2) + (y / 2)) % 2 == 0;
			hiFreq.setColorAt(x, y, Color(hi ? 245 : 10, hi ? 15 : 240, hi ? 230 : 25));
		}
	}
	MemoryRange<u8> hfJpg = JpegCodec.encode(hiFreq, 95);
	Image hfDec = JpegCodec.decode(hfJpg);
	Console.print(hfDec.width == 32 && hfDec.height == 32 && computePsnr(hiFreq, hfDec) >= 34.0);
}
""")
        self.assertEqual(lines, ["true", "true", "true", "true", "true"])

    def test_jpeg_dri_restart_422_16bit_dqt_and_external_oracle(self):
        """Tests DRI restart intervals, 4:2:2 subsampling, 16-bit DQT, and macOS sips oracle compatibility."""
        # Build a minimal valid 16x8 4:2:2 baseline JPEG with 16-bit DQT and DRI=1 (2 MCUs, 1 RST0 marker)
        # Every block has DC=0, AC=EOB (code '00' for DC=0, '1010' for AC=EOB with standard single-symbol DHT).
        # With minimal custom DHT: DC sym 0 -> code '0' (1 bit), AC sym 0x00 (EOB) -> code '0' (1 bit).
        # One 4:2:2 MCU = 2 Y blocks + 1 Cb block + 1 Cr block = 4 blocks * 2 bits = 8 bits = 0x00!
        # Two MCUs with DRI = 1 -> byte 0x00, RST0 (0xFF 0xD0), byte 0x00, EOI (0xFF 0xD9)!
        # All-zero DCT -> Y=128, Cb=128, Cr=128 -> R=128, G=128, B=128!
        dqt16 = b"\xFF\xDB" + struct.pack(">HB", 2 + 1 + 128, 0x10) + struct.pack(">64H", *([16] * 64))
        sof_422 = b"\xFF\xC0" + struct.pack(">HBHHB", 8 + 9, 8, 8, 16, 3) + bytes([
            1, 0x21, 0,  # Y: H=2, V=1 (4:2:2), Q=0
            2, 0x11, 0,  # Cb: H=1, V=1, Q=0
            3, 0x11, 0,  # Cr: H=1, V=1, Q=0
        ])
        dht_dc0 = b"\xFF\xC4" + struct.pack(">HB", 2 + 1 + 16 + 1, 0x00) + bytes([1] + [0] * 15) + bytes([0x00])
        dht_ac0 = b"\xFF\xC4" + struct.pack(">HB", 2 + 1 + 16 + 1, 0x10) + bytes([1] + [0] * 15) + bytes([0x00])
        dri = b"\xFF\xDD" + struct.pack(">HH", 4, 1)
        sos = b"\xFF\xDA" + struct.pack(">HB", 6 + 6, 3) + bytes([1, 0x00, 2, 0x00, 3, 0x00, 0, 63, 0])
        # Test COM marker skip + 0xFF fill byte tolerance too!
        com = b"\xFF\xFE" + struct.pack(">H", 6) + b"btrc"
        jpeg_422_dri = b"\xFF\xD8" + com + b"\xFF" + dqt16 + sof_422 + dht_dc0 + dht_ac0 + dri + sos + b"\x00\xFF\xD0\x00\xFF\xD9"
        arr_lit = ", ".join(str(b) for b in jpeg_422_dri)

        with tempfile.TemporaryDirectory(prefix="btrc-jpeg-oracle-") as td:
            out_jpg = str((Path(td) / "btrc_out.jpg").resolve())
            lines = self._run(f"""
import Library.Image.{{Color, ColorSpace, Image, JpegCodec, PixelFormat}};
import Library.System.File;

void main() {{
	Vector<u8> rawVec = [{arr_lit}];
	MemoryRange<u8> raw = MemoryRange.allocate<u8>(rawVec.length);
	for (i64 i = 0; i < rawVec.length; i += 1) {{
		raw[i] = rawVec[i];
	}}
	Image img = JpegCodec.decode(raw);
	Color atR = img.colorAt(15, 7); u8 r = atR.r; u8 g = atR.g; u8 b = atR.b; u8 a = atR.a;
	Console.print(img.width == 16 && img.height == 8 && r == 128 && g == 128 && b == 128 && a == 255);

	// Emit a 4:2:0 JPEG to disk for macOS sips oracle verification
	Image out = Image.allocate(24, 16);
	for (i64 y = 0; y < 16; y += 1) {{
		for (i64 x = 0; x < 24; x += 1) {{
			out.setColorAt(x, y, Color(u8(x * 10), u8(y * 15), 140));
		}}
	}}
	File.writeBytes("{out_jpg}", JpegCodec.encode(out, 90, true));
	Console.print("written");
}}
""", extra_deps=("Library.System",))
            self.assertEqual(lines, ["true", "written"])
            # If macOS sips is available outside sandbox, verify Apple ImageIO parses our emitted JPEG cleanly!
            if os.path.isfile("/usr/bin/sips") and not (os.environ.get("NIX_BUILD_TOP") and not os.environ.get("IN_NIX_SHELL")):
                proc = subprocess.run(
                    ["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", "-g", "format", out_jpg],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("pixelWidth: 24", proc.stdout)
                self.assertIn("pixelHeight: 16", proc.stdout)
                self.assertIn("format: jpeg", proc.stdout)

    def test_jpeg_malformed_truncated_and_oom_rejection(self):
        lines = self._run("""
import Library.Core.Bytes.{Bytes, CRC32};
import Library.Image.{Color, ColorSpace, Image, ImageHeaders, JpegCodec, PixelFormat, PngCodec};

bool rejectsFormat(Vector<u8> v) {
	MemoryRange<u8> buf = MemoryRange.allocate<u8>(v.length);
	for (i64 i = 0; i < v.length; i += 1) {
		buf[i] = v[i];
	}
	try {
		JpegCodec.decode(buf);
		return false;
	} catch (FormatError e) {
		return true;
	}
}

void main() {
	// 1. Empty and missing SOI
	Console.print(rejectsFormat([]));
	Console.print(rejectsFormat([0x00, 0x00, 0xFF, 0xD9]));
	// 2. EOI before SOS
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xD9]));
	// 3. Truncated segment length and length < 2
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xE0, 0x00]));
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xE0, 0x00, 0x01]));
	// 4. Unsupported SOF3 (lossless) rejected, and SOF2 with no scan rejected
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xC3, 0x00, 0x0B, 8, 0, 8, 0, 8, 1, 1, 0x11, 0]));
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xC2, 0x00, 0x0B, 8, 0, 8, 0, 8, 1, 1, 0x11, 0, 0xFF, 0xD9]));
	// 5. Zero dimension in SOF0 rejected
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xC0, 0x00, 0x0B, 8, 0, 0, 0, 8, 1, 1, 0x11, 0]));
	// 6. Zero quant value in DQT rejected
	Vector<u8> badDqt = [0xFF, 0xD8, 0xFF, 0xDB, 0x00, 0x43, 0x00];
	for (i64 i = 0; i < 64; i += 1) {
		badDqt.push(i == 0 ? u8(0) : u8(16));
	}
	Console.print(rejectsFormat(badDqt));
	// 7. Oversubscribed DHT tree (3 codes of length 1) rejected
	Vector<u8> badDht = [0xFF, 0xD8, 0xFF, 0xC4, 0x00, 0x16, 0x00, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2];
	Console.print(rejectsFormat(badDht));
	// 8. Truncated valid JPEG entropy stream rejected
	Image img = Image.allocate(16, 16);
	img.setColorAt(3, 3, Color(200, 100, 50));
	MemoryRange<u8> valid = JpegCodec.encode(img, 85);
	bool truncRejected = false;
	try {
		JpegCodec.decode(valid.slice(0, valid.length - 6));
	} catch (FormatError e) {
		truncRejected = true;
	}
	Console.print(truncRejected);
	// 9. OOM maxBytes budget rejects before allocation
	bool oomRejected = false;
	try {
		JpegCodec.decode(valid, 64);
	} catch (OutOfMemory e) {
		oomRejected = true;
	}
	Console.print(oomRejected);
	// 10. Invalid encoder quality rejected
	bool badQ = false;
	try {
		JpegCodec.encode(img, 0);
	} catch (InvalidArgumentError e) {
		badQ = true;
	}
	bool badQHi = false;
	try {
		JpegCodec.encode(img, 101);
	} catch (InvalidArgumentError e) {
		badQHi = true;
	}
	Console.print(badQ && badQHi);
	// 11. Stuffed 0x00 marker outside scan, duplicate SOI, empty DQT, and empty DHT rejected
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0x00, 0xFF, 0xD9]));
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xD8, 0xFF, 0xD9]));
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xDB, 0x00, 0x02, 0xFF, 0xD9]));
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xC4, 0x00, 0x02, 0xFF, 0xD9]));
	// 12. The zero after JFIF has to be there, and a PNG's compression has to be 0
	MemoryRange<u8> corruptApp0 = MemoryRange.allocate<u8>(16);
	corruptApp0.write(0, JpegJfifHeader(identifierNull = 1));
	bool badApp0Null = !corruptApp0.read<JpegJfifHeader>().isValid;
	MemoryRange<u8> corruptIhdr = PngCodec.encode(Image.allocate(4, 4));
	corruptIhdr[26] = 1;
	Bytes.writeU32BE(corruptIhdr, 29, CRC32.compute(corruptIhdr.slice(12, 17)));
	bool badIhdrComp = false;
	try {
		PngCodec.decode(corruptIhdr);
	} catch (FormatError e) {
		badIhdrComp = true;
	}
	// 13. Corrupt 0xFF 0xFF 0x00 inside entropy scan rejected
	Vector<u8> badScanFf = [
		0xFF, 0xD8,
		0xFF, 0xDB, 0x00, 0x43, 0x00
	];
	for (i64 i = 0; i < 64; i += 1) {
		badScanFf.push(u8(16));
	}
	Vector<u8> scanTail = [
		0xFF, 0xC0, 0x00, 0x0B, 8, 0, 8, 0, 8, 1, 1, 0x11, 0,
		0xFF, 0xC4, 0x00, 0x14, 0x00, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x00,
		0xFF, 0xC4, 0x00, 0x14, 0x10, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x00,
		0xFF, 0xDA, 0x00, 0x08, 1, 1, 0x00, 0, 63, 0,
		0xFF, 0xFF, 0x00, 0xFF, 0xD9
	];
	for b in scanTail {
		badScanFf.push(b);
	}
	Console.print(badApp0Null && badIhdrComp && rejectsFormat(badScanFf));
}
""")
        self.assertEqual(lines, ["true"] * 18)

    def test_jpeg_exif_icc_passthrough_and_exif_parse_jpeg(self):
        """Tests APP1 EXIF + multi-chunk APP2 ICC passthrough in JpegCodec and ExifReader.parseJpeg."""
        lines = self._run("""
import Library.Core.Bytes.ByteWriter;
import Library.Image.{Color, Exif, ExifTables, Image, JpegCodec};

MemoryRange<u8> buildCameraExif() {
	// Little-endian TIFF with IFD0 (Make="Leica", Model="M11", Orientation=6, ExifIFDPointer)
	// and EXIF Sub-IFD (ExposureTime=1/250, ISOSpeedRatings=800).
	ByteWriter b = ByteWriter(256);
	b.writeU8('I');
	b.writeU8('I');
	b.writeU16LE(42);
	b.writeU32LE(8); // IFD0 offset

	// IFD0 at offset 8: 4 entries (4*12 = 48) + 2 count + 4 next = 54 bytes -> ends at 62
	b.writeU16LE(4);
	// Make (0x010F, ASCII=2, count=6, "Leica\\0" at offset 62)
	b.writeU16LE(0x010F);
	b.writeU16LE(2);
	b.writeU32LE(6);
	b.writeU32LE(62);
	// Model (0x0110, ASCII=2, count=4, inline "M11\\0")
	b.writeU16LE(0x0110);
	b.writeU16LE(2);
	b.writeU32LE(4);
	b.writeU8('M');
	b.writeU8('1');
	b.writeU8('1');
	b.writeU8(0);
	// Orientation (0x0112, SHORT=3, count=1, value=6)
	b.writeU16LE(0x0112);
	b.writeU16LE(3);
	b.writeU32LE(1);
	b.writeU16LE(6);
	b.writeU16LE(0);
	// ExifIFDPointer (0x8769, LONG=4, count=1, offset=68)
	b.writeU16LE(0x8769);
	b.writeU16LE(4);
	b.writeU32LE(1);
	b.writeU32LE(68);
	// next IFD = 0
	b.writeU32LE(0);

	// offset 62: "Leica\\0" (6 bytes)
	b.writeBytes("Leica".toBytes());
	b.writeU8(0);

	// offset 68: EXIF Sub-IFD: 2 entries -> 2 + 24 + 4 = 30 bytes -> ends at 98
	b.writeU16LE(2);
	// ExposureTime (0x829A, RATIONAL=5, count=1, offset=98)
	b.writeU16LE(0x829A);
	b.writeU16LE(5);
	b.writeU32LE(1);
	b.writeU32LE(98);
	// ISOSpeedRatings (0x8827, SHORT=3, count=1, value=800)
	b.writeU16LE(0x8827);
	b.writeU16LE(3);
	b.writeU32LE(1);
	b.writeU16LE(800);
	b.writeU16LE(0);
	// next IFD = 0
	b.writeU32LE(0);

	// offset 98: rational 1/250
	b.writeU32LE(1);
	b.writeU32LE(250);
	return b.toMemoryRange();
}

void main() {
	Image src = Image.allocate(24, 16);
	for (i64 y = 0; y < 16; y += 1) {
		for (i64 x = 0; x < 24; x += 1) {
			src.setColorAt(x, y, Color(u8(40 + x * 8), u8(30 + y * 12), 180));
		}
	}

	MemoryRange<u8> exifRaw = buildCameraExif();
	// Multi-chunk ICC profile: 140000 bytes -> spans 3 APP2 chunks (65519 + 65519 + 8962)!
	i64 iccLen = 140000;
	MemoryRange<u8> iccRaw = MemoryRange.allocate<u8>(iccLen);
	for (i64 i = 0; i < iccLen; i += 1) {
		iccRaw[i] = u8((i * 31 + 7) & 0xFF);
	}
	// Put valid ICC 'acsp' signature at offset 36
	iccRaw[36] = 'a';
	iccRaw[37] = 'c';
	iccRaw[38] = 's';
	iccRaw[39] = 'p';

	// 1. Round-trip encode + decodeWithMetadata + ExifReader.parseJpeg
	MemoryRange<u8> jpg = JpegCodec.encode(src, 90, false, exifRaw, iccRaw);
	var (decImg, meta) = JpegCodec.decodeWithMetadata(jpg);
	MemoryRange<u8>? gotExif = meta.exifPayload;
	MemoryRange<u8>? gotIcc = meta.iccProfile;
	bool roundtripOk = decImg.width == 24 && decImg.height == 16
		&& gotExif != null && gotExif == exifRaw
		&& gotIcc != null && gotIcc == iccRaw;
	Console.print(roundtripOk);

	// 2. ExifReader.parseJpeg extracts Make/Model/Orientation/ISO/ExposureTime cleanly
	ExifDocument? doc = ExifReader.parseJpeg(jpg);
	bool exifOk = false;
	if (doc != null) {
		f64? expSec = doc.getRationalF64(ExifTag.ExposureTime);
		exifOk = (doc.getString(ExifTag.Make) || "") == "Leica"
			&& (doc.getString(ExifTag.Model) || "") == "M11"
			&& doc.orientation == 6
			&& (doc.getInt(ExifTag.ISOSpeedRatings) || 0) == 800
			&& expSec != null && Math.absFloat(expSec - 0.004) < 1e-6;
	}
	Console.print(exifOk);

	// 3. JPEG without EXIF/ICC returns null metadata and ExifReader.parseJpeg returns null
	MemoryRange<u8> plainJpg = JpegCodec.encode(src, 85);
	var (_, plainMeta) = JpegCodec.decodeWithMetadata(plainJpg);
	Console.print(plainMeta.exifPayload == null && plainMeta.iccProfile == null && ExifReader.parseJpeg(plainJpg) == null);

	// 4. Pre-prefixed "Exif\\0\\0" payload passed to encode does not double-prefix
	ByteWriter preBuf = ByteWriter(exifRaw.length + 6);
	preBuf.writeBytes("Exif".toBytes());
	preBuf.writeU8(0);
	preBuf.writeU8(0);
	preBuf.writeBytes(exifRaw);
	MemoryRange<u8> preJpg = JpegCodec.encode(src, 85, false, preBuf.toMemoryRange());
	var (_, preMeta) = JpegCodec.decodeWithMetadata(preJpg);
	ExifDocument? preDoc = ExifReader.parseJpeg(preJpg);
	Console.print(preMeta.exifPayload != null && preMeta.exifPayload == exifRaw && preDoc != null && (preDoc.getString(ExifTag.Make) || "") == "Leica");

	// 5. Oversized EXIF payload (> 65533 bytes) rejected cleanly by encode
	bool hugeExifRejected = false;
	try {
		JpegCodec.encode(src, 85, false, MemoryRange.allocate<u8>(65530));
	} catch (InvalidArgumentError e) {
		hugeExifRejected = true;
	}
	// Invalid JPEG passed to ExifReader.parseJpeg throws FormatError
	bool badExifJpegRejected = false;
	try {
		ExifReader.parseJpeg("not-a-jpeg".toBytes());
	} catch (FormatError e) {
		badExifJpegRejected = true;
	}
	Console.print(hugeExifRejected && badExifJpegRejected);
}
""")
        self.assertEqual(lines, ["true", "true", "true", "true", "true"])

    def test_jpeg_progressive_sof2_decode_parity_and_oracle(self):
        """Builds real multi-scan progressive SOF2 JPEGs (DC first/refine, AC spectral bands,
        AC successive approximation with EOB runs + DRI restarts) and verifies pixel parity."""
        import math

        zz = [
            0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
            12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
            35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
            58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
        ]
        # Annex K.3 DC luma + Annex K.5 AC luma (covers EOB0..EOB14, ZRL, and sizes 1..10!)
        dc_bits = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
        dc_vals = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
        # Clean canonical AC Huffman table covering all valid progressive AC symbols:
        # EOB0..EOB14 (15), ZRL 0xF0 (1), and (run<<4)|size for run 0..15, size 1..10 (160) -> 176 symbols (8-bit codes 0x00..0xAF).
        ac_vals = (
            [r << 4 for r in range(16)]
            + [(r << 4) | s for r in range(16) for s in range(1, 11)]
        )
        ac_bits = [0, 0, 0, 0, 0, 0, 0, len(ac_vals), 0, 0, 0, 0, 0, 0, 0, 0]

        def make_enc_table(bits, vals):
            tbl = {}
            code = 0
            idx = 0
            for bl in range(1, 17):
                for _ in range(bits[bl - 1]):
                    tbl[vals[idx]] = (code, bl)
                    code += 1
                    idx += 1
                code <<= 1
            return tbl

        dc_enc = make_enc_table(dc_bits, dc_vals)
        ac_enc = make_enc_table(ac_bits, ac_vals)

        class BitWriter:
            def __init__(self):
                self.buf = bytearray()
                self.acc = 0
                self.cnt = 0

            def write(self, val, nbits):
                if nbits == 0:
                    return
                self.acc = (self.acc << nbits) | (val & ((1 << nbits) - 1))
                self.cnt += nbits
                while self.cnt >= 8:
                    self.cnt -= 8
                    b = (self.acc >> self.cnt) & 0xFF
                    self.buf.append(b)
                    if b == 0xFF:
                        self.buf.append(0x00)

            def flush(self):
                if self.cnt > 0:
                    pad = 8 - self.cnt
                    self.write((1 << pad) - 1, pad)
                return bytes(self.buf)

        def cat_and_bits(v):
            if v == 0:
                return 0, 0
            mag = abs(v)
            c = mag.bit_length()
            return c, (v + (1 << c) - 1) if v < 0 else v

        # Orthonormal 8x8 FDCT matching JpegDct
        basis = [[(1.0 / math.sqrt(8.0) if u == 0 else 0.5) * math.cos(((2 * x + 1) * u) * math.pi / 16.0)
                  for x in range(8)] for u in range(8)]

        def fdct_quant(block8x8, qnat):
            tmp = [[sum(block8x8[r][x] * basis[u][x] for x in range(8)) for u in range(8)] for r in range(8)]
            freq = [sum(basis[v][y] * tmp[y][u] for y in range(8)) for v in range(8) for u in range(8)]
            return [int(round(freq[zz[k]] / qnat[zz[k]])) for k in range(64)]

        # 29x21 odd-dimension 4:2:0 color image -> tests non-interleaved scanBlocksX != mcuCols*hSamp!
        W, H = 29, 21
        q_y = [8] * 64
        q_c = [12] * 64
        rgb = [[(
            20 + (x * 200) // W,
            35 + (y * 185) // H,
            215 - ((x + y) * 150) // (W + H),
        ) for x in range(W)] for y in range(H)]

        def rgb_to_ycbcr(r, g, b):
            return (
                0.299 * r + 0.587 * g + 0.114 * b - 128.0,
                -0.168736 * r - 0.331264 * g + 0.5 * b,
                0.5 * r - 0.418688 * g - 0.081312 * b,
            )

        mcu_cols = (W + 15) // 16
        mcu_rows = (H + 15) // 16
        y_blocks = [[None] * (mcu_cols * 2) for _ in range(mcu_rows * 2)]
        cb_blocks = [[None] * mcu_cols for _ in range(mcu_rows)]
        cr_blocks = [[None] * mcu_cols for _ in range(mcu_rows)]
        for my in range(mcu_rows):
            for mx in range(mcu_cols):
                for vy in range(2):
                    for hx in range(2):
                        blk = [[rgb_to_ycbcr(*rgb[min(my * 16 + vy * 8 + dy, H - 1)][min(mx * 16 + hx * 8 + dx, W - 1)])[0]
                                for dx in range(8)] for dy in range(8)]
                        y_blocks[my * 2 + vy][mx * 2 + hx] = fdct_quant(blk, q_y)
                cb_blk = [[0.0] * 8 for _ in range(8)]
                cr_blk = [[0.0] * 8 for _ in range(8)]
                for dy in range(8):
                    for dx in range(8):
                        s_cb = s_cr = 0.0
                        for oy in range(2):
                            for ox in range(2):
                                _, cbv, crv = rgb_to_ycbcr(*rgb[min(my * 16 + dy * 2 + oy, H - 1)][min(mx * 16 + dx * 2 + ox, W - 1)])
                                s_cb += cbv
                                s_cr += crv
                        cb_blk[dy][dx] = s_cb * 0.25
                        cr_blk[dy][dx] = s_cr * 0.25
                cb_blocks[my][mx] = fdct_quant(cb_blk, q_c)
                cr_blocks[my][mx] = fdct_quant(cr_blk, q_c)

        def seg(marker, payload):
            return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload

        def encode_dc_first_interleaved(al, dri_interval=0):
            bw = BitWriter()
            preds = [0, 0, 0]
            mcu_idx = 0
            rst = 0
            for my in range(mcu_rows):
                for mx in range(mcu_cols):
                    if dri_interval > 0 and mcu_idx > 0 and mcu_idx % dri_interval == 0:
                        bw.flush()
                        bw.buf.extend([0xFF, 0xD0 + (rst & 7)])
                        rst += 1
                        preds = [0, 0, 0]
                    for vy in range(2):
                        for hx in range(2):
                            v = y_blocks[my * 2 + vy][mx * 2 + hx][0] >> al
                            diff = v - preds[0]
                            preds[0] = v
                            c, b = cat_and_bits(diff)
                            bw.write(*dc_enc[c])
                            bw.write(b, c)
                    for ci, grid in ((1, cb_blocks), (2, cr_blocks)):
                        v = grid[my][mx][0] >> al
                        diff = v - preds[ci]
                        preds[ci] = v
                        c, b = cat_and_bits(diff)
                        bw.write(*dc_enc[c])
                        bw.write(b, c)
                    mcu_idx += 1
            return bw.flush()

        def encode_dc_refine_interleaved(al, dri_interval=0):
            bw = BitWriter()
            mcu_idx = 0
            rst = 0
            for my in range(mcu_rows):
                for mx in range(mcu_cols):
                    if dri_interval > 0 and mcu_idx > 0 and mcu_idx % dri_interval == 0:
                        bw.flush()
                        bw.buf.extend([0xFF, 0xD0 + (rst & 7)])
                        rst += 1
                    for vy in range(2):
                        for hx in range(2):
                            bw.write((y_blocks[my * 2 + vy][mx * 2 + hx][0] >> al) & 1, 1)
                    bw.write((cb_blocks[my][mx][0] >> al) & 1, 1)
                    bw.write((cr_blocks[my][mx][0] >> al) & 1, 1)
                    mcu_idx += 1
            return bw.flush()

        def encode_ac_first(grid, scan_x, scan_y, ss, se, al, dri_interval=0):
            bw = BitWriter()
            eob_run = 0
            blk_idx = 0
            rst = 0

            def flush_eob():
                nonlocal eob_run
                if eob_run > 0:
                    nbits = eob_run.bit_length() - 1
                    bw.write(*ac_enc[nbits << 4])
                    bw.write(eob_run - (1 << nbits), nbits)
                    eob_run = 0

            for by in range(scan_y):
                for bx in range(scan_x):
                    if dri_interval > 0 and blk_idx > 0 and blk_idx % dri_interval == 0:
                        flush_eob()
                        bw.flush()
                        bw.buf.extend([0xFF, 0xD0 + (rst & 7)])
                        rst += 1
                    blk_idx += 1
                    blk = grid[by][bx]
                    vals = [int(blk[k] / (1 << al)) for k in range(ss, se + 1)]
                    if all(v == 0 for v in vals):
                        eob_run += 1
                        if eob_run == 32767:
                            flush_eob()
                        continue
                    flush_eob()
                    run = 0
                    for v in vals:
                        if v == 0:
                            run += 1
                        else:
                            while run >= 16:
                                bw.write(*ac_enc[0xF0])
                                run -= 16
                            c, b = cat_and_bits(v)
                            bw.write(*ac_enc[(run << 4) | c])
                            bw.write(b, c)
                            run = 0
                    if run > 0:
                        eob_run = 1
            flush_eob()
            return bw.flush()

        def encode_ac_refine(grid, scan_x, scan_y, ss, se, al, dri_interval=0):
            bw = BitWriter()
            eob_run = 0
            eob_bits = []
            blk_idx = 0
            rst = 0

            def flush_eob():
                nonlocal eob_run
                if eob_run > 0:
                    nbits = eob_run.bit_length() - 1
                    bw.write(*ac_enc[nbits << 4])
                    bw.write(eob_run - (1 << nbits), nbits)
                    for bit in eob_bits:
                        bw.write(bit, 1)
                    eob_run = 0
                    eob_bits.clear()

            for by in range(scan_y):
                for bx in range(scan_x):
                    if dri_interval > 0 and blk_idx > 0 and blk_idx % dri_interval == 0:
                        flush_eob()
                        bw.flush()
                        bw.buf.extend([0xFF, 0xD0 + (rst & 7)])
                        rst += 1
                    blk_idx += 1
                    blk = grid[by][bx]
                    # Check if block has any newly non-zero coeff at bit al
                    new_positions = [k for k in range(ss, se + 1) if (abs(blk[k]) >> (al + 1)) == 0 and ((abs(blk[k]) >> al) & 1) != 0]
                    if not new_positions:
                        eob_run += 1
                        for k in range(ss, se + 1):
                            if (abs(blk[k]) >> (al + 1)) != 0:
                                eob_bits.append((abs(blk[k]) >> al) & 1)
                        continue
                    flush_eob()
                    last_new = new_positions[-1]
                    zero_run = 0
                    pending_ref = []
                    for k in range(ss, se + 1):
                        mag = abs(blk[k])
                        prev_nz = (mag >> (al + 1)) != 0
                        cur_bit = (mag >> al) & 1
                        if prev_nz:
                            pending_ref.append(cur_bit)
                        elif cur_bit != 0:
                            bw.write(*ac_enc[(zero_run << 4) | 1])
                            bw.write(1 if blk[k] > 0 else 0, 1)
                            for b in pending_ref:
                                bw.write(b, 1)
                            pending_ref.clear()
                            zero_run = 0
                        else:
                            zero_run += 1
                            if zero_run == 16 and k < last_new:
                                bw.write(*ac_enc[0xF0])
                                for b in pending_ref:
                                    bw.write(b, 1)
                                pending_ref.clear()
                                zero_run = 0
                    if zero_run > 0 or pending_ref:
                        eob_run = 1
                        eob_bits.extend(pending_ref)
            flush_eob()
            return bw.flush()

        # Non-interleaved scan block dimensions for 29x21 4:2:0:
        # Y: ceil(29/8)=4, ceil(21/8)=3 (note mcuCols*2=4, mcuRows*2=4 -> scanY=3 != 4!)
        # Cb/Cr: ceil(15/8)=2, ceil(11/8)=2
        y_scan_x, y_scan_y = (W + 7) // 8, (H + 7) // 8
        c_scan_x, c_scan_y = ((W + 1) // 2 + 7) // 8, ((H + 1) // 2 + 7) // 8

        # Assemble real multi-scan progressive SOF2 JPEG with JFIF APP0 + 10 scans + DRI=2!
        prog = bytearray(b"\xFF\xD8")
        prog += seg(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
        prog += seg(0xDB, bytes([0]) + bytes(q_y[zz[i]] for i in range(64)))
        prog += seg(0xDB, bytes([1]) + bytes(q_c[zz[i]] for i in range(64)))
        prog += seg(0xC2, struct.pack(">BHHB", 8, H, W, 3) + bytes([1, 0x22, 0, 2, 0x11, 1, 3, 0x11, 1]))
        prog += seg(0xC4, bytes([0x00]) + bytes(dc_bits) + bytes(dc_vals))
        prog += seg(0xC4, bytes([0x10]) + bytes(ac_bits) + bytes(ac_vals))
        prog += seg(0xDD, struct.pack(">H", 2))  # DRI = 2!
        # Scan 1: Interleaved DC first (Al=1)
        prog += seg(0xDA, bytes([3, 1, 0x00, 2, 0x00, 3, 0x00, 0, 0, 0x01])) + encode_dc_first_interleaved(1, 2)
        # Scan 2: Interleaved DC refine (Ah=1, Al=0)
        prog += seg(0xDA, bytes([3, 1, 0x00, 2, 0x00, 3, 0x00, 0, 0, 0x10])) + encode_dc_refine_interleaved(0, 2)
        # Scan 3: Y AC 1..5 first (Al=2)
        prog += seg(0xDA, bytes([1, 1, 0x00, 1, 5, 0x02])) + encode_ac_first(y_blocks, y_scan_x, y_scan_y, 1, 5, 2, 2)
        # Scan 4: Y AC 6..63 first (Al=2)
        prog += seg(0xDA, bytes([1, 1, 0x00, 6, 63, 0x02])) + encode_ac_first(y_blocks, y_scan_x, y_scan_y, 6, 63, 2, 2)
        # Scan 5: Y AC 1..63 refine (Ah=2, Al=1)
        prog += seg(0xDA, bytes([1, 1, 0x00, 1, 63, 0x21])) + encode_ac_refine(y_blocks, y_scan_x, y_scan_y, 1, 63, 1, 2)
        # Scan 6: Y AC 1..63 refine (Ah=1, Al=0)
        prog += seg(0xDA, bytes([1, 1, 0x00, 1, 63, 0x10])) + encode_ac_refine(y_blocks, y_scan_x, y_scan_y, 1, 63, 0, 2)
        # Scans 7-10: Cb and Cr AC first (Al=1) + refine (Ah=1, Al=0)
        prog += seg(0xDA, bytes([1, 2, 0x00, 1, 63, 0x01])) + encode_ac_first(cb_blocks, c_scan_x, c_scan_y, 1, 63, 1, 2)
        prog += seg(0xDA, bytes([1, 2, 0x00, 1, 63, 0x10])) + encode_ac_refine(cb_blocks, c_scan_x, c_scan_y, 1, 63, 0, 2)
        prog += seg(0xDA, bytes([1, 3, 0x00, 1, 63, 0x01])) + encode_ac_first(cr_blocks, c_scan_x, c_scan_y, 1, 63, 1, 2)
        prog += seg(0xDA, bytes([1, 3, 0x00, 1, 63, 0x10])) + encode_ac_refine(cr_blocks, c_scan_x, c_scan_y, 1, 63, 0, 2)
        prog += b"\xFF\xD9"

        with tempfile.TemporaryDirectory(prefix="btrc-jpeg-prog-") as td:
            prog_path = str((Path(td) / "prog_420.jpg").resolve())
            Path(prog_path).write_bytes(prog)
            if os.path.isfile("/usr/bin/sips") and not (os.environ.get("NIX_BUILD_TOP") and not os.environ.get("IN_NIX_SHELL")):
                sp = subprocess.run(
                    ["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", "-g", "format", prog_path],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(sp.returncode, 0, sp.stderr)
                self.assertIn(f"pixelWidth: {W}", sp.stdout)
                self.assertIn(f"pixelHeight: {H}", sp.stdout)
            lines = self._run(f"""
import Library.Image.{{Color, Image, JpegCodec, PixelFormat}};
import Library.System.File;

void main() {{
	MemoryRange<u8> progBytes = File.readBytes("{prog_path}");
	Image dec = JpegCodec.decode(progBytes);
	i64 w = {W};
	i64 h = {H};
	f64 mse = 0.0;
	i64 maxDiff = 0;
	for (i64 y = 0; y < h; y += 1) {{
		for (i64 x = 0; x < w; x += 1) {{
			i64 er = 20 + (x * 200) / w;
			i64 eg = 35 + (y * 185) / h;
			i64 eb = 215 - ((x + y) * 150) / (w + h);
			Color atR = dec.colorAt(x, y); u8 r = atR.r; u8 g = atR.g; u8 b = atR.b; u8 a = atR.a;
			i64 dr = Math.abs(i64(r) - er);
			i64 dg = Math.abs(i64(g) - eg);
			i64 db = Math.abs(i64(b) - eb);
			if (dr > maxDiff) {{ maxDiff = dr; }}
			if (dg > maxDiff) {{ maxDiff = dg; }}
			if (db > maxDiff) {{ maxDiff = db; }}
			if (a != 255) {{ maxDiff = 999; }}
			mse += f64(dr * dr + dg * dg + db * db);
		}}
	}}
	mse = mse / f64(w * h * 3);
	f64 psnr = mse <= 1e-12 ? 100.0 : (10.0 * Math.log(255.0 * 255.0 / mse) / Math.log(10.0));
	Console.print(dec.width == w && dec.height == h && dec.format == PixelFormat.RGBA8 && psnr >= 36.0 && maxDiff <= 12);
}}
""", extra_deps=("Library.System",))
            self.assertEqual(lines, ["true"])

    def test_jpeg_progressive_strictness_regressions(self):
        """Regression tests for DC refine |= idempotency, AC refine ZRL overflow, and finishScan 0xFF 0x00 skipping."""
        def seg(marker: int, payload: bytes) -> bytes:
            return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload

        hdr = (
            b"\xFF\xD8"
            + seg(0xDB, bytes([0]) + bytes([16] * 64))
            + seg(0xC2, struct.pack(">BHHB", 8, 8, 8, 1) + bytes([1, 0x11, 0]))
            + seg(0xC4, bytes([0x00, 1, 1] + [0] * 14 + [0x00, 0x01]))
            + seg(0xC4, bytes([0x10, 1, 1] + [0] * 14 + [0x00, 0xF0]))
        )
        sos_dc_first = seg(0xDA, bytes([1, 1, 0x00, 0, 0, 0x01]))  # Al=1
        sos_dc_ref = seg(0xDA, bytes([1, 1, 0x00, 0, 0, 0x10]))    # Ah=1, Al=0
        sos_ac_eob = seg(0xDA, bytes([1, 1, 0x00, 1, 63, 0x00]))
        # 1. Repeated DC refine idempotency: DC=1<<1=2, refine |= 1 -> 3, duplicate refine |= 1 -> still 3 (pixel 134, not 136)
        dc_idem = hdr + sos_dc_first + b"\xBF" + sos_dc_ref + b"\x80" + sos_dc_ref + b"\x80" + sos_ac_eob + b"\x00\xFF\xD9"
        # 2. Corrupt AC refinement ZRL (0xF0) overflowing band Ss=1..Se=5 -> the image must have a problem
        sos_dc0 = seg(0xDA, bytes([1, 1, 0x00, 0, 0, 0x00]))
        sos_ac_ref5 = seg(0xDA, bytes([1, 1, 0x00, 1, 5, 0x10]))
        bad_zrl = hdr + sos_dc0 + b"\x00" + sos_ac_ref5 + b"\x80\xFF\xD9"
        # 3. finishScan() skipping trailing stuffed 0xFF 0x00 after DC refine scan before next SOS -> pixel 134
        stuffed_ok = hdr + sos_dc_first + b"\xBF" + sos_dc_ref + b"\x80\xFF\x00" + sos_ac_eob + b"\x00\xFF\xD9"
        # 4. finishScan() rejecting invalid 0xFF 0xFF 0x00 after DC refine scan -> the image has a problem
        stuffed_bad = hdr + sos_dc_first + b"\xBF" + sos_dc_ref + b"\x80\xFF\xFF\x00" + sos_ac_eob + b"\x00\xFF\xD9"

        def lit(b: bytes) -> str:
            return ", ".join(str(x) for x in b)

        lines = self._run(f"""
import Library.Image.{{Color, Image, JpegCodec}};

MemoryRange<u8> toRange(Vector<u8> v) {{
	MemoryRange<u8> r = MemoryRange.allocate<u8>(v.length);
	for (i64 i = 0; i < v.length; i += 1) {{
		r[i] = v[i];
	}}
	return r;
}}

void main() {{
	Image imgIdem = JpegCodec.decode(toRange([{lit(dc_idem)}]));
	Color atR1 = imgIdem.colorAt(0, 0); u8 r1 = atR1.r; u8 g1 = atR1.g; u8 b1 = atR1.b; u8 a1 = atR1.a;
	Console.print(r1 == 134 && g1 == 134 && b1 == 134 && a1 == 255);

	Image zrl = JpegCodec.decode(toRange([{lit(bad_zrl)}]));
	Console.print(zrl.problem != null && zrl.completeRows == 0);

	Image imgStuff = JpegCodec.decode(toRange([{lit(stuffed_ok)}]));
	Color atR2 = imgStuff.colorAt(0, 0); u8 r2 = atR2.r; u8 g2 = atR2.g; u8 b2 = atR2.b; u8 a2 = atR2.a;
	Console.print(r2 == 134 && g2 == 134 && b2 == 134 && a2 == 255);

	Image badStuff = JpegCodec.decode(toRange([{lit(stuffed_bad)}]));
	Console.print(badStuff.problem != null && badStuff.completeRows == 0);
}}
""")
        self.assertEqual(lines, ["true", "true", "true", "true"])

    def test_lossless_samples_with_every_predictor(self):
        """Encoded here from the rules of ISO/IEC 10918-1 annex H: 2 to 16 bits, 1 to 4 components, restarts, two scans."""
        def seg(marker: int, body: bytes) -> bytes:
            return struct.pack(">BBH", 0xFF, marker, len(body) + 2) + body

        def lossless(samples, w, h, comps, bits, predictor, shift=0, restart=0, scans=None):
            out = b"\xFF\xD8" + seg(0xC3, struct.pack(">BHHB", bits, h, w, comps) + b"".join(bytes([c, 0x11, 0]) for c in range(comps)))
            # 17 codes of 5 bits, one for each size of a difference.
            out += seg(0xC4, bytes([0, 0, 0, 0, 0, 17] + [0] * 11) + bytes(range(17))) + (seg(0xDD, struct.pack(">H", restart * w)) if restart else b"")
            at = [v >> shift for v in samples]
            for scan in scans or [list(range(comps))]:
                out += seg(0xDA, bytes([len(scan)]) + b"".join(bytes([c, 0]) for c in scan) + bytes([predictor, 0, shift]))
                step = restart or h
                for first in range(0, h, step):
                    text = ""
                    for y in range(first, min(first + step, h)):
                        for i in ((y * w + x) * comps + c for x in range(w) for c in scan):
                            left, up = i % (w * comps) >= comps, y > first
                            a, b, d = at[i - comps] if left else 0, at[i - w * comps] if up else 0, at[i - (w + 1) * comps] if left and up else 0
                            guess = [a, b, d, a + b - d, a + ((b - d) >> 1), b + ((a - d) >> 1), (a + b) >> 1][predictor - 1]
                            guess = guess if left and up else a if left else b if up else 1 << (bits - shift - 1)
                            diff = (at[i] - guess + 32767) % 65536 - 32767
                            size = abs(diff).bit_length()
                            text += format(size, "05b") + (format(diff if diff > 0 else diff + (1 << size) - 1, f"0{size}b") if 0 < size < 16 else "")
                    data = int(text + "1" * (-len(text) % 8), 2).to_bytes(-(-len(text) // 8), "big").replace(b"\xFF", b"\xFF\0")
                    out += (bytes([0xFF, 0xD0 + (first // step - 1) % 8]) if first else b"") + data
            return out + b"\xFF\xD9"

        random = Random(5)
        cases = [(19, 23, 1, 16, p, 0, 0, None) for p in range(1, 8)] + [(8, 9, 2, 14, 1, 0, 1, None), (7, 5, 4, 12, 6, 2, 0, None),
                 (5, 6, 3, 2, 4, 0, 2, [[0, 2], [1]]), (3, 40, 1, 16, 7, 0, 3, None)]
        for n, (w, h, comps, bits, predictor, shift, restart, scans) in enumerate(cases):
            samples = [random.choice([0, (1 << bits) - 1, random.randrange(1 << bits)]) >> shift << shift for _ in range(w * h * comps)]
            Path(self._tmp.name, f"{n}.jpg").write_bytes(lossless(samples, w, h, comps, bits, predictor, shift, restart, scans))
            Path(self._tmp.name, f"{n}.raw").write_bytes(struct.pack(f"<{len(samples)}H", *samples))
        lines = self._run("""
import Library.Image.JpegCodec;
import Library.System.File;

void main() {
	for (i64 n = 0; n < COUNT; n += 1) {
		var plane = JpegCodec.decodeLossless(File.readBytes(f"DIR/{n}.jpg"));
		Console.print(f"{plane.width} {plane.height} {plane.components} {plane.precision} {plane.samples.asBytes() == File.readBytes(f"DIR/{n}.raw")}");
	}
	try { JpegCodec.decode(File.readBytes("DIR/0.jpg")); } catch (FormatError e) { Console.print(e.message()); }
}
""".replace("COUNT", str(len(cases))).replace("DIR", self._tmp.name), ("Library.System",))
        self.assertEqual(lines, [f"{w} {h} {comps} {bits} true" for w, h, comps, bits, *_ in cases] + [
            "JPEG: this is a lossless JPEG: read its samples with JpegCodec.decodeLossless"])


if __name__ == "__main__":
    unittest.main()
