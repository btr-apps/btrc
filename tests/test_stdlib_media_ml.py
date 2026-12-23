"""Comprehensive tests for `Library.Media` and `Library.ML` (including GPU kernel verification and Round-2 soundness regressions).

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
from test_gpu import (  # noqa: E402
    find_oracle,
    in_sandbox,
    verify_cuda_syntax,
    verify_dxil,
    verify_dxil_live,
    verify_metal_live,
    verify_spirv,
)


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
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.stdout.splitlines()

    def _verify_gpu_kernel_file(self, src_path: Path, expect_fns: tuple[str, ...]) -> None:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"Gpu_{src_path.stem}_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n")
        (pkg / src_path.name).write_text(src_path.read_text())
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            with self.subTest(kernel=src_path.name, target=tgt):
                res = build(pkg, self._store, jobs=2, target=tgt)
                self.assertEqual(res.diagnostics, [], res.diagnostics)
                self.assertEqual(len(res.outputs), 1)
                out = res.outputs[0]
                if tgt == "metal":
                    msl = Path(out).read_text()
                    self.assertIn("#include <metal_stdlib>", msl)
                    for fn in expect_fns:
                        self.assertIn(fn, msl)
                    verify_metal_live(out, tuple(f"{pkg.name}_q{src_path.stem}_q{fn}" for fn in expect_fns))
                elif tgt == "wgsl":
                    wgsl = Path(out).read_text()
                    self.assertIn("@compute @workgroup_size(64)", wgsl)
                    for fn in expect_fns:
                        self.assertIn(fn, wgsl)
                    if naga and not in_sandbox():
                        p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, f"{p.stdout}\n{p.stderr}\n---\n{wgsl}")
                elif tgt == "cuda":
                    verify_cuda_syntax(out)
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
                    raw = Path(out).read_bytes()
                    info = verify_dxil(raw)
                    verify_dxil_live(raw, info["bc"])


class TestStdlibMedia(_SharedStoreTestCase):
    def test_color_spaces_transfers_oklab_icc_and_exr_header(self):
        lines = self._run(["Library.Core", "Library.Media"], """
import Library.Core.Bytes.Bytes;
import Library.Media.{Color, ColorTables, Image, ImageHeaders, PixelTables};

bool near(f64 a, f64 b, f64 tol) {
	return Math.absFloat(a - b) < tol;
}

void main() {
	// PixelTables metadata check
	Console.print(pixelFormatBytesPerPixel(PixelFormat.RGBA8) == 4 && pixelFormatBytesPerPixel(PixelFormat.RGBA32F) == 16 && pixelFormatIsFloat(PixelFormat.RGBA16F) && !pixelFormatHasAlpha(PixelFormat.RGB8));

	// Transfer function round-trips + NaN preservation (Major #7)
	bool tfOk = true;
	for (i64 i = 0; i <= 10; i += 1) {
		f64 x = f64(i) * 0.1;
		if (!near(Color.linearToSrgb(Color.srgbToLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(Color.linearToRec2020(Color.rec2020ToLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(Color.linearToPq(Color.pqToLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(Color.linearToHlg(Color.hlgToLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(Color.linearToAdobeRgb(Color.adobeRgbToLinear(x)), x, 1e-6)) { tfOk = false; }
		if (!near(Color.linearToProPhoto(Color.proPhotoToLinear(x)), x, 1e-6)) { tfOk = false; }
	}
	f64 nan64 = Math.nan();
	if (!Math.isNaN(Color.pqToLinear(nan64)) || !Math.isNaN(Color.linearToPq(nan64)) || !Math.isNaN(Color.hlgToLinear(nan64)) || !Math.isNaN(Color.linearToHlg(nan64))) { tfOk = false; }
	if (!near(Color.linearToPq(0.01), 0.508078, 1e-4)) { tfOk = false; }
	Console.print(tfOk);

	// Gamut round-trips + operator * / operator ==
	f32x3 sample = f32x3(0.65, 0.35, 0.20);
	f32x3 backP3 = Color.convertTriplet(Color.convertTriplet(sample, ColorSpace.SRGB, ColorSpace.DisplayP3), ColorSpace.DisplayP3, ColorSpace.SRGB);
	f32x3 back2020 = Color.convertTriplet(Color.convertTriplet(sample, ColorSpace.SRGB, ColorSpace.Rec2020), ColorSpace.Rec2020, ColorSpace.SRGB);
	f32x3 backPro = Color.convertTriplet(Color.convertTriplet(sample, ColorSpace.SRGB, ColorSpace.ProPhotoRGB), ColorSpace.ProPhotoRGB, ColorSpace.SRGB);
	f32x3 backPq = Color.convertTriplet(Color.convertTriplet(sample, ColorSpace.SRGB, ColorSpace.Rec2020PQ), ColorSpace.Rec2020PQ, ColorSpace.SRGB);
	ColorMatrix3x3 idM = ColorMatrix3x3.identity();
	bool matOpsOk = (idM * idM) == idM;
	Console.print(matOpsOk && near(f64(backP3.x), f64(sample.x), 1e-4) && near(f64(backP3.y), f64(sample.y), 1e-4) && near(f64(backP3.z), f64(sample.z), 1e-4));
	Console.print(near(f64(back2020.x), f64(sample.x), 1e-4) && near(f64(backPro.y), f64(sample.y), 1e-4) && near(f64(backPq.z), f64(sample.z), 1e-4));

	// Bradford D50->D65 + degenerate/NaN rejection (Major #6)
	f32x3 d65w = ColorMatrix3x3.toXyzD65(ColorSpace.ProPhotoRGB).apply(f32x3(1.0, 1.0, 1.0));
	bool badBradZero = false;
	try { ColorMatrix3x3.bradfordAdapt(f32x3(0.0, 0.0, 0.0), f32x3(0.95, 1.0, 1.08)); } catch (InvalidArgumentError e) { badBradZero = true; }
	bool badBradNan = false;
	try { ColorMatrix3x3.bradfordAdapt(f32x3(f32(Math.nan()), 1.0, 1.0), f32x3(0.95, 1.0, 1.08)); } catch (InvalidArgumentError e) { badBradNan = true; }
	Console.print(badBradZero && badBradNan && near(f64(d65w.x), 0.95046, 5e-4) && near(f64(d65w.y), 1.0, 5e-4) && near(f64(d65w.z), 1.08883, 5e-4));

	// Oklab perceptual round-trip + neutral gray achromaticity
	f32x3 labGray = Color.rgbToOklab(f32x3(0.5, 0.5, 0.5));
	f32x3 rgbCol = Color.oklabToRgb(Color.rgbToOklab(f32x3(0.7, 0.25, 0.1)));
	Console.print(near(f64(labGray.y), 0.0, 1e-5) && near(f64(labGray.z), 0.0, 1e-5) && near(f64(rgbCol.x), 0.7, 1e-5) && near(f64(rgbCol.y), 0.25, 1e-5) && near(f64(rgbCol.z), 0.1, 1e-5));

	// ImageBuffer.convertColorSpace full pipeline round-trip
	ImageBuffer img = ImageBuffer.allocateRGBA32F(2, 2, ColorSpace.SRGB);
	img.setPixelF32(0, 0, f32x4(0.8, 0.4, 0.2, 0.75));
	ImageBuffer conv = Color.convertColorSpace(Color.convertColorSpace(img, ColorSpace.Oklab), ColorSpace.SRGB);
	f32x4 p0 = conv.getPixelF32(0, 0);
	Console.print(near(f64(p0.r), 0.8, 1e-4) && near(f64(p0.g), 0.4, 1e-4) && near(f64(p0.b), 0.2, 1e-4) && near(f64(p0.a), 0.75, 1e-6));

	// Minimal ICC profile parse + tag-table overlap rejection (Major #5) + bad 'acsp' rejection
	string descTxt = "Display P3";
	i64 descOff = 144;
	i64 descSize = 12 + descTxt.length + 1;
	i64 totalIcc = descOff + descSize;
	ByteBuffer icc = ByteBuffer(totalIcc);
	IccProfileHeader ih = IccProfileHeader(u32(totalIcc), 0x6170706C, 0x04300000, 0x6D6E7472, 0x52474220, 0x58595A20, 2026, 1, 1, 0, 0, 0, 0x61637370);
	icc.writeBytes(ih.encode());
	for (i64 k = 40; k < 128; k += 1) { icc.pushU8(0); }
	icc.writeU32BE(1); // 1 tag
	icc.writeBytes(IccTagRecord(0x64657363, u32(descOff), u32(descSize)).encode());
	icc.writeU32BE(0x64657363); icc.writeU32BE(0); icc.writeU32BE(u32(descTxt.length + 1));
	icc.writeString(descTxt); icc.pushU8(0);
	MemoryRange<u8> iccBytes = icc.toMemoryRange();
	IccProfile parsedIcc = IccProfile.parse(iccBytes);
	ColorSpace? inferred = parsedIcc.inferColorSpace();
	Console.print(parsedIcc.colorSpaceTag == "RGB " && parsedIcc.description == "Display P3" && inferred != null && inferred == ColorSpace.DisplayP3);

	// ICC tag offset inside tag table (136 < 132 + 12 = 144) rejected (Major #5)
	MemoryRange<u8> overlapIcc = MemoryRange.allocate<u8>(iccBytes.length);
	overlapIcc.copyFrom(iccBytes);
	overlapIcc[139] = 136; // tag offset low byte -> 136
	bool badTagOff = false;
	try { IccProfile.parse(overlapIcc); } catch (FormatError e) { badTagOff = true; }
	bool badAcsp = false;
	iccBytes[36] = 0;
	try { IccProfile.parse(iccBytes); } catch (FormatError e) { badAcsp = true; }
	Console.print(badTagOff && badAcsp);

	// ExrHeader valid & bad-magic check
	MemoryRange<u8> exrRaw = ExrHeader(20000630, 2).encode();
	ExrHeader exrDec = ExrHeader.decode(exrRaw, 0);
	bool badExr = false;
	exrRaw[0] = 0;
	try { ExrHeader.decode(exrRaw, 0); } catch (FormatError e) { badExr = true; }
	Console.print(exrDec.magic == 20000630 && exrDec.versionField == 2 && badExr);
}
""")
        self.assertEqual(lines, ["true"] * 10)

    def test_image_buffer_geometry_resampling_and_mipmaps(self):
        lines = self._run(["Library.Core", "Library.Media"], """
import Library.Core.Bytes.CodecOps;
import Library.Media.{ColorTables, Image, PixelTables};

void main() {
	// Overflow-safe & maxBytes<=0 rejection (Major #8) + unvalidated ctor rejection (Blocker #5)
	bool caughtOom = false;
	try { ImageBuffer.checkedByteSize(65536, 65536, 16); } catch (OutOfMemory e) { caughtOom = true; }
	bool caughtMaxZero = false;
	try { ImageBuffer.checkedByteSize(4, 4, 4, 0); } catch (InvalidArgumentError e) { caughtMaxZero = true; }
	bool caughtBadCtor = false;
	try { ImageBuffer(4, 4, PixelFormat.RGBA8, ColorSpace.SRGB, MemoryRange.allocate<u8>(8), MemoryRange.allocate<f32>(0)); } catch (InvalidArgumentError e) { caughtBadCtor = true; }
	Console.print(caughtOom && caughtMaxZero && caughtBadCtor);

	// RGBA16F via CodecOps RNE (subnormal check) & BGRA8 switch path
	ImageBuffer hf = ImageBuffer.allocate(2, 2, PixelFormat.RGBA16F, ColorSpace.LinearSRGB);
	hf.setPixelF32(1, 0, f32x4(1.5, 0.25, 0.0, 1.0));
	f32x4 gotHf = hf.getPixelF32(1, 0);
	u16 subBits = CodecOps.f32ToF16Bits(f32(Math.pow(2.0, -24.0)));
	ImageBuffer bgra = ImageBuffer.allocate(2, 1, PixelFormat.BGRA8, ColorSpace.SRGB);
	bgra.setPixelRGBA8(1, 0, 11, 22, 33, 240);
	var (br, bg, bb, ba) = bgra.getPixelRGBA8(1, 0);
	Console.print(subBits == 1 && br == 11 && bg == 22 && bb == 33 && ba == 240 && Math.absFloat(f64(gotHf.r) - 1.5) < 1e-3 && Math.absFloat(f64(gotHf.g) - 0.25) < 1e-3);

	// Geometry: lossless RGBA16 crop/rotate preserves exact 16-bit samples (Major #8) + RGBA8 checks
	ImageBuffer g = ImageBuffer.allocateRGBA8(4, 2);
	g.setPixelRGBA8(0, 0, 10, 20, 30, 255);
	g.setPixelRGBA8(3, 1, 200, 150, 100, 255);
	ImageBuffer rot = g.rotate90CW();
	var (r1, g1, b1, _) = rot.getPixelRGBA8(1, 0);
	var (r2, g2, b2, _) = rot.rotate270CW().getPixelRGBA8(3, 1);
	ImageBuffer cropped = g.crop(2, 0, 2, 2);
	var (cr, _, _, _) = cropped.getPixelRGBA8(1, 1);
	ImageBuffer u16Img = ImageBuffer.allocate(2, 2, PixelFormat.RGBA16, ColorSpace.SRGB);
	CodecOps.write_u16_le(u16Img.bytes, 0, 1);
	CodecOps.write_u16_le(u16Img.bytes, 2, 65534);
	ImageBuffer u16Rot = u16Img.rotate90CW();
	u16 rotR = CodecOps.read_u16_le(u16Rot.bytes, 1 * 8);
	u16 rotG = CodecOps.read_u16_le(u16Rot.bytes, 1 * 8 + 2);
	Console.print(rot.width == 2 && rot.height == 4 && r1 == 10 && g1 == 20 && b1 == 30 && r2 == 200 && g2 == 150 && b2 == 100 && cr == 200 && rotR == 1 && rotG == 65534 && g.pixelCount == 8 && g.strideBytes == 16);

	// Bilinear & Lanczos-3 resampling preserve constant field accurately
	ImageBuffer solid = ImageBuffer.allocateRGBA32F(8, 8);
	for (i64 y = 0; y < 8; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			solid.setPixelF32(x, y, f32x4(0.4, 0.6, 0.8, 1.0));
		}
	}
	f32x4 pb = solid.resizeBilinear(5, 3).getPixelF32(2, 1);
	f32x4 pl = solid.resizeLanczos3(6, 5).getPixelF32(3, 2);
	Console.print(Math.absFloat(f64(pb.r) - 0.4) < 1e-5 && Math.absFloat(f64(pl.g) - 0.6) < 1e-4 && Math.absFloat(f64(pl.b) - 0.8) < 1e-4);

	// Mipmaps: 8x4 -> [8x4, 4x2, 2x1, 1x1]
	ImageBuffer mipSrc = ImageBuffer.allocateRGBA32F(8, 4);
	for (i64 y = 0; y < 4; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			f32 v = (x < 4) ? 0.2 : 0.8;
			mipSrc.setPixelF32(x, y, f32x4(v, v, v, 1.0));
		}
	}
	Vector<ImageBuffer> mips = mipSrc.generateMipmaps();
	f32x4 top = mips.get(3).getPixelF32(0, 0);
	Console.print(mips.length == 4 && mips.get(3).width == 1 && mips.get(3).height == 1 && Math.absFloat(f64(top.r) - 0.5) < 1e-5);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_png_codec_all_filters_formats_python_interop_and_security(self):
        lines = self._run(["Library.Core", "Library.Media"], """
import Library.Core.Bytes.{Bytes, CRC32, CodecOps};
import Library.Core.Compression.Zlib;
import Library.Media.{ColorTables, Image, ImageHeaders, PixelTables, PngCodec};

void appendChunk(ByteBuffer out, u32 ctype, MemoryRange<u8> payload) {
	out.writeBytes(PngChunkHeader(u32(payload.length), ctype).encode());
	out.writeBytes(payload);
	CRC32 c = CRC32(false);
	ByteBuffer tb = ByteBuffer(4);
	tb.writeU32BE(ctype);
	c.update(tb.toMemoryRange());
	c.update(payload);
	out.writeU32BE(c.finish());
}

void main() {
	ImageBuffer rgba = ImageBuffer.allocate(11, 9, PixelFormat.RGBA8, ColorSpace.SRGB);
	for (i64 y = 0; y < 9; y += 1) {
		for (i64 x = 0; x < 11; x += 1) {
			rgba.setPixelRGBA8(x, y, u8((x * 23 + y * 17) & 0xFF), u8((x * 7 + y * 41 + 33) & 0xFF), u8(((x ^ y) * 29 + 11) & 0xFF), u8(200 + ((x + y) % 56)));
		}
	}
	Vector<PngFilter> filters = [PngFilter.None, PngFilter.Sub, PngFilter.Up, PngFilter.Average, PngFilter.Paeth, PngFilter.Adaptive];
	bool allFiltersOk = true;
	MemoryRange<u8> adaptivePng = MemoryRange.allocate<u8>(0);
	for fm in filters {
		MemoryRange<u8> enc = PngCodec.encode(rgba, fm);
		if (fm == PngFilter.Adaptive) { adaptivePng = enc; }
		ImageBuffer dec = PngCodec.decode(enc);
		if (dec.width != 11 || dec.height != 9 || dec.format != PixelFormat.RGBA8 || !dec.bytes.equals(rgba.bytes)) {
			allFiltersOk = false;
		}
	}
	Console.print(allFiltersOk);

	ImageBuffer rgb = ImageBuffer.allocate(7, 5, PixelFormat.RGB8, ColorSpace.SRGB);
	ImageBuffer gray = ImageBuffer.allocate(7, 5, PixelFormat.Gray8, ColorSpace.SRGB);
	for (i64 y = 0; y < 5; y += 1) {
		for (i64 x = 0; x < 7; x += 1) {
			rgb.setPixelRGBA8(x, y, u8(x * 30), u8(y * 50), u8((x + y) * 20), 255);
			gray.setPixelRGBA8(x, y, u8((x * 19 + y * 37) & 0xFF), 0, 0, 255);
		}
	}
	ImageBuffer rgbDec = PngCodec.decode(PngCodec.encode(rgb, PngFilter.Paeth));
	ImageBuffer grayDec = PngCodec.decode(PngCodec.encode(gray, PngFilter.Average));
	Console.print(rgbDec.format == PixelFormat.RGB8 && rgbDec.bytes.equals(rgb.bytes) && grayDec.format == PixelFormat.Gray8 && grayDec.bytes.equals(gray.bytes));

	// Security checks: bad CRC, truncation, bad Adler-32, zip-bomb
	MemoryRange<u8> badCrc = MemoryRange.allocate<u8>(adaptivePng.length);
	badCrc.copyFrom(adaptivePng);
	badCrc[16] = badCrc[16] ^ 0xFF;
	bool caughtCrc = false;
	try { PngCodec.decode(badCrc); } catch (FormatError e) { caughtCrc = true; }
	bool caughtTrunc = false;
	try { PngCodec.decode(adaptivePng.slice(0, adaptivePng.length - 10)); } catch (FormatError e) { caughtTrunc = true; }
	MemoryRange<u8> bigPng = PngCodec.encode(ImageBuffer.allocateRGBA8(64, 64), PngFilter.None);
	bool caughtBomb = false;
	try { PngCodec.decode(bigPng, 1024); } catch (FormatError e) { caughtBomb = true; }
	MemoryRange<u8> badAdler = MemoryRange.allocate<u8>(adaptivePng.length);
	badAdler.copyFrom(adaptivePng);
	i64 idatCrcOff = badAdler.length - 16;
	badAdler[idatCrcOff - 1] = badAdler[idatCrcOff - 1] ^ 1;
	i64 idatStart = 8 + 25 + 13;
	CodecOps.write_u32_be(badAdler, idatCrcOff, CRC32.compute(badAdler.slice(idatStart + 4, idatCrcOff - (idatStart + 4))));
	bool caughtAdler = false;
	try { PngCodec.decode(badAdler); } catch (FormatError e) { caughtAdler = true; }
	Console.print(caughtCrc && caughtTrunc && caughtBomb && caughtAdler);

	// Major #1: Indexed 16x16 PNG raw=272B <= 512B cap, but decoded RGBA8=1024B > 512B cap MUST throw FormatError!
	ByteBuffer idxPng = ByteBuffer();
	idxPng.writeBytes(PngSignature(0x89504E47, 0x0D0A1A0A).encode());
	appendChunk(idxPng, u32(PngChunkType.IHDR), PngIhdr(16, 16, 8, 3, 0, 0, 0).encode());
	MemoryRange<u8> pal = MemoryRange.allocate<u8>(3);
	pal[0] = 255;
	appendChunk(idxPng, u32(PngChunkType.PLTE), pal);
	MemoryRange<u8> idxRaw = MemoryRange.allocate<u8>(16 * 17);
	appendChunk(idxPng, u32(PngChunkType.IDAT), Zlib.compress(idxRaw));
	appendChunk(idxPng, u32(PngChunkType.IEND), MemoryRange.allocate<u8>(0));
	bool caughtIdxCap = false;
	try { PngCodec.decode(idxPng.toMemoryRange(), 512); } catch (FormatError e) { caughtIdxCap = true; }

	// Major #2: duplicate IHDR, non-contiguous IDAT, post-IDAT PLTE, invalid sRGB intent
	MemoryRange<u8> onePxIdat = Zlib.compress(MemoryRange.allocate<u8>(5));
	MemoryRange<u8> ihdr1 = PngIhdr(1, 1, 8, 6, 0, 0, 0).encode();
	MemoryRange<u8> pngSig = PngSignature(0x89504E47, 0x0D0A1A0A).encode();
	MemoryRange<u8> emptyBuf = MemoryRange.allocate<u8>(0);
	ByteBuffer dupIhdr = ByteBuffer(); dupIhdr.writeBytes(pngSig);
	appendChunk(dupIhdr, u32(PngChunkType.IHDR), ihdr1); appendChunk(dupIhdr, u32(PngChunkType.IHDR), ihdr1);
	appendChunk(dupIhdr, u32(PngChunkType.IDAT), onePxIdat); appendChunk(dupIhdr, u32(PngChunkType.IEND), emptyBuf);
	bool cDupIhdr = false; try { PngCodec.decode(dupIhdr.toMemoryRange()); } catch (FormatError e) { cDupIhdr = true; }

	ByteBuffer splitIdat = ByteBuffer(); splitIdat.writeBytes(pngSig);
	appendChunk(splitIdat, u32(PngChunkType.IHDR), ihdr1); appendChunk(splitIdat, u32(PngChunkType.IDAT), onePxIdat.slice(0, 2));
	appendChunk(splitIdat, 0x74455874, emptyBuf); appendChunk(splitIdat, u32(PngChunkType.IDAT), onePxIdat.slice(2, onePxIdat.length - 2));
	appendChunk(splitIdat, u32(PngChunkType.IEND), emptyBuf);
	bool cSplitIdat = false; try { PngCodec.decode(splitIdat.toMemoryRange()); } catch (FormatError e) { cSplitIdat = true; }

	ByteBuffer postPlte = ByteBuffer(); postPlte.writeBytes(pngSig);
	appendChunk(postPlte, u32(PngChunkType.IHDR), ihdr1); appendChunk(postPlte, u32(PngChunkType.IDAT), onePxIdat);
	appendChunk(postPlte, u32(PngChunkType.PLTE), pal); appendChunk(postPlte, u32(PngChunkType.IEND), emptyBuf);
	bool cPostPlte = false; try { PngCodec.decode(postPlte.toMemoryRange()); } catch (FormatError e) { cPostPlte = true; }

	ByteBuffer badSrgb = ByteBuffer(); badSrgb.writeBytes(pngSig);
	appendChunk(badSrgb, u32(PngChunkType.IHDR), ihdr1);
	MemoryRange<u8> srgbPayload = MemoryRange.allocate<u8>(1); srgbPayload[0] = 9;
	appendChunk(badSrgb, u32(PngChunkType.SRGB), srgbPayload);
	appendChunk(badSrgb, u32(PngChunkType.IDAT), onePxIdat); appendChunk(badSrgb, u32(PngChunkType.IEND), emptyBuf);
	bool cBadSrgb = false; try { PngCodec.decode(badSrgb.toMemoryRange()); } catch (FormatError e) { cBadSrgb = true; }
	Console.print(caughtIdxCap && cDupIhdr && cSplitIdat && cPostPlte && cBadSrgb);

	Console.print(Bytes.hexEncode(adaptivePng));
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

    def test_qoi_codec_and_exif_le_be_parsing(self):
        lines = self._run(["Library.Core", "Library.Media"], """
import Library.Core.Bytes.Bytes;
import Library.Media.{ColorTables, Exif, ExifTables, Image, ImageHeaders, PixelTables, QoiCodec};

MemoryRange<u8> buildTestExif(bool bigEndian) {
	ByteBuffer b = ByteBuffer(160);
	if (bigEndian) {
		b.writeBytes(TiffHeaderBE(0x4D4D, 42, 8).encode());
		b.writeU16BE(4);
		b.writeU16BE(0x010F); b.writeU16BE(2); b.writeU32BE(6); b.writeU32BE(64);
		b.writeU16BE(0x0112); b.writeU16BE(3); b.writeU32BE(1); b.writeU16BE(6); b.writeU16BE(0);
		b.writeU16BE(0x8769); b.writeU16BE(4); b.writeU32BE(1); b.writeU32BE(80);
		b.writeU16BE(0x8825); b.writeU16BE(4); b.writeU32BE(1); b.writeU32BE(136);
		b.writeU32BE(0);
	} else {
		b.writeBytes(TiffHeaderLE(0x4949, 42, 8).encode());
		b.writeU16LE(4);
		b.writeU16LE(0x010F); b.writeU16LE(2); b.writeU32LE(6); b.writeU32LE(64);
		b.writeU16LE(0x0112); b.writeU16LE(3); b.writeU32LE(1); b.writeU16LE(6); b.writeU16LE(0);
		b.writeU16LE(0x8769); b.writeU16LE(4); b.writeU32LE(1); b.writeU32LE(80);
		b.writeU16LE(0x8825); b.writeU16LE(4); b.writeU32LE(1); b.writeU32LE(136);
		b.writeU32LE(0);
	}
	while (b.length < 64) { b.pushU8(0); }
	b.writeString("Canon"); b.pushU8(0);
	while (b.length < 80) { b.pushU8(0); }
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
	while (b.length < 124) { b.pushU8(0); }
	if (bigEndian) { b.writeU32BE(1); b.writeU32BE(250); } else { b.writeU32LE(1); b.writeU32LE(250); }
	while (b.length < 136) { b.pushU8(0); }
	if (bigEndian) {
		b.writeU16BE(1);
		b.writeU16BE(0x0001); b.writeU16BE(2); b.writeU32BE(2); b.writeString("N"); b.pushU8(0); b.pushU8(0); b.pushU8(0);
		b.writeU32BE(0);
	} else {
		b.writeU16LE(1);
		b.writeU16LE(0x0001); b.writeU16LE(2); b.writeU32LE(2); b.writeString("N"); b.pushU8(0); b.pushU8(0); b.pushU8(0);
		b.writeU32LE(0);
	}
	return b.toMemoryRange();
}

void main() {
	ImageBuffer img = ImageBuffer.allocate(16, 12, PixelFormat.RGBA8, ColorSpace.SRGB);
	for (i64 y = 0; y < 12; y += 1) {
		for (i64 x = 0; x < 16; x += 1) {
			if (y < 2) {
				img.setPixelRGBA8(x, y, 0, 0, 0, 255);
			} else if (y < 5) {
				img.setPixelRGBA8(x, y, u8(100 + x), u8(100 + x), u8(100 + x), 255);
			} else {
				img.setPixelRGBA8(x, y, u8((x * 53) & 255), u8((y * 71) & 255), u8((x * y * 13) & 255), u8(120 + (x * 7)));
			}
		}
	}
	MemoryRange<u8> qoiBytes = QoiCodec.encode(img);
	ImageBuffer qoiDec = QoiCodec.decode(qoiBytes);
	Console.print(qoiDec.width == 16 && qoiDec.height == 12 && qoiDec.bytes.equals(img.bytes));

	ImageBuffer rgb = ImageBuffer.allocate(8, 6, PixelFormat.RGB8, ColorSpace.LinearSRGB);
	for (i64 y = 0; y < 6; y += 1) {
		for (i64 x = 0; x < 8; x += 1) {
			rgb.setPixelRGBA8(x, y, u8(x * 31), u8(y * 41), u8((x + y) * 19), 255);
		}
	}
	ImageBuffer rgbDec = QoiCodec.decode(QoiCodec.encode(rgb));
	Console.print(rgbDec.format == PixelFormat.RGB8 && rgbDec.colorSpace == ColorSpace.LinearSRGB && rgbDec.bytes.equals(rgb.bytes));

	// Blocker #3: QOI_OP_RUN MUST update hash table slot 53 for (0,0,0,255) so QOI_OP_INDEX(53) recovers alpha=255
	ByteBuffer runIdx = ByteBuffer(); runIdx.writeBytes(QoiHeader(0x716F6966, 2, 1, 4, 0).encode());
	runIdx.pushU8(0xC0); runIdx.pushU8(53); runIdx.writeBytes(QoiEndMarker(1).encode());
	var (qr1, qg1, qb1, qa1) = QoiCodec.decode(runIdx.toMemoryRange()).getPixelRGBA8(1, 0);

	// Major #3: trailing garbage byte before end marker & unconsumed run length rejected + bad magic
	ByteBuffer trailing = ByteBuffer(); trailing.writeBytes(QoiHeader(0x716F6966, 1, 1, 4, 0).encode());
	trailing.pushU8(0xC0); trailing.pushU8(0x00); trailing.writeBytes(QoiEndMarker(1).encode());
	bool caughtTrail = false; try { QoiCodec.decode(trailing.toMemoryRange()); } catch (FormatError e) { caughtTrail = true; }

	ByteBuffer overRun = ByteBuffer(); overRun.writeBytes(QoiHeader(0x716F6966, 1, 1, 4, 0).encode());
	overRun.pushU8(0xC2); overRun.writeBytes(QoiEndMarker(1).encode());
	bool caughtOverRun = false; try { QoiCodec.decode(overRun.toMemoryRange()); } catch (FormatError e) { caughtOverRun = true; }

	bool badQoi = false; qoiBytes[0] = 0;
	try { QoiCodec.decode(qoiBytes); } catch (FormatError e) { badQoi = true; }
	Console.print(qr1 == 0 && qg1 == 0 && qb1 == 0 && qa1 == 255 && caughtTrail && caughtOverRun && badQoi);

	// EXIF LE & BE (using orientation property)
	ExifDocument leDoc = ExifReader.parse(buildTestExif(false));
	ByteBuffer app1 = ByteBuffer();
	app1.writeString("Exif"); app1.pushU8(0); app1.pushU8(0);
	app1.writeBytes(buildTestExif(true));
	ExifDocument beDoc = ExifReader.parse(app1.toMemoryRange());

	f64? expT = leDoc.getRationalF64(0x829A);
	bool leOk = !leDoc.isBigEndian && leDoc.getString(0x010F) == "Canon" && leDoc.orientation == 6
		&& leDoc.getInt(0x8827) == 400 && leDoc.getString(0x9003) == "2026" && leDoc.getString(0x0001) == "N"
		&& expT != null && Math.absFloat(expT - 0.004) < 1e-6;
	bool beOk = beDoc.isBigEndian && beDoc.getString(0x010F) == "Canon" && beDoc.orientation == 6
		&& beDoc.getInt(0x8827) == 400 && beDoc.getString(0x0001) == "N" && exifTagName(0x829A) == "ExposureTime";
	Console.print(leOk && beOk);

	// Cyclic IFD pointer + sub-IFD offset < 8 rejection (Major #4)
	ByteBuffer cyc = ByteBuffer(); cyc.writeBytes(TiffHeaderLE(0x4949, 42, 8).encode());
	cyc.writeU16LE(1); cyc.writeU16LE(0x8769); cyc.writeU16LE(4); cyc.writeU32LE(1); cyc.writeU32LE(8); cyc.writeU32LE(0);
	bool caughtCycle = false; try { ExifReader.parse(cyc.toMemoryRange()); } catch (FormatError e) { caughtCycle = true; }

	ByteBuffer badSub = ByteBuffer(); badSub.writeBytes(TiffHeaderLE(0x4949, 42, 8).encode());
	badSub.writeU16LE(1); badSub.writeU16LE(0x8769); badSub.writeU16LE(4); badSub.writeU32LE(1); badSub.writeU32LE(4); badSub.writeU32LE(0);
	bool caughtSubLow = false; try { ExifReader.parse(badSub.toMemoryRange()); } catch (FormatError e) { caughtSubLow = true; }
	Console.print(caughtCycle && caughtSubLow);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_raw_demosaic_photo_develop_and_filter_catalog(self):
        lines = self._run(["Library.Core", "Library.Media"], """
import Library.Core.Data.JSONTape;
import Library.Media.{Color, ColorTables, FilterCatalog, Image, PixelTables, RawPipeline, RawTables};

void main() {
	// Single-schema FilterCatalog: 14 adjustments, valid JSON, NaN clamp -> default (Major #7)
	JSONTape tape = JSONTape.parse(imageFilterInspectorJson());
	f32 nanClamp = imageFilterClamp(ImageFilterId.Exposure, f32(Math.nan()));
	Console.print(IMAGE_FILTER_COUNT == 14 && tape.kindAt(0) == JSONTapeKind.Array && tape.countAt(0) == 14 && nanClamp == 0.0);
	Console.print(imageFilterClamp(ImageFilterId.Exposure, 12.0) == 5.0 && imageFilterFromName("Vignette") == ImageFilterId.Vignette);

	// Blocker #1: RawImage rejects overflow dims, NaN black/white levels, white<=black, negative/NaN WB gains
	MemoryRange<u16> tiny = MemoryRange.allocate<u16>(16);
	bool rOom = false; try { RawImage(65536, 65536, CfaPattern.RGGB, RawFormat.DNG, tiny, 0.0, 65535.0, f32x3(1.0, 1.0, 1.0)); } catch (OutOfMemory e) { rOom = true; }
	bool rNan = false; try { RawImage(4, 4, CfaPattern.RGGB, RawFormat.DNG, tiny, f32(Math.nan()), 65535.0, f32x3(1.0, 1.0, 1.0)); } catch (InvalidArgumentError e) { rNan = true; }
	bool rWb = false; try { RawImage(4, 4, CfaPattern.RGGB, RawFormat.DNG, tiny, 0.0, 65535.0, f32x3(-1.0, 1.0, 1.0)); } catch (InvalidArgumentError e) { rWb = true; }
	Console.print(rOom && rNan && rWb && rawFormatFromExtension("raf") == RawFormat.RAF && rawFormatCfa(RawFormat.RAF) == CfaPattern.XTrans6x6 && rawFormatVendor(RawFormat.CR3) == "Canon");

	// Bayer RGGB 12x12 synthetic gray raw sensor -> Malvar-He-Cutler demosaic
	i64 w = 12;
	i64 h = 12;
	MemoryRange<u16> samples = MemoryRange.allocate<u16>(w * h);
	samples.fill(32768);
	ImageBuffer demGray = RawImage.fromProfile(w, h, RawFormat.DNG, samples).demosaic();
	f32x4 mid = demGray.getPixelF32(6, 6);
	Console.print(Math.absFloat(f64(mid.r) - 0.5) < 1e-3 && Math.absFloat(f64(mid.g) - 0.5) < 1e-3 && Math.absFloat(f64(mid.b) - 0.5) < 1e-3);

	// Bayer RGGB pure-red scene (using CfaChannel enum) + X-Trans 6x6 uniform gray
	MemoryRange<u16> redRaw = MemoryRange.allocate<u16>(w * h);
	for (i64 y = 0; y < h; y += 1) {
		for (i64 x = 0; x < w; x += 1) {
			redRaw[y * w + x] = cfaChannelAt(CfaPattern.RGGB, x, y) == CfaChannel.Red ? u16(52428) : u16(0);
		}
	}
	f32x4 redPx = RawImage.fromProfile(w, h, RawFormat.DNG, redRaw).demosaic().getPixelF32(6, 6);
	f32x4 xtPx = RawImage(w, h, CfaPattern.XTrans6x6, RawFormat.DNG, samples, 0.0, 65535.0, f32x3(1.0, 1.0, 1.0)).demosaic().getPixelF32(6, 6);
	Console.print(redPx.r > 0.75 && redPx.g < 0.05 && redPx.b < 0.05 && Math.absFloat(f64(xtPx.g) - 0.5) < 1e-3);

	// PhotoDevelopPipeline + PhotoAdjustments operator [] / []=
	PhotoAdjustments adj = PhotoAdjustments();
	f32x4 idMid = PhotoDevelopPipeline.develop(demGray, adj).getPixelF32(6, 6);
	adj[ImageFilterId.Exposure] = 1.0;
	f32x4 expMid = PhotoDevelopPipeline.develop(demGray, adj).getPixelF32(6, 6);
	adj.reset();
	adj[ImageFilterId.Temperature] = 0.8;
	adj[ImageFilterId.Vignette] = -0.8;
	ImageBuffer styled = PhotoDevelopPipeline.develop(demGray, adj);
	f32x4 stCenter = styled.getPixelF32(6, 6);
	f32x4 stCorner = styled.getPixelF32(0, 0);
	Console.print(adj[ImageFilterId.Vignette] == -0.8 && Math.absFloat(f64(idMid.r) - f64(mid.r)) < 1e-6 && Math.absFloat(f64(expMid.r) - f64(mid.r) * 2.0) < 1e-4 && stCenter.r > stCenter.b && stCorner.r < stCenter.r);
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_media_gpu_kernels_compile_across_targets(self):
        self._verify_gpu_kernel_file(
            ROOT / "stdlib" / "Media" / "ImageKernels.btrc",
            ("imageExposureContrast", "imageColorMatrix3x3", "imageLinearToSrgb"),
        )


class TestStdlibML(_SharedStoreTestCase):
    def test_tensor_ops_norms_rope_and_quantization(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.ML.{DTypeTables, OpTables, Tensor};

bool near(f64 a, f64 b, f64 tol) {
	return Math.absFloat(a - b) < tol;
}

void main() {
	// DTypeTables, OpTables, operators +, -, *, [], ==, toString(), and Blocker #6 ctor validation
	Tensor x1 = Tensor.full([2], 3.0);
	Tensor x2 = Tensor.full([2], 1.5);
	Tensor xSum = x1 + x2;
	Tensor xDiff = x1 - x2;
	Tensor xProd = x1 * x2;
	bool badTCtor1 = false;
	try { Tensor([2, 3], [3, 1], MemoryRange.allocate<f32>(2), 6); } catch (InvalidArgumentError e) { badTCtor1 = true; }
	bool badTCtor2 = false;
	try { Tensor([2, 3], [1, 1], MemoryRange.allocate<f32>(6), 6); } catch (InvalidArgumentError e) { badTCtor2 = true; }
	Console.print(badTCtor1 && badTCtor2 && xSum[0] == 4.5 && xDiff[0] == 1.5 && xProd[0] == 4.5 && (xSum == Tensor.full([2], 4.5)) && x1.toString() == "Tensor(shape=[2], numel=2)" && dtypeBlockBytes(DType.Q8_0) == 34 && dtypeBlockElements(DType.Q4_0) == 32 && dtypeFromGgufType(8) == DType.Q8_0 && dtypeFromSafetensorsName("F32") == DType.F32 && tapeOpArity(TapeOp.MatMul) == 2 && tapeOpIsDifferentiable(TapeOp.Silu));

	// Multi-tile MatMul (35x34 @ 34x33) verified against reference dot product
	Tensor a = Tensor.randn([35, 34], 101, 0.5);
	Tensor b = Tensor.randn([34, 33], 202, 0.5);
	Tensor c = a.matmul(b);
	f64 ref = 0.0;
	for (i64 k = 0; k < 34; k += 1) {
		ref += f64(a.at2D(33, k)) * f64(b.at2D(k, 32));
	}
	Console.print(c.dim(0) == 35 && c.dim(1) == 33 && near(f64(c.at2D(33, 32)), ref, 1e-4));

	// Softmax (Major #10): shift-invariant, large 1e30, all -Inf row, mixed +Inf row, no NaN; SiLU saturation (Major #9)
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

	// LayerNorm, RmsNorm, RoPE + invalid eps/theta rejection (Major #11)
	Tensor v = Tensor.zeros([1, 4]);
	v.setAt2D(0, 0, 1.0); v.setAt2D(0, 1, 2.0); v.setAt2D(0, 2, 3.0); v.setAt2D(0, 3, 4.0);
	Tensor ln = v.layerNorm();
	Tensor rn = v.rmsNorm();
	f64 rnSq = 0.0;
	for (i64 i = 0; i < 4; i += 1) { rnSq += f64(rn[i]) * f64(rn[i]); }
	bool badLnEps = false;
	try { v.layerNorm(null, null, 0.0); } catch (InvalidArgumentError e) { badLnEps = true; }
	bool badRnEps = false;
	try { v.rmsNorm(null, f32(Math.nan())); } catch (InvalidArgumentError e) { badRnEps = true; }
	bool badRopeTh = false;
	try { v.rope(0, 0.0); } catch (InvalidArgumentError e) { badRopeTh = true; }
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

	// Q8_0 / Q4_0 round-trip + NaN/overflow scale rejection (Major #12)
	Tensor qSrc = Tensor.randn([64], 303, 1.0);
	MemoryRange<u8> q8Bytes = Tensor.quantizeQ8_0(qSrc);
	Tensor q8Dec = Tensor.dequantizeQ8_0(q8Bytes, qSrc.shape);
	MemoryRange<u8> q4Bytes = Tensor.quantizeQ4_0(qSrc);
	Tensor q4Dec = Tensor.dequantizeQ4_0(q4Bytes, qSrc.shape);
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
	bool cQ8Nan = false; try { Tensor.quantizeQ8_0(qNan); } catch (InvalidArgumentError e) { cQ8Nan = true; }
	bool cQ8Huge = false; try { Tensor.quantizeQ8_0(qHuge); } catch (InvalidArgumentError e) { cQ8Huge = true; }
	bool cQ4Huge = false; try { Tensor.quantizeQ4_0(qHuge); } catch (InvalidArgumentError e) { cQ4Huge = true; }
	Console.print(cQ8Nan && cQ8Huge && cQ4Huge && q8Bytes.length == 68 && q4Bytes.length == 36 && maxE8 < 0.03 && maxE4 < 0.4);
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_autograd_finite_differences_layers_and_adamw_training(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.ML.{Autograd, Layers, Tensor};

f64 evalFullGraph(Tensor x, Tensor w, Tensor b, Tensor target) {
	AutogradTape t = AutogradTape();
	VarNode xn = t.constant(x);
	VarNode wn = t.param(w);
	VarNode bn = t.param(b);
	VarNode yn = t.constant(target);
	VarNode h = t.silu(t.add(t.matmul(xn, wn), bn));
	return f64(t.mseLoss(h, yn).value[0]);
}

f64 evalNewOps(Tensor x, Tensor target) {
	// Exercises Gelu, LayerNorm, RmsNorm, Transpose, Reshape, Softmax, CrossEntropy all together!
	AutogradTape t = AutogradTape();
	VarNode xn = t.param(x);
	VarNode tn = t.param(target);
	VarNode h1 = t.gelu(t.layerNorm(xn));
	VarNode h2 = t.rmsNorm(t.reshape(t.transpose(h1), [2, 3]));
	VarNode probs = t.softmax(h2);
	return f64(t.crossEntropy(h2, t.add(tn, probs)).value[0]);
}

void main() {
	// 1. Blocker #4: cross-tape VarNode identity check + Major #9 SiLU saturation backward
	AutogradTape t1 = AutogradTape();
	AutogradTape t2 = AutogradTape();
	VarNode a1 = t1.param(Tensor.ones([2]));
	VarNode a2 = t2.param(Tensor.ones([2]));
	bool cCrossOp = false;
	try { t2.add(a1, a2); } catch (InvalidArgumentError e) { cCrossOp = true; }
	VarNode loss1 = t1.sum(a1);
	bool cCrossBwd = false;
	try { t2.backward(loss1); } catch (InvalidArgumentError e) { cCrossBwd = true; }
	AutogradTape satTape = AutogradTape();
	Tensor satX = Tensor.zeros([2]); satX[0] = -100.0; satX[1] = 100.0;
	VarNode satN = satTape.param(satX);
	satTape.backward(satTape.sum(satTape.silu(satN)));
	Console.print(cCrossOp && cCrossBwd && satN.grad[0] == 0.0 && satN.grad[1] == 1.0);

	// 2. Finite-difference gradient check across ALL 15 TapeOp variants (Major #13)
	Tensor x = Tensor.randn([3, 2], 11, 0.8);
	Tensor w = Tensor.randn([2, 2], 22, 0.6);
	Tensor b = Tensor.randn([2], 33, 0.3);
	Tensor target = Tensor.randn([3, 2], 44, 0.5);
	AutogradTape tape = AutogradTape();
	VarNode wn = tape.param(w);
	VarNode bn = tape.param(b);
	tape.backward(tape.mseLoss(tape.silu(tape.add(tape.matmul(tape.constant(x), wn), bn)), tape.constant(target)));

	f32 eps = 1e-3;
	f64 maxErr = 0.0;
	for (i64 i = 0; i < w.numel; i += 1) {
		f32 o = w[i];
		w[i] = o + eps; f64 lp = evalFullGraph(x, w, b, target);
		w[i] = o - eps; f64 lm = evalFullGraph(x, w, b, target);
		w[i] = o;
		f64 err = Math.absFloat(f64(wn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	for (i64 i = 0; i < b.numel; i += 1) {
		f32 o = b[i];
		b[i] = o + eps; f64 lp = evalFullGraph(x, w, b, target);
		b[i] = o - eps; f64 lm = evalFullGraph(x, w, b, target);
		b[i] = o;
		f64 err = Math.absFloat(f64(bn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	// Check the 7 newly implemented ops (Gelu, LayerNorm, RmsNorm, Transpose, Reshape, Softmax, CrossEntropy)
	Tensor nx = Tensor.randn([3, 2], 88, 0.7);
	Tensor nt = Tensor.full([2, 3], 0.2);
	AutogradTape ntape = AutogradTape();
	VarNode nxn = ntape.param(nx);
	VarNode ntn = ntape.param(nt);
	VarNode nh2 = ntape.rmsNorm(ntape.reshape(ntape.transpose(ntape.gelu(ntape.layerNorm(nxn))), [2, 3]));
	ntape.backward(ntape.crossEntropy(nh2, ntape.add(ntn, ntape.softmax(nh2))));
	for (i64 i = 0; i < nx.numel; i += 1) {
		f32 o = nx[i];
		nx[i] = o + eps; f64 lp = evalNewOps(nx, nt);
		nx[i] = o - eps; f64 lm = evalNewOps(nx, nt);
		nx[i] = o;
		f64 err = Math.absFloat(f64(nxn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	for (i64 i = 0; i < nt.numel; i += 1) {
		f32 o = nt[i];
		nt[i] = o + eps; f64 lp = evalNewOps(nx, nt);
		nt[i] = o - eps; f64 lm = evalNewOps(nx, nt);
		nt[i] = o;
		f64 err = Math.absFloat(f64(ntn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	AutogradTape rt = AutogradTape();
	Tensor rx = Tensor.zeros([2]); rx[0] = -0.7; rx[1] = 1.3;
	VarNode rxn = rt.param(rx);
	rt.backward(rt.sum(rt.relu(rxn)));
	Console.print(maxErr < 5e-4 && rxn.grad[0] == 0.0 && rxn.grad[1] == 1.0);

	// 3. Train 2-layer MLP on XOR with AdamW
	Tensor xorX = Tensor.zeros([4, 2]);
	xorX.setAt2D(1, 1, 1.0); xorX.setAt2D(2, 0, 1.0); xorX.setAt2D(3, 0, 1.0); xorX.setAt2D(3, 1, 1.0);
	Tensor xorY = Tensor.zeros([4, 1]);
	xorY.setAt2D(1, 0, 1.0); xorY.setAt2D(2, 0, 1.0);
	MlpBlock mlp = MlpBlock(2, 8, 1, 1337);
	AdamW opt = AdamW(0.05, 0.9, 0.999, 1e-8, 0.0);
	f32 firstLoss = 0.0;
	f32 lastLoss = 0.0;
	for (i64 step = 0; step < 200; step += 1) {
		AutogradTape tr = AutogradTape();
		VarNode l = tr.mseLoss(mlp.forwardTape(tr, tr.constant(xorX)), tr.constant(xorY));
		if (step == 0) { firstLoss = l.value[0]; }
		lastLoss = l.value[0];
		tr.backward(l);
		Vector<VarNode> ps = Vector<VarNode>();
		mlp.appendParamNodes(ps);
		opt.step(ps);
	}
	Tensor fp = mlp.forward(xorX);
	Console.print(lastLoss < firstLoss * 0.05 && lastLoss < 0.01 && fp.at2D(0, 0) < 0.2 && fp.at2D(1, 0) > 0.8 && fp.at2D(2, 0) > 0.8 && fp.at2D(3, 0) < 0.2);

	// 4. SGD momentum on y = 3x - 1
	Tensor lx = Tensor.zeros([4, 1]);
	Tensor ly = Tensor.zeros([4, 1]);
	for (i64 i = 0; i < 4; i += 1) { f32 xv = f32(i) - 1.5; lx.setAt2D(i, 0, xv); ly.setAt2D(i, 0, 3.0 * xv - 1.0); }
	Linear lin = Linear.create(1, 1, 55);
	SGD sgd = SGD(0.08, 0.8, 0.0);
	f32 sgdInit = 0.0;
	f32 sgdEnd = 0.0;
	for (i64 step = 0; step < 120; step += 1) {
		AutogradTape tr = AutogradTape();
		VarNode l = tr.mseLoss(lin.forwardTape(tr, tr.constant(lx)), tr.constant(ly));
		if (step == 0) { sgdInit = l.value[0]; }
		sgdEnd = l.value[0];
		tr.backward(l);
		Vector<VarNode> ps = Vector<VarNode>();
		lin.appendParamNodes(ps);
		sgd.step(ps);
	}
	Console.print(sgdEnd < sgdInit * 0.001 && Math.absFloat(f64(lin.weight[0]) - 3.0) < 0.05 && Math.absFloat(f64(lin.bias[0]) + 1.0) < 0.05);

	// 5. Major #14: layer/optimizer validation + exact causal MultiHeadAttention (even +1e12 future token has zero leak!)
	bool cAdamB1 = false; try { AdamW(0.01, 1.0, 0.999, 1e-8, 0.0); } catch (InvalidArgumentError e) { cAdamB1 = true; }
	bool cAdamEps = false; try { AdamW(0.01, 0.9, 0.999, 0.0, 0.0); } catch (InvalidArgumentError e) { cAdamEps = true; }
	bool cLinShape = false; try { Linear(2, 3, Tensor.zeros([3, 2]), Tensor.zeros([3])); } catch (InvalidArgumentError e) { cLinShape = true; }
	bool cRmsEps = false; try { RmsNormLayer(8, 0.0); } catch (InvalidArgumentError e) { cRmsEps = true; }
	RmsNormLayer norm = RmsNormLayer(8);
	MultiHeadAttention mha = MultiHeadAttention(8, 2, 99, true);
	Tensor seq1 = Tensor.randn([3, 8], 501, 0.5);
	Tensor seq2 = seq1.clone();
	for (i64 d = 0; d < 8; d += 1) { seq2.setAt2D(2, d, 1e12); }
	Tensor out1 = mha.forward(norm.forward(seq1));
	Tensor out2 = mha.forward(norm.forward(seq2));
	bool causalOk = true;
	for (i64 t = 0; t < 2; t += 1) {
		for (i64 d = 0; d < 8; d += 1) {
			if (Math.absFloat(f64(out1.at2D(t, d) - out2.at2D(t, d))) > 1e-6) { causalOk = false; }
		}
	}
	Console.print(cAdamB1 && cAdamEps && cLinShape && cRmsEps && causalOk);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_safetensors_and_gguf_roundtrip_and_malformed_rejections(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.Core.Bytes.Bytes;
import Library.ML.{DTypeTables, ModelFormats, ModelHeaders, Tensor};

void main() {
	// 1. Safetensors write/read round-trip + length / tensorF32 / rawBytes
	Map<string, Tensor> tensors = Map<string, Tensor>();
	Tensor w = Tensor.randn([2, 3], 7, 1.0);
	Tensor b = Tensor.full([3], 0.25);
	tensors["bias"] = b;
	tensors["weight"] = w;
	Map<string, string> meta = Map<string, string>();
	meta["format"] = "pt";
	SafetensorsFile st = Safetensors.read(Safetensors.write(tensors, meta));
	Tensor wRead = st.tensorF32("weight");
	Tensor bRead = st.tensorF32("bias");
	Console.print(st.length == 2 && st.rawBytes("weight").length == 24 && st.metadata.get("format") == "pt" && wRead == w && bRead == b);

	// Malformed Safetensors: overlapping, OOB, duplicate tensor name, shape overflow -> FormatError (Major #15)
	string overlapJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[0,8]},\\"b\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[4,12]}}";
	ByteBuffer badOv = ByteBuffer();
	badOv.writeBytes(SafetensorsHeaderLen(u64(overlapJson.length)).encode()); badOv.writeString(overlapJson);
	for (i64 k = 0; k < 12; k += 1) { badOv.pushU8(0); }
	bool cOv = false; try { Safetensors.read(badOv.toMemoryRange()); } catch (FormatError e) { cOv = true; }

	string oobJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[0,8]}}";
	ByteBuffer badOob = ByteBuffer();
	badOob.writeBytes(SafetensorsHeaderLen(u64(oobJson.length)).encode()); badOob.writeString(oobJson); badOob.writeU32LE(0);
	bool cOob = false; try { Safetensors.read(badOob.toMemoryRange()); } catch (FormatError e) { cOob = true; }

	string dupJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1],\\"data_offsets\\":[0,4]},\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1],\\"data_offsets\\":[4,8]}}";
	ByteBuffer badDup = ByteBuffer();
	badDup.writeBytes(SafetensorsHeaderLen(u64(dupJson.length)).encode()); badDup.writeString(dupJson); badDup.writeU64LE(0);
	bool cStDup = false; try { Safetensors.read(badDup.toMemoryRange()); } catch (FormatError e) { cStDup = true; }

	string bigShapeJson = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1000000,1000000],\\"data_offsets\\":[0,4]}}";
	ByteBuffer badBig = ByteBuffer();
	badBig.writeBytes(SafetensorsHeaderLen(u64(bigShapeJson.length)).encode()); badBig.writeString(bigShapeJson); badBig.writeU32LE(0);
	bool cStBig = false; try { Safetensors.read(badBig.toMemoryRange()); } catch (FormatError e) { cStBig = true; }
	Console.print(cOv && cOob && cStDup && cStBig);

	// 2. GGUF v3 round-trip (default 32 + non-default 64 alignment Blocker #2) + invalid alignment rejection
	Map<string, string> gMeta = Map<string, string>();
	gMeta["general.architecture"] = "llama";
	gMeta["general.name"] = "tiny-test";
	MemoryRange<u8> gguf32 = GgufReader.writeF32Archive(gMeta, tensors, 32);
	GgufFile gf32 = GgufReader.parse(gguf32);
	MemoryRange<u8> gguf64 = GgufReader.writeF32Archive(gMeta, tensors, 64);
	GgufFile gf64 = GgufReader.parse(gguf64);
	bool cAlign0 = false; try { GgufReader.writeF32Archive(gMeta, tensors, 0); } catch (InvalidArgumentError e) { cAlign0 = true; }
	bool cAlign48 = false; try { GgufReader.writeF32Archive(gMeta, tensors, 48); } catch (InvalidArgumentError e) { cAlign48 = true; }
	bool metaArchOk = false;
	GgufValue? archVal = gf32.metadata.get("general.architecture");
	if (archVal != null) {
		switch (archVal) {
			case GgufValue.String(s): metaArchOk = s == "llama";
			default: metaArchOk = false;
		}
	}
	MemoryRange<u8> rawW32 = gf32.tensorBytes("weight");
	MemoryRange<u8> rawW64 = gf64.tensorBytes("weight");
	Console.print(gf32.length == 2 && gf32.version == 3 && gf32.alignment == 32 && gf64.alignment == 64 && gf64.metadataKvCount == 3 && gf64.dataOffset % 64 == 0 && rawW32.equals(rawW64) && rawW32.length == 24 && metaArchOk && cAlign0 && cAlign48);

	// 3. GGUF malformed rejections (Major #15): bad magic, truncated, invalid general.alignment, dup name, unaligned & overlapping offsets
	MemoryRange<u8> badMagic = MemoryRange.allocate<u8>(gguf32.length);
	badMagic.copyFrom(gguf32); badMagic[0] = 0;
	bool cMagic = false; try { GgufReader.parse(badMagic); } catch (FormatError e) { cMagic = true; }
	bool cTrunc = false; try { GgufReader.parse(gguf32.slice(0, gguf32.length - 4)); } catch (FormatError e) { cTrunc = true; }

	// Invalid general.alignment = 30 (not pow2), dup name, unaligned offset, overlapping spans
	ByteBuffer badAl = ByteBuffer(); badAl.writeBytes(GgufHeader(GGUF_MAGIC, 3, 0, 1).encode());
	badAl.writeU64LE(17); badAl.writeString("general.alignment"); badAl.writeU32LE(u32(GgufValueType.UInt32)); badAl.writeU32LE(30);
	bool cBadAl = false; try { GgufReader.parse(badAl.toMemoryRange()); } catch (FormatError e) { cBadAl = true; }

	ByteBuffer gDup = ByteBuffer(); gDup.writeBytes(GgufHeader(GGUF_MAGIC, 3, 2, 0).encode());
	for (i64 k = 0; k < 2; k += 1) { gDup.writeU64LE(1); gDup.writeString("t"); gDup.writeU32LE(1); gDup.writeU64LE(1); gDup.writeU32LE(0); gDup.writeU64LE(u64(k * 32)); }
	while (gDup.length < 128) { gDup.pushU8(0); }
	bool cGDup = false; try { GgufReader.parse(gDup.toMemoryRange()); } catch (FormatError e) { cGDup = true; }

	ByteBuffer gUnal = ByteBuffer(); gUnal.writeBytes(GgufHeader(GGUF_MAGIC, 3, 1, 0).encode());
	gUnal.writeU64LE(1); gUnal.writeString("t"); gUnal.writeU32LE(1); gUnal.writeU64LE(1); gUnal.writeU32LE(0); gUnal.writeU64LE(4);
	while (gUnal.length < 128) { gUnal.pushU8(0); }
	bool cGUnal = false; try { GgufReader.parse(gUnal.toMemoryRange()); } catch (FormatError e) { cGUnal = true; }

	ByteBuffer gOv = ByteBuffer(); gOv.writeBytes(GgufHeader(GGUF_MAGIC, 3, 2, 0).encode());
	gOv.writeU64LE(1); gOv.writeString("a"); gOv.writeU32LE(1); gOv.writeU64LE(2); gOv.writeU32LE(0); gOv.writeU64LE(0);
	gOv.writeU64LE(1); gOv.writeString("b"); gOv.writeU32LE(1); gOv.writeU64LE(2); gOv.writeU32LE(0); gOv.writeU64LE(0);
	while (gOv.length < 128) { gOv.pushU8(0); }
	bool cGOv = false; try { GgufReader.parse(gOv.toMemoryRange()); } catch (FormatError e) { cGOv = true; }
	Console.print(cMagic && cTrunc && cBadAl && cGDup && cGUnal && cGOv);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_ml_gpu_kernels_compile_across_targets(self):
        self._verify_gpu_kernel_file(
            ROOT / "stdlib" / "ML" / "MlKernels.btrc",
            ("mlMatMulNaive", "mlReluCompute", "mlSaxpyCompute"),
        )


if __name__ == "__main__":
    unittest.main()
