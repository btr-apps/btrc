"""Comprehensive tests for `Library.Image` and `Library.ML` (including GPU kernel verification and semantic purification).

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_media_ml.py tests/test_limits.py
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
from ptx_text import verify_ptx_files  # noqa: E402
from test_gpu import (  # noqa: E402
    find_oracle,
    in_sandbox,
    verify_dxil_files,
    verify_metal_live,
    verify_spirv,
)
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

    def _verify_gpu_kernel_file(self, src_path: Path, expect_fns: tuple[str, ...]) -> None:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"Gpu_{src_path.stem}_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, "Library.Core"))
        (pkg / src_path.name).write_text(src_path.read_text())
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
            with self.subTest(kernel=src_path.name, target=tgt):
                res = build(pkg, self._store, jobs=2, target=tgt)
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                self.assertEqual(len(res.outputs), len(expect_fns) if tgt in ("dxil", "ptx") else 1)  # a file for each entry point
                out = res.outputs[0]
                if tgt == "metal":
                    msl = Path(out).read_text()
                    self.assertIn("#include <metal_stdlib>", msl)
                    for fn in expect_fns:
                        self.assertIn(fn, msl)
                    verify_metal_live(out, tuple(f"{pkg.name}_q{src_path.stem}_q{fn}" for fn in expect_fns))
                elif tgt == "wgsl":
                    wgsl = Path(out).read_text()
                    self.assertIn("@compute @workgroup_size(64, 1, 1)", wgsl)
                    for fn in expect_fns:
                        self.assertIn(fn, wgsl)
                    if naga and not in_sandbox():
                        p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, f"{p.stdout}\n{p.stderr}\n---\n{wgsl}")
                elif tgt == "ptx":
                    self.assertEqual(set(verify_ptx_files(res.outputs)), set(expect_fns))
                elif tgt == "spirv":
                    info = verify_spirv(Path(out).read_bytes())
                    entry_names = [nm for _, nm in info["entries"]]
                    for fn in expect_fns:
                        self.assertTrue(any(nm.endswith(fn) for nm in entry_names), entry_names)
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                           capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "dxil":
                    self.assertEqual(set(expect_fns), set(verify_dxil_files(res.outputs)))


class TestStdlibMedia(_SharedStoreTestCase):
    def test_color_spaces_transfers_native_f32x3x3_oklab_and_icc(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.Image.{Color, ColorSpace, IccProfile, Image, ImageHeaders, PixelFormat, TransferFunction};

bool near(f64 a, f64 b, f64 tol) {
	return Math.absFloat(a - b) < tol;
}

void main() {
	// PixelFormat metadata check
	Console.print(PixelFormat.RGBA8.bytesPerPixel == 4 && PixelFormat.RGBA32F.bytesPerPixel == 16 && PixelFormat.RGBA16F.isFloat && !PixelFormat.RGB8.hasAlpha);

	// Transfer function round-trips + NaN preservation
	bool tfOk = true;
	for (i64 i = 0; i <= 10; i += 1) {
		f64 x = f64(i) * 0.1;
		if (!near(TransferFunction.SRGB.fromLinear(TransferFunction.SRGB.toLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(TransferFunction.Rec2020.fromLinear(TransferFunction.Rec2020.toLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(TransferFunction.PQ.fromLinear(TransferFunction.PQ.toLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(TransferFunction.HLG.fromLinear(TransferFunction.HLG.toLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(TransferFunction.AdobeRGB.fromLinear(TransferFunction.AdobeRGB.toLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(TransferFunction.ProPhoto.fromLinear(TransferFunction.ProPhoto.toLinear(x)), x, 1e-6)) { tfOk = false; }
	}
	f64 nan64 = Math.nan();
	if (!Math.isNaN(TransferFunction.PQ.toLinear(nan64)) || !Math.isNaN(TransferFunction.PQ.fromLinear(nan64)) || !Math.isNaN(TransferFunction.HLG.toLinear(nan64)) || !Math.isNaN(TransferFunction.HLG.fromLinear(nan64))) { tfOk = false; }
	if (!near(TransferFunction.PQ.fromLinear(0.01), 0.508078, 1e-4)) { tfOk = false; }
	Console.print(tfOk);

	// Gamut round-trips + native f32x3x3 value-type operators (*, ==)
	f32x3 sample = f32x3(0.65, 0.35, 0.20);
	f32x3 backP3 = ColorSpace.DisplayP3.convert(ColorSpace.SRGB.convert(sample, ColorSpace.DisplayP3), ColorSpace.SRGB);
	f32x3 back2020 = ColorSpace.Rec2020.convert(ColorSpace.SRGB.convert(sample, ColorSpace.Rec2020), ColorSpace.SRGB);
	f32x3 backPro = ColorSpace.ProPhotoRGB.convert(ColorSpace.SRGB.convert(sample, ColorSpace.ProPhotoRGB), ColorSpace.SRGB);
	f32x3 backPq = ColorSpace.Rec2020PQ.convert(ColorSpace.SRGB.convert(sample, ColorSpace.Rec2020PQ), ColorSpace.SRGB);
	f32x3x3 idM = f32x3x3(1.0);
	f32x3x3 p3Mat = ColorSpace.LinearSRGB.matrixTo(ColorSpace.LinearDisplayP3);
	f32x3x3 invP3 = ColorSpace.LinearDisplayP3.matrixTo(ColorSpace.LinearSRGB);
	f32x3 rtVec = (invP3 * p3Mat) * sample;
	bool matOpsOk = (idM * idM) == idM && near(f64(rtVec.x), f64(sample.x), 1e-4) && near(f64(rtVec.y), f64(sample.y), 1e-4);
	Console.print(matOpsOk && near(f64(backP3.x), f64(sample.x), 1e-4) && near(f64(backP3.y), f64(sample.y), 1e-4) && near(f64(backP3.z), f64(sample.z), 1e-4));
	Console.print(near(f64(back2020.x), f64(sample.x), 1e-4) && near(f64(backPro.y), f64(sample.y), 1e-4) && near(f64(backPq.z), f64(sample.z), 1e-4));

	// Bradford D50->D65 + degenerate/NaN rejection
	f32x3 d65w = ColorSpace.ProPhotoRGB.gamut.toXyz * f32x3(1.0, 1.0, 1.0);
	f32x3x3 adaptId = ColorSpace.adaptation(d65w, d65w);
	f32x3 adapted = adaptId * d65w;
	bool badBradZero = false;
	try { ColorSpace.adaptation(f32x3(0.0, 0.0, 0.0), f32x3(0.95, 1.0, 1.08)); } catch (InvalidArgumentError e) { badBradZero = true; }
	bool badBradNan = false;
	try { ColorSpace.adaptation(f32x3(f32(Math.nan()), 1.0, 1.0), f32x3(0.95, 1.0, 1.08)); } catch (InvalidArgumentError e) { badBradNan = true; }
	Console.print(badBradZero && badBradNan && near(f64(adapted.x), f64(d65w.x), 1e-4) && near(f64(d65w.x), 0.95046, 5e-4) && near(f64(d65w.y), 1.0, 5e-4) && near(f64(d65w.z), 1.08883, 5e-4));

	// Oklab perceptual round-trip (powered by Library.Core.Math.cbrt) + neutral gray achromaticity
	f32x3 labGray = ColorSpace.Oklab.fromLinear(f32x3(0.5, 0.5, 0.5));
	f32x3 rgbCol = ColorSpace.Oklab.toLinear(ColorSpace.Oklab.fromLinear(f32x3(0.7, 0.25, 0.1)));
	Console.print(near(f64(labGray.y), 0.0, 1e-5) && near(f64(labGray.z), 0.0, 1e-5) && near(f64(rgbCol.x), 0.7, 1e-5) && near(f64(rgbCol.y), 0.25, 1e-5) && near(f64(rgbCol.z), 0.1, 1e-5));

	// Image.toColorSpace full pipeline round-trip
	Image img = Image.allocate(2, 2, PixelFormat.RGBA32F, ColorSpace.SRGB);
	img.setPixelAt(0, 0, f32x4(0.8, 0.4, 0.2, 0.75));
	Image conv = img.toColorSpace(ColorSpace.Oklab).toColorSpace(ColorSpace.SRGB);
	f32x4 p0 = conv.pixelAt(0, 0);
	Console.print(near(f64(p0.r), 0.8, 1e-4) && near(f64(p0.g), 0.4, 1e-4) && near(f64(p0.b), 0.2, 1e-4) && near(f64(p0.a), 0.75, 1e-6));

	// Minimal ICC profile parse + encapsulated properties + tag-table overlap & bad 'acsp' rejection
	string descTxt = "Display P3";
	i64 descOff = 144;
	i64 descSize = 12 + descTxt.length + 1;
	i64 totalIcc = descOff + descSize;
	ByteWriter icc = ByteWriter(totalIcc);
	IccProfileHeader ih = IccProfileHeader(u32(totalIcc), 0x6170706C, 0x04300000, 0x6D6E7472, 0x52474220, 0x58595A20, 2026, 1, 1, 0, 0, 0, 0x61637370);
	icc.writeBytes(ih.encode());
	for (i64 k = 40; k < 128; k += 1) { icc.writeU8(0); }
	icc.writeU32BE(1);
	icc.writeBytes(IccTagRecord(0x64657363, u32(descOff), u32(descSize)).encode());
	icc.writeU32BE(0x64657363); icc.writeU32BE(0); icc.writeU32BE(u32(descTxt.length + 1));
	icc.writeString(descTxt); icc.writeU8(0);
	MemoryRange<u8> iccBytes = icc.toMemoryRange();
	IccProfile parsedIcc = IccProfile.parse(iccBytes);
	ColorSpace? inferred = parsedIcc.inferColorSpace();
	Console.print(parsedIcc.tagCount == 1 && parsedIcc.tagAt(0).signature == 0x64657363 && parsedIcc.colorSpaceTag == "RGB " && parsedIcc.description == "Display P3" && inferred != null && inferred == ColorSpace.DisplayP3);

	MemoryRange<u8> overlapIcc = MemoryRange.allocate<u8>(iccBytes.length);
	overlapIcc.copyFrom(iccBytes);
	overlapIcc[139] = 136;
	bool badTagOff = false;
	try { IccProfile.parse(overlapIcc); } catch (FormatError e) { badTagOff = true; }
	bool badAcsp = false;
	iccBytes[36] = 0;
	try { IccProfile.parse(iccBytes); } catch (FormatError e) { badAcsp = true; }
	Console.print(badTagOff && badAcsp);
}
""")
        self.assertEqual(lines, ["true"] * 9)

    def test_image_buffer_geometry_resampling_and_mipmaps(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.Image.{Color, ColorSpace, Image, PixelFormat, Resize};

void main() {
	// Overflow-safe & maxBytes<=0 rejection + unvalidated ctor rejection + fromRGBA8 defensive copy
	bool caughtOom = false;
	try { Image.checkedByteSize(65536, 65536, 16); } catch (OutOfMemory e) { caughtOom = true; }
	bool caughtMaxZero = false;
	try { Image.checkedByteSize(4, 4, 4, 0); } catch (InvalidArgumentError e) { caughtMaxZero = true; }
	bool caughtBadCtor = false;
	try { Image(4, 4, PixelFormat.RGBA8, MemoryRange.allocate<u8>(8)); } catch (InvalidArgumentError e) { caughtBadCtor = true; }
	// Only an image of 32-bit floats has `floats`.
	bool caughtNoFloats = false;
	try { Image.allocate(2, 2).floats; } catch (StateError e) { caughtNoFloats = true; }
	MemoryRange<u8> rawPx = MemoryRange.allocate<u8>(16);
	rawPx[0] = 42; rawPx[3] = 255;
	Image fromBuf = Image(2, 2, PixelFormat.RGBA8, rawPx).toRGBA8();
	rawPx[0] = 99;
	Color atFr0 = fromBuf.colorAt(0, 0); u8 fr0 = atFr0.r; u8 fa0 = atFr0.a;
	Console.print(caughtOom && caughtMaxZero && caughtBadCtor && caughtNoFloats && fr0 == 42 && fa0 == 255 && fromBuf.bytes.length == 16);

	// RGBA16F via Bytes RNE (subnormal check) & BGRA8 switch path
	Image hf = Image.allocate(2, 2, PixelFormat.RGBA16F, ColorSpace.LinearSRGB);
	hf.setPixelAt(1, 0, f32x4(1.5, 0.25, 0.0, 1.0));
	f32x4 gotHf = hf.pixelAt(1, 0);
	u16 subBits = Bits.f32ToF16Bits(f32(Math.pow(2.0, -24.0)));
	Image bgra = Image.allocate(2, 1, PixelFormat.BGRA8, ColorSpace.SRGB);
	bgra.setColorAt(1, 0, Color(11, 22, 33, 240));
	Color atBr = bgra.colorAt(1, 0); u8 br = atBr.r; u8 bg = atBr.g; u8 bb = atBr.b; u8 ba = atBr.a;
	Console.print(subBits == 1 && br == 11 && bg == 22 && bb == 33 && ba == 240 && Math.absFloat(f64(gotHf.r) - 1.5) < 1e-3 && Math.absFloat(f64(gotHf.g) - 0.25) < 1e-3);

	// Geometry: lossless RGBA16 crop/rotate preserves exact 16-bit samples + RGBA8 checks
	Image g = Image.allocate(4, 2);
	g.setColorAt(0, 0, Color(10, 20, 30));
	g.setColorAt(3, 1, Color(200, 150, 100));
	Image rot = g.rotate90CW();
	Color atR1 = rot.colorAt(1, 0); u8 r1 = atR1.r; u8 g1 = atR1.g; u8 b1 = atR1.b;
	Color atR2 = rot.rotate270CW().colorAt(3, 1); u8 r2 = atR2.r; u8 g2 = atR2.g; u8 b2 = atR2.b;
	Image cropped = g.crop(2, 0, 2, 2);
	Color atCr = cropped.colorAt(1, 1); u8 cr = atCr.r;
	Image u16Img = Image.allocate(2, 2, PixelFormat.RGBA16, ColorSpace.SRGB);
	Bytes.writeU16LE(u16Img.bytes, 0, 1);
	Bytes.writeU16LE(u16Img.bytes, 2, 65534);
	Image u16Rot = u16Img.rotate90CW();
	u16 rotR = Bytes.readU16LE(u16Rot.bytes, 1 * 8);
	u16 rotG = Bytes.readU16LE(u16Rot.bytes, 1 * 8 + 2);
	Console.print(rot.width == 2 && rot.height == 4 && r1 == 10 && g1 == 20 && b1 == 30 && r2 == 200 && g2 == 150 && b2 == 100 && cr == 200 && rotR == 1 && rotG == 65534 && g.width * g.height == 8 && g.strideBytes == 16);

	// Bilinear & Lanczos-3 resampling preserve constant field accurately
	Image solid = Image.allocate(8, 8, PixelFormat.RGBA32F, ColorSpace.LinearSRGB);
	for (i64 y = 0; y < 8; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			solid.setPixelAt(x, y, f32x4(0.4, 0.6, 0.8, 1.0));
		}
	}
	f32x4 pb = solid.resized(5, 3, ResizeFilter.Bilinear).pixelAt(2, 1);
	f32x4 pl = solid.resized(6, 5).pixelAt(3, 2);
	Console.print(Math.absFloat(f64(pb.r) - 0.4) < 1e-5 && Math.absFloat(f64(pl.g) - 0.6) < 1e-4 && Math.absFloat(f64(pl.b) - 0.8) < 1e-4);

	// Mipmaps: 8x4 -> [8x4, 4x2, 2x1, 1x1]
	Image mipSrc = Image.allocate(8, 4, PixelFormat.RGBA32F, ColorSpace.LinearSRGB);
	for (i64 y = 0; y < 4; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			f32 v = (x < 4) ? 0.2 : 0.8;
			mipSrc.setPixelAt(x, y, f32x4(v, v, v, 1.0));
		}
	}
	Vector<Image> mips = mipSrc.generateMipmaps();
	f32x4 top = mips[3].pixelAt(0, 0);
	Console.print(mips.length == 4 && mips[3].width == 1 && mips[3].height == 1 && Math.absFloat(f64(top.r) - 0.5) < 1e-5);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_png_codec_all_filters_formats_python_interop_and_security(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Core.Bytes.{Bits, Bytes, ByteWriter, CRC32, Hex};
import Library.Core.Compression.Zlib;
import Library.Image.{Color, ColorSpace, Image, ImageHeaders, PixelFormat, PngCodec};

const u32 CHUNK_IHDR = 0x49484452;
const u32 CHUNK_PLTE = 0x504C5445;
const u32 CHUNK_IDAT = 0x49444154;
const u32 CHUNK_IEND = 0x49454E44;
const u32 CHUNK_SRGB = 0x73524742;

void appendChunk(ByteWriter out, u32 ctype, MemoryRange<u8> payload) {
	out.writeBytes(PngChunkHeader(u32(payload.length), ctype).encode());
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
	Vector<PngFilterMode> filters = [PngFilterMode.None, PngFilterMode.Sub, PngFilterMode.Up, PngFilterMode.Average, PngFilterMode.Paeth, PngFilterMode.Adaptive];
	bool allFiltersOk = true;
	MemoryRange<u8> adaptivePng = MemoryRange.allocate<u8>(0);
	for fm in filters {
		MemoryRange<u8> enc = PngCodec.encode(rgba, fm);
		if (fm == PngFilterMode.Adaptive) { adaptivePng = enc; }
		Image dec = PngCodec.decode(enc);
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
	Image rgbDec = PngCodec.decode(PngCodec.encode(rgb, PngFilterMode.Paeth));
	Image grayDec = PngCodec.decode(PngCodec.encode(gray, PngFilterMode.Average));
	Console.print(rgbDec.format == PixelFormat.RGB8 && rgbDec.bytes == rgb.bytes && grayDec.format == PixelFormat.Gray8 && grayDec.bytes == gray.bytes);

	// Security checks: bad CRC, truncation, bad Adler-32, zip-bomb
	MemoryRange<u8> badCrc = MemoryRange.allocate<u8>(adaptivePng.length);
	badCrc.copyFrom(adaptivePng);
	badCrc[16] = badCrc[16] ^ 0xFF;
	bool caughtCrc = false;
	try { PngCodec.decode(badCrc); } catch (FormatError e) { caughtCrc = true; }
	Image truncated = PngCodec.decode(adaptivePng.slice(0, adaptivePng.length - 10));
	bool toldTrunc = truncated.problem != null && truncated.completeRows == truncated.height;
	MemoryRange<u8> bigPng = PngCodec.encode(Image.allocate(64, 64), PngFilterMode.None);
	bool caughtBomb = false;
	try { PngCodec.decode(bigPng, 1024); } catch (FormatError e) { caughtBomb = true; }
	MemoryRange<u8> badAdler = MemoryRange.allocate<u8>(adaptivePng.length);
	badAdler.copyFrom(adaptivePng);
	i64 idatCrcOff = badAdler.length - 16;
	badAdler[idatCrcOff - 1] = badAdler[idatCrcOff - 1] ^ 1;
	i64 idatStart = 8 + 25 + 13;
	Bytes.writeU32BE(badAdler, idatCrcOff, CRC32.compute(badAdler.slice(idatStart + 4, idatCrcOff - (idatStart + 4))));
	Image unsure = PngCodec.decode(badAdler);
	bool toldAdler = unsure.problem != null && unsure.completeRows == 0;
	Console.print(caughtCrc && toldTrunc && caughtBomb && toldAdler);

	// Indexed 16x16 PNG raw=272B <= 512B cap, decoded RGBA8=1024B > 512B cap MUST throw FormatError
	ByteWriter idxPng = ByteWriter();
	idxPng.writeBytes(PngSignature(0x89504E47, 0x0D0A1A0A).encode());
	appendChunk(idxPng, CHUNK_IHDR, PngIhdr(16, 16, 8, 3, 0, 0, 0).encode());
	MemoryRange<u8> pal = MemoryRange.allocate<u8>(3);
	pal[0] = 255;
	appendChunk(idxPng, CHUNK_PLTE, pal);
	MemoryRange<u8> idxRaw = MemoryRange.allocate<u8>(16 * 17);
	appendChunk(idxPng, CHUNK_IDAT, Zlib.compress(idxRaw));
	appendChunk(idxPng, CHUNK_IEND, MemoryRange.allocate<u8>(0));
	bool caughtIdxCap = false;
	try { PngCodec.decode(idxPng.toMemoryRange(), 512); } catch (FormatError e) { caughtIdxCap = true; }

	// Duplicate IHDR, non-contiguous IDAT, post-IDAT PLTE, invalid sRGB intent
	MemoryRange<u8> onePxIdat = Zlib.compress(MemoryRange.allocate<u8>(5));
	MemoryRange<u8> ihdr1 = PngIhdr(1, 1, 8, 6, 0, 0, 0).encode();
	MemoryRange<u8> pngSig = PngSignature(0x89504E47, 0x0D0A1A0A).encode();
	MemoryRange<u8> emptyBuf = MemoryRange.allocate<u8>(0);
	ByteWriter dupIhdr = ByteWriter(); dupIhdr.writeBytes(pngSig);
	appendChunk(dupIhdr, CHUNK_IHDR, ihdr1); appendChunk(dupIhdr, CHUNK_IHDR, ihdr1);
	appendChunk(dupIhdr, CHUNK_IDAT, onePxIdat); appendChunk(dupIhdr, CHUNK_IEND, emptyBuf);
	bool cDupIhdr = false; try { PngCodec.decode(dupIhdr.toMemoryRange()); } catch (FormatError e) { cDupIhdr = true; }

	ByteWriter splitIdat = ByteWriter(); splitIdat.writeBytes(pngSig);
	appendChunk(splitIdat, CHUNK_IHDR, ihdr1); appendChunk(splitIdat, CHUNK_IDAT, onePxIdat.slice(0, 2));
	appendChunk(splitIdat, 0x74455874, emptyBuf); appendChunk(splitIdat, CHUNK_IDAT, onePxIdat.slice(2, onePxIdat.length - 2));
	appendChunk(splitIdat, CHUNK_IEND, emptyBuf);
	bool cSplitIdat = false; try { PngCodec.decode(splitIdat.toMemoryRange()); } catch (FormatError e) { cSplitIdat = true; }

	ByteWriter postPlte = ByteWriter(); postPlte.writeBytes(pngSig);
	appendChunk(postPlte, CHUNK_IHDR, ihdr1); appendChunk(postPlte, CHUNK_IDAT, onePxIdat);
	appendChunk(postPlte, CHUNK_PLTE, pal); appendChunk(postPlte, CHUNK_IEND, emptyBuf);
	bool cPostPlte = false; try { PngCodec.decode(postPlte.toMemoryRange()); } catch (FormatError e) { cPostPlte = true; }

	ByteWriter badSrgb = ByteWriter(); badSrgb.writeBytes(pngSig);
	appendChunk(badSrgb, CHUNK_IHDR, ihdr1);
	MemoryRange<u8> srgbPayload = MemoryRange.allocate<u8>(1); srgbPayload[0] = 9;
	appendChunk(badSrgb, CHUNK_SRGB, srgbPayload);
	appendChunk(badSrgb, CHUNK_IDAT, onePxIdat); appendChunk(badSrgb, CHUNK_IEND, emptyBuf);
	bool cBadSrgb = false; try { PngCodec.decode(badSrgb.toMemoryRange()); } catch (FormatError e) { cBadSrgb = true; }
	Console.print(caughtIdxCap && cDupIhdr && cSplitIdat && cPostPlte && cBadSrgb);

	Console.print(Hex.encode(adaptivePng));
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

    def test_qoi_codec_and_typed_exif_le_be_parsing(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.Image.{Color, ColorSpace, Exif, ExifTables, Image, ImageHeaders, PixelFormat, QoiCodec};

MemoryRange<u8> buildTestExif(bool bigEndian) {
	ByteWriter b = ByteWriter(160);
	if (bigEndian) {
		b.writeBytes(TiffHeader(true, 8).encode());
		b.writeU16BE(4);
		b.writeU16BE(0x010F); b.writeU16BE(2); b.writeU32BE(6); b.writeU32BE(64);
		b.writeU16BE(0x0112); b.writeU16BE(3); b.writeU32BE(1); b.writeU16BE(6); b.writeU16BE(0);
		b.writeU16BE(0x8769); b.writeU16BE(4); b.writeU32BE(1); b.writeU32BE(80);
		b.writeU16BE(0x8825); b.writeU16BE(4); b.writeU32BE(1); b.writeU32BE(136);
		b.writeU32BE(0);
	} else {
		b.writeBytes(TiffHeader(false, 8).encode());
		b.writeU16LE(4);
		b.writeU16LE(0x010F); b.writeU16LE(2); b.writeU32LE(6); b.writeU32LE(64);
		b.writeU16LE(0x0112); b.writeU16LE(3); b.writeU32LE(1); b.writeU16LE(6); b.writeU16LE(0);
		b.writeU16LE(0x8769); b.writeU16LE(4); b.writeU32LE(1); b.writeU32LE(80);
		b.writeU16LE(0x8825); b.writeU16LE(4); b.writeU32LE(1); b.writeU32LE(136);
		b.writeU32LE(0);
	}
	while (b.length < 64) { b.writeU8(0); }
	b.writeString("Canon"); b.writeU8(0);
	while (b.length < 80) { b.writeU8(0); }
	if (bigEndian) {
		b.writeU16BE(3);
		b.writeU16BE(0x829A); b.writeU16BE(5); b.writeU32BE(1); b.writeU32BE(124);
		b.writeU16BE(0x8827); b.writeU16BE(3); b.writeU32BE(1); b.writeU16BE(400); b.writeU16BE(0);
		b.writeU16BE(0x9003); b.writeU16BE(2); b.writeU32BE(4); b.writeString("2026");
		b.writeU32BE(0);
	} else {
		b.writeU16LE(3);
		b.writeU16LE(0x829A); b.writeU16LE(5); b.writeU32LE(1); b.writeU32LE(124);
		b.writeU16LE(0x8827); b.writeU16LE(3); b.writeU32LE(1); b.writeU16LE(400); b.writeU16LE(0);
		b.writeU16LE(0x9003); b.writeU16LE(2); b.writeU32LE(4); b.writeString("2026");
		b.writeU32LE(0);
	}
	while (b.length < 124) { b.writeU8(0); }
	if (bigEndian) { b.writeU32BE(1); b.writeU32BE(250); } else { b.writeU32LE(1); b.writeU32LE(250); }
	while (b.length < 136) { b.writeU8(0); }
	if (bigEndian) {
		b.writeU16BE(1);
		b.writeU16BE(0x0001); b.writeU16BE(2); b.writeU32BE(2); b.writeString("N"); b.writeU8(0); b.writeU8(0); b.writeU8(0);
		b.writeU32BE(0);
	} else {
		b.writeU16LE(1);
		b.writeU16LE(0x0001); b.writeU16LE(2); b.writeU32LE(2); b.writeString("N"); b.writeU8(0); b.writeU8(0); b.writeU8(0);
		b.writeU32LE(0);
	}
	return b.toMemoryRange();
}

void main() {
	Image img = Image.allocate(16, 12, PixelFormat.RGBA8, ColorSpace.SRGB);
	for (i64 y = 0; y < 12; y += 1) {
		for (i64 x = 0; x < 16; x += 1) {
			if (y < 2) {
				img.setColorAt(x, y, Color(0, 0, 0));
			} else if (y < 5) {
				img.setColorAt(x, y, Color(u8(100 + x), u8(100 + x), u8(100 + x)));
			} else {
				img.setColorAt(x, y, Color(u8((x * 53) & 255), u8((y * 71) & 255), u8((x * y * 13) & 255), u8(120 + (x * 7))));
			}
		}
	}
	MemoryRange<u8> qoiBytes = QoiCodec.encode(img);
	Image qoiDec = QoiCodec.decode(qoiBytes);
	Console.print(qoiDec.width == 16 && qoiDec.height == 12 && qoiDec.bytes == img.bytes);

	Image rgb = Image.allocate(8, 6, PixelFormat.RGB8, ColorSpace.LinearSRGB);
	for (i64 y = 0; y < 6; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			rgb.setColorAt(x, y, Color(u8(x * 31), u8(y * 41), u8((x + y) * 19)));
		}
	}
	Image rgbDec = QoiCodec.decode(QoiCodec.encode(rgb));
	Console.print(rgbDec.format == PixelFormat.RGB8 && rgbDec.colorSpace == ColorSpace.LinearSRGB && rgbDec.bytes == rgb.bytes);

	// QOI_OP_RUN updates hash table slot 53 for (0,0,0,255); trailing bytes are a problem; reject overrun, bad magic
	ByteWriter runIdx = ByteWriter(); runIdx.writeBytes(QoiHeader(0x716F6966, 2, 1, 4, 0).encode());
	runIdx.writeU8(0xC0); runIdx.writeU8(53); runIdx.writeU64BE(1);
	Color atQr1 = QoiCodec.decode(runIdx.toMemoryRange()).colorAt(1, 0); u8 qr1 = atQr1.r; u8 qg1 = atQr1.g; u8 qb1 = atQr1.b; u8 qa1 = atQr1.a;

	ByteWriter trailing = ByteWriter(); trailing.writeBytes(QoiHeader(0x716F6966, 1, 1, 4, 0).encode());
	trailing.writeU8(0xC0); trailing.writeU8(0x00); trailing.writeU64BE(1);
	bool caughtTrail = QoiCodec.decode(trailing.toMemoryRange()).problem != null;

	ByteWriter overRun = ByteWriter(); overRun.writeBytes(QoiHeader(0x716F6966, 1, 1, 4, 0).encode());
	overRun.writeU8(0xC2); overRun.writeU64BE(1);
	bool caughtOverRun = false; try { QoiCodec.decode(overRun.toMemoryRange()); } catch (FormatError e) { caughtOverRun = true; }

	bool badQoi = false; qoiBytes[0] = 0;
	try { QoiCodec.decode(qoiBytes); } catch (FormatError e) { badQoi = true; }
	Console.print(qr1 == 0 && qg1 == 0 && qb1 == 0 && qa1 == 255 && caughtTrail && caughtOverRun && badQoi);

	// Typed ExifTag & ExifFieldType lookups on LE and BE documents
	ExifDocument leDoc = ExifReader.parse(buildTestExif(false));
	ByteWriter app1 = ByteWriter();
	app1.writeString("Exif"); app1.writeU8(0); app1.writeU8(0);
	app1.writeBytes(buildTestExif(true));
	ExifDocument beDoc = ExifReader.parse(app1.toMemoryRange());

	f64? expT = leDoc.getRationalF64(ExifTag.ExposureTime);
	ExifEntry? isoEntry = leDoc.findTag(ExifTag.ISOSpeedRatings);
	bool leOk = !leDoc.isBigEndian && leDoc.entryCount == 8 && leDoc.getString(ExifTag.Make) == "Canon" && leDoc.orientation == 6
		&& leDoc.getInt(ExifTag.ISOSpeedRatings) == 400 && leDoc.getString(ExifTag.DateTimeOriginal) == "2026"
		&& leDoc.getString(ExifTag.GPSLatitudeRef) == "N"
		&& isoEntry != null && isoEntry.tag == ExifTag.ISOSpeedRatings && isoEntry.fieldType == ExifFieldType.Short
		&& expT != null && Math.absFloat(expT - 0.004) < 1e-6;
	bool beOk = beDoc.isBigEndian && beDoc.getString(ExifTag.Make) == "Canon" && beDoc.orientation == 6
		&& beDoc.getInt(ExifTag.ISOSpeedRatings) == 400 && beDoc.getString(ExifTag.GPSLatitudeRef) == "N"
		&& exifTagName(ExifTag.ExposureTime) == "ExposureTime" && exifTagDefaultType(ExifTag.Orientation) == ExifFieldType.Short
		&& exifTypeByteSize(ExifFieldType.Rational) == 8;
	Console.print(leOk && beOk);

	// Cyclic IFD pointer + sub-IFD offset < 8 rejection
	ByteWriter cyc = ByteWriter(); cyc.writeBytes(TiffHeader(false, 8).encode());
	cyc.writeU16LE(1); cyc.writeU16LE(0x8769); cyc.writeU16LE(4); cyc.writeU32LE(1); cyc.writeU32LE(8); cyc.writeU32LE(0);
	bool caughtCycle = false; try { ExifReader.parse(cyc.toMemoryRange()); } catch (FormatError e) { caughtCycle = true; }

	ByteWriter badSub = ByteWriter(); badSub.writeBytes(TiffHeader(false, 8).encode());
	badSub.writeU16LE(1); badSub.writeU16LE(0x8769); badSub.writeU16LE(4); badSub.writeU32LE(1); badSub.writeU32LE(4); badSub.writeU32LE(0);
	bool caughtSubLow = false; try { ExifReader.parse(badSub.toMemoryRange()); } catch (FormatError e) { caughtSubLow = true; }
	Console.print(caughtCycle && caughtSubLow);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_data_driven_raw_demosaic(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Image.{ColorSpace, Image, PixelFormat, RawPipeline, RawTables};

void main() {
	// CameraColorProfile & RawImage validation: overflow dims, NaN black/white levels, white<=black, negative WB gains
	CameraColorProfile linProf = CameraColorProfile.linearSrgb(0.0, 65535.0);
	MemoryRange<u16> tiny = MemoryRange.allocate<u16>(16);
	bool rOom = false; try { RawImage(65536, 65536, CfaPattern.RGGB, tiny, linProf); } catch (OutOfMemory e) { rOom = true; }
	bool rNan = false; try { CameraColorProfile(f32(Math.nan()), 65535.0, f32x3x3(1.0)); } catch (InvalidArgumentError e) { rNan = true; }
	bool rWb = false; try { RawImage(4, 4, CfaPattern.RGGB, tiny, linProf, f32x3(-1.0, 1.0, 1.0)); } catch (InvalidArgumentError e) { rWb = true; }
	Console.print(rOom && rNan && rWb && cfaTileWidth(CfaPattern.RGGB) == 2 && cfaTileWidth(CfaPattern.XTrans6x6) == 6);

	// Bayer RGGB 12x12 synthetic gray sensor -> Malvar-He-Cutler demosaic (LinearSRGB & LinearDisplayP3)
	i64 w = 12;
	i64 h = 12;
	MemoryRange<u16> samples = MemoryRange.allocate<u16>(w * h);
	samples.fill(32768);
	RawImage rawGray = RawImage(w, h, CfaPattern.RGGB, samples, linProf);
	Image demGray = rawGray.demosaic();
	f32x4 mid = demGray.pixelAt(6, 6);
	Image demP3 = rawGray.demosaic(ColorSpace.LinearDisplayP3);
	bool nonLinearRejected = false;
	try { rawGray.demosaic(ColorSpace.SRGB); } catch (InvalidArgumentError e) { nonLinearRejected = true; }
	Console.print(nonLinearRejected && demP3.colorSpace == ColorSpace.LinearDisplayP3 && Math.absFloat(f64(mid.r) - 0.5) < 1e-3 && Math.absFloat(f64(mid.g) - 0.5) < 1e-3 && Math.absFloat(f64(mid.b) - 0.5) < 1e-3);

	// Bayer RGGB pure-red scene + X-Trans 6x6 uniform gray + custom CameraColorProfile matrix
	MemoryRange<u16> redRaw = MemoryRange.allocate<u16>(w * h);
	for (i64 y = 0; y < h; y += 1) {
		for (i64 x = 0; x < w; x += 1) {
			redRaw[y * w + x] = cfaChannelAt(CfaPattern.RGGB, x, y) == CfaChannel.Red ? u16(52428) : u16(0);
		}
	}
	CameraColorProfile customProf = CameraColorProfile.fromCameraToLinearSrgb(0.0, 65535.0, f32x3x3(1.0));
	f32x4 redPx = RawImage(w, h, CfaPattern.RGGB, redRaw, customProf).demosaic().pixelAt(6, 6);
	f32x4 xtPx = RawImage(w, h, CfaPattern.XTrans6x6, samples, linProf).demosaic().pixelAt(6, 6);
	bool bayerCellsOk = cfaChannelAt(CfaPattern.RGGB, 0, 0) == CfaChannel.Red && cfaChannelAt(CfaPattern.RGGB, 1, 1) == CfaChannel.Blue
		&& cfaChannelAt(CfaPattern.BGGR, 0, 0) == CfaChannel.Blue && cfaChannelAt(CfaPattern.BGGR, 1, 1) == CfaChannel.Red
		&& cfaChannelAt(CfaPattern.GRBG, 1, 0) == CfaChannel.Red && cfaChannelAt(CfaPattern.GRBG, 0, 1) == CfaChannel.Blue
		&& cfaChannelAt(CfaPattern.GBRG, 1, 0) == CfaChannel.Blue && cfaChannelAt(CfaPattern.GBRG, 0, 1) == CfaChannel.Red
		&& cfaChannelAt(CfaPattern.RGGB, -1, -1) == CfaChannel.Blue;
	Console.print(bayerCellsOk && redPx.r > 0.75 && redPx.g < 0.05 && redPx.b < 0.05 && Math.absFloat(f64(xtPx.g) - 0.5) < 1e-3);
}
""")
        self.assertEqual(lines, ["true"] * 3)

    def test_image_gpu_kernels_compile_across_targets(self):
        self._verify_gpu_kernel_file(
            ROOT / "stdlib" / "Image" / "ImageKernels.btrc",
            ("imageColorMatrix3x3", "imageLinearToSrgb"),
        )


class TestStdlibML(_SharedStoreTestCase):
    def test_tensor_ops_norms_rope_and_quantization(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.ML.{DTypeTables, OpTables, Quantization, Tensor};

bool near(f64 a, f64 b, f64 tol) {
	return Math.absFloat(a - b) < tol;
}

void main() {
	// DTypeTables, OpTables, operators, encapsulation, at2D IndexError on OOB
	Tensor x1 = Tensor.full([2], 3.0);
	Tensor x2 = Tensor.full([2], 1.5);
	Tensor xSum = x1 + x2;
	Tensor xDiff = x1 - x2;
	Tensor xProd = x1 * x2;
	Vector<i64> shCopy = x1.shape;
	shCopy[0] = 999;
	bool shapeEncapOk = x1.dim(0) == 2 && x1.elementCount == 2;
	bool badTCtor1 = false;
	try { Tensor([2, 3], [3, 1], MemoryRange.allocate<f32>(2), 6); } catch (InvalidArgumentError e) { badTCtor1 = true; }
	bool badTCtor2 = false;
	try { Tensor([2, 3], [1, 1], MemoryRange.allocate<f32>(6), 6); } catch (InvalidArgumentError e) { badTCtor2 = true; }
	Tensor m2 = Tensor.zeros([2, 3]);
	bool oobAt2D = false;
	try { m2.at2D(2, 0); } catch (IndexError e) { oobAt2D = true; }
	bool oobSet2D = false;
	try { m2.setAt2D(0, 3, 1.0); } catch (IndexError e) { oobSet2D = true; }
	bool badRank2D = false;
	try { x1.at2D(0, 0); } catch (InvalidArgumentError e) { badRank2D = true; }
	Console.print(shapeEncapOk && badTCtor1 && badTCtor2 && oobAt2D && oobSet2D && badRank2D && xSum[0] == 4.5 && xDiff[0] == 1.5 && xProd[0] == 4.5 && (xSum == Tensor.full([2], 4.5)) && x1.toString() == "Tensor(shape=[2], elementCount=2)" && dtypeBlockBytes(DType.Q8_0) == 34 && dtypeBlockElements(DType.Q4_0) == 32 && dtypeStorageBytes(DType.Q8_0, 64) == 68 && dtypeFromGgufType(8) == DType.Q8_0 && dtypeFromSafetensorsName("F32") == DType.F32 && tapeOpArity(TapeOp.MatMul) == 2 && tapeOpIsDifferentiable(TapeOp.Silu));

	// Multi-tile matMul (35x34 @ 34x33) & transpose verified against reference dot product
	Tensor a = Tensor.randn([35, 34], 101, 0.5);
	Tensor b = Tensor.randn([34, 33], 202, 0.5);
	Tensor c = a.matMul(b);
	Tensor aT = a.transpose();
	f64 ref = 0.0;
	for (i64 k = 0; k < 34; k += 1) {
		ref += f64(a.at2D(33, k)) * f64(b.at2D(k, 32));
	}
	Console.print(c.dim(0) == 35 && c.dim(1) == 33 && aT.dim(0) == 34 && aT.at2D(5, 3) == a.at2D(3, 5) && near(f64(c.at2D(33, 32)), ref, 1e-4));

	// Softmax (shift-invariant, 1e30, -Inf, +Inf) and SiLU saturation
	Tensor logits = Tensor.zeros([1, 4]);
	logits.setAt2D(0, 0, 1.0); logits.setAt2D(0, 1, 2.0); logits.setAt2D(0, 2, 3.0); logits.setAt2D(0, 3, 4.0);
	Tensor p1 = logits.softmax();
	Tensor p2 = (logits + Tensor.full([1, 4], 1000.0)).softmax();
	Tensor bigRow = Tensor.full([1, 2], 1e30).softmax();
	Tensor negInf = Tensor.full([1, 2], Math.f32FromBits(0xFF800000)).softmax();
	Tensor posInf = Tensor.zeros([1, 2]); posInf[0] = Math.f32FromBits(0x7F800000); posInf[1] = 1.0;
	Tensor posInfOut = posInf.softmax();
	Tensor siluExt = Tensor.zeros([2]); siluExt[0] = -100.0; siluExt[1] = 100.0;
	Tensor siluOut = siluExt.silu();
	Console.print(near(f64(p1.sum()), 1.0, 1e-5) && near(f64(p1[3]), f64(p2[3]), 1e-5) && p1.argmax() == 3 && near(f64(bigRow[0]), 0.5, 1e-5) && near(f64(negInf[0]), 0.5, 1e-5) && posInfOut[0] == 1.0 && posInfOut[1] == 0.0 && siluOut[0] == 0.0 && siluOut[1] == 100.0);

	// LayerNorm, RmsNorm, RoPE + invalid eps/theta rejection
	Tensor v = Tensor.zeros([1, 4]);
	v.setAt2D(0, 0, 1.0); v.setAt2D(0, 1, 2.0); v.setAt2D(0, 2, 3.0); v.setAt2D(0, 3, 4.0);
	Tensor ln = v.layerNorm();
	Tensor rn = v.rmsNorm();
	f64 rnSq = 0.0;
	for (i64 i = 0; i < 4; i += 1) { rnSq += f64(rn[i]) * f64(rn[i]); }
	bool badLnEps = false; try { v.layerNorm(null, null, 0.0); } catch (InvalidArgumentError e) { badLnEps = true; }
	bool badRnEps = false; try { v.rmsNorm(null, f32(Math.nan())); } catch (InvalidArgumentError e) { badRnEps = true; }
	bool badRopeTh = false; try { v.rope(0, 0.0); } catch (InvalidArgumentError e) { badRopeTh = true; }
	Console.print(badLnEps && badRnEps && badRopeTh && near(f64(ln.mean()), 0.0, 1e-5) && near(rnSq / 4.0, 1.0, 1e-4));

	// RoPE: position 0 identity + position 5 preserves L2 norm
	Tensor rIn = Tensor.randn([6, 8], 77, 1.0);
	Tensor rOut = rIn.rope(0, 10000.0);
	bool pos0Same = true;
	f64 normIn = 0.0;
	f64 normOut = 0.0;
	for (i64 d = 0; d < 8; d += 1) {
		if (!near(f64(rIn.at2D(0, d)), f64(rOut.at2D(0, d)), 1e-6)) { pos0Same = false; }
		normIn += f64(rIn.at2D(5, d)) * f64(rIn.at2D(5, d));
		normOut += f64(rOut.at2D(5, d)) * f64(rOut.at2D(5, d));
	}
	Console.print(pos0Same && near(normIn, normOut, 1e-4));

	// Extracted Quantization module: Q8_0 / Q4_0 round-trip + NaN/overflow scale rejection
	Tensor qSrc = Tensor.randn([64], 303, 1.0);
	MemoryRange<u8> q8Bytes = Quantization.quantizeQ8_0(qSrc);
	Tensor q8Dec = Quantization.dequantizeQ8_0(q8Bytes, qSrc.shape);
	MemoryRange<u8> q4Bytes = Quantization.quantizeQ4_0(qSrc);
	Tensor q4Dec = Quantization.dequantizeQ4_0(q4Bytes, qSrc.shape);
	f64 maxE8 = 0.0;
	f64 maxE4 = 0.0;
	for (i64 i = 0; i < 64; i += 1) {
		f64 e8 = Math.absFloat(f64(qSrc[i] - q8Dec[i]));
		f64 e4 = Math.absFloat(f64(qSrc[i] - q4Dec[i]));
		if (e8 > maxE8) { maxE8 = e8; }
		if (e4 > maxE4) { maxE4 = e4; }
	}
	Tensor qNan = Tensor.zeros([32]); qNan[0] = f32(Math.nan());
	Tensor qHuge = Tensor.zeros([32]); qHuge[0] = 1e9;
	bool cQ8Nan = false; try { Quantization.quantizeQ8_0(qNan); } catch (InvalidArgumentError e) { cQ8Nan = true; }
	bool cQ8Huge = false; try { Quantization.quantizeQ8_0(qHuge); } catch (InvalidArgumentError e) { cQ8Huge = true; }
	bool cQ4Huge = false; try { Quantization.quantizeQ4_0(qHuge); } catch (InvalidArgumentError e) { cQ4Huge = true; }
	Console.print(cQ8Nan && cQ8Huge && cQ4Huge && q8Bytes.length == 68 && q4Bytes.length == 36 && maxE8 < 0.03 && maxE4 < 0.4);
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_autograd_tied_weights_ilayer_mha_and_identity_optimizers(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.ML.{Autograd, Layers, Tensor};

f64 evalFullGraph(Tensor x, Tensor w, Tensor b, Tensor target) {
	AutogradTape t = AutogradTape();
	VarNode h = t.silu(t.add(t.matMul(t.constant(x), t.param(w)), t.param(b)));
	return f64(t.mseLoss(h, t.constant(target)).value[0]);
}

f64 evalNewOps(Tensor x, Tensor target) {
	AutogradTape t = AutogradTape();
	VarNode h2 = t.rmsNorm(t.reshape(t.transpose(t.gelu(t.layerNorm(t.param(x)))), [2, 3]));
	return f64(t.crossEntropy(h2, t.add(t.param(target), t.softmax(h2))).value[0]);
}

f64 evalTied(Tensor x, Linear l1, Linear l2) {
	AutogradTape t = AutogradTape();
	return f64(t.sum(l2.forwardTape(t, l1.forwardTape(t, t.constant(x)))).value[0]);
}

f64 evalLayerLoss(ILayer layer, Tensor x, Tensor target) {
	AutogradTape t = AutogradTape();
	return f64(t.mseLoss(layer.forwardTape(t, t.constant(x)), t.constant(target)).value[0]);
}

void main() {
	// 1. Cross-tape VarNode identity check (===) + SiLU saturation backward
	AutogradTape t1 = AutogradTape(); AutogradTape t2 = AutogradTape();
	VarNode a1 = t1.param(Tensor.ones([2])); VarNode a2 = t2.param(Tensor.ones([2]));
	bool cCrossOp = false; try { t2.add(a1, a2); } catch (InvalidArgumentError e) { cCrossOp = true; }
	VarNode loss1 = t1.sum(a1);
	bool cCrossBwd = false; try { t2.backward(loss1); } catch (InvalidArgumentError e) { cCrossBwd = true; }
	AutogradTape satTape = AutogradTape(); Tensor satX = Tensor.zeros([2]); satX[0] = -100.0; satX[1] = 100.0;
	VarNode satN = satTape.param(satX); satTape.backward(satTape.sum(satTape.silu(satN)));
	Console.print(cCrossOp && cCrossBwd && satN.grad[0] == 0.0 && satN.grad[1] == 1.0);

	// 2. Finite-difference gradient check across all 15 TapeOp variants + tied-weight reuse
	Tensor x = Tensor.randn([3, 2], 11, 0.8); Tensor w = Tensor.randn([2, 2], 22, 0.6);
	Tensor b = Tensor.randn([2], 33, 0.3); Tensor target = Tensor.randn([3, 2], 44, 0.5);
	AutogradTape tape = AutogradTape(); VarNode wn = tape.param(w); VarNode bn = tape.param(b);
	tape.backward(tape.mseLoss(tape.silu(tape.add(tape.matMul(tape.constant(x), wn), bn)), tape.constant(target)));
	f32 eps = 1e-3; f64 maxErr = 0.0;
	for (i64 i = 0; i < w.elementCount; i += 1) {
		f32 o = w[i]; w[i] = o + eps; f64 lp = evalFullGraph(x, w, b, target);
		w[i] = o - eps; f64 lm = evalFullGraph(x, w, b, target); w[i] = o;
		f64 err = Math.absFloat(f64(wn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	for (i64 i = 0; i < b.elementCount; i += 1) {
		f32 o = b[i]; b[i] = o + eps; f64 lp = evalFullGraph(x, w, b, target);
		b[i] = o - eps; f64 lm = evalFullGraph(x, w, b, target); b[i] = o;
		f64 err = Math.absFloat(f64(bn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	Tensor nx = Tensor.randn([3, 2], 88, 0.7); Tensor nt = Tensor.full([2, 3], 0.2);
	AutogradTape ntape = AutogradTape(); VarNode nxn = ntape.param(nx); VarNode ntn = ntape.param(nt);
	VarNode nh2 = ntape.rmsNorm(ntape.reshape(ntape.transpose(ntape.gelu(ntape.layerNorm(nxn))), [2, 3]));
	ntape.backward(ntape.crossEntropy(nh2, ntape.add(ntn, ntape.softmax(nh2))));
	for (i64 i = 0; i < nx.elementCount; i += 1) {
		f32 o = nx[i]; nx[i] = o + eps; f64 lp = evalNewOps(nx, nt);
		nx[i] = o - eps; f64 lm = evalNewOps(nx, nt); nx[i] = o;
		f64 err = Math.absFloat(f64(nxn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	// Tied weights: two Linear layers sharing the exact same Tensor weight accumulate BOTH gradients on one VarNode.
	Tensor sharedW = Tensor.randn([2, 2], 707, 0.5);
	Linear tl1 = Linear(2, 2, sharedW, Tensor.zeros([2])); Linear tl2 = Linear(2, 2, sharedW, Tensor.zeros([2]));
	AutogradTape tiedTape = AutogradTape();
	tiedTape.backward(tiedTape.sum(tl2.forwardTape(tiedTape, tl1.forwardTape(tiedTape, tiedTape.constant(x)))));
	VarNode? swNode = tiedTape.paramNode(sharedW);
	Vector<VarNode> dedupNodes = tiedTape.paramNodesFor([sharedW, tl1.bias, sharedW, tl2.bias]);
	bool tiedOk = swNode != null && dedupNodes.length == 3;
	if (swNode != null) {
		for (i64 i = 0; i < sharedW.elementCount; i += 1) {
			f32 o = sharedW[i]; sharedW[i] = o + eps; f64 lp = evalTied(x, tl1, tl2);
			sharedW[i] = o - eps; f64 lm = evalTied(x, tl1, tl2); sharedW[i] = o;
			if (Math.absFloat(f64(swNode.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { tiedOk = false; }
		}
	}
	Console.print(maxErr < 5e-4 && tiedOk);

	// 3. ILayer & IOptimizer polymorphism: XOR training with AdamW + reordered-param identity check
	Tensor xorX = Tensor.zeros([4, 2]);
	xorX.setAt2D(1, 1, 1.0); xorX.setAt2D(2, 0, 1.0); xorX.setAt2D(3, 0, 1.0); xorX.setAt2D(3, 1, 1.0);
	Tensor xorY = Tensor.zeros([4, 1]); xorY.setAt2D(1, 0, 1.0); xorY.setAt2D(2, 0, 1.0);
	ILayer mlpLayer = MlpBlock(2, 8, 1, 1337); IOptimizer opt = AdamW(0.05, 0.9, 0.999, 1e-8, 0.0);
	f32 firstLoss = 0.0; f32 lastLoss = 0.0;
	for (i64 step = 0; step < 200; step += 1) {
		AutogradTape tr = AutogradTape();
		VarNode l = tr.mseLoss(mlpLayer.forwardTape(tr, tr.constant(xorX)), tr.constant(xorY));
		if (step == 0) { firstLoss = l.value[0]; }
		lastLoss = l.value[0]; tr.backward(l);
		Vector<VarNode> ps = tr.paramNodesFor(mlpLayer.parameters());
		opt.step(ps); opt.zeroGrad(ps);
	}
	Tensor fp = mlpLayer.forward(xorX);
	Console.print(lastLoss < firstLoss * 0.05 && lastLoss < 0.01 && fp.at2D(0, 0) < 0.2 && fp.at2D(1, 0) > 0.8 && fp.at2D(2, 0) > 0.8 && fp.at2D(3, 0) < 0.2);

	// Reordered parameter vectors produce identical AdamW and Sgd updates because state is keyed by Tensor identity (===).
	Tensor pa1 = Tensor.full([2], 1.0); Tensor pb1 = Tensor.full([2], -2.0); Tensor pa2 = pa1.clone(); Tensor pb2 = pb1.clone();
	AdamW oa1 = AdamW(0.1, 0.9, 0.999, 1e-8, 0.01); AdamW oa2 = AdamW(0.1, 0.9, 0.999, 1e-8, 0.01);
	Sgd os1 = Sgd(0.1, 0.8, 0.01); Sgd os2 = Sgd(0.1, 0.8, 0.01);
	Tensor sa1 = Tensor.full([2], 1.0); Tensor sb1 = Tensor.full([2], -2.0); Tensor sa2 = sa1.clone(); Tensor sb2 = sb1.clone();
	for (i64 step = 0; step < 3; step += 1) {
		AutogradTape ta1 = AutogradTape(); VarNode va1 = ta1.param(pa1); VarNode vb1 = ta1.param(pb1);
		va1.grad[0] = 0.5; va1.grad[1] = -0.3; vb1.grad[0] = -1.2; vb1.grad[1] = 0.7; oa1.step([va1, vb1]);
		AutogradTape ta2 = AutogradTape(); VarNode va2 = ta2.param(pa2); VarNode vb2 = ta2.param(pb2);
		va2.grad[0] = 0.5; va2.grad[1] = -0.3; vb2.grad[0] = -1.2; vb2.grad[1] = 0.7; oa2.step(step == 1 ? [vb2, va2] : [va2, vb2]);
		AutogradTape ts1 = AutogradTape(); VarNode vsa1 = ts1.param(sa1); VarNode vsb1 = ts1.param(sb1);
		vsa1.grad[0] = 0.5; vsa1.grad[1] = -0.3; vsb1.grad[0] = -1.2; vsb1.grad[1] = 0.7; os1.step([vsa1, vsb1]);
		AutogradTape ts2 = AutogradTape(); VarNode vsa2 = ts2.param(sa2); VarNode vsb2 = ts2.param(sb2);
		vsa2.grad[0] = 0.5; vsa2.grad[1] = -0.3; vsb2.grad[0] = -1.2; vsb2.grad[1] = 0.7; os2.step(step == 1 ? [vsb2, vsa2] : [vsa2, vsb2]);
	}
	Console.print(pa1 == pa2 && pb1 == pb2 && sa1 == sa2 && sb1 == sb2);

	// 4. RmsNormLayer & MultiHeadAttention implement ILayer with exact forwardTape gradients & causal zero-leakage
	bool cAdamB1 = false; try { AdamW(0.01, 1.0, 0.999, 1e-8, 0.0); } catch (InvalidArgumentError e) { cAdamB1 = true; }
	bool cAdamEps = false; try { AdamW(0.01, 0.9, 0.999, 0.0, 0.0); } catch (InvalidArgumentError e) { cAdamEps = true; }
	bool cLinShape = false; try { Linear(2, 3, Tensor.zeros([3, 2]), Tensor.zeros([3])); } catch (InvalidArgumentError e) { cLinShape = true; }
	bool cRmsEps = false; try { RmsNormLayer(4, 0.0); } catch (InvalidArgumentError e) { cRmsEps = true; }
	RmsNormLayer norm = RmsNormLayer(4); MultiHeadAttention mha = MultiHeadAttention(4, 2, 99, true);
	Tensor seq1 = Tensor.randn([3, 4], 501, 0.5); Tensor seq2 = seq1.clone();
	for (i64 d = 0; d < 4; d += 1) { seq2.setAt2D(2, d, 1e12); }
	Tensor out1 = mha.forward(norm.forward(seq1)); Tensor out2 = mha.forward(norm.forward(seq2));
	AutogradTape tCausal1 = AutogradTape(); Tensor tapeOut1 = mha.forwardTape(tCausal1, norm.forwardTape(tCausal1, tCausal1.constant(seq1))).value;
	AutogradTape tCausal2 = AutogradTape(); Tensor tapeOut2 = mha.forwardTape(tCausal2, norm.forwardTape(tCausal2, tCausal2.constant(seq2))).value;
	bool causalAndParityOk = true;
	for (i64 t = 0; t < 3; t += 1) {
		for (i64 d = 0; d < 4; d += 1) {
			if (Math.absFloat(f64(out1.at2D(t, d) - tapeOut1.at2D(t, d))) > 1e-5) { causalAndParityOk = false; }
			if (t < 2 && (Math.absFloat(f64(out1.at2D(t, d) - out2.at2D(t, d))) > 1e-6 || Math.absFloat(f64(tapeOut1.at2D(t, d) - tapeOut2.at2D(t, d))) > 1e-6)) { causalAndParityOk = false; }
		}
	}
	Tensor mhaTgt = Tensor.randn([3, 4], 601, 0.4);
	AutogradTape rmsT = AutogradTape(); rmsT.backward(rmsT.mseLoss(norm.forwardTape(rmsT, rmsT.constant(seq1)), rmsT.constant(mhaTgt)));
	VarNode? rmsWn = rmsT.paramNode(norm.weight);
	bool layerGradOk = rmsWn != null && norm.parameters().length == 1 && mha.parameters().length == 8;
	if (rmsWn != null) {
		for (i64 i = 0; i < norm.weight.elementCount; i += 1) {
			f32 o = norm.weight[i]; norm.weight[i] = o + eps; f64 lp = evalLayerLoss(norm, seq1, mhaTgt);
			norm.weight[i] = o - eps; f64 lm = evalLayerLoss(norm, seq1, mhaTgt); norm.weight[i] = o;
			if (Math.absFloat(f64(rmsWn.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { layerGradOk = false; }
		}
	}
	AutogradTape mhaT = AutogradTape(); mhaT.backward(mhaT.mseLoss(mha.forwardTape(mhaT, mhaT.constant(seq1)), mhaT.constant(mhaTgt)));
	VarNode? qWn = mhaT.paramNode(mha.qProj.weight);
	if (qWn == null) { layerGradOk = false; } else {
		for (i64 i = 0; i < 4; i += 1) {
			f32 o = mha.qProj.weight[i]; mha.qProj.weight[i] = o + eps; f64 lp = evalLayerLoss(mha, seq1, mhaTgt);
			mha.qProj.weight[i] = o - eps; f64 lm = evalLayerLoss(mha, seq1, mhaTgt); mha.qProj.weight[i] = o;
			if (Math.absFloat(f64(qWn.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { layerGradOk = false; }
		}
	}
	Tensor seq3 = Tensor.randn([2, 3, 4], 709, 0.6); Tensor tgt3 = Tensor.randn([2, 3, 4], 710, 0.4);
	Tensor fwd3 = norm.forward(seq3);
	AutogradTape rms3T = AutogradTape(); VarNode seq3N = rms3T.param(seq3);
	VarNode rms3Out = norm.forwardTape(rms3T, seq3N);
	bool rank3Ok = rms3Out.value.rank == 3 && rms3Out.value == fwd3;
	rms3T.backward(rms3T.mseLoss(rms3Out, rms3T.constant(tgt3)));
	VarNode? rms3Wn = rms3T.paramNode(norm.weight);
	if (rms3Wn == null) { rank3Ok = false; } else {
		for (i64 i = 0; i < norm.weight.elementCount; i += 1) {
			f32 o = norm.weight[i]; norm.weight[i] = o + eps; f64 lp = evalLayerLoss(norm, seq3, tgt3);
			norm.weight[i] = o - eps; f64 lm = evalLayerLoss(norm, seq3, tgt3); norm.weight[i] = o;
			if (Math.absFloat(f64(rms3Wn.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { rank3Ok = false; }
		}
		for (i64 i = 0; i < 4; i += 1) {
			f32 o = seq3[i]; seq3[i] = o + eps; f64 lp = evalLayerLoss(norm, seq3, tgt3);
			seq3[i] = o - eps; f64 lm = evalLayerLoss(norm, seq3, tgt3); seq3[i] = o;
			if (Math.absFloat(f64(seq3N.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { rank3Ok = false; }
		}
	}
	Console.print(cAdamB1 && cAdamEps && cLinShape && cRmsEps && causalAndParityOk && layerGradOk && rank3Ok);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_safetensors_and_gguf_codecs_and_malformed_rejections(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.ML.{DTypeTables, Gguf, ModelHeaders, Safetensors, Tensor};

const u32 TEST_GGUF_MAGIC = 0x46554747;

void main() {
	// 1. SafetensorsCodec encode/decode + consistent inspection API (tensors, findTensor, tensorBytes, tensorF32)
	Map<string, Tensor> tensors = Map<string, Tensor>();
	Tensor w = Tensor.randn([2, 3], 7, 1.0);
	Tensor b = Tensor.full([3], 0.25);
	tensors["bias"] = b;
	tensors["weight"] = w;
	Map<string, string> meta = Map<string, string>();
	meta["format"] = "pt";
	SafetensorsFile st = SafetensorsCodec.decode(SafetensorsCodec.encode(tensors, meta));
	Tensor wRead = st.tensorF32("weight");
	Tensor bRead = st.tensorF32("bias");
	SafetensorsEntry? stW = st.findTensor("weight");
	Console.print(st.length == 2 && st.tensors.length == 2 && stW != null && stW.shape.length == 2 && stW.byteSize == 24 && st.tensorBytes("weight").length == 24 && st.metadataValue("format") == "pt" && st.metadata["format"] == "pt" && wRead == w && bRead == b);

	// Malformed Safetensors: overlapping, OOB, duplicate tensor name, shape overflow -> FormatError
	string overlapJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[0,8]},\\"b\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[4,12]}}";
	ByteWriter badOv = ByteWriter();
	badOv.writeBytes(SafetensorsHeaderLen(u64(overlapJson.length)).encode()); badOv.writeString(overlapJson);
	for (i64 k = 0; k < 12; k += 1) { badOv.writeU8(0); }
	bool cOv = false; try { SafetensorsCodec.decode(badOv.toMemoryRange()); } catch (FormatError e) { cOv = true; }

	string oobJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[0,8]}}";
	ByteWriter badOob = ByteWriter();
	badOob.writeBytes(SafetensorsHeaderLen(u64(oobJson.length)).encode()); badOob.writeString(oobJson); badOob.writeU32LE(0);
	bool cOob = false; try { SafetensorsCodec.decode(badOob.toMemoryRange()); } catch (FormatError e) { cOob = true; }

	string dupJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1],\\"data_offsets\\":[0,4]},\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1],\\"data_offsets\\":[4,8]}}";
	ByteWriter badDup = ByteWriter();
	badDup.writeBytes(SafetensorsHeaderLen(u64(dupJson.length)).encode()); badDup.writeString(dupJson); badDup.writeU64LE(0);
	bool cStDup = false; try { SafetensorsCodec.decode(badDup.toMemoryRange()); } catch (FormatError e) { cStDup = true; }

	string bigShapeJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1000000,1000000],\\"data_offsets\\":[0,4]}}";
	ByteWriter badBig = ByteWriter();
	badBig.writeBytes(SafetensorsHeaderLen(u64(bigShapeJson.length)).encode()); badBig.writeString(bigShapeJson); badBig.writeU32LE(0);
	bool cStBig = false; try { SafetensorsCodec.decode(badBig.toMemoryRange()); } catch (FormatError e) { cStBig = true; }
	Map<string, Tensor> badMetaName = Map<string, Tensor>(); badMetaName["__metadata__"] = b;
	bool cReservedMeta = false; try { SafetensorsCodec.encode(badMetaName); } catch (InvalidArgumentError e) { cReservedMeta = true; }
	Console.print(cOv && cOob && cStDup && cStBig && cReservedMeta);

	// 2. GgufCodec v3 round-trip (consistent (tensors, metadata, alignment) arg order + tensorF32 + shape)
	Map<string, string> gMeta = Map<string, string>();
	gMeta["general.architecture"] = "llama";
	gMeta["general.name"] = "tiny-test";
	MemoryRange<u8> gguf32 = GgufCodec.encode(tensors, gMeta, 32);
	GgufFile gf32 = GgufCodec.decode(gguf32);
	MemoryRange<u8> gguf64 = GgufCodec.encode(tensors, gMeta, 64);
	GgufFile gf64 = GgufCodec.decode(gguf64);
	bool cAlign0 = false; try { GgufCodec.encode(tensors, gMeta, 0); } catch (InvalidArgumentError e) { cAlign0 = true; }
	bool cAlign48 = false; try { GgufCodec.encode(tensors, gMeta, 48); } catch (InvalidArgumentError e) { cAlign48 = true; }
	bool metaArchOk = false;
	GgufValue? archVal = gf32.metadataValue("general.architecture");
	if (archVal != null) {
		switch (archVal) {
			case GgufValue.String(s): metaArchOk = s == "llama";
			default: metaArchOk = false;
		}
	}
	GgufTensorInfo? gfWInfo = gf32.findTensor("weight");
	MemoryRange<u8> rawW32 = gf32.tensorBytes("weight");
	MemoryRange<u8> rawW64 = gf64.tensorBytes("weight");
	Tensor gfW = gf32.tensorF32("weight");
	Console.print(gf32.length == 2 && gf32.version == 3 && gf32.alignment == 32 && gf64.alignment == 64 && gf64.metadataKvCount == 3 && gf64.dataOffset % 64 == 0 && gfWInfo != null && gfWInfo.shape.length == 2 && gfW == w && rawW32 == rawW64 && rawW32.length == 24 && metaArchOk && cAlign0 && cAlign48);

	// 3. GGUF malformed rejections: bad magic, truncated, invalid general.alignment, dup name, unaligned & overlapping offsets
	MemoryRange<u8> badMagic = MemoryRange.allocate<u8>(gguf32.length);
	badMagic.copyFrom(gguf32); badMagic[0] = 0;
	bool cMagic = false; try { GgufCodec.decode(badMagic); } catch (FormatError e) { cMagic = true; }
	bool cTrunc = false; try { GgufCodec.decode(gguf32.slice(0, gguf32.length - 4)); } catch (FormatError e) { cTrunc = true; }

	ByteWriter badAl = ByteWriter(); badAl.writeBytes(GgufHeader(TEST_GGUF_MAGIC, 3, 0, 1).encode());
	badAl.writeU64LE(17); badAl.writeString("general.alignment"); badAl.writeU32LE(u32(GgufValueType.UInt32)); badAl.writeU32LE(30);
	bool cBadAl = false; try { GgufCodec.decode(badAl.toMemoryRange()); } catch (FormatError e) { cBadAl = true; }

	ByteWriter gDup = ByteWriter(); gDup.writeBytes(GgufHeader(TEST_GGUF_MAGIC, 3, 2, 0).encode());
	for (i64 k = 0; k < 2; k += 1) { gDup.writeU64LE(1); gDup.writeString("t"); gDup.writeU32LE(1); gDup.writeU64LE(1); gDup.writeU32LE(0); gDup.writeU64LE(u64(k * 32)); }
	while (gDup.length < 128) { gDup.writeU8(0); }
	bool cGDup = false; try { GgufCodec.decode(gDup.toMemoryRange()); } catch (FormatError e) { cGDup = true; }

	ByteWriter gUnal = ByteWriter(); gUnal.writeBytes(GgufHeader(TEST_GGUF_MAGIC, 3, 1, 0).encode());
	gUnal.writeU64LE(1); gUnal.writeString("t"); gUnal.writeU32LE(1); gUnal.writeU64LE(1); gUnal.writeU32LE(0); gUnal.writeU64LE(4);
	while (gUnal.length < 128) { gUnal.writeU8(0); }
	bool cGUnal = false; try { GgufCodec.decode(gUnal.toMemoryRange()); } catch (FormatError e) { cGUnal = true; }

	ByteWriter gOv = ByteWriter(); gOv.writeBytes(GgufHeader(TEST_GGUF_MAGIC, 3, 2, 0).encode());
	gOv.writeU64LE(1); gOv.writeString("a"); gOv.writeU32LE(1); gOv.writeU64LE(2); gOv.writeU32LE(0); gOv.writeU64LE(0);
	gOv.writeU64LE(1); gOv.writeString("b"); gOv.writeU32LE(1); gOv.writeU64LE(2); gOv.writeU32LE(0); gOv.writeU64LE(0);
	while (gOv.length < 128) { gOv.writeU8(0); }
	bool cGOv = false; try { GgufCodec.decode(gOv.toMemoryRange()); } catch (FormatError e) { cGOv = true; }
	Console.print(cMagic && cTrunc && cBadAl && cGDup && cGUnal && cGOv);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_ml_gpu_kernels_compile_across_targets(self):
        self._verify_gpu_kernel_file(
            ROOT / "stdlib" / "ML" / "MlKernels.btrc",
            ("mlMatMul", "mlReluCompute", "mlSaxpyCompute"),
        )


if __name__ == "__main__":
    unittest.main()
