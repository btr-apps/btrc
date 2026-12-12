#ifndef BTRC_AUDIO_BLOCKS_H
#define BTRC_AUDIO_BLOCKS_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* Keep the same limits as CoreAudioUnit.prepare. A duplex aggregate may
 * expose 512 physical channels, of which at most 256 are routed. */
static inline void btrcAudioClear(void *data, size_t bytes) {
    if (data && bytes) { memset(data, 0, bytes); }
}

static inline int btrcAudioSelection(const int *channels, int count, int width) {
    if (!channels || count <= 0 || count > 256 || count > width || width > 512) { return -2; }
    int start = channels[0];
    int contiguous = 1;
    for (int c = 0; c < count; c++) {
        if (channels[c] < 0 || channels[c] >= width) { return -2; }
        if (channels[c] - start != c) { contiguous = 0; }
    }
    return contiguous ? start : -1;
}

/* Source and destination are distinct device buffers. Capacities count float
 * samples. Never read or write a fraction of a device frame. */
static inline int btrcAudioCopyFrames(const float *source, size_t sourceSamples, float *destination,
                                      size_t destinationSamples, int physical, const int *channels,
                                      int selected, int frames, int capture) {
    if (!source || !destination || frames <= 0 || frames > 65536 || (capture != 0 && capture != 1)) { return 0; }
    if (selected <= 0 || selected > 256 || selected > physical || physical > 512) { return 0; }
    size_t input = (size_t)(capture ? physical : selected);
    size_t output = (size_t)(capture ? selected : physical);
    size_t count = (size_t)frames;
    if (count > sourceSamples / input) { count = sourceSamples / input; }
    if (count > destinationSamples / output) { count = destinationSamples / output; }
    if (!count || count > SIZE_MAX / sizeof(float) / input || count > SIZE_MAX / sizeof(float) / output) { return 0; }
    int start = btrcAudioSelection(channels, selected, physical);
    if (start == -2) { return 0; }
    if (start == 0 && physical == selected) {
        memcpy(destination, source, count * input * sizeof(float));
    } else if (start >= 0) {
        if (capture) { source += start; } else { destination += start; }
        for (size_t i = 0; i < count; i++) {
            memcpy(destination + i * output, source + i * input, (size_t)selected * sizeof(float));
        }
    } else {
        for (size_t i = 0; i < count; i++) {
            const float *in = source + i * input;
            float *out = destination + i * output;
            if (capture) {
                for (int c = 0; c < selected; c++) { out[c] = in[channels[c]]; }
            } else {
                for (int c = 0; c < selected; c++) { out[channels[c]] = in[c]; }
            }
        }
    }
    return (int)count;
}

#endif
