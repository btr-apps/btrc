"""Tests for `Library.Image`.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests.test_stdlib_media_ml
"""

from __future__ import annotations

import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_build import run_program  # noqa: E402
from manifests import manifest


class _SharedStoreTestCase(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable, seconds=60)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.stdout.splitlines()


class TestStdlibMedia(_SharedStoreTestCase):
    def test_png_codec_all_filters_formats_python_interop_and_security(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Core.Bytes.{Bits, Bytes, ByteWriter, CRC32, Hex};
import Library.Core.Compression.Zlib;
import Library.Image.{Color, ColorSpace, Image, ImageHeaders, PixelFormat, PNGCodec};

const u32 CHUNK_IHDR = 0x49484452;
const u32 CHUNK_PLTE = 0x504C5445;
const u32 CHUNK_IDAT = 0x49444154;
const u32 CHUNK_IEND = 0x49454E44;
const u32 CHUNK_SRGB = 0x73524742;

void appendChunk(ByteWriter out, u32 ctype, MemoryRange<u8> payload) {
	out.write(PNGChunkHeader(u32(payload.length), ctype));
	out.writeBytes(payload);
	CRC32 c = CRC32(false);
	ByteWriter tb = ByteWriter(4);
	tb.writeU32BE(ctype);
	c.update(tb.toMemoryRange());
	c.update(payload);
	out.writeU32BE(c.finish());
}

void main() {
	Image rgba = Image.allocate(11, 9, PixelFormat.RGBA8, ColorSpace.SRGB);
	for (i64 y = 0; y < 9; y += 1) {
		for (i64 x = 0; x < 11; x += 1) {
			rgba.setColorAt(x, y, Color(u8((x * 23 + y * 17) & 0xFF), u8((x * 7 + y * 41 + 33) & 0xFF), u8(((x ^ y) * 29 + 11) & 0xFF), u8(200 + ((x + y) % 56))));
		}
	}
	Vector<PNGFilterMode> filters = [PNGFilterMode.None, PNGFilterMode.Sub, PNGFilterMode.Up, PNGFilterMode.Average, PNGFilterMode.Paeth, PNGFilterMode.Adaptive];
	bool allFiltersOk = true;
	MemoryRange<u8> adaptivePNG = MemoryRange.allocate<u8>(0);
	for fm in filters {
		MemoryRange<u8> enc = PNGCodec.encode(rgba, fm);
		if (fm == PNGFilterMode.Adaptive) { adaptivePNG = enc; }
		Image dec = PNGCodec.decode(enc);
		if (dec.width != 11 || dec.height != 9 || dec.format != PixelFormat.RGBA8 || dec.bytes != rgba.bytes) {
			allFiltersOk = false;
		}
	}
	Console.print(allFiltersOk);

	Image rgb = Image.allocate(7, 5, PixelFormat.RGB8, ColorSpace.SRGB);
	Image gray = Image.allocate(7, 5, PixelFormat.Gray8, ColorSpace.SRGB);
	for (i64 y = 0; y < 5; y += 1) {
		for (i64 x = 0; x < 7; x += 1) {
			rgb.setColorAt(x, y, Color(u8(x * 30), u8(y * 50), u8((x + y) * 20)));
			gray.setColorAt(x, y, Color(u8((x * 19 + y * 37) & 0xFF), 0, 0));
		}
	}
	Image rgbDec = PNGCodec.decode(PNGCodec.encode(rgb, PNGFilterMode.Paeth));
	Image grayDec = PNGCodec.decode(PNGCodec.encode(gray, PNGFilterMode.Average));
	Console.print(rgbDec.format == PixelFormat.RGB8 && rgbDec.bytes == rgb.bytes && grayDec.format == PixelFormat.Gray8 && grayDec.bytes == gray.bytes);

	// Security checks: bad CRC, truncation, bad Adler-32, zip-bomb
	MemoryRange<u8> badCrc = MemoryRange.allocate<u8>(adaptivePNG.length);
	badCrc.copyFrom(adaptivePNG);
	badCrc[16] = badCrc[16] ^ 0xFF;
	bool caughtCrc = false;
	try { PNGCodec.decode(badCrc); } catch (FormatError e) { caughtCrc = true; }
	Image truncated = PNGCodec.decode(adaptivePNG.subrange(0, adaptivePNG.length - 10));
	bool toldTrunc = truncated.problem != null && truncated.completeRows == truncated.height;
	MemoryRange<u8> bigPNG = PNGCodec.encode(Image.allocate(64, 64), PNGFilterMode.None);
	bool caughtBomb = false;
	try { PNGCodec.decode(bigPNG, 1024); } catch (OutOfMemory e) { caughtBomb = true; }
	MemoryRange<u8> badAdler = MemoryRange.allocate<u8>(adaptivePNG.length);
	badAdler.copyFrom(adaptivePNG);
	i64 idatCrcOff = badAdler.length - 16;
	badAdler[idatCrcOff - 1] = badAdler[idatCrcOff - 1] ^ 1;
	i64 idatStart = 8 + 25 + 13;
	Bytes.writeU32BE(badAdler, idatCrcOff, CRC32.compute(badAdler.subrange(idatStart + 4, idatCrcOff - (idatStart + 4))));
	Image unsure = PNGCodec.decode(badAdler);
	bool toldAdler = unsure.problem != null && unsure.completeRows == 0;
	Console.print(caughtCrc && toldTrunc && caughtBomb && toldAdler);

	// Indexed 16x16 PNG raw=272B <= 512B cap, decoded RGBA8=1024B > 512B cap MUST throw OutOfMemory
	ByteWriter idxPNG = ByteWriter();
	idxPNG.write(PNGSignature());
	MemoryRange<u8> idxHeader = MemoryRange.allocate<u8>(13); idxHeader.write(0, PNGHeader(16, 16, 8, 3));
	appendChunk(idxPNG, CHUNK_IHDR, idxHeader);
	MemoryRange<u8> pal = MemoryRange.allocate<u8>(3);
	pal[0] = 255;
	appendChunk(idxPNG, CHUNK_PLTE, pal);
	MemoryRange<u8> idxRaw = MemoryRange.allocate<u8>(16 * 17);
	appendChunk(idxPNG, CHUNK_IDAT, Zlib.compress(idxRaw));
	appendChunk(idxPNG, CHUNK_IEND, MemoryRange.allocate<u8>(0));
	bool caughtIdxCap = false;
	try { PNGCodec.decode(idxPNG.toMemoryRange(), 512); } catch (OutOfMemory e) { caughtIdxCap = true; }

	// Duplicate IHDR, non-contiguous IDAT, post-IDAT PLTE, invalid sRGB intent
	MemoryRange<u8> onePxIdat = Zlib.compress(MemoryRange.allocate<u8>(5));
	MemoryRange<u8> ihdr1 = MemoryRange.allocate<u8>(13); ihdr1.write(0, PNGHeader(1, 1, 8, 6));
	MemoryRange<u8> pngSig = MemoryRange.allocate<u8>(8); pngSig.write(0, PNGSignature());
	MemoryRange<u8> emptyBuf = MemoryRange.allocate<u8>(0);
	ByteWriter dupIHDR = ByteWriter(); dupIHDR.writeBytes(pngSig);
	appendChunk(dupIHDR, CHUNK_IHDR, ihdr1); appendChunk(dupIHDR, CHUNK_IHDR, ihdr1);
	appendChunk(dupIHDR, CHUNK_IDAT, onePxIdat); appendChunk(dupIHDR, CHUNK_IEND, emptyBuf);
	bool cDupIHDR = false; try { PNGCodec.decode(dupIHDR.toMemoryRange()); } catch (FormatError e) { cDupIHDR = true; }

	ByteWriter splitIdat = ByteWriter(); splitIdat.writeBytes(pngSig);
	appendChunk(splitIdat, CHUNK_IHDR, ihdr1); appendChunk(splitIdat, CHUNK_IDAT, onePxIdat.subrange(0, 2));
	appendChunk(splitIdat, 0x74455874, emptyBuf); appendChunk(splitIdat, CHUNK_IDAT, onePxIdat.subrange(2, onePxIdat.length - 2));
	appendChunk(splitIdat, CHUNK_IEND, emptyBuf);
	bool cSplitIdat = false; try { PNGCodec.decode(splitIdat.toMemoryRange()); } catch (FormatError e) { cSplitIdat = true; }

	ByteWriter postPlte = ByteWriter(); postPlte.writeBytes(pngSig);
	appendChunk(postPlte, CHUNK_IHDR, ihdr1); appendChunk(postPlte, CHUNK_IDAT, onePxIdat);
	appendChunk(postPlte, CHUNK_PLTE, pal); appendChunk(postPlte, CHUNK_IEND, emptyBuf);
	bool cPostPlte = false; try { PNGCodec.decode(postPlte.toMemoryRange()); } catch (FormatError e) { cPostPlte = true; }

	ByteWriter badSRGB = ByteWriter(); badSRGB.writeBytes(pngSig);
	appendChunk(badSRGB, CHUNK_IHDR, ihdr1);
	MemoryRange<u8> srgbPayload = MemoryRange.allocate<u8>(1); srgbPayload[0] = 9;
	appendChunk(badSRGB, CHUNK_SRGB, srgbPayload);
	appendChunk(badSRGB, CHUNK_IDAT, onePxIdat); appendChunk(badSRGB, CHUNK_IEND, emptyBuf);
	bool cBadSRGB = false; try { PNGCodec.decode(badSRGB.toMemoryRange()); } catch (FormatError e) { cBadSRGB = true; }
	Console.print(caughtIdxCap && cDupIHDR && cSplitIdat && cPostPlte && cBadSRGB);

	Console.print(Hex.encode(adaptivePNG));
}
""")
        self.assertEqual(lines[:4], ["true", "true", "true", "true"])
        png_bytes = bytes.fromhex(lines[4])
        self.assertEqual(png_bytes[:8], b"\x89PNG\r\n\x1a\n")
        pos, ihdr, idat = 8, None, bytearray()
        while pos < len(png_bytes):
            clen, ctype = struct.unpack(">I4s", png_bytes[pos:pos + 8])
            data = png_bytes[pos + 8:pos + 8 + clen]
            crc_expected, = struct.unpack(">I", png_bytes[pos + 8 + clen:pos + 12 + clen])
            self.assertEqual(zlib.crc32(ctype + data) & 0xFFFFFFFF, crc_expected)
            if ctype == b"IHDR":
                ihdr = struct.unpack(">IIBBBBB", data)
            elif ctype == b"IDAT":
                idat.extend(data)
            pos += 12 + clen
        self.assertEqual(ihdr, (11, 9, 8, 6, 0, 0, 0))
        self.assertEqual(len(zlib.decompress(bytes(idat))), 9 * (1 + 11 * 4))
