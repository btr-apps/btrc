#ifndef BTRC_DSP_SIMD_H
#define BTRC_DSP_SIMD_H

/* The inner loops of the DSP kernels, one table per instruction set.
 *
 * RealFft.c, PitchDetector.c and TimeStretcher.c call these through the table
 * their object chose when it was opened, so a hot path makes no feature test.
 * Every entry is a plain loop over caller memory: no allocation, lock or call
 * that can block. The scalar table is portable C11 and is the reference the
 * others agree with to within float rounding. */

enum {
    BTRC_DSP_ISA_BEST = -1,
    BTRC_DSP_ISA_SCALAR = 0,
    BTRC_DSP_ISA_SSE2 = 1,
    BTRC_DSP_ISA_AVX2 = 2,
    BTRC_DSP_ISA_NEON = 3,
    BTRC_DSP_ISA_WASM_SIMD = 4,
    BTRC_DSP_ISA_COUNT = 5
};

typedef struct BtrcDspKernels {
    int isa;
    /* One radix-2 decimation-in-time stage over split complex data: groups of
     * 2 * half points, twiddles wr[k] + i wi[k] for k < half. half is a power
     * of two of at least 4 and size a multiple of 2 * half. */
    void (*stage)(float *re, float *im, const float *wr, const float *wi, int half, int size);
    /* out[i] = a[i] * b[i]. out may alias a or b. */
    void (*multiply)(const float *a, const float *b, float *out, int count);
    /* out[i] = a[i] * b[i] + c[i]. out may alias c. */
    void (*multiplyAdd)(const float *a, const float *b, const float *c, float *out, int count);
    /* Interleaved complex bins: out[k] = conj(a[k]) * b[k]. out may alias a
     * or b, and a may be b, which gives |a[k]|^2 with a zero imaginary part. */
    void (*conjugateMultiply)(const float *a, const float *b, float *out, int bins);
    /* The sum of a[i] * b[i]. */
    float (*dot)(const float *a, const float *b, int count);
} BtrcDspKernels;

/* Whether this build and this processor can run an instruction set's table.
 * The scalar table always can. */
int btrcDspIsaAvailable(int isa);

/* The fastest table this processor runs: NEON on ARM64, AVX2 or SSE2 on
 * x86-64 as the processor and system allow, WebAssembly SIMD on the web, and
 * scalar elsewhere. */
int btrcDspBestIsa(void);

/* The table for an instruction set, BTRC_DSP_ISA_BEST for the fastest, or
 * NULL when it is not available here. */
const BtrcDspKernels *btrcDspKernels(int isa);

/* Allocates count bytes aligned to 64 and zeroed, or returns NULL. Free it
 * with btrcDspFree. */
void *btrcDspAllocate(unsigned long long count);
void btrcDspFree(void *block);

/* The smallest power of two at least value, for value from 1 to 1 << 24, or 0. */
int btrcDspNextPowerOfTwo(int value);

#endif
