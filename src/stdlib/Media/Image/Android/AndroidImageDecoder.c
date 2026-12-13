#include "AndroidImageDecoder.h"
#if defined(__ANDROID__)
#include <dlfcn.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct AImageDecoder AImageDecoder;
typedef struct AImageDecoderHeaderInfo AImageDecoderHeaderInfo;
typedef int (*CreateFromBufferFn)(const void*, size_t, AImageDecoder**);
typedef const AImageDecoderHeaderInfo* (*GetHeaderInfoFn)(const AImageDecoder*);
typedef int32_t (*GetInt32Fn)(const AImageDecoderHeaderInfo*);
typedef int (*SetFormatFn)(AImageDecoder*, int32_t);
typedef int (*SetTargetSizeFn)(AImageDecoder*, int32_t, int32_t);
typedef size_t (*GetMinStrideFn)(AImageDecoder*);
typedef int (*DecodeImageFn)(AImageDecoder*, void*, size_t, size_t);
typedef void (*DeleteDecoderFn)(AImageDecoder*);

unsigned char* btrcAndroidDecodeRGBA8(const unsigned char* encoded, size_t len, int maxW, int maxH, unsigned long long maxPixels, int maxEdge, unsigned char* destination, int destW, int destH, int* originalW, int* originalH, int* outW, int* outH, int* outStatus) {
	if (outStatus) *outStatus = 1;
	if (!encoded || len == 0 || !originalW || !originalH || !outW || !outH) { return NULL; }
	void* lib = dlopen("libjnigraphics.so", RTLD_LAZY | RTLD_LOCAL);
	if (!lib) { return NULL; }
	CreateFromBufferFn createFn = (CreateFromBufferFn)dlsym(lib, "AImageDecoder_createFromBuffer");
	GetHeaderInfoFn headerFn = (GetHeaderInfoFn)dlsym(lib, "AImageDecoder_getHeaderInfo");
	GetInt32Fn widthFn = (GetInt32Fn)dlsym(lib, "AImageDecoderHeaderInfo_getWidth");
	GetInt32Fn heightFn = (GetInt32Fn)dlsym(lib, "AImageDecoderHeaderInfo_getHeight");
	SetFormatFn setFmtFn = (SetFormatFn)dlsym(lib, "AImageDecoder_setAndroidBitmapFormat");
	SetTargetSizeFn setTargetSize = (SetTargetSizeFn)dlsym(lib, "AImageDecoder_setTargetSize");
	GetMinStrideFn strideFn = (GetMinStrideFn)dlsym(lib, "AImageDecoder_getMinimumStride");
	DecodeImageFn decodeFn = (DecodeImageFn)dlsym(lib, "AImageDecoder_decodeImage");
	DeleteDecoderFn delFn = (DeleteDecoderFn)dlsym(lib, "AImageDecoder_delete");
	if (!createFn || !headerFn || !widthFn || !heightFn || !setFmtFn || !strideFn || !decodeFn || !delFn) {
		dlclose(lib);
		return NULL;
	}
	AImageDecoder* dec = NULL;
	if (createFn(encoded, len, &dec) != 0 || !dec) { dlclose(lib); return NULL; }
	const AImageDecoderHeaderInfo* info = headerFn(dec);
	int32_t w = info ? widthFn(info) : 0;
	int32_t h = info ? heightFn(info) : 0;
	unsigned char* result = NULL;
	if (w > 0 && h > 0) {
		unsigned long long px = (unsigned long long)w * (unsigned long long)h;
		if (w > maxW || h > maxH || px > maxPixels || px > 268435200ULL) {
			if (outStatus) *outStatus = 2;
		} else if (setFmtFn(dec, 1 /* ANDROID_BITMAP_FORMAT_RGBA_8888 */) == 0) {
			*originalW = (int)w;
			*originalH = (int)h;
			int32_t edge = w > h ? w : h;
			if (maxEdge > 0 && maxEdge < edge) {
				w = (int32_t)((int64_t)w * maxEdge / edge);
				h = (int32_t)((int64_t)h * maxEdge / edge);
				if (!w) w = 1;
				if (!h) h = 1;
				if (!setTargetSize || setTargetSize(dec, w, h) != 0) goto done;
			}
			size_t stride = strideFn(dec);
			if (stride < (size_t)w * 4u || stride > SIZE_MAX / (size_t)h) goto done;
			size_t total = stride * (size_t)h;
			unsigned char* output = destination && w == destW && h == destH ? destination : NULL;
			unsigned char* buf = output && stride == (size_t)w * 4u ? output : (unsigned char*)malloc(total);
			if (buf && decodeFn(dec, buf, stride, total) == 0) {
				if (stride == (size_t)w * 4u) {
					result = buf;
				} else {
					result = output ? output : (unsigned char*)malloc((size_t)w * (size_t)h * 4u);
					if (result) {
						size_t rowBytes = (size_t)w * 4u;
						for (int32_t y = 0; y < h; y++) {
							memcpy(result + (size_t)y * rowBytes, buf + (size_t)y * stride, rowBytes);
						}
					}
					if (buf != destination) free(buf);
				}
				if (result) {
					*outW = (int)w;
					*outH = (int)h;
					if (outStatus) *outStatus = 0;
				}
			} else {
				if (buf != destination) free(buf);
			}
		}
	}
done:
	delFn(dec);
	dlclose(lib);
	return result;
}

void btrcAndroidImageFree(unsigned char* pixels) { free(pixels); }
#else
unsigned char* btrcAndroidDecodeRGBA8(const unsigned char* e, size_t l, int mw, int mh, unsigned long long mp, int edge, unsigned char* dst, int dw, int dh, int* sw, int* sh, int* ow, int* oh, int* os) {
	(void)e;(void)l;(void)mw;(void)mh;(void)mp;(void)edge;(void)dst;(void)dw;(void)dh;(void)sw;(void)sh;(void)ow;(void)oh;
	if (os) *os = 1;
	return NULL;
}
void btrcAndroidImageFree(unsigned char* pixels) { (void)pixels; }
#endif
