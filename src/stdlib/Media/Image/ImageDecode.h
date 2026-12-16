#ifndef BTRC_MEDIA_IMAGE_DECODE_H
#define BTRC_MEDIA_IMAGE_DECODE_H

/* Runtime-free C11 RGBA8 image decoder, the raw boundary companion to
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
 *     Android, Web) uses the portable btrc PNG/JPEG decoder emitted as C11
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

/* Only implementation units need the freestanding btrc codec. */
#include "ImageDecodePolicy.generated.h"

/* =========================================================================
 * Optional OS-native platform backends (Apple ImageIO / Windows WIC)
 * ========================================================================= */

#if BTRC_IMG_HAVE_APPLE_IMAGEIO_
static inline BtrcImageDecodeStatus btrcImgAppleDecodeRGBA8_(
	const unsigned char *data, size_t len, const BtrcImageDecodeOptions *opt,
	unsigned char *dst, size_t dstBytes, BtrcDecodedImage *outImage) {
	if (len > (size_t)LONG_MAX) { return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED; }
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
			origW = wv > UINT32_MAX ? UINT32_MAX : (uint32_t)wv;
		}
		if (hn != NULL && CFGetTypeID(hn) == CFNumberGetTypeID() && CFNumberGetValue(hn, kCFNumberLongLongType, &hv) && hv > 0) {
			origH = hv > UINT32_MAX ? UINT32_MAX : (uint32_t)hv;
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

	if (CGImageGetWidth(image) > opt->maxWidth || CGImageGetHeight(image) > opt->maxHeight) {
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
	}
	uint32_t outW = (uint32_t)CGImageGetWidth(image);
	uint32_t outH = (uint32_t)CGImageGetHeight(image);
	if (origW == 0u) { origW = outW; }
	if (origH == 0u) { origH = outH; }
	if (!btrcImgCheckDimensions_(outW, outH, opt)) {
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_LIMIT_EXCEEDED;
	}
	BtrcImageDecodeStatus status = (BtrcImageDecodeStatus)btrcImgPrepareOutput_(
		outImage, outW, outH, origW, origH, dst, dstBytes, NULL);
	if (status != BTRC_IMAGE_DECODE_OK) {
		CGImageRelease(image);
		return status;
	}
	unsigned char *rgba = outImage->pixels;
	size_t stride = outImage->stride;
	memset(rgba, 0, stride * outH);
	CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
	if (cs == NULL) {
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	CGContextRef ctx = CGBitmapContextCreate(
		rgba, (size_t)outW, (size_t)outH, 8u, stride, cs,
		(CGBitmapInfo)kCGImageAlphaPremultipliedLast | (CGBitmapInfo)kCGBitmapByteOrder32Big);
	CGColorSpaceRelease(cs);
	if (ctx == NULL) {
		CGImageRelease(image);
		return BTRC_IMAGE_DECODE_OUT_OF_MEMORY;
	}
	CGContextSetBlendMode(ctx, kCGBlendModeCopy);
	CGContextSetInterpolationQuality(ctx, kCGInterpolationHigh);
	CGContextDrawImage(ctx, CGRectMake(0.0, 0.0, (CGFloat)outW, (CGFloat)outH), image);
	CGContextRelease(ctx);
	CGImageRelease(image);
	btrcImgStraightPixels_(rgba, outW, outH);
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
				BtrcImgSize target = btrcImgTargetSize_(origW, origH, opt->maxEdge);
				uint32_t targetW = target.width, targetH = target.height;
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
					status = (BtrcImageDecodeStatus)btrcImgPrepareOutput_(
						outImage, targetW, targetH, origW, origH, dst, dstBytes, NULL);
					if (status == BTRC_IMAGE_DECODE_OK) {
						UINT stride = (UINT)outImage->stride;
						hr = IWICFormatConverter_CopyPixels(converter, NULL, stride, stride * targetH, outImage->pixels);
						if (FAILED(hr)) { status = BTRC_IMAGE_DECODE_CORRUPT_DATA; }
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
	return (BtrcImageFormat)btrcImgSniff_(data, len);
}

BTRC_IMG_API_ BtrcImageDecodeStatus btrcImageProbeMemory(const unsigned char *data, size_t len, BtrcImageInfo *outInfo) {
	return (BtrcImageDecodeStatus)btrcImgProbe_(data, len, outInfo);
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
	BtrcImageFormat format = btrcImageSniffFormat(data, len);
	BtrcImageDecodeStatus status = BTRC_IMAGE_DECODE_UNSUPPORTED_FORMAT;
#if BTRC_IMG_HAVE_APPLE_IMAGEIO_
	status = btrcImgAppleDecodeRGBA8_(data, len, &opt, dst, dstBytes, outImage);
#elif BTRC_IMG_HAVE_WIC_
	status = btrcImgWicDecodeRGBA8_(data, len, &opt, dst, dstBytes, outImage);
#endif
	return (BtrcImageDecodeStatus)btrcImgFinish_(status, format, data, len, &opt, dst, dstBytes, outImage);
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
	btrcImgFree_(image);
}

BTRC_IMG_API_ void btrcImageFreePixels(unsigned char *pixels) {
	free(pixels);
}

#endif /* !defined(BTRC_IMAGE_DECODE_DECLARATIONS_ONLY) */
#endif /* BTRC_MEDIA_IMAGE_DECODE_H */
