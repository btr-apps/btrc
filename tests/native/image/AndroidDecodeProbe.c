/* Compile the first half as a test libjnigraphics.so. The executable
 * exercises the production dynamic loader and both output ownership paths. */
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef TEST_IMAGE_NDK
typedef struct AImageDecoderHeaderInfo {
    int32_t width;
    int32_t height;
} AImageDecoderHeaderInfo;

typedef struct AImageDecoder {
    AImageDecoderHeaderInfo original;
    int32_t width, height;
    unsigned char mode;
} AImageDecoder;

int AImageDecoder_createFromBuffer(const void *bytes, size_t length, AImageDecoder **result) {
    assert(length == 1);
    *result = calloc(1, sizeof(AImageDecoder));
    if (!*result) return -1;
    (*result)->mode = *(const unsigned char *)bytes;
    (*result)->original.width = (*result)->width = 128;
    (*result)->original.height = (*result)->height = 64;
    return 0;
}

void AImageDecoder_delete(AImageDecoder *decoder) { free(decoder); }

const AImageDecoderHeaderInfo *AImageDecoder_getHeaderInfo(const AImageDecoder *decoder) {
    return &decoder->original;
}

int32_t AImageDecoderHeaderInfo_getWidth(const AImageDecoderHeaderInfo *info) { return info->width; }
int32_t AImageDecoderHeaderInfo_getHeight(const AImageDecoderHeaderInfo *info) { return info->height; }

int AImageDecoder_setAndroidBitmapFormat(AImageDecoder *decoder, int32_t format) {
    assert(decoder->width == 128);
    return format == 1 ? 0 : -1;
}

int AImageDecoder_setTargetSize(AImageDecoder *decoder, int32_t width, int32_t height) {
    assert(width == 16 && height == 8);
    if (decoder->mode == 3) return -1;
    decoder->width = width;
    decoder->height = height;
    return 0;
}

size_t AImageDecoder_getMinimumStride(AImageDecoder *decoder) {
    assert(decoder->width == 16 && decoder->height == 8);
    if (decoder->mode == 4) return 63;
    if (decoder->mode == 5) return SIZE_MAX;
    return decoder->mode == 1 ? 72 : 64;
}

int AImageDecoder_decodeImage(AImageDecoder *decoder, void *output, size_t stride, size_t length) {
    assert(stride == AImageDecoder_getMinimumStride(decoder));
    assert(length == stride * 8);
    if (decoder->mode == 2) return -1;
    for (size_t y = 0; y < 8; y++) memset((unsigned char *)output + y * stride, (int)y + 1, 64);
    return 0;
}

#else

#include "AndroidImageDecoder.h"

static unsigned char *decode(unsigned char mode, int limit, unsigned char *dst, int dw, int expected) {
    int ow = 0, oh = 0, width = 0, height = 0, status = -1;
    unsigned char *result = btrcAndroidDecodeRGBA8(&mode, 1, limit, 64, 8192, 16, dst, dw, 8,
                                                    &ow, &oh, &width, &height, &status);
    assert(status == expected);
    if (expected) {
        assert(result == NULL);
        return NULL;
    }
    assert(ow == 128 && oh == 64 && width == 16 && height == 8);
    assert(result != NULL);
    for (size_t y = 0; y < 8; y++) {
        assert(result[y * 64] == y + 1 && result[y * 64 + 63] == y + 1);
    }
    return result;
}

int main(void) {
    unsigned char cells[16 * 8 * 4 + 2] = {0};
    unsigned char *dst = cells + 1;
    decode(0, 127, dst, 16, 2);
    for (unsigned char mode = 0; mode <= 1; mode++) {
        memset(cells, 0, sizeof(cells));
        unsigned char *result = decode(mode, 128, dst, 16, 0);
        assert(result == dst && cells[0] == 0 && cells[sizeof(cells) - 1] == 0);
        result = decode(mode, 128, dst, 15, 0);
        assert(result != dst);
        btrcAndroidImageFree(result);
    }
    for (unsigned char mode = 2; mode <= 5; mode++) decode(mode, 128, dst, 16, 1);
    return 0;
}
#endif
