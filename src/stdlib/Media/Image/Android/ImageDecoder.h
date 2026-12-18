/* btrc-native-justification: abi — AImageDecoder arrived in Android 11 (API 30)
 * while the stdlib targets API 29, so its functions are looked up in
 * libjnigraphics.so at run time and called through this table. */
#ifndef BTRC_MEDIA_IMAGE_ANDROID_IMAGE_DECODER_H
#define BTRC_MEDIA_IMAGE_ANDROID_IMAGE_DECODER_H
#include <android/bitmap.h>
#include <android/imagedecoder.h>
#include <stddef.h>
#include <stdint.h>

/* Each call forwards to the AImageDecoder function of the same suffix. The
 * provider (SystemImageDecoderProvider.btrc) makes every decision. */

/* 1 when this system has AImageDecoder, 0 before Android 11. */
int btrcImageDecoderAvailable(void);
/* AImageDecoder_createFromBuffer. The decoder reads `encoded` until it is
 * deleted, so the caller keeps the bytes alive that long. */
int btrcImageDecoderCreate(const void *encoded, size_t length, AImageDecoder **decoder);
void btrcImageDecoderDelete(AImageDecoder *decoder);
/* The header's width and height, or 0 when there is no header. */
int32_t btrcImageDecoderWidth(const AImageDecoder *decoder);
int32_t btrcImageDecoderHeight(const AImageDecoder *decoder);
int btrcImageDecoderSetFormat(AImageDecoder *decoder, int32_t format);
int btrcImageDecoderSetTargetSize(AImageDecoder *decoder, int32_t width, int32_t height);
size_t btrcImageDecoderMinimumStride(AImageDecoder *decoder);
int btrcImageDecoderDecode(AImageDecoder *decoder, void *pixels, size_t stride, size_t size);
#endif
