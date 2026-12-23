"""Comprehensive tests for `Library.Media.JpegCodec` (Baseline DCT SOF0 encoder & decoder)
and `ImageBuffer.rgba8BytesOrConvert()`.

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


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
        deps = ("Library.Core", "Library.Media", *extra_deps)
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=60)
        return proc.stdout.splitlines()

    def test_image_rgba8_bytes_or_convert(self):
        lines = self._run("""
import Library.Media.{ColorTables, Image, PixelTables};

void main() {
	// 1. Zero-copy when already RGBA8 (mutation through returned range reflects in img.bytes)
	ImageBuffer rgba = ImageBuffer.allocateRGBA8(4, 2);
	rgba.setPixelRGBA8(1, 0, 10, 20, 30, 40);
	MemoryRange<u8> direct = rgba.rgba8BytesOrConvert();
	direct[0] = 99;
	Console.print(rgba.bytes[0] == 99 && direct[4] == 10 && direct[5] == 20 && direct[6] == 30 && direct[7] == 40);

	// 2. Converts RGB8 -> RGBA8 with alpha = 255
	ImageBuffer rgb = ImageBuffer.allocate(2, 1, PixelFormat.RGB8);
	rgb.setPixelRGBA8(0, 0, 120, 140, 160, 255);
	rgb.setPixelRGBA8(1, 0, 10, 20, 30, 255);
	MemoryRange<u8> fromRgb = rgb.rgba8BytesOrConvert();
	Console.print(fromRgb.length == 8 && fromRgb[0] == 120 && fromRgb[1] == 140 && fromRgb[2] == 160 && fromRgb[3] == 255 && fromRgb[4] == 10);

	// 3. Converts Gray8 -> RGBA8
	ImageBuffer gray = ImageBuffer.allocate(2, 1, PixelFormat.Gray8);
	gray.setPixelRGBA8(0, 0, 77, 77, 77, 255);
	gray.setPixelRGBA8(1, 0, 211, 211, 211, 255);
	MemoryRange<u8> fromGray = gray.rgba8BytesOrConvert();
	Console.print(fromGray.length == 8 && fromGray[0] == 77 && fromGray[1] == 77 && fromGray[2] == 77 && fromGray[3] == 255 && fromGray[4] == 211);

	// 4. Converts BGRA8 -> RGBA8
	ImageBuffer bgra = ImageBuffer.allocate(1, 1, PixelFormat.BGRA8);
	bgra.setPixelRGBA8(0, 0, 200, 100, 50, 220);
	MemoryRange<u8> fromBgra = bgra.rgba8BytesOrConvert();
	Console.print(fromBgra.length == 4 && fromBgra[0] == 200 && fromBgra[1] == 100 && fromBgra[2] == 50 && fromBgra[3] == 220);
}
""")
        self.assertEqual(lines, ["true", "true", "true", "true"])

    def test_jpeg_roundtrip_444_420_grayscale_quality_psnr_and_odd_dims(self):
        lines = self._run("""
import Library.Media.{ColorTables, Image, ImageHeaders, JpegCodec, PixelTables};

f64 computePsnr(ImageBuffer a, ImageBuffer b) {
	i64 n = a.width * a.height;
	f64 mse = 0.0;
	for (i64 y = 0; y < a.height; y += 1) {
		for (i64 x = 0; x < a.width; x += 1) {
			var (r1, g1, b1, _) = a.getPixelRGBA8(x, y);
			var (r2, g2, b2, _) = b.getPixelRGBA8(x, y);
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
	ImageBuffer src = ImageBuffer.allocateRGBA8(w, h);
	for (i64 y = 0; y < h; y += 1) {
		for (i64 x = 0; x < w; x += 1) {
			u8 r = u8(20 + (x * 200) / w);
			u8 g = u8(30 + (y * 190) / h);
			u8 b = u8(220 - ((x + y) * 160) / (w + h));
			src.setPixelRGBA8(x, y, r, g, b, 255);
		}
	}

	// 1. 4:4:4 quality sensitivity: high quality (95) has larger byte size and higher PSNR than low quality (25)
	MemoryRange<u8> jpgHi = JpegCodec.encode(src, 95, false);
	MemoryRange<u8> jpgLo = JpegCodec.encode(src, 25, false);
	JpegJfifApp0Header app0 = JpegJfifApp0Header.decode(jpgHi, 2);
	bool markersOk = jpgHi.length > 20
		&& jpgHi[0] == 0xFF && jpgHi[1] == 0xD8
		&& app0.versionMajor == 1 && app0.versionMinor == 1 && app0.segmentLength == 16
		&& jpgHi[jpgHi.length - 2] == 0xFF && jpgHi[jpgHi.length - 1] == 0xD9;
	ImageBuffer decHi = JpegCodec.decode(jpgHi);
	ImageBuffer decLo = JpegCodec.decode(jpgLo);
	f64 psnrHi = computePsnr(src, decHi);
	f64 psnrLo = computePsnr(src, decLo);
	Console.print(markersOk && decHi.width == w && decHi.height == h && decHi.format == PixelFormat.RGBA8);
	Console.print(jpgHi.length > jpgLo.length && psnrHi > psnrLo && psnrHi >= 38.0 && psnrLo >= 28.0);

	// 2. 4:2:0 subsampling encode + decode round-trip on odd dimensions (37x29)
	MemoryRange<u8> jpg420 = JpegCodec.encode(src, 90, true);
	ImageBuffer dec420 = JpegCodec.decode(jpg420);
	f64 psnr420 = computePsnr(src, dec420);
	Console.print(dec420.width == w && dec420.height == h && psnr420 >= 36.0 && jpg420.length < jpgHi.length);

	// 3. 1-component grayscale (Gray8) encode + decode round-trip
	ImageBuffer gray = ImageBuffer.allocate(33, 25, PixelFormat.Gray8);
	for (i64 y = 0; y < 25; y += 1) {
		for (i64 x = 0; x < 33; x += 1) {
			u8 v = u8(16 + (x * 110) / 33 + (y * 110) / 25);
			gray.setPixelRGBA8(x, y, v, v, v, 255);
		}
	}
	MemoryRange<u8> grayJpg = JpegCodec.encode(gray, 92);
	ImageBuffer grayDec = JpegCodec.decode(grayJpg);
	var (gr, gg, gb, ga) = grayDec.getPixelRGBA8(16, 12);
	f64 grayPsnr = computePsnr(gray.toRGBA8(), grayDec);
	Console.print(grayDec.width == 33 && grayDec.height == 25 && gr == gg && gg == gb && ga == 255 && grayPsnr >= 38.0);

	// 4. High-frequency checkerboard (triggers 0xFF byte stuffing and AC ZRL/nonzero runs)
	ImageBuffer hiFreq = ImageBuffer.allocateRGBA8(32, 32);
	for (i64 y = 0; y < 32; y += 1) {
		for (i64 x = 0; x < 32; x += 1) {
			bool hi = ((x / 2) + (y / 2)) % 2 == 0;
			hiFreq.setPixelRGBA8(x, y, hi ? 245 : 10, hi ? 15 : 240, hi ? 230 : 25, 255);
		}
	}
	MemoryRange<u8> hfJpg = JpegCodec.encode(hiFreq, 95);
	ImageBuffer hfDec = JpegCodec.decode(hfJpg);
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
import Library.Media.{{ColorTables, Image, JpegCodec, PixelTables}};
import Library.System.File;

void main() {{
	Vector<u8> rawVec = [{arr_lit}];
	MemoryRange<u8> raw = MemoryRange.allocate<u8>(rawVec.length);
	for (i64 i = 0; i < rawVec.length; i += 1) {{
		raw[i] = rawVec[i];
	}}
	ImageBuffer img = JpegCodec.decode(raw);
	var (r, g, b, a) = img.getPixelRGBA8(15, 7);
	Console.print(img.width == 16 && img.height == 8 && r == 128 && g == 128 && b == 128 && a == 255);

	// Emit a 4:2:0 JPEG to disk for macOS sips oracle verification
	ImageBuffer out = ImageBuffer.allocateRGBA8(24, 16);
	for (i64 y = 0; y < 16; y += 1) {{
		for (i64 x = 0; x < 24; x += 1) {{
			out.setPixelRGBA8(x, y, u8(x * 10), u8(y * 15), 140, 255);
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
import Library.Media.{ColorTables, Image, ImageHeaders, JpegCodec, PixelTables};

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
	// 4. Progressive SOF2 rejected
	Console.print(rejectsFormat([0xFF, 0xD8, 0xFF, 0xC2, 0x00, 0x0B, 8, 0, 8, 0, 8, 1, 1, 0x11, 0]));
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
	ImageBuffer img = ImageBuffer.allocateRGBA8(16, 16);
	img.setPixelRGBA8(3, 3, 200, 100, 50, 255);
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
	// 12. JpegJfifApp0Header.decode enforces check = "0" on identifierNull (and PngIhdr enforces check = "0")
	MemoryRange<u8> corruptApp0 = JpegJfifApp0Header(0xFFE0, 16, 0x4A464946, 1, 1, 1, 0, 1, 1, 0, 0).encode();
	bool badApp0Null = false;
	try {
		JpegJfifApp0Header.decode(corruptApp0, 0);
	} catch (FormatError e) {
		badApp0Null = true;
	}
	MemoryRange<u8> corruptIhdr = PngIhdr(4, 4, 8, 6, 1, 0, 0).encode();
	bool badIhdrComp = false;
	try {
		PngIhdr.decode(corruptIhdr, 0);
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
        self.assertEqual(lines, ["true"] * 17)


if __name__ == "__main__":
    unittest.main()
