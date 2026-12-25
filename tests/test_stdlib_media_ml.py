"""Tests for `Library.Image`, with its kernels for a GPU.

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
import Library.Image.{Color, ColorSpace, ICCProfile, Image, ImageHeaders, PixelFormat, TransferFunction};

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
	f32x3 backPQ = ColorSpace.Rec2020PQ.convert(ColorSpace.SRGB.convert(sample, ColorSpace.Rec2020PQ), ColorSpace.SRGB);
	f32x3x3 idM = f32x3x3(1.0);
	f32x3x3 p3Mat = ColorSpace.LinearSRGB.matrixTo(ColorSpace.LinearDisplayP3);
	f32x3x3 invP3 = ColorSpace.LinearDisplayP3.matrixTo(ColorSpace.LinearSRGB);
	f32x3 rtVec = (invP3 * p3Mat) * sample;
	bool matOpsOk = (idM * idM) == idM && near(f64(rtVec.x), f64(sample.x), 1e-4) && near(f64(rtVec.y), f64(sample.y), 1e-4);
	Console.print(matOpsOk && near(f64(backP3.x), f64(sample.x), 1e-4) && near(f64(backP3.y), f64(sample.y), 1e-4) && near(f64(backP3.z), f64(sample.z), 1e-4));
	Console.print(near(f64(back2020.x), f64(sample.x), 1e-4) && near(f64(backPro.y), f64(sample.y), 1e-4) && near(f64(backPQ.z), f64(sample.z), 1e-4));

	// Bradford D50->D65 + degenerate/NaN rejection
	f32x3 d65w = ColorSpace.ProPhotoRGB.gamut.toXYZ * f32x3(1.0, 1.0, 1.0);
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
	i64 totalICC = descOff + descSize;
	ByteWriter icc = ByteWriter(totalICC);
	icc.write(ICCProfileHeader(profileSize = u32(totalICC), cmmType = 0x6170706C, tagCount = 1));
	icc.write(ICCTagRecord(0x64657363, u32(descOff), u32(descSize)));
	icc.writeU32BE(0x64657363); icc.writeU32BE(0); icc.writeU32BE(u32(descTxt.length + 1));
	icc.writeString(descTxt); icc.writeU8(0);
	MemoryRange<u8> iccBytes = icc.toMemoryRange();
	ICCProfile parsedICC = ICCProfile.parse(iccBytes);
	ColorSpace? inferred = parsedICC.inferColorSpace();
	Console.print(parsedICC.tagCount == 1 && parsedICC.tagAt(0).signature == 0x64657363 && parsedICC.colorSpaceTag == "RGB " && parsedICC.description == "Display P3" && inferred != null && inferred == ColorSpace.DisplayP3);

	MemoryRange<u8> overlapICC = MemoryRange.allocate<u8>(iccBytes.length);
	overlapICC.copyFrom(iccBytes);
	overlapICC[139] = 136;
	bool badTagOff = false;
	try { ICCProfile.parse(overlapICC); } catch (FormatError e) { badTagOff = true; }
	bool badAcsp = false;
	iccBytes[36] = 0;
	try { ICCProfile.parse(iccBytes); } catch (FormatError e) { badAcsp = true; }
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
	try { PNGCodec.decode(bigPNG, 1024); } catch (FormatError e) { caughtBomb = true; }
	MemoryRange<u8> badAdler = MemoryRange.allocate<u8>(adaptivePNG.length);
	badAdler.copyFrom(adaptivePNG);
	i64 idatCrcOff = badAdler.length - 16;
	badAdler[idatCrcOff - 1] = badAdler[idatCrcOff - 1] ^ 1;
	i64 idatStart = 8 + 25 + 13;
	Bytes.writeU32BE(badAdler, idatCrcOff, CRC32.compute(badAdler.subrange(idatStart + 4, idatCrcOff - (idatStart + 4))));
	Image unsure = PNGCodec.decode(badAdler);
	bool toldAdler = unsure.problem != null && unsure.completeRows == 0;
	Console.print(caughtCrc && toldTrunc && caughtBomb && toldAdler);

	// Indexed 16x16 PNG raw=272B <= 512B cap, decoded RGBA8=1024B > 512B cap MUST throw FormatError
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
	try { PNGCodec.decode(idxPNG.toMemoryRange(), 512); } catch (FormatError e) { caughtIdxCap = true; }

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

    def test_qoi_codec_and_typed_exif_le_be_parsing(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.Image.{Color, ColorSpace, Exif, ExifTables, Image, ImageHeaders, PixelFormat, QOICodec};

MemoryRange<u8> buildTestExif(bool bigEndian) {
	ByteWriter b = ByteWriter(160);
	if (bigEndian) {
		b.writeString("MM"); b.writeU16BE(42); b.writeU32BE(8);
		b.writeU16BE(4);
		b.writeU16BE(0x010F); b.writeU16BE(2); b.writeU32BE(6); b.writeU32BE(64);
		b.writeU16BE(0x0112); b.writeU16BE(3); b.writeU32BE(1); b.writeU16BE(6); b.writeU16BE(0);
		b.writeU16BE(0x8769); b.writeU16BE(4); b.writeU32BE(1); b.writeU32BE(80);
		b.writeU16BE(0x8825); b.writeU16BE(4); b.writeU32BE(1); b.writeU32BE(136);
		b.writeU32BE(0);
	} else {
		b.writeString("II"); b.writeU16LE(42); b.writeU32LE(8);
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
	MemoryRange<u8> qoiBytes = QOICodec.encode(img);
	Image qoiDec = QOICodec.decode(qoiBytes);
	Console.print(qoiDec.width == 16 && qoiDec.height == 12 && qoiDec.bytes == img.bytes);

	Image rgb = Image.allocate(8, 6, PixelFormat.RGB8, ColorSpace.LinearSRGB);
	for (i64 y = 0; y < 6; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			rgb.setColorAt(x, y, Color(u8(x * 31), u8(y * 41), u8((x + y) * 19)));
		}
	}
	Image rgbDec = QOICodec.decode(QOICodec.encode(rgb));
	Console.print(rgbDec.format == PixelFormat.RGB8 && rgbDec.colorSpace == ColorSpace.LinearSRGB && rgbDec.bytes == rgb.bytes);

	// QOI_OP_RUN updates hash table slot 53 for (0,0,0,255); trailing bytes are a problem; reject overrun, bad magic
	ByteWriter runIdx = ByteWriter(); runIdx.write(QOIHeader(width = 2, height = 1));
	runIdx.writeU8(0xC0); runIdx.writeU8(53); runIdx.writeU64BE(1);
	Color atQr1 = QOICodec.decode(runIdx.toMemoryRange()).colorAt(1, 0); u8 qr1 = atQr1.r; u8 qg1 = atQr1.g; u8 qb1 = atQr1.b; u8 qa1 = atQr1.a;

	ByteWriter trailing = ByteWriter(); trailing.write(QOIHeader(width = 1, height = 1));
	trailing.writeU8(0xC0); trailing.writeU8(0x00); trailing.writeU64BE(1);
	bool caughtTrail = QOICodec.decode(trailing.toMemoryRange()).problem != null;

	ByteWriter overRun = ByteWriter(); overRun.write(QOIHeader(width = 1, height = 1));
	overRun.writeU8(0xC2); overRun.writeU64BE(1);
	bool caughtOverRun = false; try { QOICodec.decode(overRun.toMemoryRange()); } catch (FormatError e) { caughtOverRun = true; }

	bool badQOI = false; qoiBytes[0] = 0;
	try { QOICodec.decode(qoiBytes); } catch (FormatError e) { badQOI = true; }
	Console.print(qr1 == 0 && qg1 == 0 && qb1 == 0 && qa1 == 255 && caughtTrail && caughtOverRun && badQOI);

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
	ByteWriter cyc = ByteWriter(); cyc.writeString("II"); cyc.writeU16LE(42); cyc.writeU32LE(8);
	cyc.writeU16LE(1); cyc.writeU16LE(0x8769); cyc.writeU16LE(4); cyc.writeU32LE(1); cyc.writeU32LE(8); cyc.writeU32LE(0);
	bool caughtCycle = false; try { ExifReader.parse(cyc.toMemoryRange()); } catch (FormatError e) { caughtCycle = true; }

	ByteWriter badSub = ByteWriter(); badSub.writeString("II"); badSub.writeU16LE(42); badSub.writeU32LE(8);
	badSub.writeU16LE(1); badSub.writeU16LE(0x8769); badSub.writeU16LE(4); badSub.writeU32LE(1); badSub.writeU32LE(4); badSub.writeU32LE(0);
	bool caughtSubLow = false; try { ExifReader.parse(badSub.toMemoryRange()); } catch (FormatError e) { caughtSubLow = true; }
	Console.print(caughtCycle && caughtSubLow);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_data_driven_raw_demosaic(self):
        lines = self._run(["Library.Core", "Library.Image"], """
import Library.Image.{CFAPattern, ColorSpace, Image, PixelFormat, RawImage};

void main() {
	// CameraColorProfile & RawImage validation: overflow dims, NaN black/white levels, white<=black, negative WB gains
	CameraColorProfile linProf = CameraColorProfile.linearSRGB(0.0, 65535.0);
	MemoryRange<u16> tiny = MemoryRange.allocate<u16>(16);
	bool rOom = false; try { RawImage(65536, 65536, CFAPattern.RGGB, tiny, linProf); } catch (OutOfMemory e) { rOom = true; }
	bool rNan = false; try { CameraColorProfile(f32(Math.nan()), 65535.0, f32x3x3(1.0)); } catch (InvalidArgumentError e) { rNan = true; }
	bool rWb = false; try { RawImage(4, 4, CFAPattern.RGGB, tiny, linProf, f32x3(-1.0, 1.0, 1.0)); } catch (InvalidArgumentError e) { rWb = true; }
	Console.print(rOom && rNan && rWb && cfaTileWidth(CFAPattern.RGGB) == 2 && cfaTileWidth(CFAPattern.XTrans6x6) == 6);

	// Bayer RGGB 12x12 synthetic gray sensor -> Malvar-He-Cutler demosaic (LinearSRGB & LinearDisplayP3)
	i64 w = 12;
	i64 h = 12;
	MemoryRange<u16> samples = MemoryRange.allocate<u16>(w * h);
	samples.fill(32768);
	RawImage rawGray = RawImage(w, h, CFAPattern.RGGB, samples, linProf);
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
			redRaw[y * w + x] = cfaChannelAt(CFAPattern.RGGB, x, y) == CFAChannel.Red ? u16(52428) : u16(0);
		}
	}
	CameraColorProfile customProf = CameraColorProfile.fromCameraToLinearSRGB(0.0, 65535.0, f32x3x3(1.0));
	f32x4 redPx = RawImage(w, h, CFAPattern.RGGB, redRaw, customProf).demosaic().pixelAt(6, 6);
	f32x4 xtPx = RawImage(w, h, CFAPattern.XTrans6x6, samples, linProf).demosaic().pixelAt(6, 6);
	bool bayerCellsOk = cfaChannelAt(CFAPattern.RGGB, 0, 0) == CFAChannel.Red && cfaChannelAt(CFAPattern.RGGB, 1, 1) == CFAChannel.Blue
		&& cfaChannelAt(CFAPattern.BGGR, 0, 0) == CFAChannel.Blue && cfaChannelAt(CFAPattern.BGGR, 1, 1) == CFAChannel.Red
		&& cfaChannelAt(CFAPattern.GRBG, 1, 0) == CFAChannel.Red && cfaChannelAt(CFAPattern.GRBG, 0, 1) == CFAChannel.Blue
		&& cfaChannelAt(CFAPattern.GBRG, 1, 0) == CFAChannel.Blue && cfaChannelAt(CFAPattern.GBRG, 0, 1) == CFAChannel.Red
		&& cfaChannelAt(CFAPattern.RGGB, -1, -1) == CFAChannel.Blue;
	Console.print(bayerCellsOk && redPx.r > 0.75 && redPx.g < 0.05 && redPx.b < 0.05 && Math.absFloat(f64(xtPx.g) - 0.5) < 1e-3);
}
""")
        self.assertEqual(lines, ["true"] * 3)

    def test_image_gpu_kernels_compile_across_targets(self):
        self._verify_gpu_kernel_file(
            ROOT / "stdlib" / "Image" / "ImageKernels.btrc",
            ("imageColorMatrix3x3", "imageLinearToSRGB"),
        )
