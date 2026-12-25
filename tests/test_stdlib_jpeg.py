"""Comprehensive tests for `Library.Image.JPEGCodec` (Baseline DCT SOF0 encoder & decoder)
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
	MemoryRange<u8> fromRGB = rgb.rgba8BytesOrConvert();
	Console.print(fromRGB.length == 8 && fromRGB[0] == 120 && fromRGB[1] == 140 && fromRGB[2] == 160 && fromRGB[3] == 255 && fromRGB[4] == 10);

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
import Library.Image.{Color, ColorSpace, Image, ImageHeaders, JPEGCodec, PixelFormat};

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
	MemoryRange<u8> jpgHi = JPEGCodec.encode(src, 95, false);
	MemoryRange<u8> jpgLo = JPEGCodec.encode(src, 25, false);
	JFIFHeader app0 = jpgHi.read<JFIFHeader>(4);
	bool markersOk = jpgHi.length > 20
		&& jpgHi[0] == 0xFF && jpgHi[1] == 0xD8 && jpgHi[2] == 0xFF && jpgHi[3] == 0xE0 && app0.isValid
		&& app0.versionMajor == 1 && app0.versionMinor == 1 && app0.segmentLength == 16
		&& jpgHi[jpgHi.length - 2] == 0xFF && jpgHi[jpgHi.length - 1] == 0xD9;
	Image decHi = JPEGCodec.decode(jpgHi);
	Image decLo = JPEGCodec.decode(jpgLo);
	f64 psnrHi = computePsnr(src, decHi);
	f64 psnrLo = computePsnr(src, decLo);
	Console.print(markersOk && decHi.width == w && decHi.height == h && decHi.format == PixelFormat.RGBA8);
	Console.print(jpgHi.length > jpgLo.length && psnrHi > psnrLo && psnrHi >= 38.0 && psnrLo >= 28.0);

	// 2. 4:2:0 subsampling encode + decode round-trip on odd dimensions (37x29)
	MemoryRange<u8> jpg420 = JPEGCodec.encode(src, 90, true);
	Image dec420 = JPEGCodec.decode(jpg420);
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
	MemoryRange<u8> grayJpg = JPEGCodec.encode(gray, 92);
	Image grayDec = JPEGCodec.decode(grayJpg);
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
	MemoryRange<u8> hfJpg = JPEGCodec.encode(hiFreq, 95);
	Image hfDec = JPEGCodec.decode(hfJpg);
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
import Library.Image.{{Color, ColorSpace, Image, JPEGCodec, PixelFormat}};
import Library.System.File;

void main() {{
	Vector<u8> rawVec = [{arr_lit}];
	MemoryRange<u8> raw = MemoryRange.allocate<u8>(rawVec.length);
	for (i64 i = 0; i < rawVec.length; i += 1) {{
		raw[i] = rawVec[i];
	}}
	Image img = JPEGCodec.decode(raw);
	Color atR = img.colorAt(15, 7); u8 r = atR.r; u8 g = atR.g; u8 b = atR.b; u8 a = atR.a;
	Console.print(img.width == 16 && img.height == 8 && r == 128 && g == 128 && b == 128 && a == 255);

	// Emit a 4:2:0 JPEG to disk for macOS sips oracle verification
	Image out = Image.allocate(24, 16);
	for (i64 y = 0; y < 16; y += 1) {{
		for (i64 x = 0; x < 24; x += 1) {{
			out.setColorAt(x, y, Color(u8(x * 10), u8(y * 15), 140));
		}}
	}}
	File.writeBytes("{out_jpg}", JPEGCodec.encode(out, 90, true));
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
import Library.Image.{Color, ColorSpace, Image, ImageHeaders, JPEGCodec, PixelFormat, PNGCodec};

bool rejectsFormat(Vector<u8> v) {
	MemoryRange<u8> buf = MemoryRange.allocate<u8>(v.length);
	for (i64 i = 0; i < v.length; i += 1) {
		buf[i] = v[i];
	}
	try {
		JPEGCodec.decode(buf);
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
	Vector<u8> badDQT = [0xFF, 0xD8, 0xFF, 0xDB, 0x00, 0x43, 0x00];
	for (i64 i = 0; i < 64; i += 1) {
		badDQT.push(i == 0 ? u8(0) : u8(16));
	}
	Console.print(rejectsFormat(badDQT));
	// 7. Oversubscribed DHT tree (3 codes of length 1) rejected
	Vector<u8> badDHT = [0xFF, 0xD8, 0xFF, 0xC4, 0x00, 0x16, 0x00, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2];
	Console.print(rejectsFormat(badDHT));
	// 8. Truncated valid JPEG entropy stream rejected
	Image img = Image.allocate(16, 16);
	img.setColorAt(3, 3, Color(200, 100, 50));
	MemoryRange<u8> valid = JPEGCodec.encode(img, 85);
	bool truncRejected = false;
	try {
		JPEGCodec.decode(valid.subrange(0, valid.length - 6));
	} catch (FormatError e) {
		truncRejected = true;
	}
	Console.print(truncRejected);
	// 9. OOM maxBytes budget rejects before allocation
	bool oomRejected = false;
	try {
		JPEGCodec.decode(valid, 64);
	} catch (OutOfMemory e) {
		oomRejected = true;
	}
	Console.print(oomRejected);
	// 10. Invalid encoder quality rejected
	bool badQ = false;
	try {
		JPEGCodec.encode(img, 0);
	} catch (InvalidArgumentError e) {
		badQ = true;
	}
	bool badQHi = false;
	try {
		JPEGCodec.encode(img, 101);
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
	corruptApp0.write(0, JFIFHeader(identifierNull = 1));
	bool badApp0Null = !corruptApp0.read<JFIFHeader>().isValid;
	MemoryRange<u8> corruptIHDR = PNGCodec.encode(Image.allocate(4, 4));
	corruptIHDR[26] = 1;
	Bytes.writeU32BE(corruptIHDR, 29, CRC32.compute(corruptIHDR.subrange(12, 17)));
	bool badIHDRComp = false;
	try {
		PNGCodec.decode(corruptIHDR);
	} catch (FormatError e) {
		badIHDRComp = true;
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
	Console.print(badApp0Null && badIHDRComp && rejectsFormat(badScanFf));
}
""")
        self.assertEqual(lines, ["true"] * 18)

    def test_jpeg_exif_icc_passthrough_and_exif_parse_jpeg(self):
        """Tests APP1 EXIF + multi-chunk APP2 ICC passthrough in JPEGCodec and ExifReader.parseJPEG."""
        lines = self._run("""
import Library.Core.Bytes.ByteWriter;
import Library.Image.{Color, Exif, ExifTables, Image, JPEGCodec};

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

	// 1. Round-trip encode + decodeWithMetadata + ExifReader.parseJPEG
	MemoryRange<u8> jpg = JPEGCodec.encode(src, 90, false, exifRaw, iccRaw);
	var (decImg, meta) = JPEGCodec.decodeWithMetadata(jpg);
	MemoryRange<u8>? gotExif = meta.exifPayload;
	MemoryRange<u8>? gotICC = meta.iccProfile;
	bool roundtripOk = decImg.width == 24 && decImg.height == 16
		&& gotExif != null && gotExif == exifRaw
		&& gotICC != null && gotICC == iccRaw;
	Console.print(roundtripOk);

	// 2. ExifReader.parseJPEG extracts Make/Model/Orientation/ISO/ExposureTime cleanly
	ExifDocument? doc = ExifReader.parseJPEG(jpg);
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

	// 3. JPEG without EXIF/ICC returns null metadata and ExifReader.parseJPEG returns null
	MemoryRange<u8> plainJpg = JPEGCodec.encode(src, 85);
	var (_, plainMeta) = JPEGCodec.decodeWithMetadata(plainJpg);
	Console.print(plainMeta.exifPayload == null && plainMeta.iccProfile == null && ExifReader.parseJPEG(plainJpg) == null);

	// 4. Pre-prefixed "Exif\\0\\0" payload passed to encode does not double-prefix
	ByteWriter preBuf = ByteWriter(exifRaw.length + 6);
	preBuf.writeBytes("Exif".toBytes());
	preBuf.writeU8(0);
	preBuf.writeU8(0);
	preBuf.writeBytes(exifRaw);
	MemoryRange<u8> preJpg = JPEGCodec.encode(src, 85, false, preBuf.toMemoryRange());
	var (_, preMeta) = JPEGCodec.decodeWithMetadata(preJpg);
	ExifDocument? preDoc = ExifReader.parseJPEG(preJpg);
	Console.print(preMeta.exifPayload != null && preMeta.exifPayload == exifRaw && preDoc != null && (preDoc.getString(ExifTag.Make) || "") == "Leica");

	// 5. Oversized EXIF payload (> 65533 bytes) rejected cleanly by encode
	bool hugeExifRejected = false;
	try {
		JPEGCodec.encode(src, 85, false, MemoryRange.allocate<u8>(65530));
	} catch (InvalidArgumentError e) {
		hugeExifRejected = true;
	}
	// Invalid JPEG passed to ExifReader.parseJPEG throws FormatError
	bool badExifJPEGRejected = false;
	try {
		ExifReader.parseJPEG("not-a-jpeg".toBytes());
	} catch (FormatError e) {
		badExifJPEGRejected = true;
	}
	Console.print(hugeExifRejected && badExifJPEGRejected);
}
""")
        self.assertEqual(lines, ["true", "true", "true", "true", "true"])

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
import Library.Image.{{Color, Image, JPEGCodec}};

MemoryRange<u8> toRange(Vector<u8> v) {{
	MemoryRange<u8> r = MemoryRange.allocate<u8>(v.length);
	for (i64 i = 0; i < v.length; i += 1) {{
		r[i] = v[i];
	}}
	return r;
}}

void main() {{
	Image imgIdem = JPEGCodec.decode(toRange([{lit(dc_idem)}]));
	Color atR1 = imgIdem.colorAt(0, 0); u8 r1 = atR1.r; u8 g1 = atR1.g; u8 b1 = atR1.b; u8 a1 = atR1.a;
	Console.print(r1 == 134 && g1 == 134 && b1 == 134 && a1 == 255);

	Image zrl = JPEGCodec.decode(toRange([{lit(bad_zrl)}]));
	Console.print(zrl.problem != null && zrl.completeRows == 0);

	Image imgStuff = JPEGCodec.decode(toRange([{lit(stuffed_ok)}]));
	Color atR2 = imgStuff.colorAt(0, 0); u8 r2 = atR2.r; u8 g2 = atR2.g; u8 b2 = atR2.b; u8 a2 = atR2.a;
	Console.print(r2 == 134 && g2 == 134 && b2 == 134 && a2 == 255);

	Image badStuff = JPEGCodec.decode(toRange([{lit(stuffed_bad)}]));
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
import Library.Image.JPEGCodec;
import Library.System.File;

void main() {
	for (i64 n = 0; n < COUNT; n += 1) {
		var plane = JPEGCodec.decodeLossless(File.readBytes(f"DIR/{n}.jpg"));
		Console.print(f"{plane.width} {plane.height} {plane.components} {plane.precision} {plane.samples.asBytes() == File.readBytes(f"DIR/{n}.raw")}");
	}
	try { JPEGCodec.decode(File.readBytes("DIR/0.jpg")); } catch (FormatError e) { Console.print(e.message()); }
}
""".replace("COUNT", str(len(cases))).replace("DIR", self._tmp.name), ("Library.System",))
        self.assertEqual(lines, [f"{w} {h} {comps} {bits} true" for w, h, comps, bits, *_ in cases] + [
            "JPEG: this is a lossless JPEG: read its samples with JPEGCodec.decodeLossless"])


if __name__ == "__main__":
    unittest.main()
