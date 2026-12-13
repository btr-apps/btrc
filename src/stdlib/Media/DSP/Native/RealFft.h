#ifndef BTRC_DSP_REAL_FFT_H
#define BTRC_DSP_REAL_FFT_H

/* A power-of-two real FFT whose tables and work space are built when it is
 * opened.
 *
 * A transform of n reals packs them into n/2 complex points, runs an
 * iterative radix-2 FFT over split real and imaginary arrays, and untangles
 * the n/2 + 1 bins of the real spectrum. Forward is unscaled; inverse scales
 * by 1/n, so inverse(forward(x)) is x. Forward, inverse and the power
 * spectrum touch only the object and the caller's arrays: no allocation,
 * lock or call that can block. One object serves one thread at a time. */

#include "DspSimd.h"

typedef struct BtrcRealFftStorage *BtrcRealFft;

/* The largest size an FFT takes. */
#define BTRC_REAL_FFT_MAX_SIZE 16777216

/* Opens an FFT of size reals, a power of two from 2 to
 * BTRC_REAL_FFT_MAX_SIZE, with the inner loops of an instruction set
 * (BTRC_DSP_ISA_BEST for the fastest here). NULL for a size out of range,
 * an instruction set this processor lacks, or no memory. */
BtrcRealFft btrcRealFftOpen(int size, int isa);
void btrcRealFftClose(BtrcRealFft fft);
int btrcRealFftSize(BtrcRealFft fft);
int btrcRealFftIsa(BtrcRealFft fft);

/* size reals -> size/2 + 1 complex bins, interleaved real and imaginary.
 * input and spectrum may be the same memory. */
void btrcRealFftForward(BtrcRealFft fft, const float *input, float *spectrum);
/* size/2 + 1 interleaved bins -> size reals, scaled by 1/size. The imaginary
 * parts of the first and last bins are ignored. */
void btrcRealFftInverse(BtrcRealFft fft, const float *spectrum, float *output);
/* size reals -> size/2 + 1 squared magnitudes. */
void btrcRealFftPowerSpectrum(BtrcRealFft fft, const float *input, float *power);

#endif
