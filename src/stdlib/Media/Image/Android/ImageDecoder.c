/* btrc-native-justification: abi — AImageDecoder arrived in Android 11 (API 30)
 * while the stdlib targets API 29, so its functions are looked up in
 * libjnigraphics.so once and called through function pointers here. */
#include "ImageDecoder.h"
#include <dlfcn.h>
#include <pthread.h>
#include <string.h>

struct DecoderTable {
    int (*createFromBuffer)(const void *, size_t, AImageDecoder **);
    void (*destroy)(AImageDecoder *);
    const AImageDecoderHeaderInfo *(*headerInfo)(const AImageDecoder *);
    int32_t (*width)(const AImageDecoderHeaderInfo *);
    int32_t (*height)(const AImageDecoderHeaderInfo *);
    int (*setFormat)(AImageDecoder *, int32_t);
    int (*setTargetSize)(AImageDecoder *, int32_t, int32_t);
    size_t (*minimumStride)(AImageDecoder *);
    int (*decode)(AImageDecoder *, void *, size_t, size_t);
};
static struct DecoderTable table;
static int loaded;
static pthread_once_t loadOnce = PTHREAD_ONCE_INIT;

/* The table is published only once every symbol resolved. The library stays
 * loaded for the life of the process, as the system's own users keep it. */
static int resolve(void *library, const char *name, void *slot, size_t size) {
    void *entry = dlsym(library, name);
    if (!entry || size != sizeof(entry)) return 0;
    memcpy(slot, &entry, sizeof(entry));
    return 1;
}

static void load(void) {
    void *library = dlopen("libjnigraphics.so", RTLD_NOW | RTLD_LOCAL);
    if (!library) return;
    struct DecoderTable found;
    if (resolve(library, "AImageDecoder_createFromBuffer", &found.createFromBuffer, sizeof(found.createFromBuffer)) &&
        resolve(library, "AImageDecoder_delete", &found.destroy, sizeof(found.destroy)) &&
        resolve(library, "AImageDecoder_getHeaderInfo", &found.headerInfo, sizeof(found.headerInfo)) &&
        resolve(library, "AImageDecoderHeaderInfo_getWidth", &found.width, sizeof(found.width)) &&
        resolve(library, "AImageDecoderHeaderInfo_getHeight", &found.height, sizeof(found.height)) &&
        resolve(library, "AImageDecoder_setAndroidBitmapFormat", &found.setFormat, sizeof(found.setFormat)) &&
        resolve(library, "AImageDecoder_setTargetSize", &found.setTargetSize, sizeof(found.setTargetSize)) &&
        resolve(library, "AImageDecoder_getMinimumStride", &found.minimumStride, sizeof(found.minimumStride)) &&
        resolve(library, "AImageDecoder_decodeImage", &found.decode, sizeof(found.decode))) {
        table = found;
        loaded = 1;
        return;
    }
    dlclose(library);
}

int btrcImageDecoderAvailable(void) {
    pthread_once(&loadOnce, load);
    return loaded;
}

int btrcImageDecoderCreate(const void *encoded, size_t length, AImageDecoder **decoder) {
    *decoder = NULL;
    if (!btrcImageDecoderAvailable()) return ANDROID_IMAGE_DECODER_INTERNAL_ERROR;
    return table.createFromBuffer(encoded, length, decoder);
}

void btrcImageDecoderDelete(AImageDecoder *decoder) { table.destroy(decoder); }

int32_t btrcImageDecoderWidth(const AImageDecoder *decoder) {
    const AImageDecoderHeaderInfo *info = table.headerInfo(decoder);
    return info ? table.width(info) : 0;
}

int32_t btrcImageDecoderHeight(const AImageDecoder *decoder) {
    const AImageDecoderHeaderInfo *info = table.headerInfo(decoder);
    return info ? table.height(info) : 0;
}

int btrcImageDecoderSetFormat(AImageDecoder *decoder, int32_t format) { return table.setFormat(decoder, format); }

int btrcImageDecoderSetTargetSize(AImageDecoder *decoder, int32_t width, int32_t height) {
    return table.setTargetSize(decoder, width, height);
}

size_t btrcImageDecoderMinimumStride(AImageDecoder *decoder) { return table.minimumStride(decoder); }

int btrcImageDecoderDecode(AImageDecoder *decoder, void *pixels, size_t stride, size_t size) {
    return table.decode(decoder, pixels, stride, size);
}
