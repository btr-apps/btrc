/* Convert a little-endian PCM region in bounded pieces on a decode worker.
 * The frame stride can exceed the scratch buffer for very wide recordings.
 * In that case read just the selected channels. */
#include "StreamingCache.h"
#include "StreamFile.h"
#include <limits.h>
#include <math.h>
#include <string.h>

static float pcmSample(const unsigned char *p, int format) {
    if (format == 8) { return (float)((int)p[0] - 128) / 128.0f; }
    uint32_t value = (uint32_t)p[0] | ((uint32_t)p[1] << 8);
    if (format == 16) { return (float)((int)(value ^ 0x8000u) - 32768) / 32768.0f; }
    value |= (uint32_t)p[2] << 16;
    if (format == 24) { return (float)((int)(value ^ 0x800000u) - 8388608) / 8388608.0f; }
    value |= (uint32_t)p[3] << 24;
    if (format == 32) { return (float)((long long)(value ^ 0x80000000u) - 2147483648LL) / 2147483648.0f; }
    float sample;
    if (format == 33) {
        memcpy(&sample, &value, sizeof sample);
    } else {
        uint64_t bits = value;
        for (int i = 4; i < 8; i++) { bits |= (uint64_t)p[i] << (i * 8); }
        double wide;
        memcpy(&wide, &bits, sizeof wide);
        sample = (float)wide;
    }
    return isfinite(sample) ? sample : 0.0f;
}

int btrcStreamReadPcm(const char *path, long long offset, int format, int channels, int a, int b,
                      long long frame, int frames, float *left, float *right) {
    if (!path || !left || !right || frame < 0 || frames <= 0 || offset < 0 ||
        a < 0 || b < 0 || a >= channels || b >= channels) { return -1; }
    if (format != 8 && format != 16 && format != 24 && format != 32 && format != 33 && format != 64) { return -1; }
    int width = format / 8;
    long long stride = (long long)channels * width;
    if (frame > (LLONG_MAX - offset) / stride - frames) { return -1; }
    intptr_t file = btrcStreamFileOpen(path);
    if (file == -1) { return -1; }
    unsigned char scratch[32768];
    int batch = (int)(sizeof scratch / (uint64_t)stride);
    int done = 0;
    while (done < frames) {
        long long at = offset + (frame + done) * stride;
        if (!batch) {
            if (!btrcStreamFileRead(file, at + (long long)a * width, scratch, width) ||
                !btrcStreamFileRead(file, at + (long long)b * width, scratch + width, width)) { break; }
            left[done] = pcmSample(scratch, format);
            right[done] = pcmSample(scratch + width, format);
            done++;
            continue;
        }
        int count = frames - done > batch ? batch : frames - done;
        if (!btrcStreamFileRead(file, at, scratch, count * (int)stride)) { break; }
        for (int i = 0; i < count; i++) {
            const unsigned char *p = scratch + i * (int)stride;
            left[done] = pcmSample(p + a * width, format);
            right[done] = pcmSample(p + b * width, format);
            done++;
        }
    }
    btrcStreamFileClose(file);
    return done == frames ? done : -1;
}
