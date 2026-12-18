/* btrc-native-justification: abi - declares the two WIC entry points the Windows image
 * decoder binds; see WicDecoder.c for why WIC stays in C. */
#ifndef BTRC_MEDIA_IMAGE_WIC_DECODER_H
#define BTRC_MEDIA_IMAGE_WIC_DECODER_H
#include <stddef.h>

/* Decodes encoded image bytes into RGBA8888 using Windows Imaging Component (WIC),
 * fitting the requested edge after checking the dimensions of the stored frame.
 * Returns destination on a size match, otherwise a buffer to free with btrcWicFree.
 * Returns NULL on failure. */
unsigned char* btrcWicDecodeRGBA8(const unsigned char* encoded, size_t len, int maxW, int maxH, unsigned long long maxPixels, int maxEdge, unsigned char* destination, int destW, int destH, int* originalW, int* originalH, int* outW, int* outH, int* outStatus);
void btrcWicFree(unsigned char* pixels);

#endif
