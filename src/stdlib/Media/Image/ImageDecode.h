#ifndef BTRC_MEDIA_IMAGE_DECODE_H
#define BTRC_MEDIA_IMAGE_DECODE_H

/* Runtime-free C11 RGBA8 image decoder: the raw boundary companion to
 * Library.Media.Image.SystemImageDecoder, alongside System/IPC/RecordRing.h,
 * System/IPC/SnapshotCell.h, and GPU/AssetResidency.h.
 *
 * Injected or --no-stdlib libraries (preload renderers, Vulkan layers, foreign
 * host engines) include this header without pulling in the BTRC runtime, ARC,
 * or third-party codecs (no libpng, libjpeg, zlib, or stb_image).
 *
 * Output contract:
 *   - Tightly packed straight sRGB RGBA8 rows, top-to-bottom by default (or
 *     bottom-to-top when options->flipVertical is true), stride = width * 4,
 *     suitable for direct or row-band GPU texture upload via AssetResidency.h.
 *   - Supports PNG (color types 0/2/3/4/6, bit depths 1/2/4/8/16, tRNS, PLTE,
 *     all 5 scanline filters, non-interlaced and Adam7 interlaced, RFC 1950/1951
 *     stored/fixed/dynamic deflate) and JPEG (baseline SOF0, extended SOF1,
 *     progressive SOF2, grayscale/YCbCr/Adobe RGB/CMYK/YCCK, 4:4:4/4:2:2/4:2:0
 *     and arbitrary 1..4 sampling factors, DRI/RST restart markers).
 *   - Optional platform-native fast paths when the caller links the OS codec
 *     frameworks/libraries:
 *       * macOS / iOS: define BTRC_IMAGE_DECODE_USE_APPLE_IMAGEIO=1 and link
 *         -framework ImageIO -framework CoreGraphics -framework CoreFoundation
 *       * Windows: define BTRC_IMAGE_DECODE_USE_WIC=1 and link
 *         -lwindowscodecs -lole32 -luuid
 *     Without those opt-in macros, every platform (Linux, macOS, Windows,
 *     Android, Web) uses the built-in zero-dependency C11 PNG/JPEG decoder
 *     with no extra link flags (not even -lm).
 *
 * Linkage control:
 *   - Default: all entrypoints are `static inline` (single-TU drop-in).
 *   - Multi-TU sharing: define BTRC_IMAGE_DECODE_DECLARATIONS_ONLY in headers
 *     and BTRC_IMAGE_DECODE_IMPLEMENTATION in exactly one .c translation unit.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(__APPLE__) && defined(BTRC_IMAGE_DECODE_USE_APPLE_IMAGEIO) && BTRC_IMAGE_DECODE_USE_APPLE_IMAGEIO
#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CoreGraphics.h>
#include <ImageIO/ImageIO.h>
#define BTRC_IMG_HAVE_APPLE_IMAGEIO_ 1
#else
#define BTRC_IMG_HAVE_APPLE_IMAGEIO_ 0
#endif

#if defined(_WIN32) && defined(BTRC_IMAGE_DECODE_USE_WIC) && BTRC_IMAGE_DECODE_USE_WIC
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef COBJMACROS
#define COBJMACROS
#endif
#include <windows.h>
#include <objbase.h>
#include <wincodec.h>
#define BTRC_IMG_HAVE_WIC_ 1
#else
#define BTRC_IMG_HAVE_WIC_ 0
#endif

#if defined(BTRC_IMAGE_DECODE_DECLARATIONS_ONLY)
#define BTRC_IMG_API_ extern
#elif defined(BTRC_IMAGE_DECODE_IMPLEMENTATION)
#define BTRC_IMG_API_
#else
#define BTRC_IMG_API_ static inline
#endif

#define BTRC_IMAGE_DECODE_VERSION 1u
#define BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE 16384u
#define BTRC_IMAGE_DECODE_DEFAULT_MAX_PIXELS UINT64_C(268435200)
#define BTRC_IMAGE_DECODE_MAX_FILE_BYTES (UINT64_C(256) * UINT64_C(1024) * UINT64_C(1024))

typedef enum BtrcImageFormat {
	BTRC_IMAGE_FORMAT_UNKNOWN = 0,
	BTRC_IMAGE_FORMAT_PNG = 1,
	BTRC_IMAGE_FORMAT_JPEG = 2
} BtrcImageFormat;

typedef enum BtrcImageDecodeStatus {
	BTRC_IMAGE_DECODE_OK = 0,
	BTRC_IMAGE_DECODE_INVALID_ARGUMENT = 1,
	BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT = 2,
	BTRC_IMAGE_DECODE_CORRUPT_DATA = 3,
	BTRC_IMAGE_DECODE_LIMIT_EXCEEDED = 4,
	BTRC_IMAGE_DECODE_OUT_OF_MEMORY = 5,
	BTRC_IMAGE_DECODE_IO_ERROR = 6,
	BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL = 7
} BtrcImageDecodeStatus;

typedef struct BtrcImageInfo {
	BtrcImageFormat format;
	uint32_t width;
	uint32_t height;
	uint32_t channels;
	uint32_t bitDepth;
} BtrcImageInfo;

typedef struct BtrcImageDecodeOptions {
	uint32_t maxWidth;  /* 0 -> BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE */
	uint32_t maxHeight; /* 0 -> BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE */
	uint64_t maxPixels; /* 0 -> BTRC_IMAGE_DECODE_DEFAULT_MAX_PIXELS */
	uint32_t maxEdge;   /* 0 -> full resolution; >0 -> prefiltered fit inside maxEdge */
	bool flipVertical;  /* false -> top-to-bottom; true -> bottom-to-top */
} BtrcImageDecodeOptions;

typedef struct BtrcDecodedImage {
	unsigned char *pixels;
	uint32_t width;
	uint32_t height;
	uint32_t stride;
	uint32_t originalWidth;
	uint32_t originalHeight;
	BtrcImageFormat format;
	BtrcImageDecodeStatus status;
	bool callerOwned;
} BtrcDecodedImage;

BTRC_IMG_API_ BtrcImageDecodeOptions btrcImageDecodeDefaultOptions(void);
BTRC_IMG_API_ BtrcImageFormat btrcImageSniffFormat(const unsigned char *data, size_t len);
BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageProbeMemory(const unsigned char *data, size_t len, BtrcImageInfo *outInfo);
BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageProbeFile(const char *path, BtrcImageInfo *outInfo);
BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeMemoryRGBA8(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *options, BtrcDecodedImage *outImage);
BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeMemoryIntoRGBA8(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *options,
	unsigned char *dst, size_t dstBytes, BtrcDecodedImage *outImage);
BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeFileRGBA8(
	const char *path, const BtrcImageDecodeOptions *options, BtrcDecodedImage *outImage);
BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeFileIntoRGBA8(
	const char *path, const BtrcImageDecodeOptions *options,
	unsigned char *dst, size_t dstBytes, BtrcDecodedImage *outImage);
BTRC_IMG_API_ void btrcImageFree(BtrcDecodedImage *image);
BTRC_IMG_API_ void btrcImageFreePixels(unsigned char *pixels);

#if !defined(BTRC_IMAGE_DECODE_DECLARATIONS_ONLY)

/* =========================================================================
 * Common helpers, bounds checks, post-processing (box-area downscale, flip)
 * ========================================================================= */

static inline uint16_t btrcImgReadBe16_(const unsigned char *p) {
	return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static inline uint32_t btrcImgReadBe32_(const unsigned char *p) {
	return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static inline unsigned char btrcImgClampU8_(int32_t v) {
	if (v <= 0) { return 0u; }
	if (v >= 255) { return 255u; }
	return (unsigned char)v;
}

static inline BtrcImageDecodeOptions btrcImgResolveOptions_(const BtrcImageDecodeOptions *options) {
	BtrcImageDecodeOptions out;
	if (options != NULL) {
		out = *options;
	} else {
		memset(&out, 0, sizeof out);
	}
	if (out.maxWidth == 0u || out.maxWidth > BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE) {
		out.maxWidth = BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE;
	}
	if (out.maxHeight == 0u || out.maxHeight > BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE) {
		out.maxHeight = BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE;
	}
	if (out.maxPixels == 0u || out.maxPixels > BTRC_IMAGE_DECODE_DEFAULT_MAX_PIXELS) {
		out.maxPixels = BTRC_IMAGE_DECODE_DEFAULT_MAX_PIXELS;
	}
	return out;
}

static inline bool btrcImgCheckDimensions_(uint32_t w, uint32_t h, const BtrcImageDecodeOptions *opt) {
	if (w == 0u || h == 0u) { return false; }
	if (w > opt->maxWidth || h > opt->maxHeight) { return false; }
	uint64_t pixels = (uint64_t)w * (uint64_t)h;
	if (pixels > opt->maxPixels || pixels > BTRC_IMAGE_DECODE_DEFAULT_MAX_PIXELS) { return false; }
	if (pixels > (uint64_t)(SIZE_MAX / 4u)) { return false; }
	return true;
}

static inline void btrcImgComputeTargetSize_(uint32_t w, uint32_t h, uint32_t maxEdge, uint32_t *outW, uint32_t *outH) {
	uint32_t edge = w > h ? w : h;
	if (maxEdge == 0u || edge <= maxEdge) {
		*outW = w;
		*outH = h;
		return;
	}
	uint32_t tw = (uint32_t)(((uint64_t)w * (uint64_t)maxEdge + (uint64_t)(edge / 2u)) / (uint64_t)edge);
	uint32_t th = (uint32_t)(((uint64_t)h * (uint64_t)maxEdge + (uint64_t)(edge / 2u)) / (uint64_t)edge);
	if (tw == 0u) { tw = 1u; }
	if (th == 0u) { th = 1u; }
	*outW = tw;
	*outH = th;
}

/* Prefiltered box-area downscale (exact integer-weighted footprint average). */
static inline void btrcImgDownscaleRGBA8_(
	const unsigned char *src, uint32_t srcW, uint32_t srcH,
	unsigned char *dst, uint32_t dstW, uint32_t dstH) {
	for (uint32_t dy = 0u; dy < dstH; dy++) {
		uint32_t sy0 = (uint32_t)(((uint64_t)dy * (uint64_t)srcH) / (uint64_t)dstH);
		uint32_t sy1 = (uint32_t)(((uint64_t)(dy + 1u) * (uint64_t)srcH + (uint64_t)dstH - 1u) / (uint64_t)dstH);
		if (sy1 <= sy0) { sy1 = sy0 + 1u; }
		if (sy1 > srcH) { sy1 = srcH; }
		for (uint32_t dx = 0u; dx < dstW; dx++) {
			uint32_t sx0 = (uint32_t)(((uint64_t)dx * (uint64_t)srcW) / (uint64_t)dstW);
			uint32_t sx1 = (uint32_t)(((uint64_t)(dx + 1u) * (uint64_t)srcW + (uint64_t)dstW - 1u) / (uint64_t)dstW);
			if (sx1 <= sx0) { sx1 = sx0 + 1u; }
			if (sx1 > srcW) { sx1 = srcW; }
			uint64_t sumR = 0u, sumG = 0u, sumB = 0u, sumA = 0u, count = 0u;
			for (uint32_t sy = sy0; sy < sy1; sy++) {
				const unsigned char *row = src + ((size_t)sy * (size_t)srcW + (size_t)sx0) * 4u;
				for (uint32_t sx = sx0; sx < sx1; sx++) {
					sumR += row[0];
					sumG += row[1];
					sumB += row[2];
					sumA += row[3];
					row += 4;
					count++;
				}
			}
			unsigned char *out = dst + ((size_t)dy * (size_t)dstW + (size_t)dx) * 4u;
			uint64_t half = count / 2u;
			out[0] = (unsigned char)((sumR + half) / count);
			out[1] = (unsigned char)((sumG + half) / count);
			out[2] = (unsigned char)((sumB + half) / count);
			out[3] = (unsigned char)((sumA + half) / count);
		}
	}
}

static inline void btrcImgFlipVerticalInPlace_(unsigned char *pixels, uint32_t width, uint32_t height) {
	if (height <= 1u) { return; }
	size_t stride = (size_t)width * 4u;
	unsigned char stackTmp[1024];
	unsigned char *tmp = stride <= sizeof stackTmp ? stackTmp : (unsigned char *)malloc(stride);
	if (tmp != NULL) {
		for (uint32_t y = 0u; y < height / 2u; y++) {
			unsigned char *top = pixels + (size_t)y * stride;
			unsigned char *bot = pixels + (size_t)(height - 1u - y) * stride;
			memcpy(tmp, top, stride);
			memcpy(top, bot, stride);
			memcpy(bot, tmp, stride);
		}
		if (tmp != stackTmp) { free(tmp); }
		return;
	}
	for (uint32_t y = 0u; y < height / 2u; y++) {
		unsigned char *top = pixels + (size_t)y * stride;
		unsigned char *bot = pixels + (size_t)(height - 1u - y) * stride;
		for (size_t i = 0u; i < stride; i++) {
			unsigned char t = top[i];
			top[i] = bot[i];
			bot[i] = t;
		}
	}
}

/* =========================================================================
 * Portable RFC 1950/1951 Zlib + Deflate inflater (for PNG)
 * ========================================================================= */

typedef struct BtrcImgDeflateHuff_ {
	uint16_t fast[512];    /* 9-bit LSB-first fast table: (len << 10) | sym */
	uint16_t count[16];    /* codes per bit length 1..15 */
	uint16_t firstCode[16];
	uint16_t firstSym[16];
	uint16_t symbols[288];
} BtrcImgDeflateHuff_;

typedef struct BtrcImgBitIn_ {
	const unsigned char *data;
	size_t len;
	size_t pos;
	uint64_t buf;
	int bits;
} BtrcImgBitIn_;

static inline void btrcImgBitFill_(BtrcImgBitIn_ *in, int need) {
	while (in->bits < need && in->pos < in->len) {
		in->buf |= (uint64_t)in->data[in->pos++] << in->bits;
		in->bits += 8;
	}
}

static inline bool btrcImgBitRead_(BtrcImgBitIn_ *in, int count, uint32_t *out) {
	if (count == 0) {
		*out = 0u;
		return true;
	}
	btrcImgBitFill_(in, count);
	if (in->bits < count) { return false; }
	*out = (uint32_t)(in->buf & ((UINT64_C(1) << count) - 1u));
	in->buf >>= count;
	in->bits -= count;
	return true;
}

static inline uint32_t btrcImgBitReverse_(uint32_t code, int len) {
	uint32_t r = 0u;
	for (int i = 0; i < len; i++) {
		r = (r << 1) | (code & 1u);
		code >>= 1;
	}
	return r;
}

static inline bool btrcImgDeflateBuildHuff_(
	BtrcImgDeflateHuff_ *h, const uint8_t *lengths, int numSyms, bool allowEmpty) {
	memset(h, 0, sizeof *h);
	if (numSyms > 288) { return false; }
	int total = 0;
	for (int i = 0; i < numSyms; i++) {
		if (lengths[i] > 15u) { return false; }
		if (lengths[i] > 0u) {
			h->count[lengths[i]]++;
			total++;
		}
	}
	if (total == 0) { return allowEmpty; }

	uint32_t code = 0u;
	uint16_t symOffset = 0u;
	uint16_t nextIdx[16];
	memset(nextIdx, 0, sizeof nextIdx);
	for (int len = 1; len <= 15; len++) {
		code <<= 1;
		h->firstCode[len] = (uint16_t)code;
		h->firstSym[len] = symOffset;
		nextIdx[len] = symOffset;
		uint32_t c = h->count[len];
		if (code + c > (UINT32_C(1) << len)) { return false; }
		code += c;
		symOffset = (uint16_t)(symOffset + c);
	}
	for (int sym = 0; sym < numSyms; sym++) {
		uint8_t len = lengths[sym];
		if (len > 0u) {
			uint16_t idx = nextIdx[len]++;
			h->symbols[idx] = (uint16_t)sym;
			if (len <= 9u) {
				uint32_t cw = (uint32_t)h->firstCode[len] + (uint32_t)(idx - h->firstSym[len]);
				uint32_t rev = btrcImgBitReverse_(cw, (int)len);
				uint32_t step = UINT32_C(1) << len;
				uint16_t packed = (uint16_t)(((uint32_t)len << 10) | (uint32_t)sym);
				for (uint32_t slot = rev; slot < 512u; slot += step) {
					h->fast[slot] = packed;
				}
			}
		}
	}
	return true;
}

static inline bool btrcImgDeflateDecodeSym_(BtrcImgBitIn_ *in, const BtrcImgDeflateHuff_ *h, uint32_t *outSym) {
	btrcImgBitFill_(in, 15);
	uint16_t entry = h->fast[in->buf & 511u];
	if (entry != 0u) {
		int len = (int)(entry >> 10);
		if (in->bits < len) { return false; }
		in->buf >>= len;
		in->bits -= len;
		*outSym = (uint32_t)(entry & 1023u);
		return true;
	}
	uint32_t code = 0u;
	for (int len = 1; len <= 15; len++) {
		if (in->bits < 1) {
			btrcImgBitFill_(in, 1);
			if (in->bits < 1) { return false; }
		}
		code = (code << 1) | (uint32_t)(in->buf & 1u);
		in->buf >>= 1;
		in->bits--;
		uint32_t first = h->firstCode[len];
		uint32_t count = h->count[len];
		if (code >= first && code - first < count) {
			*outSym = h->symbols[h->firstSym[len] + (code - first)];
			return true;
		}
	}
	return false;
}

static inline BtrcImageDecodeStatus btrcImgZlibInflate_(
	const unsigned char *src, size_t srcLen, unsigned char *dst, size_t expectedLen, size_t *outWritten) {
	static const uint16_t lenBase[29] = {
		3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
		35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258
	};
	static const uint8_t lenExtra[29] = {
		0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
		3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0
	};
	static const uint16_t distBase[30] = {
		1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
		257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577
	};
	static const uint8_t distExtra[30] = {
		0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
		7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13
	};
	static const uint8_t clOrder[19] = {
		16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15
	};

	if (srcLen < 6u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
	uint32_t cmf = src[0];
	uint32_t flg = src[1];
	if ((cmf & 0x0Fu) != 8u || (cmf >> 4) > 7u || (((cmf << 8) | flg) % 31u) != 0u || (flg & 0x20u) != 0u) {
		return BTRC_IMAGE_DECODE_CORRUPT_DATA;
	}

	BtrcImgBitIn_ in;
	in.data = src + 2;
	in.len = srcLen - 2u;
	in.pos = 0u;
	in.buf = 0u;
	in.bits = 0;

	BtrcImgDeflateHuff_ litHuff;
	BtrcImgDeflateHuff_ distHuff;
	BtrcImgDeflateHuff_ clHuff;

	size_t outPos = 0u;
	bool finalBlock = false;
	while (!finalBlock) {
		uint32_t bfinal = 0u, btype = 0u;
		if (!btrcImgBitRead_(&in, 1, &bfinal) || !btrcImgBitRead_(&in, 2, &btype)) {
			return BTRC_IMAGE_DECODE_CORRUPT_DATA;
		}
		finalBlock = bfinal != 0u;
		if (btype == 0u) {
			/* Uncompressed stored block: align to byte boundary. */
			int drop = in.bits & 7;
			in.buf >>= drop;
			in.bits -= drop;
			/* Return whole buffered bytes back to stream cursor. */
			while (in.bits >= 8) {
				in.pos--;
				in.bits -= 8;
			}
			in.buf = 0u;
			in.bits = 0;
			if (in.len - in.pos < 4u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			uint16_t blen = (uint16_t)((uint16_t)in.data[in.pos] | ((uint16_t)in.data[in.pos + 1u] << 8));
			uint16_t nlen = (uint16_t)((uint16_t)in.data[in.pos + 2u] | ((uint16_t)in.data[in.pos + 3u] << 8));
			in.pos += 4u;
			if ((uint16_t)(blen ^ nlen) != 0xFFFFu) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			if (in.len - in.pos < blen || expectedLen - outPos < blen) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			if (blen > 0u) {
				memcpy(dst + outPos, in.data + in.pos, blen);
				in.pos += blen;
				outPos += blen;
			}
			continue;
		}
		if (btype == 3u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }

		if (btype == 1u) {
			uint8_t litLens[288];
			uint8_t distLens[32];
			for (int i = 0; i <= 143; i++) { litLens[i] = 8u; }
			for (int i = 144; i <= 255; i++) { litLens[i] = 9u; }
			for (int i = 256; i <= 279; i++) { litLens[i] = 7u; }
			for (int i = 280; i <= 287; i++) { litLens[i] = 8u; }
			for (int i = 0; i < 32; i++) { distLens[i] = 5u; }
			if (!btrcImgDeflateBuildHuff_(&litHuff, litLens, 288, false) ||
				!btrcImgDeflateBuildHuff_(&distHuff, distLens, 32, false)) {
				return BTRC_IMAGE_DECODE_CORRUPT_DATA;
			}
		} else {
			uint32_t hlit = 0u, hdist = 0u, hclen = 0u;
			if (!btrcImgBitRead_(&in, 5, &hlit) || !btrcImgBitRead_(&in, 5, &hdist) || !btrcImgBitRead_(&in, 4, &hclen)) {
				return BTRC_IMAGE_DECODE_CORRUPT_DATA;
			}
			hlit += 257u;
			hdist += 1u;
			hclen += 4u;
			if (hlit > 286u || hdist > 30u || hclen > 19u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			uint8_t clLens[19];
			memset(clLens, 0, sizeof clLens);
			for (uint32_t i = 0u; i < hclen; i++) {
				uint32_t v = 0u;
				if (!btrcImgBitRead_(&in, 3, &v)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
				clLens[clOrder[i]] = (uint8_t)v;
			}
			if (!btrcImgDeflateBuildHuff_(&clHuff, clLens, 19, false)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			uint8_t lengths[320];
			memset(lengths, 0, sizeof lengths);
			uint32_t totalCodes = hlit + hdist;
			uint32_t idx = 0u;
			while (idx < totalCodes) {
				uint32_t sym = 0u;
				if (!btrcImgDeflateDecodeSym_(&in, &clHuff, &sym)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
				if (sym < 16u) {
					lengths[idx++] = (uint8_t)sym;
				} else if (sym == 16u) {
					if (idx == 0u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
					uint32_t extra = 0u;
					if (!btrcImgBitRead_(&in, 2, &extra)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
					uint32_t rep = 3u + extra;
					if (idx + rep > totalCodes) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
					uint8_t prev = lengths[idx - 1u];
					for (uint32_t r = 0u; r < rep; r++) { lengths[idx++] = prev; }
				} else if (sym == 17u) {
					uint32_t extra = 0u;
					if (!btrcImgBitRead_(&in, 3, &extra)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
					uint32_t rep = 3u + extra;
					if (idx + rep > totalCodes) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
					idx += rep;
				} else if (sym == 18u) {
					uint32_t extra = 0u;
					if (!btrcImgBitRead_(&in, 7, &extra)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
					uint32_t rep = 11u + extra;
					if (idx + rep > totalCodes) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
					idx += rep;
				} else {
					return BTRC_IMAGE_DECODE_CORRUPT_DATA;
				}
			}
			if (lengths[256] == 0u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			if (!btrcImgDeflateBuildHuff_(&litHuff, lengths, (int)hlit, false) ||
				!btrcImgDeflateBuildHuff_(&distHuff, lengths + hlit, (int)hdist, true)) {
				return BTRC_IMAGE_DECODE_CORRUPT_DATA;
			}
		}

		for (;;) {
			uint32_t sym = 0u;
			if (!btrcImgDeflateDecodeSym_(&in, &litHuff, &sym)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			if (sym < 256u) {
				if (outPos >= expectedLen) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
				dst[outPos++] = (unsigned char)sym;
			} else if (sym == 256u) {
				break;
			} else {
				uint32_t lidx = sym - 257u;
				if (lidx >= 29u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
				uint32_t extra = 0u;
				if (!btrcImgBitRead_(&in, (int)lenExtra[lidx], &extra)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
				uint32_t matchLen = (uint32_t)lenBase[lidx] + extra;
				uint32_t dsym = 0u;
				if (!btrcImgDeflateDecodeSym_(&in, &distHuff, &dsym) || dsym >= 30u) {
					return BTRC_IMAGE_DECODE_CORRUPT_DATA;
				}
				uint32_t dextra = 0u;
				if (!btrcImgBitRead_(&in, (int)distExtra[dsym], &dextra)) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
				uint32_t dist = (uint32_t)distBase[dsym] + dextra;
				if (dist == 0u || dist > outPos || expectedLen - outPos < matchLen) {
					return BTRC_IMAGE_DECODE_CORRUPT_DATA;
				}
				if (dist >= matchLen) {
					memcpy(dst + outPos, dst + outPos - dist, matchLen);
					outPos += matchLen;
				} else {
					for (uint32_t k = 0u; k < matchLen; k++) {
						dst[outPos] = dst[outPos - dist];
						outPos++;
					}
				}
			}
		}
	}

	*outWritten = outPos;
	return BTRC_IMAGE_DECODE_OK;
}

/* =========================================================================
 * Portable PNG decoder (RFC 2083)
 * ========================================================================= */

static inline unsigned char btrcImgPngPaeth_(int a, int b, int c) {
	int p = a + b - c;
	int pa = p >= a ? p - a : a - p;
	int pb = p >= b ? p - b : b - p;
	int pc = p >= c ? p - c : c - p;
	if (pa <= pb && pa <= pc) { return (unsigned char)a; }
	if (pb <= pc) { return (unsigned char)b; }
	return (unsigned char)c;
}

static inline uint32_t btrcImgPngChannels_(uint8_t colorType) {
	switch (colorType) {
		case 0u: return 1u;
		case 2u: return 3u;
		case 3u: return 1u;
		case 4u: return 2u;
		case 6u: return 4u;
		default: return 0u;
	}
}

static inline bool btrcImgPngValidDepth_(uint8_t colorType, uint8_t bitDepth) {
	switch (colorType) {
		case 0u: return bitDepth == 1u || bitDepth == 2u || bitDepth == 4u || bitDepth == 8u || bitDepth == 16u;
		case 2u: return bitDepth == 8u || bitDepth == 16u;
		case 3u: return bitDepth == 1u || bitDepth == 2u || bitDepth == 4u || bitDepth == 8u;
		case 4u: return bitDepth == 8u || bitDepth == 16u;
		case 6u: return bitDepth == 8u || bitDepth == 16u;
		default: return false;
	}
}

static inline BtrcImageDecodeStatus btrcImgPngProbe_(const unsigned char *data, size_t len, BtrcImageInfo *outInfo) {
	static const unsigned char sig[8] = {137u, 80u, 78u, 71u, 13u, 10u, 26u, 10u};
	if (len < 33u || memcmp(data, sig, 8u) != 0) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
	uint32_t ihdrLen = btrcImgReadBe32_(data + 8u);
	if (ihdrLen != 13u || memcmp(data + 12u, "IHDR", 4u) != 0) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
	uint32_t w = btrcImgReadBe32_(data + 16u);
	uint32_t h = btrcImgReadBe32_(data + 20u);
	uint8_t bitDepth = data[24u];
	uint8_t colorType = data[25u];
	uint8_t compression = data[26u];
	uint8_t filter = data[27u];
	uint8_t interlace = data[28u];
	if (w == 0u || h == 0u || compression != 0u || filter != 0u || interlace > 1u ||
		!btrcImgPngValidDepth_(colorType, bitDepth)) {
		return BTRC_IMAGE_DECODE_CORRUPT_DATA;
	}
	outInfo->format = BTRC_IMAGE_FORMAT_PNG;
	outInfo->width = w;
	outInfo->height = h;
	outInfo->channels = colorType == 3u ? 3u : btrcImgPngChannels_(colorType);
	outInfo->bitDepth = bitDepth;
	return BTRC_IMAGE_DECODE_OK;
}

static inline unsigned char btrcImgPngScaleSubByte_(uint32_t sample, uint8_t bitDepth) {
	if (bitDepth == 1u) { return sample != 0u ? 255u : 0u; }
	if (bitDepth == 2u) { return (unsigned char)(sample * 85u); }
	if (bitDepth == 4u) { return (unsigned char)(sample * 17u); }
	return (unsigned char)sample;
}

static inline BtrcImageDecodeStatus btrcImgPngDecodeRaw_(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *opt,
	unsigned char **outPixels, uint32_t *outW, uint32_t *outH) {
	BtrcImageInfo info;
	BtrcImageDecodeStatus st = btrcImgPngProbe_(data, len, &info);
	if (st != BTRC_IMAGE_DECODE_OK) { return st; }
	if (!btrcImgCheckDimensions_(info.width, info.height, opt)) { return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED; }

	uint8_t bitDepth = data[24u];
	uint8_t colorType = data[25u];
	uint8_t interlace = data[28u];
	uint32_t rawChannels = btrcImgPngChannels_(colorType);
	uint32_t bitsPerPixel = rawChannels * (uint32_t)bitDepth;
	uint32_t bpp = (bitsPerPixel + 7u) / 8u;
	if (bpp == 0u) { bpp = 1u; }

	unsigned char plte[256 * 3];
	unsigned char trnsAlpha[256];
	memset(plte, 0, sizeof plte);
	memset(trnsAlpha, 255, sizeof trnsAlpha);
	uint32_t plteCount = 0u;
	bool hasTrns = false;
	uint16_t trnsGray = 0u, trnsR = 0u, trnsG = 0u, trnsB = 0u;

	/* First pass over chunks: validate layout, capture PLTE/tRNS, measure total IDAT bytes. */
	size_t totalIdat = 0u;
	bool sawIend = false;
	size_t pos = 8u;
	while (pos < len) {
		if (len - pos < 12u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
		uint32_t clen = btrcImgReadBe32_(data + pos);
		if (clen > 0x7FFFFFFFu || (size_t)clen > len - pos - 12u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
		const unsigned char *ctype = data + pos + 4u;
		const unsigned char *cdata = data + pos + 8u;
		if (memcmp(ctype, "PLTE", 4u) == 0) {
			if (clen == 0u || (clen % 3u) != 0u || clen > 768u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			plteCount = clen / 3u;
			memcpy(plte, cdata, clen);
		} else if (memcmp(ctype, "tRNS", 4u) == 0) {
			hasTrns = true;
			if (colorType == 3u) {
				if (clen > 256u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
				memcpy(trnsAlpha, cdata, clen);
			} else if (colorType == 0u && clen >= 2u) {
				trnsGray = btrcImgReadBe16_(cdata);
			} else if (colorType == 2u && clen >= 6u) {
				trnsR = btrcImgReadBe16_(cdata);
				trnsG = btrcImgReadBe16_(cdata + 2u);
				trnsB = btrcImgReadBe16_(cdata + 4u);
			}
		} else if (memcmp(ctype, "IDAT", 4u) == 0) {
			if ((size_t)clen > SIZE_MAX - totalIdat) { return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED; }
			totalIdat += (size_t)clen;
		} else if (memcmp(ctype, "IEND", 4u) == 0) {
			sawIend = true;
			break;
		}
		pos += 12u + (size_t)clen;
	}
	if (!sawIend || totalIdat == 0u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
	if (colorType == 3u && plteCount == 0u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }

	/* Calculate exact decompressed scanline buffer size across 1 (none) or 7 (Adam7) passes. */
	static const uint32_t adamStartX[7] = {0u, 4u, 0u, 2u, 0u, 1u, 0u};
	static const uint32_t adamStartY[7] = {0u, 0u, 4u, 0u, 2u, 0u, 1u};
	static const uint32_t adamStepX[7] = {8u, 8u, 4u, 4u, 2u, 2u, 1u};
	static const uint32_t adamStepY[7] = {8u, 8u, 8u, 4u, 4u, 2u, 2u};
	int numPasses = interlace == 1u ? 7 : 1;
	uint64_t expectedRaw = 0u;
	for (int p = 0; p < numPasses; p++) {
		uint32_t sx = interlace == 1u ? adamStartX[p] : 0u;
		uint32_t sy = interlace == 1u ? adamStartY[p] : 0u;
		uint32_t dx = interlace == 1u ? adamStepX[p] : 1u;
		uint32_t dy = interlace == 1u ? adamStepY[p] : 1u;
		if (info.width <= sx || info.height <= sy) { continue; }
		uint32_t pw = (info.width - sx + dx - 1u) / dx;
		uint32_t ph = (info.height - sy + dy - 1u) / dy;
		uint64_t rowBytes = ((uint64_t)pw * (uint64_t)bitsPerPixel + 7u) / 8u;
		expectedRaw += (uint64_t)ph * (1u + rowBytes);
	}
	if (expectedRaw == 0u || expectedRaw > (uint64_t)SIZE_MAX) { return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED; }

	unsigned char *idatBuf = (unsigned char *)malloc(totalIdat);
	if (idatBuf == NULL) { return BTRC_IMAGE_DECODE_OUT_OF_MEMORY; }
	size_t copied = 0u;
	pos = 8u;
	while (pos < len) {
		uint32_t clen = btrcImgReadBe32_(data + pos);
		const unsigned char *ctype = data + pos + 4u;
		if (memcmp(ctype, "IDAT", 4u) == 0 && clen > 0u) {
			memcpy(idatBuf + copied, data + pos + 8u, clen);
			copied += clen;
		} else if (memcmp(ctype, "IEND", 4u) == 0) {
			break;
		}
		pos += 12u + (size_t)clen;
	}

	unsigned char *raw = (unsigned char *)malloc((size_t)expectedRaw);
	if (raw == NULL) {
		free(idatBuf);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	size_t inflated = 0u;
	st = btrcImgZlibInflate_(idatBuf, totalIdat, raw, (size_t)expectedRaw, &inflated);
	free(idatBuf);
	if (st != BTRC_IMAGE_DECODE_OK || inflated != (size_t)expectedRaw) {
		free(raw);
		return BTRC_IMAGE_DECODE_CORRUPT_DATA;
	}

	size_t rgbaBytes = (size_t)info.width * (size_t)info.height * 4u;
	unsigned char *rgba = (unsigned char *)malloc(rgbaBytes);
	if (rgba == NULL) {
		free(raw);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}

	size_t rawOff = 0u;
	for (int p = 0; p < numPasses; p++) {
		uint32_t sx = interlace == 1u ? adamStartX[p] : 0u;
		uint32_t sy = interlace == 1u ? adamStartY[p] : 0u;
		uint32_t dx = interlace == 1u ? adamStepX[p] : 1u;
		uint32_t dy = interlace == 1u ? adamStepY[p] : 1u;
		if (info.width <= sx || info.height <= sy) { continue; }
		uint32_t pw = (info.width - sx + dx - 1u) / dx;
		uint32_t ph = (info.height - sy + dy - 1u) / dy;
		size_t rowBytes = (size_t)(((uint64_t)pw * (uint64_t)bitsPerPixel + 7u) / 8u);
		const unsigned char *prevRow = NULL;
		for (uint32_t py = 0u; py < ph; py++) {
			unsigned char ftype = raw[rawOff];
			unsigned char *cur = raw + rawOff + 1u;
			rawOff += 1u + rowBytes;
			if (ftype == 1u) {
				for (size_t i = bpp; i < rowBytes; i++) {
					cur[i] = (unsigned char)(cur[i] + cur[i - bpp]);
				}
			} else if (ftype == 2u) {
				if (prevRow != NULL) {
					for (size_t i = 0u; i < rowBytes; i++) {
						cur[i] = (unsigned char)(cur[i] + prevRow[i]);
					}
				}
			} else if (ftype == 3u) {
				for (size_t i = 0u; i < rowBytes; i++) {
					int a = i >= bpp ? (int)cur[i - bpp] : 0;
					int b = prevRow != NULL ? (int)prevRow[i] : 0;
					cur[i] = (unsigned char)(cur[i] + ((a + b) >> 1));
				}
			} else if (ftype == 4u) {
				for (size_t i = 0u; i < rowBytes; i++) {
					int a = i >= bpp ? (int)cur[i - bpp] : 0;
					int b = prevRow != NULL ? (int)prevRow[i] : 0;
					int c = (i >= bpp && prevRow != NULL) ? (int)prevRow[i - bpp] : 0;
					cur[i] = (unsigned char)(cur[i] + btrcImgPngPaeth_(a, b, c));
				}
			} else if (ftype != 0u) {
				free(rgba);
				free(raw);
				return BTRC_IMAGE_DECODE_CORRUPT_DATA;
			}
			prevRow = cur;

			uint32_t oy = sy + py * dy;
			for (uint32_t px = 0u; px < pw; px++) {
				uint32_t ox = sx + px * dx;
				unsigned char *dstPx = rgba + ((size_t)oy * (size_t)info.width + (size_t)ox) * 4u;
				if (colorType == 6u) {
					if (bitDepth == 8u) {
						const unsigned char *s = cur + (size_t)px * 4u;
						dstPx[0] = s[0]; dstPx[1] = s[1]; dstPx[2] = s[2]; dstPx[3] = s[3];
					} else {
						const unsigned char *s = cur + (size_t)px * 8u;
						dstPx[0] = s[0]; dstPx[1] = s[2]; dstPx[2] = s[4]; dstPx[3] = s[6];
					}
				} else if (colorType == 2u) {
					if (bitDepth == 8u) {
						const unsigned char *s = cur + (size_t)px * 3u;
						dstPx[0] = s[0]; dstPx[1] = s[1]; dstPx[2] = s[2];
						dstPx[3] = (hasTrns && s[0] == trnsR && s[1] == trnsG && s[2] == trnsB) ? 0u : 255u;
					} else {
						const unsigned char *s = cur + (size_t)px * 6u;
						uint16_t rr = btrcImgReadBe16_(s);
						uint16_t gg = btrcImgReadBe16_(s + 2u);
						uint16_t bb = btrcImgReadBe16_(s + 4u);
						dstPx[0] = s[0]; dstPx[1] = s[2]; dstPx[2] = s[4];
						dstPx[3] = (hasTrns && rr == trnsR && gg == trnsG && bb == trnsB) ? 0u : 255u;
					}
				} else if (colorType == 4u) {
					if (bitDepth == 8u) {
						const unsigned char *s = cur + (size_t)px * 2u;
						dstPx[0] = s[0]; dstPx[1] = s[0]; dstPx[2] = s[0]; dstPx[3] = s[1];
					} else {
						const unsigned char *s = cur + (size_t)px * 4u;
						dstPx[0] = s[0]; dstPx[1] = s[0]; dstPx[2] = s[0]; dstPx[3] = s[2];
					}
				} else if (colorType == 0u) {
					if (bitDepth == 16u) {
						const unsigned char *s = cur + (size_t)px * 2u;
						uint16_t gv = btrcImgReadBe16_(s);
						dstPx[0] = s[0]; dstPx[1] = s[0]; dstPx[2] = s[0];
						dstPx[3] = (hasTrns && gv == trnsGray) ? 0u : 255u;
					} else if (bitDepth == 8u) {
						unsigned char gv = cur[px];
						dstPx[0] = gv; dstPx[1] = gv; dstPx[2] = gv;
						dstPx[3] = (hasTrns && (uint16_t)gv == trnsGray) ? 0u : 255u;
					} else {
						size_t bitPos = (size_t)px * (size_t)bitDepth;
						uint32_t shift = 8u - (uint32_t)bitDepth - (uint32_t)(bitPos & 7u);
						uint32_t sample = ((uint32_t)cur[bitPos >> 3] >> shift) & ((1u << bitDepth) - 1u);
						unsigned char gv = btrcImgPngScaleSubByte_(sample, bitDepth);
						dstPx[0] = gv; dstPx[1] = gv; dstPx[2] = gv;
						dstPx[3] = (hasTrns && (uint16_t)sample == trnsGray) ? 0u : 255u;
					}
				} else {
					/* colorType == 3 (indexed palette) */
					uint32_t pidx = 0u;
					if (bitDepth == 8u) {
						pidx = cur[px];
					} else {
						size_t bitPos = (size_t)px * (size_t)bitDepth;
						uint32_t shift = 8u - (uint32_t)bitDepth - (uint32_t)(bitPos & 7u);
						pidx = ((uint32_t)cur[bitPos >> 3] >> shift) & ((1u << bitDepth) - 1u);
					}
					if (pidx < plteCount) {
						dstPx[0] = plte[pidx * 3u + 0u];
						dstPx[1] = plte[pidx * 3u + 1u];
						dstPx[2] = plte[pidx * 3u + 2u];
						dstPx[3] = trnsAlpha[pidx];
					} else {
						dstPx[0] = 0u; dstPx[1] = 0u; dstPx[2] = 0u; dstPx[3] = 255u;
					}
				}
			}
		}
	}

	free(raw);
	*outPixels = rgba;
	*outW = info.width;
	*outH = info.height;
	return BTRC_IMAGE_DECODE_OK;
}

/* =========================================================================
 * Portable JPEG decoder (ITU-T T.81: baseline SOF0, extended SOF1, progressive SOF2)
 * ========================================================================= */

typedef struct BtrcImgJpegHuff_ {
	bool valid;
	uint16_t fast[256]; /* 8-bit MSB-first fast lookup: (len << 8) | sym */
	int32_t maxCode[18];
	int32_t valOffset[18];
	uint8_t symbols[256];
} BtrcImgJpegHuff_;

typedef struct BtrcImgJpegComp_ {
	uint8_t id;
	uint8_t h;
	uint8_t v;
	uint8_t qt;
	uint8_t td;
	uint8_t ta;
	int32_t dcPred;
	uint32_t blocksX;
	uint32_t blocksY;
	uint32_t visibleW;
	uint32_t visibleH;
	uint32_t planeW;
	uint32_t planeH;
	int16_t *coeffs;      /* allocated only for progressive (SOF2) */
	unsigned char *plane; /* decoded 8-bit samples: planeW * planeH */
} BtrcImgJpegComp_;

typedef struct BtrcImgJpegBit_ {
	const unsigned char *data;
	size_t len;
	size_t pos;
	uint64_t buf;
	int bits;
	bool hitMarker;
} BtrcImgJpegBit_;

static inline void btrcImgJpegBitReset_(BtrcImgJpegBit_ *br, const unsigned char *data, size_t len, size_t pos) {
	br->data = data;
	br->len = len;
	br->pos = pos;
	br->buf = 0u;
	br->bits = 0;
	br->hitMarker = false;
}

static inline void btrcImgJpegBitFill_(BtrcImgJpegBit_ *br, int need) {
	while (br->bits < need) {
		uint32_t byteVal = 0u;
		if (!br->hitMarker && br->pos < br->len) {
			unsigned char b = br->data[br->pos];
			if (b == 0xFFu) {
				if (br->pos + 1u < br->len && br->data[br->pos + 1u] == 0x00u) {
					byteVal = 0xFFu;
					br->pos += 2u;
				} else {
					br->hitMarker = true;
					byteVal = 0u;
				}
			} else {
				byteVal = b;
				br->pos++;
			}
		}
		br->buf = (br->buf << 8) | (uint64_t)byteVal;
		br->bits += 8;
	}
}

static inline uint32_t btrcImgJpegGetBits_(BtrcImgJpegBit_ *br, int count) {
	if (count <= 0) { return 0u; }
	btrcImgJpegBitFill_(br, count);
	br->bits -= count;
	return (uint32_t)((br->buf >> br->bits) & ((UINT64_C(1) << count) - 1u));
}

static inline int32_t btrcImgJpegExtend_(uint32_t bits, int s) {
	if (s <= 0) { return 0; }
	uint32_t half = UINT32_C(1) << (s - 1);
	if (bits < half) {
		return (int32_t)bits - (int32_t)((UINT32_C(1) << s) - 1u);
	}
	return (int32_t)bits;
}

static inline bool btrcImgJpegBuildHuff_(BtrcImgJpegHuff_ *h, const uint8_t *counts, const uint8_t *syms) {
	memset(h, 0, sizeof *h);
	int total = 0;
	for (int len = 1; len <= 16; len++) { total += counts[len - 1]; }
	if (total > 256) { return false; }
	if (total > 0) { memcpy(h->symbols, syms, (size_t)total); }
	int32_t code = 0;
	int idx = 0;
	for (int len = 1; len <= 16; len++) {
		int c = counts[len - 1];
		if (c == 0) {
			h->maxCode[len] = -1;
			h->valOffset[len] = 0;
		} else {
			if (code + c > (1 << len)) { return false; }
			h->valOffset[len] = idx - code;
			h->maxCode[len] = code + c - 1;
			if (len <= 8) {
				int shift = 8 - len;
				int span = 1 << shift;
				for (int j = 0; j < c; j++) {
					int base = (code + j) << shift;
					uint16_t packed = (uint16_t)(((uint32_t)len << 8) | (uint32_t)syms[idx + j]);
					for (int k = 0; k < span; k++) { h->fast[base + k] = packed; }
				}
			}
			idx += c;
			code += c;
		}
		code <<= 1;
	}
	h->valid = true;
	return true;
}

static inline int btrcImgJpegDecodeHuff_(BtrcImgJpegBit_ *br, const BtrcImgJpegHuff_ *h) {
	if (!h->valid) { return -1; }
	btrcImgJpegBitFill_(br, 16);
	uint32_t peek8 = (uint32_t)((br->buf >> (br->bits - 8)) & 0xFFu);
	uint16_t fast = h->fast[peek8];
	if (fast != 0u) {
		br->bits -= (int)(fast >> 8);
		return (int)(fast & 0xFFu);
	}
	int32_t code = (int32_t)peek8;
	br->bits -= 8;
	for (int len = 9; len <= 16; len++) {
		br->bits--;
		code = (code << 1) | (int32_t)((br->buf >> br->bits) & 1u);
		if (code <= h->maxCode[len]) {
			int idx = code + h->valOffset[len];
			if (idx < 0 || idx >= 256) { return -1; }
			return (int)h->symbols[idx];
		}
	}
	return -1;
}

/* 13-bit fixed-point 8x8 integer IDCT matching Library.Media.Image.JPEG.Transform. */
static inline void btrcImgJpegIdctBlock_(
	unsigned char *dst, size_t dstStride, const int16_t *coeffs, const uint16_t *qt) {
	static const uint8_t zigzag[64] = {
		0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
		12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
		35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
		58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63
	};
	static const int32_t basis[64] = {
		8192, 11363, 10703, 9633, 8192, 6437, 4433, 2260,
		8192, 9633, 4433, -2259, -8192, -11362, -10704, -6436,
		8192, 6437, -4433, -11362, -8192, 2261, 10704, 9633,
		8192, 2260, -10703, -6436, 8192, 9633, -4433, -11363,
		8192, -2260, -10703, 6436, 8192, -9633, -4433, 11363,
		8192, -6437, -4433, 11362, -8192, -2261, 10704, -9633,
		8192, -9633, 4433, 2259, -8192, 11362, -10704, 6436,
		8192, -11363, 10703, -9633, 8192, -6437, 4433, -2260
	};
	int64_t deq[64];
	for (int i = 0; i < 64; i++) {
		deq[zigzag[i]] = (int64_t)coeffs[i] * (int64_t)qt[i];
	}
	int64_t mid[64];
	for (int x = 0; x < 8; x++) {
		for (int y = 0; y < 8; y++) {
			int64_t sum = 1024;
			for (int v = 0; v < 8; v++) { sum += deq[v * 8 + x] * (int64_t)basis[y * 8 + v]; }
			mid[y * 8 + x] = sum >> 11;
		}
	}
	for (int y = 0; y < 8; y++) {
		unsigned char *row = dst + (size_t)y * dstStride;
		for (int x = 0; x < 8; x++) {
			int64_t sum = 131072;
			for (int u = 0; u < 8; u++) { sum += mid[y * 8 + u] * (int64_t)basis[x * 8 + u]; }
			int64_t sample = 128 + (sum >> 18);
			row[x] = btrcImgClampU8_((int32_t)sample);
		}
	}
}

static inline void btrcImgJpegConsumeRestart_(BtrcImgJpegBit_ *br, BtrcImgJpegComp_ *comps, int numComp, uint32_t *eobrun) {
	/* Align stream position back to the start of the restart marker if needed. */
	if (!br->hitMarker) {
		int extraBytes = br->bits / 8;
		if ((size_t)extraBytes <= br->pos) { br->pos -= (size_t)extraBytes; }
	}
	br->buf = 0u;
	br->bits = 0;
	br->hitMarker = false;
	while (br->pos < br->len && br->data[br->pos] != 0xFFu) { br->pos++; }
	while (br->pos < br->len && br->data[br->pos] == 0xFFu) { br->pos++; }
	if (br->pos < br->len) {
		unsigned char m = br->data[br->pos];
		if (m >= 0xD0u && m <= 0xD7u) {
			br->pos++;
		} else {
			/* Not a restart marker: back up to the 0xFF so outer parser sees it. */
			if (br->pos > 0u) { br->pos--; }
		}
	}
	for (int c = 0; c < numComp; c++) { comps[c].dcPred = 0; }
	*eobrun = 0u;
}

static inline bool btrcImgJpegDecodeBaselineBlock_(
	BtrcImgJpegBit_ *br, BtrcImgJpegComp_ *comp,
	const BtrcImgJpegHuff_ *dcHuff, const BtrcImgJpegHuff_ *acHuff, int16_t *outCoeffs) {
	memset(outCoeffs, 0, 64u * sizeof(int16_t));
	int t = btrcImgJpegDecodeHuff_(br, dcHuff);
	if (t < 0 || t > 11) { return false; }
	int32_t diff = t > 0 ? btrcImgJpegExtend_(btrcImgJpegGetBits_(br, t), t) : 0;
	comp->dcPred += diff;
	outCoeffs[0] = (int16_t)comp->dcPred;
	for (int k = 1; k < 64; k++) {
		int rs = btrcImgJpegDecodeHuff_(br, acHuff);
		if (rs < 0) { return false; }
		int r = rs >> 4;
		int s = rs & 0x0F;
		if (s == 0) {
			if (r == 15) {
				k += 15;
				continue;
			}
			break;
		}
		if (s > 11) { return false; }
		k += r;
		if (k >= 64) { return false; }
		outCoeffs[k] = (int16_t)btrcImgJpegExtend_(btrcImgJpegGetBits_(br, s), s);
	}
	return true;
}

static inline bool btrcImgJpegDecodeProgAcFirst_(
	BtrcImgJpegBit_ *br, const BtrcImgJpegHuff_ *acHuff, int ss, int se, int al,
	uint32_t *eobrun, int16_t *coeffs) {
	if (*eobrun > 0u) {
		(*eobrun)--;
		return true;
	}
	int32_t scale = 1 << al;
	for (int k = ss; k <= se; k++) {
		int rs = btrcImgJpegDecodeHuff_(br, acHuff);
		if (rs < 0) { return false; }
		int r = rs >> 4;
		int s = rs & 0x0F;
		if (s == 0) {
			if (r == 15) {
				k += 15;
				continue;
			}
			*eobrun = (UINT32_C(1) << r) + btrcImgJpegGetBits_(br, r) - 1u;
			break;
		}
		if (s > 11) { return false; }
		k += r;
		if (k > se) { return false; }
		int32_t val = btrcImgJpegExtend_(btrcImgJpegGetBits_(br, s), s);
		coeffs[k] = (int16_t)(val * scale);
	}
	return true;
}

static inline void btrcImgJpegRefineNz_(BtrcImgJpegBit_ *br, int16_t *slot, int32_t p1, int32_t m1) {
	if (btrcImgJpegGetBits_(br, 1) != 0u) {
		int32_t v = (int32_t)(*slot);
		int32_t mag = v >= 0 ? v : -v;
		if ((mag & p1) == 0) {
			*slot = (int16_t)(v + (v >= 0 ? p1 : m1));
		}
	}
}

static inline bool btrcImgJpegDecodeProgAcRefine_(
	BtrcImgJpegBit_ *br, const BtrcImgJpegHuff_ *acHuff, int ss, int se, int al,
	uint32_t *eobrun, int16_t *coeffs) {
	int32_t p1 = 1 << al;
	int32_t m1 = -p1;
	int k = ss;
	if (*eobrun == 0u) {
		for (; k <= se; k++) {
			int rs = btrcImgJpegDecodeHuff_(br, acHuff);
			if (rs < 0) { return false; }
			int r = rs >> 4;
			int s = rs & 0x0F;
			int32_t newVal = 0;
			if (s != 0) {
				if (s != 1) { return false; }
				newVal = btrcImgJpegGetBits_(br, 1) != 0u ? p1 : m1;
			} else if (r != 15) {
				*eobrun = (UINT32_C(1) << r) + btrcImgJpegGetBits_(br, r);
				break;
			}
			for (; k <= se; k++) {
				if (coeffs[k] != 0) {
					btrcImgJpegRefineNz_(br, &coeffs[k], p1, m1);
				} else {
					if (r == 0) { break; }
					r--;
				}
			}
			if (s != 0) {
				if (k > se) { return false; }
				coeffs[k] = (int16_t)newVal;
			}
		}
	}
	if (*eobrun > 0u) {
		for (; k <= se; k++) {
			if (coeffs[k] != 0) {
				btrcImgJpegRefineNz_(br, &coeffs[k], p1, m1);
			}
		}
		(*eobrun)--;
	}
	return true;
}

static inline BtrcImageDecodeStatus btrcImgJpegProbe_(const unsigned char *data, size_t len, BtrcImageInfo *outInfo) {
	if (len < 4u || data[0] != 0xFFu || data[1] != 0xD8u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
	size_t pos = 2u;
	while (pos < len) {
		while (pos < len && data[pos] != 0xFFu) { pos++; }
		while (pos < len && data[pos] == 0xFFu) { pos++; }
		if (pos >= len) { break; }
		unsigned char marker = data[pos++];
		if (marker == 0xD9u) { break; }
		if (marker == 0x01u || (marker >= 0xD0u && marker <= 0xD8u)) { continue; }
		if (len - pos < 2u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
		uint16_t segLen = btrcImgReadBe16_(data + pos);
		if (segLen < 2u || (size_t)segLen > len - pos) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
		if (marker == 0xC0u || marker == 0xC1u || marker == 0xC2u) {
			if (segLen < 8u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }
			uint8_t prec = data[pos + 2u];
			uint16_t h = btrcImgReadBe16_(data + pos + 3u);
			uint16_t w = btrcImgReadBe16_(data + pos + 5u);
			uint8_t nc = data[pos + 7u];
			if (prec != 8u || w == 0u || h == 0u || (nc != 1u && nc != 3u && nc != 4u)) {
				return BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT;
			}
			outInfo->format = BTRC_IMAGE_FORMAT_JPEG;
			outInfo->width = w;
			outInfo->height = h;
			outInfo->channels = nc;
			outInfo->bitDepth = prec;
			return BTRC_IMAGE_DECODE_OK;
		}
		if (marker == 0xC3u || (marker >= 0xC5u && marker <= 0xCFu && marker != 0xC8u && marker != 0xCCu)) {
			return BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT;
		}
		pos += segLen;
	}
	return BTRC_IMAGE_DECODE_CORRUPT_DATA;
}

static inline unsigned char btrcImgJpegSamplePlane_(
	const BtrcImgJpegComp_ *comp, uint32_t x, uint32_t y, uint32_t maxH, uint32_t maxV) {
	if (comp->h == maxH && comp->v == maxV) {
		return comp->plane[(size_t)y * (size_t)comp->planeW + (size_t)x];
	}
	uint32_t sx = (x * (uint32_t)comp->h) / maxH;
	uint32_t sy = (y * (uint32_t)comp->v) / maxV;
	if (sx >= comp->visibleW) { sx = comp->visibleW - 1u; }
	if (sy >= comp->visibleH) { sy = comp->visibleH - 1u; }
	int32_t center = (int32_t)comp->plane[(size_t)sy * (size_t)comp->planeW + (size_t)sx];
	bool horizontal = ((uint32_t)comp->h * 2u == maxH && comp->visibleW > 2u);
	bool vertical = ((uint32_t)comp->v * 2u == maxV);
	if (!horizontal && !vertical) { return (unsigned char)center; }
	if (((uint32_t)comp->h != maxH && !horizontal) || ((uint32_t)comp->v != maxV && !vertical)) {
		return (unsigned char)center;
	}
	int32_t nx = (int32_t)sx + ((x & 1u) == 0u ? -1 : 1);
	int32_t ny = (int32_t)sy + ((y & 1u) == 0u ? -1 : 1);
	uint32_t ux = (nx < 0 || (uint32_t)nx >= comp->visibleW) ? sx : (uint32_t)nx;
	uint32_t uy = (ny < 0 || (uint32_t)ny >= comp->visibleH) ? sy : (uint32_t)ny;
	if (!vertical) {
		int32_t adj = (int32_t)comp->plane[(size_t)sy * (size_t)comp->planeW + (size_t)ux];
		return (unsigned char)((3 * center + adj + 1 + (int32_t)(x & 1u)) >> 2);
	}
	if (!horizontal) {
		int32_t adj = (int32_t)comp->plane[(size_t)uy * (size_t)comp->planeW + (size_t)sx];
		return (unsigned char)((3 * center + adj + 1 + (int32_t)(y & 1u)) >> 2);
	}
	int32_t sxy = (int32_t)comp->plane[(size_t)uy * (size_t)comp->planeW + (size_t)sx];
	int32_t nxs = (int32_t)comp->plane[(size_t)sy * (size_t)comp->planeW + (size_t)ux];
	int32_t nxy = (int32_t)comp->plane[(size_t)uy * (size_t)comp->planeW + (size_t)ux];
	int32_t col = 3 * center + sxy;
	int32_t adj = 3 * nxs + nxy;
	return (unsigned char)((3 * col + adj + 8 - (int32_t)(x & 1u)) >> 4);
}

static inline BtrcImageDecodeStatus btrcImgJpegDecodeRaw_(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *opt,
	unsigned char **outPixels, uint32_t *outW, uint32_t *outH) {
	if (len < 4u || data[0] != 0xFFu || data[1] != 0xD8u) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }

	uint16_t qtables[4][64];
	bool qtValid[4] = {false, false, false, false};
	BtrcImgJpegHuff_ dcHuff[4];
	BtrcImgJpegHuff_ acHuff[4];
	memset(qtables, 0, sizeof qtables);
	memset(dcHuff, 0, sizeof dcHuff);
	memset(acHuff, 0, sizeof acHuff);

	BtrcImgJpegComp_ comps[4];
	memset(comps, 0, sizeof comps);
	uint32_t width = 0u, height = 0u;
	int numComp = 0;
	uint32_t maxH = 1u, maxV = 1u;
	uint32_t mcuCols = 0u, mcuRows = 0u;
	uint32_t restartInterval = 0u;
	bool sawSof = false;
	bool progressive = false;
	bool hasJfif = false;
	bool hasAdobe = false;
	uint8_t adobeTransform = 0u;
	bool sawScan = false;
	BtrcImageDecodeStatus status = BTRC_IMAGE_DECODE_OK;

	size_t pos = 2u;
	while (pos < len) {
		while (pos < len && data[pos] != 0xFFu) { pos++; }
		while (pos < len && data[pos] == 0xFFu) { pos++; }
		if (pos >= len) { break; }
		unsigned char marker = data[pos++];
		if (marker == 0xD9u) { break; }
		if (marker == 0x01u || (marker >= 0xD0u && marker <= 0xD8u)) { continue; }
		if (len - pos < 2u) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
		uint16_t segLen = btrcImgReadBe16_(data + pos);
		if (segLen < 2u || (size_t)segLen > len - pos) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
		const unsigned char *seg = data + pos + 2u;
		size_t segBody = (size_t)segLen - 2u;
		pos += segLen;

		if (marker == 0xE0u && segBody >= 5u && memcmp(seg, "JFIF\0", 5u) == 0) {
			hasJfif = true;
		} else if (marker == 0xEEu && segBody >= 12u && memcmp(seg, "Adobe", 5u) == 0) {
			hasAdobe = true;
			adobeTransform = seg[11u];
		} else if (marker == 0xDDu) {
			if (segBody != 2u) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
			restartInterval = btrcImgReadBe16_(seg);
		} else if (marker == 0xDBu) {
			size_t qpos = 0u;
			while (qpos < segBody) {
				uint8_t hdr = seg[qpos++];
				uint8_t pq = hdr >> 4;
				uint8_t tq = hdr & 0x0Fu;
				if (tq >= 4u || pq > 1u) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
				size_t entryBytes = pq == 0u ? 64u : 128u;
				if (segBody - qpos < entryBytes) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
				for (int i = 0; i < 64; i++) {
					qtables[tq][i] = pq == 0u ? (uint16_t)seg[qpos + (size_t)i] : btrcImgReadBe16_(seg + qpos + (size_t)i * 2u);
				}
				qtValid[tq] = true;
				qpos += entryBytes;
			}
		} else if (marker == 0xC4u) {
			size_t hpos = 0u;
			while (hpos < segBody) {
				if (segBody - hpos < 17u) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
				uint8_t hdr = seg[hpos++];
				uint8_t tc = hdr >> 4;
				uint8_t th = hdr & 0x0Fu;
				if (tc > 1u || th >= 4u) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
				const uint8_t *counts = seg + hpos;
				hpos += 16u;
				size_t symTotal = 0u;
				for (int i = 0; i < 16; i++) { symTotal += counts[i]; }
				if (symTotal > 256u || segBody - hpos < symTotal) {
					status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
					goto cleanup;
				}
				BtrcImgJpegHuff_ *target = tc == 0u ? &dcHuff[th] : &acHuff[th];
				if (!btrcImgJpegBuildHuff_(target, counts, seg + hpos)) {
					status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
					goto cleanup;
				}
				hpos += symTotal;
			}
		} else if (marker == 0xC0u || marker == 0xC1u || marker == 0xC2u) {
			if (sawSof || segBody < 6u) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
			uint8_t prec = seg[0];
			height = btrcImgReadBe16_(seg + 1u);
			width = btrcImgReadBe16_(seg + 3u);
			numComp = (int)seg[5u];
			if (prec != 8u || (numComp != 1 && numComp != 3 && numComp != 4) || segBody != (size_t)(6 + numComp * 3)) {
				status = BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT;
				goto cleanup;
			}
			if (!btrcImgCheckDimensions_(width, height, opt)) {
				status = BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
				goto cleanup;
			}
			progressive = (marker == 0xC2u);
			maxH = 1u;
			maxV = 1u;
			for (int c = 0; c < numComp; c++) {
				comps[c].id = seg[6 + c * 3];
				uint8_t sf = seg[7 + c * 3];
				comps[c].h = sf >> 4;
				comps[c].v = sf & 0x0Fu;
				comps[c].qt = seg[8 + c * 3];
				if (comps[c].h == 0u || comps[c].h > 4u || comps[c].v == 0u || comps[c].v > 4u || comps[c].qt >= 4u) {
					status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
					goto cleanup;
				}
				if (comps[c].h > maxH) { maxH = comps[c].h; }
				if (comps[c].v > maxV) { maxV = comps[c].v; }
			}
			mcuCols = (width + maxH * 8u - 1u) / (maxH * 8u);
			mcuRows = (height + maxV * 8u - 1u) / (maxV * 8u);
			for (int c = 0; c < numComp; c++) {
				uint32_t allocBlocksX = mcuCols * (uint32_t)comps[c].h;
				uint32_t allocBlocksY = mcuRows * (uint32_t)comps[c].v;
				uint32_t compPixW = (width * (uint32_t)comps[c].h + maxH - 1u) / maxH;
				uint32_t compPixH = (height * (uint32_t)comps[c].v + maxV - 1u) / maxV;
				comps[c].visibleW = compPixW;
				comps[c].visibleH = compPixH;
				comps[c].blocksX = (compPixW + 7u) / 8u;
				comps[c].blocksY = (compPixH + 7u) / 8u;
				comps[c].planeW = allocBlocksX * 8u;
				comps[c].planeH = allocBlocksY * 8u;
				size_t planeBytes = (size_t)comps[c].planeW * (size_t)comps[c].planeH;
				comps[c].plane = (unsigned char *)calloc(planeBytes, 1u);
				if (comps[c].plane == NULL) { status = BTRC_IMAGE_DECODE_OUT_OF_MEMORY; goto cleanup; }
				if (progressive) {
					uint64_t totalBlocks = (uint64_t)allocBlocksX * (uint64_t)allocBlocksY;
					if (totalBlocks > (uint64_t)(SIZE_MAX / (64u * sizeof(int16_t)))) {
						status = BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
						goto cleanup;
					}
					comps[c].coeffs = (int16_t *)calloc((size_t)totalBlocks * 64u, sizeof(int16_t));
					if (comps[c].coeffs == NULL) { status = BTRC_IMAGE_DECODE_OUT_OF_MEMORY; goto cleanup; }
				}
			}
			sawSof = true;
		} else if (marker == 0xDAu) {
			if (!sawSof || segBody < 4u) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
			int ns = (int)seg[0];
			if (ns < 1 || ns > numComp || segBody != (size_t)(4 + ns * 2)) {
				status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
				goto cleanup;
			}
			int scanComp[4];
			for (int i = 0; i < ns; i++) {
				uint8_t cid = seg[1 + i * 2];
				uint8_t tdta = seg[2 + i * 2];
				int found = -1;
				for (int c = 0; c < numComp; c++) {
					if (comps[c].id == cid) { found = c; break; }
				}
				if (found < 0 || (tdta >> 4) >= 4u || (tdta & 0x0Fu) >= 4u) {
					status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
					goto cleanup;
				}
				scanComp[i] = found;
				comps[found].td = tdta >> 4;
				comps[found].ta = tdta & 0x0Fu;
				comps[found].dcPred = 0;
			}
			int ss = (int)seg[1 + ns * 2];
			int se = (int)seg[2 + ns * 2];
			uint8_t ahal = seg[3 + ns * 2];
			int ah = (int)(ahal >> 4);
			int al = (int)(ahal & 0x0Fu);
			if (ss > se || se >= 64 || ah > 13 || al > 13) {
				status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
				goto cleanup;
			}
			if (progressive && ss > 0 && ns != 1) {
				status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
				goto cleanup;
			}

			BtrcImgJpegBit_ br;
			btrcImgJpegBitReset_(&br, data, len, pos);
			uint32_t eobrun = 0u;
			uint32_t mcuCount = 0u;
			int16_t tmpBlock[64];

			if (!progressive) {
				if (ns == 1) {
					int c = scanComp[0];
					if (!qtValid[comps[c].qt]) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
					for (uint32_t by = 0u; by < comps[c].blocksY; by++) {
						for (uint32_t bx = 0u; bx < comps[c].blocksX; bx++) {
							if (restartInterval > 0u && mcuCount > 0u && (mcuCount % restartInterval) == 0u) {
								btrcImgJpegConsumeRestart_(&br, comps, numComp, &eobrun);
							}
							if (!btrcImgJpegDecodeBaselineBlock_(&br, &comps[c], &dcHuff[comps[c].td], &acHuff[comps[c].ta], tmpBlock)) {
								status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
								goto cleanup;
							}
							btrcImgJpegIdctBlock_(
								comps[c].plane + ((size_t)by * 8u) * (size_t)comps[c].planeW + (size_t)bx * 8u,
								(size_t)comps[c].planeW, tmpBlock, qtables[comps[c].qt]);
							mcuCount++;
						}
					}
				} else {
					for (int i = 0; i < ns; i++) {
						if (!qtValid[comps[scanComp[i]].qt]) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
					}
					for (uint32_t my = 0u; my < mcuRows; my++) {
						for (uint32_t mx = 0u; mx < mcuCols; mx++) {
							if (restartInterval > 0u && mcuCount > 0u && (mcuCount % restartInterval) == 0u) {
								btrcImgJpegConsumeRestart_(&br, comps, numComp, &eobrun);
							}
							for (int i = 0; i < ns; i++) {
								int c = scanComp[i];
								for (uint32_t vy = 0u; vy < comps[c].v; vy++) {
									for (uint32_t hx = 0u; hx < comps[c].h; hx++) {
										if (!btrcImgJpegDecodeBaselineBlock_(&br, &comps[c], &dcHuff[comps[c].td], &acHuff[comps[c].ta], tmpBlock)) {
											status = BTRC_IMAGE_DECODE_CORRUPT_DATA;
											goto cleanup;
										}
										uint32_t bx = mx * (uint32_t)comps[c].h + hx;
										uint32_t by = my * (uint32_t)comps[c].v + vy;
										btrcImgJpegIdctBlock_(
											comps[c].plane + ((size_t)by * 8u) * (size_t)comps[c].planeW + (size_t)bx * 8u,
											(size_t)comps[c].planeW, tmpBlock, qtables[comps[c].qt]);
									}
								}
							}
							mcuCount++;
						}
					}
				}
			} else {
				/* Progressive scan (SOF2) */
				if (ss == 0) {
					if (se != 0) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
					if (ns == 1) {
						int c = scanComp[0];
						uint32_t strideBlocks = mcuCols * (uint32_t)comps[c].h;
						for (uint32_t by = 0u; by < comps[c].blocksY; by++) {
							for (uint32_t bx = 0u; bx < comps[c].blocksX; bx++) {
								if (restartInterval > 0u && mcuCount > 0u && (mcuCount % restartInterval) == 0u) {
									btrcImgJpegConsumeRestart_(&br, comps, numComp, &eobrun);
								}
								int16_t *blk = comps[c].coeffs + ((size_t)by * (size_t)strideBlocks + (size_t)bx) * 64u;
								if (ah == 0) {
									int t = btrcImgJpegDecodeHuff_(&br, &dcHuff[comps[c].td]);
									if (t < 0 || t > 11) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
									int32_t diff = t > 0 ? btrcImgJpegExtend_(btrcImgJpegGetBits_(&br, t), t) : 0;
									comps[c].dcPred += diff;
									blk[0] = (int16_t)(comps[c].dcPred * (1 << al));
								} else {
									if (btrcImgJpegGetBits_(&br, 1) != 0u) {
										blk[0] = (int16_t)(blk[0] + (1 << al));
									}
								}
								mcuCount++;
							}
						}
					} else {
						for (uint32_t my = 0u; my < mcuRows; my++) {
							for (uint32_t mx = 0u; mx < mcuCols; mx++) {
								if (restartInterval > 0u && mcuCount > 0u && (mcuCount % restartInterval) == 0u) {
									btrcImgJpegConsumeRestart_(&br, comps, numComp, &eobrun);
								}
								for (int i = 0; i < ns; i++) {
									int c = scanComp[i];
									uint32_t strideBlocks = mcuCols * (uint32_t)comps[c].h;
									for (uint32_t vy = 0u; vy < comps[c].v; vy++) {
										for (uint32_t hx = 0u; hx < comps[c].h; hx++) {
											uint32_t bx = mx * (uint32_t)comps[c].h + hx;
											uint32_t by = my * (uint32_t)comps[c].v + vy;
											int16_t *blk = comps[c].coeffs + ((size_t)by * (size_t)strideBlocks + (size_t)bx) * 64u;
											if (ah == 0) {
												int t = btrcImgJpegDecodeHuff_(&br, &dcHuff[comps[c].td]);
												if (t < 0 || t > 11) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
												int32_t diff = t > 0 ? btrcImgJpegExtend_(btrcImgJpegGetBits_(&br, t), t) : 0;
												comps[c].dcPred += diff;
												blk[0] = (int16_t)(comps[c].dcPred * (1 << al));
											} else {
												if (btrcImgJpegGetBits_(&br, 1) != 0u) {
													blk[0] = (int16_t)(blk[0] + (1 << al));
												}
											}
										}
									}
								}
								mcuCount++;
							}
						}
					}
				} else {
					/* Progressive AC scan (always ns == 1) */
					int c = scanComp[0];
					uint32_t strideBlocks = mcuCols * (uint32_t)comps[c].h;
					for (uint32_t by = 0u; by < comps[c].blocksY; by++) {
						for (uint32_t bx = 0u; bx < comps[c].blocksX; bx++) {
							if (restartInterval > 0u && mcuCount > 0u && (mcuCount % restartInterval) == 0u) {
								btrcImgJpegConsumeRestart_(&br, comps, numComp, &eobrun);
							}
							int16_t *blk = comps[c].coeffs + ((size_t)by * (size_t)strideBlocks + (size_t)bx) * 64u;
							bool ok = ah == 0
								? btrcImgJpegDecodeProgAcFirst_(&br, &acHuff[comps[c].ta], ss, se, al, &eobrun, blk)
								: btrcImgJpegDecodeProgAcRefine_(&br, &acHuff[comps[c].ta], ss, se, al, &eobrun, blk);
							if (!ok) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
							mcuCount++;
						}
					}
				}
			}

			/* Rewind buffered unconsumed bytes so outer marker parser picks up next marker cleanly. */
			if (!br.hitMarker) {
				int extraBytes = br.bits / 8;
				if ((size_t)extraBytes <= br.pos) { br.pos -= (size_t)extraBytes; }
			}
			pos = br.pos;
			sawScan = true;
		} else if (marker == 0xC3u || (marker >= 0xC5u && marker <= 0xCFu && marker != 0xC8u && marker != 0xCCu)) {
			status = BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT;
			goto cleanup;
		}
	}

	if (!sawSof || !sawScan) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }

	if (progressive) {
		for (int c = 0; c < numComp; c++) {
			if (!qtValid[comps[c].qt]) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; goto cleanup; }
			uint32_t strideBlocks = mcuCols * (uint32_t)comps[c].h;
			uint32_t totalBlocksY = mcuRows * (uint32_t)comps[c].v;
			for (uint32_t by = 0u; by < totalBlocksY; by++) {
				for (uint32_t bx = 0u; bx < strideBlocks; bx++) {
					const int16_t *blk = comps[c].coeffs + ((size_t)by * (size_t)strideBlocks + (size_t)bx) * 64u;
					btrcImgJpegIdctBlock_(
						comps[c].plane + ((size_t)by * 8u) * (size_t)comps[c].planeW + (size_t)bx * 8u,
						(size_t)comps[c].planeW, blk, qtables[comps[c].qt]);
				}
			}
		}
	}

	{
		size_t rgbaBytes = (size_t)width * (size_t)height * 4u;
		unsigned char *rgba = (unsigned char *)malloc(rgbaBytes);
		if (rgba == NULL) { status = BTRC_IMAGE_DECODE_OUT_OF_MEMORY; goto cleanup; }
		bool isRgb = (numComp == 3 && ((hasAdobe && adobeTransform == 0u) ||
			(!hasJfif && !hasAdobe && comps[0].id == 'R' && comps[1].id == 'G' && comps[2].id == 'B')));
		for (uint32_t y = 0u; y < height; y++) {
			unsigned char *row = rgba + (size_t)y * (size_t)width * 4u;
			for (uint32_t x = 0u; x < width; x++) {
				if (numComp == 1) {
					unsigned char g = btrcImgJpegSamplePlane_(&comps[0], x, y, maxH, maxV);
					row[0] = g; row[1] = g; row[2] = g; row[3] = 255u;
				} else if (numComp == 3) {
					int32_t c0 = (int32_t)btrcImgJpegSamplePlane_(&comps[0], x, y, maxH, maxV);
					int32_t c1 = (int32_t)btrcImgJpegSamplePlane_(&comps[1], x, y, maxH, maxV);
					int32_t c2 = (int32_t)btrcImgJpegSamplePlane_(&comps[2], x, y, maxH, maxV);
					if (isRgb) {
						row[0] = (unsigned char)c0; row[1] = (unsigned char)c1; row[2] = (unsigned char)c2; row[3] = 255u;
					} else {
						int32_t cb = c1 - 128;
						int32_t cr = c2 - 128;
						int32_t r = c0 + ((91881 * cr + 32768) >> 16);
						int32_t g = c0 + ((-22554 * cb - 46802 * cr + 32768) >> 16);
						int32_t b = c0 + ((116130 * cb + 32768) >> 16);
						row[0] = btrcImgClampU8_(r);
						row[1] = btrcImgClampU8_(g);
						row[2] = btrcImgClampU8_(b);
						row[3] = 255u;
					}
				} else {
					/* 4-component CMYK or Adobe YCCK */
					int32_t c0 = (int32_t)btrcImgJpegSamplePlane_(&comps[0], x, y, maxH, maxV);
					int32_t c1 = (int32_t)btrcImgJpegSamplePlane_(&comps[1], x, y, maxH, maxV);
					int32_t c2 = (int32_t)btrcImgJpegSamplePlane_(&comps[2], x, y, maxH, maxV);
					int32_t k = (int32_t)btrcImgJpegSamplePlane_(&comps[3], x, y, maxH, maxV);
					int32_t cmyC = c0, cmyM = c1, cmyY = c2;
					if (hasAdobe && adobeTransform == 2u) {
						int32_t cb = c1 - 128;
						int32_t cr = c2 - 128;
						cmyC = 255 - (int32_t)btrcImgClampU8_(c0 + ((91881 * cr + 32768) >> 16));
						cmyM = 255 - (int32_t)btrcImgClampU8_(c0 + ((-22554 * cb - 46802 * cr + 32768) >> 16));
						cmyY = 255 - (int32_t)btrcImgClampU8_(c0 + ((116130 * cb + 32768) >> 16));
					}
					row[0] = (unsigned char)((cmyC * k + 127) / 255);
					row[1] = (unsigned char)((cmyM * k + 127) / 255);
					row[2] = (unsigned char)((cmyY * k + 127) / 255);
					row[3] = 255u;
				}
				row += 4;
			}
		}
		*outPixels = rgba;
		*outW = width;
		*outH = height;
	}

cleanup:
	for (int c = 0; c < 4; c++) {
		free(comps[c].coeffs);
		free(comps[c].plane);
	}
	return status;
}

/* =========================================================================
 * Optional OS-native platform backends (Apple ImageIO / Windows WIC)
 * ========================================================================= */

#if BTRC_IMG_HAVE_APPLE_IMAGEIO_
static inline BtrcImageDecodeStatus btrcImgAppleDecodeRGBA8_(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *opt,
	unsigned char *dst, size_t dstBytes, BtrcDecodedImage *outImage) {
	CFDataRef cfData = CFDataCreateWithBytesNoCopy(kCFAllocatorDefault, data, (CFIndex)len, kCFAllocatorNull);
	if (cfData == NULL) { return BTRC_IMAGE_DECODE_OUT_OF_MEMORY; }
	CGImageSourceRef source = CGImageSourceCreateWithData(cfData, NULL);
	if (source == NULL || CGImageSourceGetCount(source) == 0u) {
		if (source != NULL) { CFRelease(source); }
		CFRelease(cfData);
		return BTRC_IMAGE_DECODE_CORRUPT_DATA;
	}
	CFDictionaryRef props = CGImageSourceCopyPropertiesAtIndex(source, 0u, NULL);
	uint32_t origW = 0u, origH = 0u;
	if (props != NULL) {
		CFNumberRef wn = (CFNumberRef)CFDictionaryGetValue(props, kCGImagePropertyPixelWidth);
		CFNumberRef hn = (CFNumberRef)CFDictionaryGetValue(props, kCGImagePropertyPixelHeight);
		long long wv = 0, hv = 0;
		if (wn != NULL && CFGetTypeID(wn) == CFNumberGetTypeID() && CFNumberGetValue(wn, kCFNumberLongLongType, &wv) && wv > 0) {
			origW = (uint32_t)wv;
		}
		if (hn != NULL && CFGetTypeID(hn) == CFNumberGetTypeID() && CFNumberGetValue(hn, kCFNumberLongLongType, &hv) && hv > 0) {
			origH = (uint32_t)hv;
		}
		CFRelease(props);
	}
	if (origW > 0u && origH > 0u && !btrcImgCheckDimensions_(origW, origH, opt)) {
		CFRelease(source);
		CFRelease(cfData);
		return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
	}

	CFMutableDictionaryRef decOpts = CFDictionaryCreateMutable(
		kCFAllocatorDefault, 4, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	if (decOpts == NULL) {
		CFRelease(source);
		CFRelease(cfData);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	CFDictionarySetValue(decOpts, kCGImageSourceShouldCache, kCFBooleanFalse);
	CGImageRef image = NULL;
	if (opt->maxEdge > 0u && origW > 0u && origH > 0u && (origW > opt->maxEdge || origH > opt->maxEdge)) {
		int maxEdgeInt = (int)opt->maxEdge;
		CFNumberRef edgeNum = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &maxEdgeInt);
		if (edgeNum != NULL) {
			CFDictionarySetValue(decOpts, kCGImageSourceCreateThumbnailFromImageAlways, kCFBooleanTrue);
			CFDictionarySetValue(decOpts, kCGImageSourceThumbnailMaxPixelSize, edgeNum);
			image = CGImageSourceCreateThumbnailAtIndex(source, 0u, decOpts);
			CFRelease(edgeNum);
		}
	}
	if (image == NULL) {
		image = CGImageSourceCreateImageAtIndex(source, 0u, decOpts);
	}
	CFRelease(decOpts);
	CFRelease(source);
	CFRelease(cfData);
	if (image == NULL) { return BTRC_IMAGE_DECODE_CORRUPT_DATA; }

	uint32_t outW = (uint32_t)CGImageGetWidth(image);
	uint32_t outH = (uint32_t)CGImageGetHeight(image);
	if (origW == 0u) { origW = outW; }
	if (origH == 0u) { origH = outH; }
	if (!btrcImgCheckDimensions_(outW, outH, opt)) {
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
	}
	size_t stride = (size_t)outW * 4u;
	size_t totalBytes = stride * (size_t)outH;
	if (dst != NULL && dstBytes < totalBytes) {
		CGImageRelease(image);
		outImage->width = outW;
		outImage->height = outH;
		outImage->stride = (uint32_t)stride;
		outImage->originalWidth = origW;
		outImage->originalHeight = origH;
		outImage->status = BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL;
		return BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL;
	}
	unsigned char *rgba = dst != NULL ? dst : (unsigned char *)calloc(totalBytes, 1u);
	if (rgba == NULL) {
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	if (dst != NULL) { memset(rgba, 0, totalBytes); }
	CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
	if (cs == NULL) {
		if (dst == NULL) { free(rgba); }
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	CGContextRef ctx = CGBitmapContextCreate(
		rgba, (size_t)outW, (size_t)outH, 8u, stride, cs,
		(CGBitmapInfo)kCGImageAlphaPremultipliedLast | (CGBitmapInfo)kCGBitmapByteOrder32Big);
	CGColorSpaceRelease(cs);
	if (ctx == NULL) {
		if (dst == NULL) { free(rgba); }
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	CGContextSetBlendMode(ctx, kCGBlendModeCopy);
	CGContextSetInterpolationQuality(ctx, kCGInterpolationHigh);
	CGContextDrawImage(ctx, CGRectMake(0.0, 0.0, (CGFloat)outW, (CGFloat)outH), image);
	CGContextRelease(ctx);
	CGImageRelease(image);

	/* Unpremultiply straight alpha. */
	size_t pixelCount = (size_t)outW * (size_t)outH;
	for (size_t i = 0u; i < pixelCount; i++) {
		unsigned char *px = rgba + i * 4u;
		unsigned int a = px[3];
		if (a > 0u && a < 255u) {
			unsigned int r = ((unsigned int)px[0] * 255u + a / 2u) / a;
			unsigned int g = ((unsigned int)px[1] * 255u + a / 2u) / a;
			unsigned int b = ((unsigned int)px[2] * 255u + a / 2u) / a;
			px[0] = (unsigned char)(r > 255u ? 255u : r);
			px[1] = (unsigned char)(g > 255u ? 255u : g);
			px[2] = (unsigned char)(b > 255u ? 255u : b);
		}
	}
	if (opt->flipVertical) { btrcImgFlipVerticalInPlace_(rgba, outW, outH); }
	outImage->pixels = rgba;
	outImage->width = outW;
	outImage->height = outH;
	outImage->stride = (uint32_t)stride;
	outImage->originalWidth = origW;
	outImage->originalHeight = origH;
	outImage->callerOwned = (dst != NULL);
	outImage->status = BTRC_IMAGE_DECODE_OK;
	return BTRC_IMAGE_DECODE_OK;
}
#endif

#if BTRC_IMG_HAVE_WIC_
static inline BtrcImageDecodeStatus btrcImgWicDecodeRGBA8_(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *opt,
	unsigned char *dst, size_t dstBytes, BtrcDecodedImage *outImage) {
	if (len > (size_t)UINT32_MAX) { return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED; }
	HRESULT hrInit = CoInitializeEx(NULL, COINIT_MULTITHREADED);
	bool didInit = SUCCEEDED(hrInit);
	IWICImagingFactory *factory = NULL;
	IWICStream *stream = NULL;
	IWICBitmapDecoder *decoder = NULL;
	IWICBitmapFrameDecode *frame = NULL;
	IWICBitmapScaler *scaler = NULL;
	IWICFormatConverter *converter = NULL;
	BtrcImageDecodeStatus status = BTRC_IMAGE_DECODE_CORRUPT_DATA;

	HRESULT hr = CoCreateInstance(&CLSID_WICImagingFactory, NULL, CLSCTX_INPROC_SERVER, &IID_IWICImagingFactory, (void **)&factory);
	if (SUCCEEDED(hr) && factory != NULL) { hr = IWICImagingFactory_CreateStream(factory, &stream); }
	if (SUCCEEDED(hr) && stream != NULL) { hr = IWICStream_InitializeFromMemory(stream, (BYTE *)data, (DWORD)len); }
	if (SUCCEEDED(hr) && stream != NULL) {
		hr = IWICImagingFactory_CreateDecoderFromStream(factory, (IStream *)stream, NULL, WICDecodeMetadataCacheOnDemand, &decoder);
	}
	if (SUCCEEDED(hr) && decoder != NULL) { hr = IWICBitmapDecoder_GetFrame(decoder, 0u, &frame); }
	if (SUCCEEDED(hr) && frame != NULL) {
		UINT w = 0u, h = 0u;
		hr = IWICBitmapFrameDecode_GetSize(frame, &w, &h);
		if (SUCCEEDED(hr)) {
			if (!btrcImgCheckDimensions_((uint32_t)w, (uint32_t)h, opt)) {
				status = BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
				hr = E_FAIL;
			} else {
				uint32_t origW = (uint32_t)w;
				uint32_t origH = (uint32_t)h;
				uint32_t targetW = origW, targetH = origH;
				btrcImgComputeTargetSize_(origW, origH, opt->maxEdge, &targetW, &targetH);
				IWICBitmapSource *source = (IWICBitmapSource *)frame;
				if (targetW != origW || targetH != origH) {
					hr = IWICImagingFactory_CreateBitmapScaler(factory, &scaler);
					if (SUCCEEDED(hr) && scaler != NULL) {
						hr = IWICBitmapScaler_Initialize(scaler, source, (UINT)targetW, (UINT)targetH, WICBitmapInterpolationModeFant);
						source = (IWICBitmapSource *)scaler;
					}
				}
				if (SUCCEEDED(hr)) { hr = IWICImagingFactory_CreateFormatConverter(factory, &converter); }
				if (SUCCEEDED(hr) && converter != NULL) {
					hr = IWICFormatConverter_Initialize(
						converter, source, &GUID_WICPixelFormat32bppRGBA,
						WICBitmapDitherTypeNone, NULL, 0.0, WICBitmapPaletteTypeCustom);
				}
				if (SUCCEEDED(hr) && converter != NULL) {
					size_t stride = (size_t)targetW * 4u;
					size_t totalBytes = stride * (size_t)targetH;
					if (dst != NULL && dstBytes < totalBytes) {
						outImage->width = targetW;
						outImage->height = targetH;
						outImage->stride = (uint32_t)stride;
						outImage->originalWidth = origW;
						outImage->originalHeight = origH;
						status = BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL;
					} else {
						unsigned char *rgba = dst != NULL ? dst : (unsigned char *)malloc(totalBytes);
						if (rgba == NULL) {
							status = BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
						} else {
							hr = IWICFormatConverter_CopyPixels(converter, NULL, (UINT)stride, (UINT)totalBytes, rgba);
							if (SUCCEEDED(hr)) {
								if (opt->flipVertical) { btrcImgFlipVerticalInPlace_(rgba, targetW, targetH); }
								outImage->pixels = rgba;
								outImage->width = targetW;
								outImage->height = targetH;
								outImage->stride = (uint32_t)stride;
								outImage->originalWidth = origW;
								outImage->originalHeight = origH;
								outImage->callerOwned = (dst != NULL);
								status = BTRC_IMAGE_DECODE_OK;
							} else if (dst == NULL) {
								free(rgba);
							}
						}
					}
				}
			}
		}
	}
	if (converter != NULL) { IWICFormatConverter_Release(converter); }
	if (scaler != NULL) { IWICBitmapScaler_Release(scaler); }
	if (frame != NULL) { IWICBitmapFrameDecode_Release(frame); }
	if (decoder != NULL) { IWICBitmapDecoder_Release(decoder); }
	if (stream != NULL) { IWICStream_Release(stream); }
	if (factory != NULL) { IWICImagingFactory_Release(factory); }
	if (didInit) { CoUninitialize(); }
	outImage->status = status;
	return status;
}
#endif

/* =========================================================================
 * Public API implementations
 * ========================================================================= */

BTRC_IMG_API_ BtrcImageDecodeOptions btrcImageDecodeDefaultOptions(void) {
	BtrcImageDecodeOptions opt;
	opt.maxWidth = BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE;
	opt.maxHeight = BTRC_IMAGE_DECODE_DEFAULT_MAX_EDGE;
	opt.maxPixels = BTRC_IMAGE_DECODE_DEFAULT_MAX_PIXELS;
	opt.maxEdge = 0u;
	opt.flipVertical = false;
	return opt;
}

BTRC_IMG_API_ BtrcImageFormat btrcImageSniffFormat(const unsigned char *data, size_t len) {
	static const unsigned char pngSig[8] = {137u, 80u, 78u, 71u, 13u, 10u, 26u, 10u};
	if (data == NULL) { return BTRC_IMAGE_FORMAT_UNKNOWN; }
	if (len >= 8u && memcmp(data, pngSig, 8u) == 0) { return BTRC_IMAGE_FORMAT_PNG; }
	if (len >= 2u && data[0] == 0xFFu && data[1] == 0xD8u) { return BTRC_IMAGE_FORMAT_JPEG; }
	return BTRC_IMAGE_FORMAT_UNKNOWN;
}

BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageProbeMemory(const unsigned char *data, size_t len, BtrcImageInfo *outInfo) {
	if (data == NULL || len == 0u || outInfo == NULL) { return BTRC_IMAGE_DECODE_INVALID_ARGUMENT; }
	memset(outInfo, 0, sizeof *outInfo);
	BtrcImageFormat fmt = btrcImageSniffFormat(data, len);
	if (fmt == BTRC_IMAGE_FORMAT_PNG) { return btrcImgPngProbe_(data, len, outInfo); }
	if (fmt == BTRC_IMAGE_FORMAT_JPEG) { return btrcImgJpegProbe_(data, len, outInfo); }
	return BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT;
}

static inline BtrcImageDecodeStatus btrcImgReadWholeFile_(const char *path, unsigned char **outData, size_t *outLen) {
	if (path == NULL || path[0] == '\0') { return BTRC_IMAGE_DECODE_INVALID_ARGUMENT; }
	FILE *f = fopen(path, "rb");
	if (f == NULL) { return BTRC_IMAGE_DECODE_IO_ERROR; }
	if (fseek(f, 0, SEEK_END) != 0) {
		fclose(f);
		return BTRC_IMAGE_DECODE_IO_ERROR;
	}
	long fsize = ftell(f);
	if (fsize <= 0 || (uint64_t)fsize > BTRC_IMAGE_DECODE_MAX_FILE_BYTES) {
		fclose(f);
		return fsize <= 0 ? BTRC_IMAGE_DECODE_CORRUPT_DATA : BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
	}
	if (fseek(f, 0, SEEK_SET) != 0) {
		fclose(f);
		return BTRC_IMAGE_DECODE_IO_ERROR;
	}
	size_t n = (size_t)fsize;
	unsigned char *buf = (unsigned char *)malloc(n);
	if (buf == NULL) {
		fclose(f);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	size_t got = fread(buf, 1u, n, f);
	fclose(f);
	if (got != n) {
		free(buf);
		return BTRC_IMAGE_DECODE_IO_ERROR;
	}
	*outData = buf;
	*outLen = n;
	return BTRC_IMAGE_DECODE_OK;
}

BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageProbeFile(const char *path, BtrcImageInfo *outInfo) {
	if (path == NULL || path[0] == '\0' || outInfo == NULL) { return BTRC_IMAGE_DECODE_INVALID_ARGUMENT; }
	unsigned char *buf = NULL;
	size_t len = 0u;
	BtrcImageDecodeStatus st = btrcImgReadWholeFile_(path, &buf, &len);
	if (st != BTRC_IMAGE_DECODE_OK) { return st; }
	st = btrcImageProbeMemory(buf, len, outInfo);
	free(buf);
	return st;
}

BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeMemoryIntoRGBA8(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *options,
	unsigned char *dst, size_t dstBytes, BtrcDecodedImage *outImage) {
	if (outImage == NULL) { return BTRC_IMAGE_DECODE_INVALID_ARGUMENT; }
	memset(outImage, 0, sizeof *outImage);
	if (data == NULL || len == 0u) {
		outImage->status = BTRC_IMAGE_DECODE_INVALID_ARGUMENT;
		return outImage->status;
	}
	BtrcImageDecodeOptions opt = btrcImgResolveOptions_(options);
	BtrcImageFormat fmt = btrcImageSniffFormat(data, len);
	outImage->format = fmt;

#if BTRC_IMG_HAVE_APPLE_IMAGEIO_
	{
		BtrcImageDecodeStatus nativeSt = btrcImgAppleDecodeRGBA8_(data, len, &opt, dst, dstBytes, outImage);
		if (nativeSt == BTRC_IMAGE_DECODE_OK || nativeSt == BTRC_IMAGE_DECODE_LIMIT_EXCEEDED ||
			nativeSt == BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL) {
			return nativeSt;
		}
	}
#elif BTRC_IMG_HAVE_WIC_
	{
		BtrcImageDecodeStatus nativeSt = btrcImgWicDecodeRGBA8_(data, len, &opt, dst, dstBytes, outImage);
		if (nativeSt == BTRC_IMAGE_DECODE_OK || nativeSt == BTRC_IMAGE_DECODE_LIMIT_EXCEEDED ||
			nativeSt == BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL) {
			return nativeSt;
		}
	}
#endif

	if (fmt == BTRC_IMAGE_FORMAT_UNKNOWN) {
		outImage->status = BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT;
		return outImage->status;
	}

	unsigned char *rawPixels = NULL;
	uint32_t origW = 0u, origH = 0u;
	BtrcImageDecodeStatus st = fmt == BTRC_IMAGE_FORMAT_PNG
		? btrcImgPngDecodeRaw_(data, len, &opt, &rawPixels, &origW, &origH)
		: btrcImgJpegDecodeRaw_(data, len, &opt, &rawPixels, &origW, &origH);
	if (st != BTRC_IMAGE_DECODE_OK) {
		outImage->status = st;
		return st;
	}

	uint32_t targetW = origW, targetH = origH;
	btrcImgComputeTargetSize_(origW, origH, opt.maxEdge, &targetW, &targetH);
	size_t stride = (size_t)targetW * 4u;
	size_t totalBytes = stride * (size_t)targetH;

	if (dst != NULL && dstBytes < totalBytes) {
		free(rawPixels);
		outImage->width = targetW;
		outImage->height = targetH;
		outImage->stride = (uint32_t)stride;
		outImage->originalWidth = origW;
		outImage->originalHeight = origH;
		outImage->status = BTRC_IMAGE_DECODE_BUFFER_TOO_SMALL;
		return outImage->status;
	}

	unsigned char *finalPixels = NULL;
	if (targetW == origW && targetH == origH) {
		if (dst != NULL) {
			memcpy(dst, rawPixels, totalBytes);
			free(rawPixels);
			finalPixels = dst;
		} else {
			finalPixels = rawPixels;
		}
	} else {
		finalPixels = dst != NULL ? dst : (unsigned char *)malloc(totalBytes);
		if (finalPixels == NULL) {
			free(rawPixels);
			outImage->status = BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
			return outImage->status;
		}
		btrcImgDownscaleRGBA8_(rawPixels, origW, origH, finalPixels, targetW, targetH);
		free(rawPixels);
	}

	if (opt.flipVertical) { btrcImgFlipVerticalInPlace_(finalPixels, targetW, targetH); }

	outImage->pixels = finalPixels;
	outImage->width = targetW;
	outImage->height = targetH;
	outImage->stride = (uint32_t)stride;
	outImage->originalWidth = origW;
	outImage->originalHeight = origH;
	outImage->callerOwned = (dst != NULL);
	outImage->status = BTRC_IMAGE_DECODE_OK;
	return BTRC_IMAGE_DECODE_OK;
}

BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeMemoryRGBA8(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *options, BtrcDecodedImage *outImage) {
	return btrcImageDecodeMemoryIntoRGBA8(data, len, options, NULL, 0u, outImage);
}

BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeFileIntoRGBA8(
	const char *path, const BtrcImageDecodeOptions *options,
	unsigned char *dst, size_t dstBytes, BtrcDecodedImage *outImage) {
	if (outImage == NULL) { return BTRC_IMAGE_DECODE_INVALID_ARGUMENT; }
	memset(outImage, 0, sizeof *outImage);
	unsigned char *buf = NULL;
	size_t len = 0u;
	BtrcImageDecodeStatus st = btrcImgReadWholeFile_(path, &buf, &len);
	if (st != BTRC_IMAGE_DECODE_OK) {
		outImage->status = st;
		return st;
	}
	st = btrcImageDecodeMemoryIntoRGBA8(buf, len, options, dst, dstBytes, outImage);
	free(buf);
	return st;
}

BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageDecodeFileRGBA8(
	const char *path, const BtrcImageDecodeOptions *options, BtrcDecodedImage *outImage) {
	return btrcImageDecodeFileIntoRGBA8(path, options, NULL, 0u, outImage);
}

BTRC_IMG_API_ void btrcImageFree(BtrcDecodedImage *image) {
	if (image == NULL) { return; }
	if (image->pixels != NULL && !image->callerOwned) {
		free(image->pixels);
	}
	memset(image, 0, sizeof *image);
}

BTRC_IMG_API_ void btrcImageFreePixels(unsigned char *pixels) {
	free(pixels);
}

#endif /* !defined(BTRC_IMAGE_DECODE_DECLARATIONS_ONLY) */
#endif /* BTRC_MEDIA_IMAGE_DECODE_H */
