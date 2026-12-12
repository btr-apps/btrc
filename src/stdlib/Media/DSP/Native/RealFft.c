/* The real FFT. See RealFft.h. */

#include "RealFft.h"

#include <math.h>
#include <stddef.h>

#define BTRC_DSP_PI 3.14159265358979323846

struct BtrcRealFftStorage {
    int size;
    int half;
    const BtrcDspKernels *kernels;
    /* reverse[k]: the bit reversal of k over log2(half) bits. */
    int *reverse;
    /* The twiddles of the stage with h butterflies per group start at h - 1:
     * exp(-i pi k / h) for k < h. */
    float *twiddleRe;
    float *twiddleIm;
    /* exp(-2 pi i k / size) for k <= half / 2, to untangle the packed halves. */
    float *postRe;
    float *postIm;
    /* The complex work array, split. */
    float *re;
    float *im;
    void *block;
};

static size_t realFftAlign(size_t bytes) { return (bytes + 63u) & ~(size_t)63u; }

BtrcRealFft btrcRealFftOpen(int size, int isa) {
    if (size < 2 || size > BTRC_REAL_FFT_MAX_SIZE || (size & (size - 1)) != 0) { return NULL; }
    const BtrcDspKernels *kernels = btrcDspKernels(isa);
    if (kernels == NULL) { return NULL; }
    int half = size / 2;
    int twiddles = half > 1 ? half - 1 : 1;
    int post = half / 2 + 1;
    size_t bytes = realFftAlign(sizeof(struct BtrcRealFftStorage));
    size_t reverseAt = bytes;
    bytes += realFftAlign((size_t)half * sizeof(int));
    size_t twiddleAt = bytes;
    bytes += 2u * realFftAlign((size_t)twiddles * sizeof(float));
    size_t postAt = bytes;
    bytes += 2u * realFftAlign((size_t)post * sizeof(float));
    size_t workAt = bytes;
    bytes += 2u * realFftAlign((size_t)half * sizeof(float));
    unsigned char *block = (unsigned char *)btrcDspAllocate((unsigned long long)bytes);
    if (block == NULL) { return NULL; }
    BtrcRealFft fft = (BtrcRealFft)block;
    fft->block = block;
    fft->size = size;
    fft->half = half;
    fft->kernels = kernels;
    fft->reverse = (int *)(block + reverseAt);
    fft->twiddleRe = (float *)(block + twiddleAt);
    fft->twiddleIm = (float *)(block + twiddleAt + realFftAlign((size_t)twiddles * sizeof(float)));
    fft->postRe = (float *)(block + postAt);
    fft->postIm = (float *)(block + postAt + realFftAlign((size_t)post * sizeof(float)));
    fft->re = (float *)(block + workAt);
    fft->im = (float *)(block + workAt + realFftAlign((size_t)half * sizeof(float)));
    int bits = 0;
    while ((1 << bits) < half) { bits++; }
    for (int k = 0; k < half; k++) {
        int reversed = 0;
        for (int bit = 0; bit < bits; bit++) { reversed |= ((k >> bit) & 1) << (bits - 1 - bit); }
        fft->reverse[k] = reversed;
    }
    for (int h = 1; h < half; h <<= 1) {
        for (int k = 0; k < h; k++) {
            double angle = BTRC_DSP_PI * (double)k / (double)h;
            fft->twiddleRe[h - 1 + k] = (float)cos(angle);
            fft->twiddleIm[h - 1 + k] = (float)-sin(angle);
        }
    }
    for (int k = 0; k < post; k++) {
        double angle = 2.0 * BTRC_DSP_PI * (double)k / (double)size;
        fft->postRe[k] = (float)cos(angle);
        fft->postIm[k] = (float)-sin(angle);
    }
    return fft;
}

void btrcRealFftClose(BtrcRealFft fft) {
    if (fft == NULL) { return; }
    btrcDspFree(fft->block);
}

int btrcRealFftSize(BtrcRealFft fft) { return fft == NULL ? 0 : fft->size; }

int btrcRealFftIsa(BtrcRealFft fft) { return fft == NULL ? BTRC_DSP_ISA_SCALAR : fft->kernels->isa; }

/* The complex FFT of the bit-reversed work array, in place. The first two
 * stages have the trivial twiddles 1 and -i and run as one radix-4 pass. */
static void realFftComplex(BtrcRealFft fft) {
    int half = fft->half;
    float *re = fft->re;
    float *im = fft->im;
    if (half == 2) {
        float r = re[1];
        float i = im[1];
        re[1] = re[0] - r;
        im[1] = im[0] - i;
        re[0] += r;
        im[0] += i;
        return;
    }
    if (half < 4) { return; }
    for (int g = 0; g < half; g += 4) {
        float r0 = re[g] + re[g + 1];
        float i0 = im[g] + im[g + 1];
        float r1 = re[g] - re[g + 1];
        float i1 = im[g] - im[g + 1];
        float r2 = re[g + 2] + re[g + 3];
        float i2 = im[g + 2] + im[g + 3];
        float r3 = re[g + 2] - re[g + 3];
        float i3 = im[g + 2] - im[g + 3];
        re[g] = r0 + r2;
        im[g] = i0 + i2;
        re[g + 2] = r0 - r2;
        im[g + 2] = i0 - i2;
        /* -i * (r3 + i i3) = i3 - i r3 */
        re[g + 1] = r1 + i3;
        im[g + 1] = i1 - r3;
        re[g + 3] = r1 - i3;
        im[g + 3] = i1 + r3;
    }
    for (int h = 4; h < half; h <<= 1) { fft->kernels->stage(re, im, fft->twiddleRe + h - 1, fft->twiddleIm + h - 1, h, half); }
}

/* Untangles bin k and bin half - k of the packed transform Z: with
 * E = (Z[k] + conj Z[half-k]) / 2 and O = (Z[k] - conj Z[half-k]) / 2i, the
 * real spectrum is X[k] = E + W^k O and X[half-k] = conj(E - W^k O). */
static void realFftUntangle(BtrcRealFft fft, int k, float *xr, float *xi, float *yr, float *yi) {
    int j = fft->half - k;
    float ar = fft->re[k];
    float ai = fft->im[k];
    float br = fft->re[j];
    float bi = -fft->im[j];
    float er = 0.5f * (ar + br);
    float ei = 0.5f * (ai + bi);
    float orr = 0.5f * (ai - bi);
    float oi = -0.5f * (ar - br);
    float wr = fft->postRe[k];
    float wi = fft->postIm[k];
    float tr = wr * orr - wi * oi;
    float ti = wr * oi + wi * orr;
    *xr = er + tr;
    *xi = ei + ti;
    *yr = er - tr;
    *yi = ti - ei;
}

static void realFftLoad(BtrcRealFft fft, const float *input) {
    int half = fft->half;
    const int *reverse = fft->reverse;
    for (int k = 0; k < half; k++) {
        int j = reverse[k];
        fft->re[k] = input[2 * j];
        fft->im[k] = input[2 * j + 1];
    }
}

void btrcRealFftForward(BtrcRealFft fft, const float *input, float *spectrum) {
    if (fft == NULL || input == NULL || spectrum == NULL) { return; }
    int half = fft->half;
    realFftLoad(fft, input);
    realFftComplex(fft);
    float r0 = fft->re[0];
    float i0 = fft->im[0];
    for (int k = 1; k <= half / 2; k++) {
        float xr;
        float xi;
        float yr;
        float yi;
        realFftUntangle(fft, k, &xr, &xi, &yr, &yi);
        spectrum[2 * k] = xr;
        spectrum[2 * k + 1] = xi;
        spectrum[2 * (half - k)] = yr;
        spectrum[2 * (half - k) + 1] = yi;
    }
    spectrum[0] = r0 + i0;
    spectrum[1] = 0.0f;
    spectrum[2 * half] = r0 - i0;
    spectrum[2 * half + 1] = 0.0f;
}

void btrcRealFftPowerSpectrum(BtrcRealFft fft, const float *input, float *power) {
    if (fft == NULL || input == NULL || power == NULL) { return; }
    int half = fft->half;
    realFftLoad(fft, input);
    realFftComplex(fft);
    float r0 = fft->re[0];
    float i0 = fft->im[0];
    for (int k = 1; k <= half / 2; k++) {
        float xr;
        float xi;
        float yr;
        float yi;
        realFftUntangle(fft, k, &xr, &xi, &yr, &yi);
        power[k] = xr * xr + xi * xi;
        power[half - k] = yr * yr + yi * yi;
    }
    power[0] = (r0 + i0) * (r0 + i0);
    power[half] = (r0 - i0) * (r0 - i0);
}

void btrcRealFftInverse(BtrcRealFft fft, const float *spectrum, float *output) {
    if (fft == NULL || spectrum == NULL || output == NULL) { return; }
    int half = fft->half;
    const int *reverse = fft->reverse;
    float *re = fft->re;
    float *im = fft->im;
    /* Rebuild Z[k] = E + i O from X[k] and X[half-k], conjugated and in
     * bit-reversed order, so the forward FFT computes the inverse. */
    float e0 = 0.5f * (spectrum[0] + spectrum[2 * half]);
    float o0 = 0.5f * (spectrum[0] - spectrum[2 * half]);
    re[0] = e0;
    im[0] = -o0;
    for (int k = 1; k <= half / 2; k++) {
        int j = half - k;
        float ar = spectrum[2 * k];
        float ai = spectrum[2 * k + 1];
        float br = spectrum[2 * j];
        float bi = -spectrum[2 * j + 1];
        float er = 0.5f * (ar + br);
        float ei = 0.5f * (ai + bi);
        float dr = ar - br;
        float di = ai - bi;
        float wr = fft->postRe[k];
        float wi = fft->postIm[k];
        float orr = 0.5f * (dr * wr + di * wi);
        float oi = 0.5f * (di * wr - dr * wi);
        re[reverse[k]] = er - oi;
        im[reverse[k]] = -(ei + orr);
        re[reverse[j]] = er + oi;
        im[reverse[j]] = -(orr - ei);
    }
    realFftComplex(fft);
    float scale = 1.0f / (float)half;
    for (int k = 0; k < half; k++) {
        output[2 * k] = re[k] * scale;
        output[2 * k + 1] = -im[k] * scale;
    }
}
