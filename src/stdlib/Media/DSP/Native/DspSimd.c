/* The DSP kernels' inner loops: a scalar table and one table per SIMD
 * instruction set this build can target. See DspSimd.h. */

#include "DspSimd.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if defined(__x86_64__) || defined(_M_X64)
#define BTRC_DSP_X86 1
#include <emmintrin.h>
#include <immintrin.h>
#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
#define BTRC_DSP_AVX2_TARGET
#else
#include <cpuid.h>
#define BTRC_DSP_AVX2_TARGET __attribute__((target("avx2,fma")))
#endif
#elif defined(__aarch64__) || defined(_M_ARM64)
#define BTRC_DSP_NEON 1
#include <arm_neon.h>
#elif defined(__wasm__)
#define BTRC_DSP_WASM 1
#include <wasm_simd128.h>
/* The module needs WebAssembly SIMD, which every current browser runs; a
 * module validates as a whole, so the choice is made when it is built. */
#define BTRC_DSP_WASM_TARGET __attribute__((target("simd128")))
#endif

/* Scalar: portable C11, the reference every other table agrees with. */

static void scalarStage(float *re, float *im, const float *wr, const float *wi, int half, int size) {
    for (int group = 0; group < size; group += 2 * half) {
        float *ar = re + group;
        float *ai = im + group;
        float *br = ar + half;
        float *bi = ai + half;
        for (int k = 0; k < half; k++) {
            float tr = br[k] * wr[k] - bi[k] * wi[k];
            float ti = br[k] * wi[k] + bi[k] * wr[k];
            br[k] = ar[k] - tr;
            bi[k] = ai[k] - ti;
            ar[k] = ar[k] + tr;
            ai[k] = ai[k] + ti;
        }
    }
}

static void scalarMultiply(const float *a, const float *b, float *out, int count) {
    for (int i = 0; i < count; i++) { out[i] = a[i] * b[i]; }
}

static void scalarMultiplyAdd(const float *a, const float *b, const float *c, float *out, int count) {
    for (int i = 0; i < count; i++) { out[i] = a[i] * b[i] + c[i]; }
}

static void scalarConjugateMultiply(const float *a, const float *b, float *out, int bins) {
    for (int k = 0; k < bins; k++) {
        float ar = a[2 * k];
        float ai = a[2 * k + 1];
        float br = b[2 * k];
        float bi = b[2 * k + 1];
        out[2 * k] = ar * br + ai * bi;
        out[2 * k + 1] = ar * bi - ai * br;
    }
}

static float scalarDot(const float *a, const float *b, int count) {
    float sum = 0.0f;
    for (int i = 0; i < count; i++) { sum += a[i] * b[i]; }
    return sum;
}

static const BtrcDspKernels scalarKernels = {
    BTRC_DSP_ISA_SCALAR, scalarStage, scalarMultiply, scalarMultiplyAdd, scalarConjugateMultiply, scalarDot
};

#if defined(BTRC_DSP_X86)

/* SSE2: part of every x86-64 processor. */

static void sse2Stage(float *re, float *im, const float *wr, const float *wi, int half, int size) {
    for (int group = 0; group < size; group += 2 * half) {
        float *ar = re + group;
        float *ai = im + group;
        float *br = ar + half;
        float *bi = ai + half;
        for (int k = 0; k < half; k += 4) {
            __m128 xr = _mm_loadu_ps(br + k);
            __m128 xi = _mm_loadu_ps(bi + k);
            __m128 cr = _mm_loadu_ps(wr + k);
            __m128 ci = _mm_loadu_ps(wi + k);
            __m128 tr = _mm_sub_ps(_mm_mul_ps(xr, cr), _mm_mul_ps(xi, ci));
            __m128 ti = _mm_add_ps(_mm_mul_ps(xr, ci), _mm_mul_ps(xi, cr));
            __m128 yr = _mm_loadu_ps(ar + k);
            __m128 yi = _mm_loadu_ps(ai + k);
            _mm_storeu_ps(br + k, _mm_sub_ps(yr, tr));
            _mm_storeu_ps(bi + k, _mm_sub_ps(yi, ti));
            _mm_storeu_ps(ar + k, _mm_add_ps(yr, tr));
            _mm_storeu_ps(ai + k, _mm_add_ps(yi, ti));
        }
    }
}

static void sse2Multiply(const float *a, const float *b, float *out, int count) {
    int i = 0;
    for (; i + 4 <= count; i += 4) { _mm_storeu_ps(out + i, _mm_mul_ps(_mm_loadu_ps(a + i), _mm_loadu_ps(b + i))); }
    for (; i < count; i++) { out[i] = a[i] * b[i]; }
}

static void sse2MultiplyAdd(const float *a, const float *b, const float *c, float *out, int count) {
    int i = 0;
    for (; i + 4 <= count; i += 4) {
        _mm_storeu_ps(out + i, _mm_add_ps(_mm_mul_ps(_mm_loadu_ps(a + i), _mm_loadu_ps(b + i)), _mm_loadu_ps(c + i)));
    }
    for (; i < count; i++) { out[i] = a[i] * b[i] + c[i]; }
}

static void sse2ConjugateMultiply(const float *a, const float *b, float *out, int bins) {
    int k = 0;
    for (; k + 4 <= bins; k += 4) {
        __m128 a0 = _mm_loadu_ps(a + 2 * k);
        __m128 a1 = _mm_loadu_ps(a + 2 * k + 4);
        __m128 b0 = _mm_loadu_ps(b + 2 * k);
        __m128 b1 = _mm_loadu_ps(b + 2 * k + 4);
        __m128 ar = _mm_shuffle_ps(a0, a1, _MM_SHUFFLE(2, 0, 2, 0));
        __m128 ai = _mm_shuffle_ps(a0, a1, _MM_SHUFFLE(3, 1, 3, 1));
        __m128 br = _mm_shuffle_ps(b0, b1, _MM_SHUFFLE(2, 0, 2, 0));
        __m128 bi = _mm_shuffle_ps(b0, b1, _MM_SHUFFLE(3, 1, 3, 1));
        __m128 rr = _mm_add_ps(_mm_mul_ps(ar, br), _mm_mul_ps(ai, bi));
        __m128 ri = _mm_sub_ps(_mm_mul_ps(ar, bi), _mm_mul_ps(ai, br));
        _mm_storeu_ps(out + 2 * k, _mm_unpacklo_ps(rr, ri));
        _mm_storeu_ps(out + 2 * k + 4, _mm_unpackhi_ps(rr, ri));
    }
    scalarConjugateMultiply(a + 2 * k, b + 2 * k, out + 2 * k, bins - k);
}

static float sse2Sum(__m128 v) {
    __m128 high = _mm_movehl_ps(v, v);
    __m128 pair = _mm_add_ps(v, high);
    __m128 last = _mm_shuffle_ps(pair, pair, _MM_SHUFFLE(1, 1, 1, 1));
    return _mm_cvtss_f32(_mm_add_ss(pair, last));
}

static float sse2Dot(const float *a, const float *b, int count) {
    __m128 sum0 = _mm_setzero_ps();
    __m128 sum1 = _mm_setzero_ps();
    int i = 0;
    for (; i + 8 <= count; i += 8) {
        sum0 = _mm_add_ps(sum0, _mm_mul_ps(_mm_loadu_ps(a + i), _mm_loadu_ps(b + i)));
        sum1 = _mm_add_ps(sum1, _mm_mul_ps(_mm_loadu_ps(a + i + 4), _mm_loadu_ps(b + i + 4)));
    }
    float sum = sse2Sum(_mm_add_ps(sum0, sum1));
    for (; i < count; i++) { sum += a[i] * b[i]; }
    return sum;
}

static const BtrcDspKernels sse2Kernels = {
    BTRC_DSP_ISA_SSE2, sse2Stage, sse2Multiply, sse2MultiplyAdd, sse2ConjugateMultiply, sse2Dot
};

/* AVX2 with FMA: chosen at run time when the processor and the system's
 * saved register state allow it. */

BTRC_DSP_AVX2_TARGET static void avx2Stage(float *re, float *im, const float *wr, const float *wi, int half, int size) {
    if (half < 8) {
        sse2Stage(re, im, wr, wi, half, size);
        return;
    }
    for (int group = 0; group < size; group += 2 * half) {
        float *ar = re + group;
        float *ai = im + group;
        float *br = ar + half;
        float *bi = ai + half;
        for (int k = 0; k < half; k += 8) {
            __m256 xr = _mm256_loadu_ps(br + k);
            __m256 xi = _mm256_loadu_ps(bi + k);
            __m256 cr = _mm256_loadu_ps(wr + k);
            __m256 ci = _mm256_loadu_ps(wi + k);
            __m256 tr = _mm256_fmsub_ps(xr, cr, _mm256_mul_ps(xi, ci));
            __m256 ti = _mm256_fmadd_ps(xr, ci, _mm256_mul_ps(xi, cr));
            __m256 yr = _mm256_loadu_ps(ar + k);
            __m256 yi = _mm256_loadu_ps(ai + k);
            _mm256_storeu_ps(br + k, _mm256_sub_ps(yr, tr));
            _mm256_storeu_ps(bi + k, _mm256_sub_ps(yi, ti));
            _mm256_storeu_ps(ar + k, _mm256_add_ps(yr, tr));
            _mm256_storeu_ps(ai + k, _mm256_add_ps(yi, ti));
        }
    }
}

BTRC_DSP_AVX2_TARGET static void avx2Multiply(const float *a, const float *b, float *out, int count) {
    int i = 0;
    for (; i + 8 <= count; i += 8) { _mm256_storeu_ps(out + i, _mm256_mul_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i))); }
    for (; i < count; i++) { out[i] = a[i] * b[i]; }
}

BTRC_DSP_AVX2_TARGET static void avx2MultiplyAdd(const float *a, const float *b, const float *c, float *out, int count) {
    int i = 0;
    for (; i + 8 <= count; i += 8) {
        _mm256_storeu_ps(out + i, _mm256_fmadd_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i), _mm256_loadu_ps(c + i)));
    }
    for (; i < count; i++) { out[i] = a[i] * b[i] + c[i]; }
}

BTRC_DSP_AVX2_TARGET static void avx2ConjugateMultiply(const float *a, const float *b, float *out, int bins) {
    int k = 0;
    for (; k + 8 <= bins; k += 8) {
        __m256 a0 = _mm256_loadu_ps(a + 2 * k);
        __m256 a1 = _mm256_loadu_ps(a + 2 * k + 8);
        __m256 b0 = _mm256_loadu_ps(b + 2 * k);
        __m256 b1 = _mm256_loadu_ps(b + 2 * k + 8);
        /* Within each 128-bit lane: bins 0 1 4 5 | 2 3 6 7. The unpacks
         * below restore the order. */
        __m256 ar = _mm256_shuffle_ps(a0, a1, _MM_SHUFFLE(2, 0, 2, 0));
        __m256 ai = _mm256_shuffle_ps(a0, a1, _MM_SHUFFLE(3, 1, 3, 1));
        __m256 br = _mm256_shuffle_ps(b0, b1, _MM_SHUFFLE(2, 0, 2, 0));
        __m256 bi = _mm256_shuffle_ps(b0, b1, _MM_SHUFFLE(3, 1, 3, 1));
        __m256 rr = _mm256_fmadd_ps(ar, br, _mm256_mul_ps(ai, bi));
        __m256 ri = _mm256_fmsub_ps(ar, bi, _mm256_mul_ps(ai, br));
        _mm256_storeu_ps(out + 2 * k, _mm256_unpacklo_ps(rr, ri));
        _mm256_storeu_ps(out + 2 * k + 8, _mm256_unpackhi_ps(rr, ri));
    }
    sse2ConjugateMultiply(a + 2 * k, b + 2 * k, out + 2 * k, bins - k);
}

BTRC_DSP_AVX2_TARGET static float avx2Dot(const float *a, const float *b, int count) {
    __m256 sum0 = _mm256_setzero_ps();
    __m256 sum1 = _mm256_setzero_ps();
    int i = 0;
    for (; i + 16 <= count; i += 16) {
        sum0 = _mm256_fmadd_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i), sum0);
        sum1 = _mm256_fmadd_ps(_mm256_loadu_ps(a + i + 8), _mm256_loadu_ps(b + i + 8), sum1);
    }
    __m256 sum = _mm256_add_ps(sum0, sum1);
    float total = sse2Sum(_mm_add_ps(_mm256_castps256_ps128(sum), _mm256_extractf128_ps(sum, 1)));
    for (; i < count; i++) { total += a[i] * b[i]; }
    return total;
}

static const BtrcDspKernels avx2Kernels = {
    BTRC_DSP_ISA_AVX2, avx2Stage, avx2Multiply, avx2MultiplyAdd, avx2ConjugateMultiply, avx2Dot
};

static int x86HasAvx2(void) {
#if defined(_MSC_VER) && !defined(__clang__)
    int registers[4];
    __cpuid(registers, 1);
    unsigned int c = (unsigned int)registers[2];
    if (((c >> 27) & 1u) == 0u || ((c >> 28) & 1u) == 0u || ((c >> 12) & 1u) == 0u) { return 0; }
    if ((_xgetbv(0) & 6u) != 6u) { return 0; }
    __cpuid(registers, 0);
    if (registers[0] < 7) { return 0; }
    __cpuidex(registers, 7, 0);
    return (((unsigned int)registers[1] >> 5) & 1u) != 0u;
#else
    unsigned int a = 0u;
    unsigned int b = 0u;
    unsigned int c = 0u;
    unsigned int d = 0u;
    if (__get_cpuid(1u, &a, &b, &c, &d) == 0) { return 0; }
    /* OSXSAVE, AVX and FMA. */
    if (((c >> 27) & 1u) == 0u || ((c >> 28) & 1u) == 0u || ((c >> 12) & 1u) == 0u) { return 0; }
    unsigned int low = 0u;
    unsigned int high = 0u;
    __asm__ __volatile__("xgetbv" : "=a"(low), "=d"(high) : "c"(0u));
    (void)high;
    /* The system saves the SSE and AVX registers. */
    if ((low & 6u) != 6u) { return 0; }
    if (__get_cpuid_max(0u, NULL) < 7u) { return 0; }
    __cpuid_count(7u, 0u, a, b, c, d);
    return ((b >> 5) & 1u) != 0u;
#endif
}

#endif

#if defined(BTRC_DSP_NEON)

/* NEON: part of every ARM64 processor. */

static void neonStage(float *re, float *im, const float *wr, const float *wi, int half, int size) {
    for (int group = 0; group < size; group += 2 * half) {
        float *ar = re + group;
        float *ai = im + group;
        float *br = ar + half;
        float *bi = ai + half;
        for (int k = 0; k < half; k += 4) {
            float32x4_t xr = vld1q_f32(br + k);
            float32x4_t xi = vld1q_f32(bi + k);
            float32x4_t cr = vld1q_f32(wr + k);
            float32x4_t ci = vld1q_f32(wi + k);
            float32x4_t tr = vfmsq_f32(vmulq_f32(xr, cr), xi, ci);
            float32x4_t ti = vfmaq_f32(vmulq_f32(xr, ci), xi, cr);
            float32x4_t yr = vld1q_f32(ar + k);
            float32x4_t yi = vld1q_f32(ai + k);
            vst1q_f32(br + k, vsubq_f32(yr, tr));
            vst1q_f32(bi + k, vsubq_f32(yi, ti));
            vst1q_f32(ar + k, vaddq_f32(yr, tr));
            vst1q_f32(ai + k, vaddq_f32(yi, ti));
        }
    }
}

static void neonMultiply(const float *a, const float *b, float *out, int count) {
    int i = 0;
    for (; i + 4 <= count; i += 4) { vst1q_f32(out + i, vmulq_f32(vld1q_f32(a + i), vld1q_f32(b + i))); }
    for (; i < count; i++) { out[i] = a[i] * b[i]; }
}

static void neonMultiplyAdd(const float *a, const float *b, const float *c, float *out, int count) {
    int i = 0;
    for (; i + 4 <= count; i += 4) { vst1q_f32(out + i, vfmaq_f32(vld1q_f32(c + i), vld1q_f32(a + i), vld1q_f32(b + i))); }
    for (; i < count; i++) { out[i] = a[i] * b[i] + c[i]; }
}

static void neonConjugateMultiply(const float *a, const float *b, float *out, int bins) {
    int k = 0;
    for (; k + 4 <= bins; k += 4) {
        float32x4x2_t x = vld2q_f32(a + 2 * k);
        float32x4x2_t y = vld2q_f32(b + 2 * k);
        float32x4x2_t r;
        r.val[0] = vfmaq_f32(vmulq_f32(x.val[0], y.val[0]), x.val[1], y.val[1]);
        r.val[1] = vfmsq_f32(vmulq_f32(x.val[0], y.val[1]), x.val[1], y.val[0]);
        vst2q_f32(out + 2 * k, r);
    }
    scalarConjugateMultiply(a + 2 * k, b + 2 * k, out + 2 * k, bins - k);
}

static float neonDot(const float *a, const float *b, int count) {
    float32x4_t sum0 = vdupq_n_f32(0.0f);
    float32x4_t sum1 = vdupq_n_f32(0.0f);
    int i = 0;
    for (; i + 8 <= count; i += 8) {
        sum0 = vfmaq_f32(sum0, vld1q_f32(a + i), vld1q_f32(b + i));
        sum1 = vfmaq_f32(sum1, vld1q_f32(a + i + 4), vld1q_f32(b + i + 4));
    }
    float sum = vaddvq_f32(vaddq_f32(sum0, sum1));
    for (; i < count; i++) { sum += a[i] * b[i]; }
    return sum;
}

static const BtrcDspKernels neonKernels = {
    BTRC_DSP_ISA_NEON, neonStage, neonMultiply, neonMultiplyAdd, neonConjugateMultiply, neonDot
};

#endif

#if defined(BTRC_DSP_WASM)

/* WebAssembly SIMD (128-bit). */

BTRC_DSP_WASM_TARGET static void wasmStage(float *re, float *im, const float *wr, const float *wi, int half, int size) {
    for (int group = 0; group < size; group += 2 * half) {
        float *ar = re + group;
        float *ai = im + group;
        float *br = ar + half;
        float *bi = ai + half;
        for (int k = 0; k < half; k += 4) {
            v128_t xr = wasm_v128_load(br + k);
            v128_t xi = wasm_v128_load(bi + k);
            v128_t cr = wasm_v128_load(wr + k);
            v128_t ci = wasm_v128_load(wi + k);
            v128_t tr = wasm_f32x4_sub(wasm_f32x4_mul(xr, cr), wasm_f32x4_mul(xi, ci));
            v128_t ti = wasm_f32x4_add(wasm_f32x4_mul(xr, ci), wasm_f32x4_mul(xi, cr));
            v128_t yr = wasm_v128_load(ar + k);
            v128_t yi = wasm_v128_load(ai + k);
            wasm_v128_store(br + k, wasm_f32x4_sub(yr, tr));
            wasm_v128_store(bi + k, wasm_f32x4_sub(yi, ti));
            wasm_v128_store(ar + k, wasm_f32x4_add(yr, tr));
            wasm_v128_store(ai + k, wasm_f32x4_add(yi, ti));
        }
    }
}

BTRC_DSP_WASM_TARGET static void wasmMultiply(const float *a, const float *b, float *out, int count) {
    int i = 0;
    for (; i + 4 <= count; i += 4) { wasm_v128_store(out + i, wasm_f32x4_mul(wasm_v128_load(a + i), wasm_v128_load(b + i))); }
    for (; i < count; i++) { out[i] = a[i] * b[i]; }
}

BTRC_DSP_WASM_TARGET static void wasmMultiplyAdd(const float *a, const float *b, const float *c, float *out, int count) {
    int i = 0;
    for (; i + 4 <= count; i += 4) {
        wasm_v128_store(out + i, wasm_f32x4_add(wasm_f32x4_mul(wasm_v128_load(a + i), wasm_v128_load(b + i)), wasm_v128_load(c + i)));
    }
    for (; i < count; i++) { out[i] = a[i] * b[i] + c[i]; }
}

BTRC_DSP_WASM_TARGET static void wasmConjugateMultiply(const float *a, const float *b, float *out, int bins) {
    int k = 0;
    for (; k + 4 <= bins; k += 4) {
        v128_t a0 = wasm_v128_load(a + 2 * k);
        v128_t a1 = wasm_v128_load(a + 2 * k + 4);
        v128_t b0 = wasm_v128_load(b + 2 * k);
        v128_t b1 = wasm_v128_load(b + 2 * k + 4);
        v128_t ar = wasm_i32x4_shuffle(a0, a1, 0, 2, 4, 6);
        v128_t ai = wasm_i32x4_shuffle(a0, a1, 1, 3, 5, 7);
        v128_t br = wasm_i32x4_shuffle(b0, b1, 0, 2, 4, 6);
        v128_t bi = wasm_i32x4_shuffle(b0, b1, 1, 3, 5, 7);
        v128_t rr = wasm_f32x4_add(wasm_f32x4_mul(ar, br), wasm_f32x4_mul(ai, bi));
        v128_t ri = wasm_f32x4_sub(wasm_f32x4_mul(ar, bi), wasm_f32x4_mul(ai, br));
        wasm_v128_store(out + 2 * k, wasm_i32x4_shuffle(rr, ri, 0, 4, 1, 5));
        wasm_v128_store(out + 2 * k + 4, wasm_i32x4_shuffle(rr, ri, 2, 6, 3, 7));
    }
    scalarConjugateMultiply(a + 2 * k, b + 2 * k, out + 2 * k, bins - k);
}

BTRC_DSP_WASM_TARGET static float wasmDot(const float *a, const float *b, int count) {
    v128_t sum = wasm_f32x4_splat(0.0f);
    int i = 0;
    for (; i + 4 <= count; i += 4) { sum = wasm_f32x4_add(sum, wasm_f32x4_mul(wasm_v128_load(a + i), wasm_v128_load(b + i))); }
    float total = wasm_f32x4_extract_lane(sum, 0) + wasm_f32x4_extract_lane(sum, 1) + wasm_f32x4_extract_lane(sum, 2) + wasm_f32x4_extract_lane(sum, 3);
    for (; i < count; i++) { total += a[i] * b[i]; }
    return total;
}

static const BtrcDspKernels wasmKernels = {
    BTRC_DSP_ISA_WASM_SIMD, wasmStage, wasmMultiply, wasmMultiplyAdd, wasmConjugateMultiply, wasmDot
};

#endif

int btrcDspIsaAvailable(int isa) {
    switch (isa) {
    case BTRC_DSP_ISA_SCALAR:
        return 1;
#if defined(BTRC_DSP_X86)
    case BTRC_DSP_ISA_SSE2:
        return 1;
    case BTRC_DSP_ISA_AVX2:
        return x86HasAvx2();
#endif
#if defined(BTRC_DSP_NEON)
    case BTRC_DSP_ISA_NEON:
        return 1;
#endif
#if defined(BTRC_DSP_WASM)
    case BTRC_DSP_ISA_WASM_SIMD:
        return 1;
#endif
    default:
        return 0;
    }
}

int btrcDspBestIsa(void) {
#if defined(BTRC_DSP_X86)
    return x86HasAvx2() ? BTRC_DSP_ISA_AVX2 : BTRC_DSP_ISA_SSE2;
#elif defined(BTRC_DSP_NEON)
    return BTRC_DSP_ISA_NEON;
#elif defined(BTRC_DSP_WASM)
    return BTRC_DSP_ISA_WASM_SIMD;
#else
    return BTRC_DSP_ISA_SCALAR;
#endif
}

const BtrcDspKernels *btrcDspKernels(int isa) {
    if (isa == BTRC_DSP_ISA_BEST) { isa = btrcDspBestIsa(); }
    if (!btrcDspIsaAvailable(isa)) { return NULL; }
    switch (isa) {
#if defined(BTRC_DSP_X86)
    case BTRC_DSP_ISA_SSE2:
        return &sse2Kernels;
    case BTRC_DSP_ISA_AVX2:
        return &avx2Kernels;
#endif
#if defined(BTRC_DSP_NEON)
    case BTRC_DSP_ISA_NEON:
        return &neonKernels;
#endif
#if defined(BTRC_DSP_WASM)
    case BTRC_DSP_ISA_WASM_SIMD:
        return &wasmKernels;
#endif
    default:
        return &scalarKernels;
    }
}

void *btrcDspAllocate(unsigned long long count) {
    const size_t alignment = 64u;
    if (count == 0ull || count > (unsigned long long)(SIZE_MAX - alignment - sizeof(void *))) { return NULL; }
    unsigned char *raw = (unsigned char *)malloc((size_t)count + alignment + sizeof(void *));
    if (raw == NULL) { return NULL; }
    uintptr_t start = (uintptr_t)(raw + sizeof(void *));
    uintptr_t aligned = (start + (uintptr_t)(alignment - 1u)) & ~(uintptr_t)(alignment - 1u);
    unsigned char *block = (unsigned char *)aligned;
    memcpy(block - sizeof(void *), &raw, sizeof(void *));
    memset(block, 0, (size_t)count);
    return block;
}

void btrcDspFree(void *block) {
    if (block == NULL) { return; }
    unsigned char *raw = NULL;
    memcpy(&raw, (unsigned char *)block - sizeof(void *), sizeof(void *));
    free(raw);
}

int btrcDspNextPowerOfTwo(int value) {
    if (value < 1 || value > (1 << 24)) { return 0; }
    int power = 1;
    while (power < value) { power <<= 1; }
    return power;
}
