/* btrc-native-justification: abi - WIC runs on decode workers in any apartment, and
 * the COM projection only reaches the single UI apartment and cannot pass
 * CoCreateInstance's outer object or a borrowed InitializeFromMemory buffer. */
#include "WicDecoder.h"
#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <objbase.h>
#include <wincodec.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

unsigned char* btrcWicDecodeRGBA8(const unsigned char* encoded, size_t len, int maxW, int maxH, unsigned long long maxPixels, int maxEdge, unsigned char* destination, int destW, int destH, int* originalW, int* originalH, int* outW, int* outH, int* outStatus) {
	if (outStatus) *outStatus = 1;
	if (!encoded || len == 0 || len > UINT_MAX || !originalW || !originalH || !outW || !outH) { return NULL; }
	HRESULT hrInit = CoInitializeEx(NULL, COINIT_MULTITHREADED);
	int didInit = SUCCEEDED(hrInit);
	IWICImagingFactory* factory = NULL;
	IWICStream* stream = NULL;
	IWICBitmapDecoder* decoder = NULL;
	IWICBitmapFrameDecode* frame = NULL;
	IWICBitmapScaler* scaler = NULL;
	IWICFormatConverter* converter = NULL;
	unsigned char* result = NULL;
	HRESULT hr = CoCreateInstance(&CLSID_WICImagingFactory, NULL, CLSCTX_INPROC_SERVER, &IID_IWICImagingFactory, (void**)&factory);
	if (SUCCEEDED(hr) && factory) {
		hr = IWICImagingFactory_CreateStream(factory, &stream);
	}
	if (SUCCEEDED(hr) && stream) {
		hr = IWICStream_InitializeFromMemory(stream, (BYTE*)encoded, (DWORD)len);
	}
	if (SUCCEEDED(hr) && stream) {
		hr = IWICImagingFactory_CreateDecoderFromStream(factory, (IStream*)stream, NULL, WICDecodeMetadataCacheOnDemand, &decoder);
	}
	if (SUCCEEDED(hr) && decoder) {
		hr = IWICBitmapDecoder_GetFrame(decoder, 0, &frame);
	}
	if (SUCCEEDED(hr) && frame) {
		UINT w = 0, h = 0;
		hr = IWICBitmapFrameDecode_GetSize(frame, &w, &h);
		if (SUCCEEDED(hr) && w > 0 && h > 0) {
			unsigned long long px = (unsigned long long)w * (unsigned long long)h;
			if (w > INT_MAX || h > INT_MAX || (int)w > maxW || (int)h > maxH || px > maxPixels || px > 268435200ULL) {
				if (outStatus) *outStatus = 2;
				hr = E_FAIL;
			} else {
				*originalW = (int)w;
				*originalH = (int)h;
				IWICBitmapSource* source = (IWICBitmapSource*)frame;
				UINT targetW = w;
				UINT targetH = h;
				int scale = 0;
				if (destination && destW > 0 && destH > 0) {
					unsigned long long dstPx = (unsigned long long)destW * (unsigned long long)destH;
					if (destW > maxW || destH > maxH || dstPx > maxPixels || dstPx > 268435200ULL) {
						if (outStatus) *outStatus = 2;
						hr = E_FAIL;
					} else if ((UINT)destW != w || (UINT)destH != h) {
						targetW = (UINT)destW;
						targetH = (UINT)destH;
						scale = 1;
					}
				} else {
					UINT edge = w > h ? w : h;
					if (maxEdge > 0 && (UINT)maxEdge < edge) {
						targetW = (UINT)((unsigned long long)w * (UINT)maxEdge / edge);
						targetH = (UINT)((unsigned long long)h * (UINT)maxEdge / edge);
						if (!targetW) targetW = 1;
						if (!targetH) targetH = 1;
						scale = 1;
					}
				}
				if (SUCCEEDED(hr) && scale) {
					w = targetW;
					h = targetH;
					hr = IWICImagingFactory_CreateBitmapScaler(factory, &scaler);
					if (SUCCEEDED(hr) && scaler) {
						hr = IWICBitmapScaler_Initialize(scaler, source, w, h, WICBitmapInterpolationModeFant);
						source = (IWICBitmapSource*)scaler;
					} else {
						hr = E_FAIL;
					}
				}
				if (SUCCEEDED(hr)) hr = IWICImagingFactory_CreateFormatConverter(factory, &converter);
				if (SUCCEEDED(hr) && converter) {
					hr = IWICFormatConverter_Initialize(converter, source, &GUID_WICPixelFormat32bppRGBA,
						WICBitmapDitherTypeNone, NULL, 0.0, WICBitmapPaletteTypeCustom);
				}
				if (SUCCEEDED(hr) && converter) {
					size_t stride = (size_t)w * 4u;
					size_t total = stride * (size_t)h;
					result = destination && (int)w == destW && (int)h == destH ? destination : (unsigned char*)malloc(total);
					if (result) {
						hr = IWICFormatConverter_CopyPixels(converter, NULL, (UINT)stride, (UINT)total, result);
						if (SUCCEEDED(hr)) {
							*outW = (int)w;
							*outH = (int)h;
							if (outStatus) *outStatus = 0;
						} else {
							if (result != destination) free(result);
							result = NULL;
						}
					}
				}
			}
		}
	}
	if (converter) IWICFormatConverter_Release(converter);
	if (scaler) IWICBitmapScaler_Release(scaler);
	if (frame) IWICBitmapFrameDecode_Release(frame);
	if (decoder) IWICBitmapDecoder_Release(decoder);
	if (stream) IWICStream_Release(stream);
	if (factory) IWICImagingFactory_Release(factory);
	if (didInit) CoUninitialize();
	return result;
}

void btrcWicFree(unsigned char* pixels) { free(pixels); }
#else
unsigned char* btrcWicDecodeRGBA8(const unsigned char* e, size_t l, int mw, int mh, unsigned long long mp, int edge, unsigned char* dst, int dw, int dh, int* sw, int* sh, int* ow, int* oh, int* os) {
	(void)e;(void)l;(void)mw;(void)mh;(void)mp;(void)edge;(void)dst;(void)dw;(void)dh;(void)sw;(void)sh;(void)ow;(void)oh;
	if (os) *os = 1;
	return NULL;
}
void btrcWicFree(unsigned char* pixels) { (void)pixels; }
#endif
