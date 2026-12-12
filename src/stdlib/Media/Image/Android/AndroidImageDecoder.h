#ifndef BTRC_MEDIA_IMAGE_ANDROID_DECODER_H
#define BTRC_MEDIA_IMAGE_ANDROID_DECODER_H
#include <stddef.h>

/* Decodes encoded image bytes into RGBA8888 via Android NDK AImageDecoder (API 30+, dynamically resolved).
 * Returns destination on a size match, otherwise a buffer to free with btrcAndroidImageFree.
 * Returns NULL on failure. */
unsigned char* btrcAndroidDecodeRGBA8(const unsigned char* encoded, size_t len, int maxW, int maxH, unsigned long long maxPixels, int maxEdge, unsigned char* destination, int destW, int destH, int* originalW, int* originalH, int* outW, int* outH, int* outStatus);
void btrcAndroidImageFree(unsigned char* pixels);

#endif
