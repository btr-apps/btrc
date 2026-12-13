"""Tests for src/stdlib/Media/Image/ImageDecode.h (btrc#323).

Verifies the runtime-free --no-stdlib C11 PNG/JPEG RGBA8 decoder across:
- Strict C11 (-std=c11 -pedantic-errors -Wall -Wextra -Werror) with -O2 and ASan+UBSan
- Multi-TU linkage (BTRC_IMAGE_DECODE_DECLARATIONS_ONLY + BTRC_IMAGE_DECODE_IMPLEMENTATION)
- Every PNG color type (0/2/3/4/6), bit depth (1/2/4/8/16), tRNS, PLTE, all 5 filters,
  Adam7 interlacing, stored/fixed/dynamic deflate, and split IDAT chunks
- Real repo PNG fixtures (tests/fixtures/gpu/image_grid/Scene0.png, Scene1.png)
- Baseline 4:2:0 color JPEG (odd dimensions, TurboJPEG byte parity, JFIF RGB-id override)
  and progressive SOF2 JPEG with AC refinement and DRI/RST restart markers
- Caller-provided DecodeInto buffers, BUFFER_TOO_SMALL sizing, maxEdge prefiltered downscale,
  flipVertical, corrupt/truncated/dimension-bomb rejection
- Optional Apple ImageIO fast path on macOS (-DBTRC_IMAGE_DECODE_USE_APPLE_IMAGEIO=1)
- Windows cross-compilation via zig cc (both portable and -DBTRC_IMAGE_DECODE_USE_WIC=1)
- WebAssembly (wasm32-wasi) compilation check via zig cc
"""

from __future__ import annotations

import binascii
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
IMAGE_DECODE_DIR = ROOT / "src" / "stdlib" / "Media" / "Image"
SCENE0_PNG = ROOT / "tests" / "fixtures" / "gpu" / "image_grid" / "Scene0.png"
SCENE1_PNG = ROOT / "tests" / "fixtures" / "gpu" / "image_grid" / "Scene1.png"
JPEG_CORPUS_BTRC = ROOT / "tests" / "corpus" / "stdlib" / "JPEG.btrc"


def _load_corpus_jpeg_fixtures() -> tuple[bytes, bytes, bytes]:
    hexs = re.findall(r'Bytes\.fromHex\("([0-9a-f]+)"\)', JPEG_CORPUS_BTRC.read_text(encoding="utf-8"))
    # [1]: 23x13 progressive SOF2 grayscale with AC refinement & DRI=2
    # [3]: 7x5 4:2:0 subsampled baseline color JPEG
    # [4]: exact 7x5 TurboJPEG RGBA output bytes
    return bytes.fromhex(hexs[1]), bytes.fromhex(hexs[3]), bytes.fromhex(hexs[4])


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = binascii.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _filter_rows(rows: list[bytes], bpp: int, filters: list[int]) -> bytes:
    out = bytearray()
    prev = bytes(len(rows[0]))
    for idx, row in enumerate(rows):
        f = filters[idx % len(filters)]
        out.append(f)
        for i, v in enumerate(row):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 0:
                out.append(v)
            elif f == 1:
                out.append((v - a) & 0xFF)
            elif f == 2:
                out.append((v - b) & 0xFF)
            elif f == 3:
                out.append((v - ((a + b) >> 1)) & 0xFF)
            elif f == 4:
                out.append((v - _paeth(a, b, c)) & 0xFF)
        prev = row
    return bytes(out)


def _make_png(
    width: int,
    height: int,
    bit_depth: int,
    color_type: int,
    raw_scanlines: bytes,
    *,
    interlace: int = 0,
    plte: bytes | None = None,
    trns: bytes | None = None,
    compress_level: int = 6,
    split_idat: int = 0,
) -> bytes:
    out = bytearray(b"\x89PNG\r\n\x1a\n")
    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, interlace)
    out += _png_chunk(b"IHDR", ihdr)
    if plte is not None:
        out += _png_chunk(b"PLTE", plte)
    if trns is not None:
        out += _png_chunk(b"tRNS", trns)
    compressed = zlib.compress(raw_scanlines, level=compress_level)
    if split_idat > 0:
        for i in range(0, len(compressed), split_idat):
            out += _png_chunk(b"IDAT", compressed[i : i + split_idat])
    else:
        out += _png_chunk(b"IDAT", compressed)
    out += _png_chunk(b"IEND", b"")
    return bytes(out)


def _build_fixtures(out_dir: Path) -> None:
    # 1. RGBA8 11x9 exercising all 5 PNG filters + split IDAT + dynamic deflate
    w, h = 11, 9
    rgba_rows = []
    rgba_flat = bytearray()
    for y in range(h):
        row = bytearray()
        for x in range(w):
            r = (x * 23 + y * 17) & 0xFF
            g = (x * 11 + y * 29 + 40) & 0xFF
            b = (255 - x * 19 + y * 7) & 0xFF
            a = 255 if (x + y) % 3 != 0 else ((x * 37 + y * 13) & 0xFF)
            row += bytes([r, g, b, a])
            rgba_flat += bytes([r, g, b, a])
        rgba_rows.append(bytes(row))
    (out_dir / "rgba8_filters.png").write_bytes(
        _make_png(w, h, 8, 6, _filter_rows(rgba_rows, 4, [0, 1, 2, 3, 4]), split_idat=19)
    )
    (out_dir / "rgba8_filters.rgba").write_bytes(bytes(rgba_flat))

    # 2. Stored (uncompressed) deflate block PNG
    (out_dir / "rgba8_stored.png").write_bytes(_make_png(w, h, 8, 6, _filter_rows(rgba_rows, 4, [0]), compress_level=0))

    # 3. Adam7 interlaced RGBA8 (13x11 odd size)
    iw, ih = 13, 11
    adam_px = bytearray()
    for y in range(ih):
        for x in range(iw):
            adam_px += bytes([(x * 19 + 5) & 255, (y * 23 + 11) & 255, ((x ^ y) * 17) & 255, 255])
    passes = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
    interlaced_raw = bytearray()
    for sx, sy, dx, dy in passes:
        if iw <= sx or ih <= sy:
            continue
        p_rows = []
        for y in range(sy, ih, dy):
            prow = bytearray()
            for x in range(sx, iw, dx):
                off = (y * iw + x) * 4
                prow += adam_px[off : off + 4]
            p_rows.append(bytes(prow))
        interlaced_raw += _filter_rows(p_rows, 4, [4, 1, 2, 3, 0])
    (out_dir / "rgba8_adam7.png").write_bytes(_make_png(iw, ih, 8, 6, bytes(interlaced_raw), interlace=1))
    (out_dir / "rgba8_adam7.rgba").write_bytes(bytes(adam_px))

    # 4. Indexed 4-bit PLTE + tRNS (7x5)
    pw, ph = 7, 5
    plte = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 250, 240, 10])
    trns = bytes([255, 128, 0])  # index 3 defaults to 255
    idx_rows = []
    idx_exp = bytearray()
    for y in range(ph):
        row = bytearray()
        for x in range(0, pw, 2):
            p0 = (x + y) % 4
            p1 = (x + 1 + y) % 4 if x + 1 < pw else 0
            row.append((p0 << 4) | p1)
        idx_rows.append(bytes(row))
        for x in range(pw):
            pi = (x + y) % 4
            a = trns[pi] if pi < len(trns) else 255
            idx_exp += bytes([plte[pi * 3], plte[pi * 3 + 1], plte[pi * 3 + 2], a])
    (out_dir / "indexed4_trns.png").write_bytes(
        _make_png(pw, ph, 4, 3, _filter_rows(idx_rows, 1, [0]), plte=plte, trns=trns)
    )
    (out_dir / "indexed4_trns.rgba").write_bytes(bytes(idx_exp))

    # 5. 16-bit RGB + tRNS (4x3)
    rw, rh = 4, 3
    rgb16_rows = []
    rgb16_exp = bytearray()
    for y in range(rh):
        row = bytearray()
        for x in range(rw):
            if x == 1 and y == 1:
                r16, g16, b16 = 0x1234, 0x5678, 0x9ABC
                a = 0
            else:
                r16 = ((x * 60 + 20) << 8) | 0x55
                g16 = ((y * 80 + 10) << 8) | 0xAA
                b16 = 0xF00F
                a = 255
            row += struct.pack(">HHH", r16, g16, b16)
            rgb16_exp += bytes([r16 >> 8, g16 >> 8, b16 >> 8, a])
        rgb16_rows.append(bytes(row))
    (out_dir / "rgb16_trns.png").write_bytes(
        _make_png(
            rw, rh, 16, 2, _filter_rows(rgb16_rows, 6, [1, 4, 3]), trns=struct.pack(">HHH", 0x1234, 0x5678, 0x9ABC)
        )
    )
    (out_dir / "rgb16_trns.rgba").write_bytes(bytes(rgb16_exp))

    # 6. 1-bit grayscale + tRNS (9x3)
    gw, gh = 9, 3
    g1_rows = []
    g1_exp = bytearray()
    for y in range(gh):
        bits = [((x + y) & 1) for x in range(gw)]
        row = bytearray((gw + 7) // 8)
        for x, b in enumerate(bits):
            if b:
                row[x >> 3] |= 1 << (7 - (x & 7))
            v = 255 if b else 0
            a = 0 if b == 0 else 255  # tRNS gray=0 is transparent
            g1_exp += bytes([v, v, v, a])
        g1_rows.append(bytes(row))
    (out_dir / "gray1_trns.png").write_bytes(
        _make_png(gw, gh, 1, 0, _filter_rows(g1_rows, 1, [0]), trns=struct.pack(">H", 0))
    )
    (out_dir / "gray1_trns.rgba").write_bytes(bytes(g1_exp))

    # 7. 64x32 solid 4-quadrant RGBA8 PNG for maxEdge prefiltered downscale + flipVertical
    dw, dh = 64, 32
    d_rows = []
    for y in range(dh):
        row = bytearray()
        for x in range(dw):
            if y < 16 and x < 32:
                row += bytes([200, 40, 20, 255])
            elif y < 16 and x >= 32:
                row += bytes([20, 200, 40, 255])
            elif y >= 16 and x < 32:
                row += bytes([40, 20, 200, 255])
            else:
                row += bytes([220, 220, 220, 255])
        d_rows.append(bytes(row))
    (out_dir / "quadrants_64x32.png").write_bytes(_make_png(dw, dh, 8, 6, _filter_rows(d_rows, 4, [1])))

    # 8. Dimension bomb PNG (50000x50000 IHDR, tiny body)
    bomb = bytearray(b"\x89PNG\r\n\x1a\n")
    bomb += _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 50000, 50000, 8, 6, 0, 0, 0))
    bomb += _png_chunk(b"IDAT", zlib.compress(b"\x00"))
    bomb += _png_chunk(b"IEND", b"")
    (out_dir / "bomb.png").write_bytes(bytes(bomb))

    # 9. Real baseline 4:2:0 JPEG + exact TurboJPEG expected RGBA + JFIF RGB-ID variant
    jpg_prog, jpg420, jpg420_expected = _load_corpus_jpeg_fixtures()
    (out_dir / "jpeg_420_7x5.jpg").write_bytes(jpg420)
    (out_dir / "jpeg_420_7x5.rgba").write_bytes(jpg420_expected)
    jpg_jfif_rgb = bytearray(jpg420)
    sof = jpg_jfif_rgb.index(b"\xff\xc0")
    sos = jpg_jfif_rgb.index(b"\xff\xda")
    jpg_jfif_rgb[sof + 10], jpg_jfif_rgb[sof + 13], jpg_jfif_rgb[sof + 16] = ord("R"), ord("G"), ord("B")
    jpg_jfif_rgb[sos + 5], jpg_jfif_rgb[sos + 7], jpg_jfif_rgb[sos + 9] = ord("R"), ord("G"), ord("B")
    (out_dir / "jpeg_jfif_rgb_7x5.jpg").write_bytes(bytes(jpg_jfif_rgb))

    # 10. Real progressive SOF2 JPEG with AC refinement + DRI/RST
    (out_dir / "jpeg_prog_23x13.jpg").write_bytes(jpg_prog)


HARNESS_C = r"""
#include "ImageDecode.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned char *readRaw(const char *path, size_t *outLen) {
	FILE *f = fopen(path, "rb");
	if (!f) return NULL;
	fseek(f, 0, SEEK_END);
	long n = ftell(f);
	fseek(f, 0, SEEK_SET);
	unsigned char *buf = (unsigned char *)malloc((size_t)n);
	if (!buf) { fclose(f); return NULL; }
	if (fread(buf, 1u, (size_t)n, f) != (size_t)n) { free(buf); fclose(f); return NULL; }
	fclose(f);
	*outLen = (size_t)n;
	return buf;
}

static int maxByteDiff(const unsigned char *a, const unsigned char *b, size_t n, int premultQuantBound) {
	int best = 0;
	for (size_t i = 0; i < n; i += 4) {
		int da = (int)a[i + 3] - (int)b[i + 3];
		if (da < 0) da = -da;
		if (da > best) best = da;
		if (premultQuantBound && b[i + 3] == 0) continue;
		int alphaAllowance = (premultQuantBound && b[i + 3] < 255) ? (1 + 255 / (int)b[i + 3]) : 0;
		for (size_t c = 0; c < 3; c++) {
			int d = (int)a[i + c] - (int)b[i + c];
			if (d < 0) d = -d;
			int excess = d > alphaAllowance ? (d - alphaAllowance) : 0;
			if (excess > best) best = excess;
		}
	}
	return best;
}

static int checkExactFile(const char *dir, const char *imgName, const char *refName, uint32_t expW, uint32_t expH, int maxTol, int ignoreTransparentRgb) {
	char pImg[512], pRef[512];
	snprintf(pImg, sizeof pImg, "%s/%s", dir, imgName);
	snprintf(pRef, sizeof pRef, "%s/%s", dir, refName);
	size_t refLen = 0;
	unsigned char *ref = readRaw(pRef, &refLen);
	if (!ref || refLen != (size_t)expW * (size_t)expH * 4u) { free(ref); return 1; }

	BtrcImageInfo info;
	if (btrcImageProbeFile(pImg, &info) != BTRC_IMAGE_DECODE_OK || info.width != expW || info.height != expH) {
		free(ref);
		return 2;
	}
	BtrcDecodedImage img;
	if (btrcImageDecodeFileRGBA8(pImg, NULL, &img) != BTRC_IMAGE_DECODE_OK) {
		free(ref);
		return 3;
	}
	if (img.width != expW || img.height != expH || img.stride != expW * 4u || img.callerOwned) {
		btrcImageFree(&img);
		free(ref);
		return 4;
	}
	int diff = maxByteDiff(img.pixels, ref, refLen, ignoreTransparentRgb);
	btrcImageFree(&img);
	free(ref);
	if (diff > maxTol) {
		fprintf(stderr, "FAIL %s: maxByteDiff=%d > tol=%d\n", imgName, diff, maxTol);
		return 5;
	}
	return 0;
}

int main(int argc, char **argv) {
	if (argc < 4) return 1;
	const char *dir = argv[1];
	const char *scene0 = argv[2];
	const char *scene1 = argv[3];
	const int isAppleNative =
#if defined(BTRC_IMAGE_DECODE_USE_APPLE_IMAGEIO) && BTRC_IMAGE_DECODE_USE_APPLE_IMAGEIO
		1;
#else
		0;
#endif

	/* 1. PNG matrix: all 5 filters + split IDAT + stored deflate + Adam7 + 4-bit PLTE+tRNS + 16-bit RGB+tRNS + 1-bit Gray+tRNS */
	/* ImageIO premultiplies then unpremultiplies alpha (losing RGB on alpha==0 and rounding up to 2 LSB on low alpha). */
	int pngTol = isAppleNative ? 4 : 0;
	if (checkExactFile(dir, "rgba8_filters.png", "rgba8_filters.rgba", 11, 9, pngTol, isAppleNative) != 0) return 10;
	if (checkExactFile(dir, "rgba8_stored.png", "rgba8_filters.rgba", 11, 9, pngTol, isAppleNative) != 0) return 11;
	if (checkExactFile(dir, "rgba8_adam7.png", "rgba8_adam7.rgba", 13, 11, 0, isAppleNative) != 0) return 12;
	if (checkExactFile(dir, "indexed4_trns.png", "indexed4_trns.rgba", 7, 5, pngTol, isAppleNative) != 0) return 13;
	if (checkExactFile(dir, "rgb16_trns.png", "rgb16_trns.rgba", 4, 3, pngTol, isAppleNative) != 0) return 14;
	if (checkExactFile(dir, "gray1_trns.png", "gray1_trns.rgba", 9, 3, pngTol, isAppleNative) != 0) return 15;

	/* 2. Real repo PNG fixtures (Scene0.png, Scene1.png) */
	BtrcDecodedImage s0, s1;
	if (btrcImageDecodeFileRGBA8(scene0, NULL, &s0) != BTRC_IMAGE_DECODE_OK || s0.width == 0 || s0.height == 0) return 20;
	if (btrcImageDecodeFileRGBA8(scene1, NULL, &s1) != BTRC_IMAGE_DECODE_OK || s1.width == 0 || s1.height == 0) return 21;
	btrcImageFreePixels(s0.pixels); /* test raw pixel free API (for AssetResidency.h handoff) */
	btrcImageFree(&s1);

	/* 3. Baseline 4:2:0 color JPEG (odd 7x5, exact TurboJPEG parity on portable, <=6 on Apple color management) */
	int jpegTol = isAppleNative ? 6 : 0;
	if (checkExactFile(dir, "jpeg_420_7x5.jpg", "jpeg_420_7x5.rgba", 7, 5, jpegTol, 0) != 0) return 30;
	if (checkExactFile(dir, "jpeg_jfif_rgb_7x5.jpg", "jpeg_420_7x5.rgba", 7, 5, jpegTol, 0) != 0) return 31;

	/* 4. Progressive SOF2 grayscale JPEG with AC refinement + DRI/RST (23x13) */
	{
		char pProg[512];
		snprintf(pProg, sizeof pProg, "%s/jpeg_prog_23x13.jpg", dir);
		BtrcImageInfo pinfo;
		if (btrcImageProbeFile(pProg, &pinfo) != BTRC_IMAGE_DECODE_OK || pinfo.format != BTRC_IMAGE_FORMAT_JPEG ||
			pinfo.width != 23 || pinfo.height != 13 || pinfo.channels != 1) return 40;
		BtrcDecodedImage prog;
		if (btrcImageDecodeFileRGBA8(pProg, NULL, &prog) != BTRC_IMAGE_DECODE_OK) return 41;
		if (prog.width != 23 || prog.height != 13) { btrcImageFree(&prog); return 42; }
		int r1 = prog.pixels[(1 * 23 + 1) * 4];
		int r2 = prog.pixels[(6 * 23 + 13) * 4];
		int r3 = prog.pixels[(12 * 23 + 21) * 4];
		int tol = isAppleNative ? 6 : 1;
		if (abs(r1 - 19) > tol || abs(r2 - 169) > tol || abs(r3 - 46) > tol) {
			fprintf(stderr, "FAIL progressive JPEG: got (%d,%d,%d) expected ~(19,169,46)\n", r1, r2, r3);
			btrcImageFree(&prog);
			return 43;
		}
		btrcImageFree(&prog);
	}

	/* 5. DecodeInto caller buffer, BUFFER_TOO_SMALL, maxEdge prefiltered downscale, and flipVertical */
	{
		char pQuad[512];
		snprintf(pQuad, sizeof pQuad, "%s/quadrants_64x32.png", dir);
		BtrcImageDecodeOptions opt = btrcImageDecodeDefaultOptions();
		opt.maxEdge = 16;
		unsigned char tooSmall[16];
		BtrcDecodedImage smallRes;
		if (btrcImageDecodeFileIntoRGBA8(pQuad, &opt, tooSmall, sizeof tooSmall, &smallRes) != BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL) return 50;
		if (smallRes.width != 16 || smallRes.height != 8 || smallRes.originalWidth != 64 || smallRes.originalHeight != 32) return 51;

		unsigned char poolBuf[16 * 8 * 4];
		BtrcDecodedImage scaled;
		if (btrcImageDecodeFileIntoRGBA8(pQuad, &opt, poolBuf, sizeof poolBuf, &scaled) != BTRC_IMAGE_DECODE_OK) return 52;
		if (scaled.pixels != poolBuf || !scaled.callerOwned || scaled.width != 16 || scaled.height != 8) return 53;
		/* Top-left quadrant (1,1) should be (200, 40, 20, 255); bottom-right (14,6) should be (220, 220, 220, 255). */
		const unsigned char *tl = poolBuf + (1 * 16 + 1) * 4;
		const unsigned char *br = poolBuf + (6 * 16 + 14) * 4;
		if (abs((int)tl[0] - 200) > 2 || abs((int)tl[1] - 40) > 2 || abs((int)tl[2] - 20) > 2 || tl[3] != 255) return 54;
		if (abs((int)br[0] - 220) > 2 || abs((int)br[1] - 220) > 2 || abs((int)br[2] - 220) > 2 || br[3] != 255) return 55;
		btrcImageFree(&scaled); /* must not free callerOwned poolBuf */

		opt.flipVertical = true;
		if (btrcImageDecodeFileIntoRGBA8(pQuad, &opt, poolBuf, sizeof poolBuf, &scaled) != BTRC_IMAGE_DECODE_OK) return 56;
		/* After vertical flip, top-left (1,1) is former bottom-left (40, 20, 200, 255). */
		const unsigned char *ftl = poolBuf + (1 * 16 + 1) * 4;
		if (abs((int)ftl[0] - 40) > 2 || abs((int)ftl[1] - 20) > 2 || abs((int)ftl[2] - 200) > 2) return 57;
		btrcImageFree(&scaled);
	}

	/* 6. Hardening: bomb, corrupt, truncated, unsupported, missing file, null args */
	{
		char pBomb[512];
		snprintf(pBomb, sizeof pBomb, "%s/bomb.png", dir);
		BtrcDecodedImage bad;
		if (btrcImageDecodeFileRGBA8(pBomb, NULL, &bad) != BTRC_IMAGE_DECODE_LIMIT_EXCEEDED) return 60;
		if (btrcImageDecodeFileRGBA8("/nonexistent/btrc_missing_image.png", NULL, &bad) != BTRC_IMAGE_DECODE_IO_ERROR) return 61;
		unsigned char junk[16] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16};
		if (btrcImageSniffFormat(junk, sizeof junk) != BTRC_IMAGE_FORMAT_UNKNOWN) return 62;
		if (btrcImageDecodeMemoryRGBA8(junk, sizeof junk, NULL, &bad) != BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT) return 63;
		if (btrcImageDecodeMemoryRGBA8(NULL, 0, NULL, &bad) != BTRC_IMAGE_DECODE_INVALID_ARGUMENT) return 64;
		/* Truncated PNG header */
		unsigned char truncPng[12] = {137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13};
		if (btrcImageDecodeMemoryRGBA8(truncPng, sizeof truncPng, NULL, &bad) != BTRC_IMAGE_DECODE_CORRUPT_DATA) return 65;
		/* Truncated JPEG */
		unsigned char truncJpg[8] = {0xFF, 0xD8, 0xFF, 0xC0, 0x00, 0x11, 0x08, 0x00};
		if (btrcImageDecodeMemoryRGBA8(truncJpg, sizeof truncJpg, NULL, &bad) != BTRC_IMAGE_DECODE_CORRUPT_DATA) return 66;
	}

	printf("PASS ImageDecodeCAbi (appleNative=%d)\n", isAppleNative);
	return 0;
}
"""

MULTI_TU_IMPL_C = """
#define BTRC_IMAGE_DECODE_IMPLEMENTATION
#include "ImageDecode.h"
"""

MULTI_TU_CALLER_C = """
#define BTRC_IMAGE_DECODE_DECLARATIONS_ONLY
#include "ImageDecode.h"
int main(void) {
	unsigned char pngSig[8] = {137, 80, 78, 71, 13, 10, 26, 10};
	unsigned char jpgSig[2] = {0xFF, 0xD8};
	if (btrcImageSniffFormat(pngSig, sizeof pngSig) != BTRC_IMAGE_FORMAT_PNG) return 1;
	if (btrcImageSniffFormat(jpgSig, sizeof jpgSig) != BTRC_IMAGE_FORMAT_JPEG) return 2;
	BtrcImageDecodeOptions opt = btrcImageDecodeDefaultOptions();
	if (opt.maxWidth != BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE) return 3;
	return 0;
}
"""


def _host_cc() -> str:
    if sys.platform == "darwin" and Path("/usr/bin/clang").is_file():
        return "/usr/bin/clang"
    cc = shutil.which("clang") or shutil.which("gcc")
    if not cc:
        pytest.skip("C compiler unavailable")
    return cc


def _clean_env() -> dict[str, str]:
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    return {k: v for k, v in os.environ.items() if sys.platform != "darwin" or k not in nix_on_apple}


@pytest.mark.parametrize("sanitize", [False, True])
def test_image_decode_c_abi_portable(sanitize: bool, tmp_path: Path) -> None:
    cc = _host_cc()
    _build_fixtures(tmp_path)
    src = tmp_path / "harness.c"
    src.write_text(HARNESS_C, encoding="utf-8")
    exe = tmp_path / ("harness_san" if sanitize else "harness")
    flags = ["-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror", f"-I{IMAGE_DECODE_DIR}"]
    if sanitize:
        flags += ["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-fno-sanitize-recover=all"]
    else:
        flags += ["-O2"]
    build = subprocess.run(
        [cc, *flags, str(src), "-o", str(exe)], capture_output=True, text=True, env=_clean_env(), timeout=120
    )
    assert build.returncode == 0, build.stderr
    env = _clean_env()
    if sanitize:
        env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    run = subprocess.run(
        [str(exe), str(tmp_path), str(SCENE0_PNG), str(SCENE1_PNG)], capture_output=True, text=True, env=env, timeout=60
    )
    assert run.returncode == 0, f"exit={run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}"
    assert "PASS ImageDecodeCAbi (appleNative=0)" in run.stdout


def test_image_decode_c_abi_multi_tu_linkage(tmp_path: Path) -> None:
    cc = _host_cc()
    impl_c = tmp_path / "impl.c"
    caller_c = tmp_path / "caller.c"
    impl_c.write_text(MULTI_TU_IMPL_C, encoding="utf-8")
    caller_c.write_text(MULTI_TU_CALLER_C, encoding="utf-8")
    exe = tmp_path / "multi_tu"
    flags = ["-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror", "-O2", f"-I{IMAGE_DECODE_DIR}"]
    build = subprocess.run(
        [cc, *flags, str(impl_c), str(caller_c), "-o", str(exe)],
        capture_output=True,
        text=True,
        env=_clean_env(),
        timeout=120,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, env=_clean_env(), timeout=30)
    assert run.returncode == 0, run.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple ImageIO fast path runs on macOS")
def test_image_decode_c_abi_apple_imageio_fast_path(tmp_path: Path) -> None:
    cc = _host_cc()
    _build_fixtures(tmp_path)
    src = tmp_path / "harness_apple.c"
    src.write_text(HARNESS_C, encoding="utf-8")
    exe = tmp_path / "harness_apple"
    flags = [
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O1",
        "-g",
        "-fsanitize=address,undefined",
        "-fno-omit-frame-pointer",
        "-fno-sanitize-recover=all",
        "-DBTRC_IMAGE_DECODE_USE_APPLE_IMAGEIO=1",
        f"-I{IMAGE_DECODE_DIR}",
    ]
    build = subprocess.run(
        [
            cc,
            *flags,
            str(src),
            "-framework",
            "ImageIO",
            "-framework",
            "CoreGraphics",
            "-framework",
            "CoreFoundation",
            "-o",
            str(exe),
        ],
        capture_output=True,
        text=True,
        env=_clean_env(),
        timeout=120,
    )
    assert build.returncode == 0, build.stderr
    env = _clean_env()
    env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
    env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    run = subprocess.run(
        [str(exe), str(tmp_path), str(SCENE0_PNG), str(SCENE1_PNG)], capture_output=True, text=True, env=env, timeout=60
    )
    assert run.returncode == 0, f"exit={run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}"
    assert "PASS ImageDecodeCAbi (appleNative=1)" in run.stdout


@pytest.mark.parametrize("use_wic", [False, True])
def test_image_decode_c_abi_windows_cross_compile(use_wic: bool, tmp_path: Path) -> None:
    zig = shutil.which("zig")
    if not zig:
        pytest.skip("zig unavailable for Windows cross-compile")
    src = tmp_path / "win_check.c"
    src.write_text(HARNESS_C, encoding="utf-8")
    out_exe = tmp_path / ("win_wic.exe" if use_wic else "win_portable.exe")
    cmd = [
        zig,
        "cc",
        "-target",
        "x86_64-windows-gnu",
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O2",
        f"-I{IMAGE_DECODE_DIR}",
    ]
    if use_wic:
        cmd.append("-DBTRC_IMAGE_DECODE_USE_WIC=1")
    cmd += [str(src), "-o", str(out_exe)]
    if use_wic:
        cmd += ["-lwindowscodecs", "-lole32", "-luuid"]
    build = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert build.returncode == 0, build.stderr
    assert out_exe.is_file() and out_exe.stat().st_size > 0


def test_image_decode_c_abi_wasm32_cross_compile(tmp_path: Path) -> None:
    zig = shutil.which("zig")
    if not zig:
        pytest.skip("zig unavailable for wasm32 cross-compile")
    src = tmp_path / "wasm_check.c"
    src.write_text(MULTI_TU_CALLER_C.replace("#define BTRC_IMAGE_DECODE_DECLARATIONS_ONLY\n", ""), encoding="utf-8")
    out_wasm = tmp_path / "wasm_check.wasm"
    cmd = [
        zig,
        "cc",
        "-target",
        "wasm32-wasi",
        "-std=c11",
        "-pedantic-errors",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O2",
        f"-I{IMAGE_DECODE_DIR}",
        str(src),
        "-o",
        str(out_wasm),
    ]
    build = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert build.returncode == 0, build.stderr
    assert out_wasm.is_file() and out_wasm.stat().st_size > 0
