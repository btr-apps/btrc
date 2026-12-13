#ifndef BTRC_DSP_PITCH_DETECTOR_H
#define BTRC_DSP_PITCH_DETECTOR_H

/* Monophonic pitch detection by YIN or MPM in O(n log n).
 *
 * Both methods start from correlations taken through a real FFT of the
 * zero-padded window. YIN's difference function is the window's energy plus
 * a sliding energy (running sums of squares) minus twice the cross-correlation
 * of its first part with the whole; MPM's normalized square difference is
 * twice the autocorrelation over the matching running sums. The chosen lag is
 * refined by parabolic interpolation. Detection touches only the detector and
 * the caller's samples: no allocation, lock or call that can block. One
 * detector serves one thread at a time. */

#include "DspSimd.h"

typedef struct BtrcPitchDetectorStorage *BtrcPitchDetector;

enum {
    BTRC_PITCH_MPM = 0,
    BTRC_PITCH_YIN = 1
};

/* The fields detection writes, in this order, as floats. */
enum {
    BTRC_PITCH_HZ = 0,
    BTRC_PITCH_MIDI_NOTE = 1,
    BTRC_PITCH_CENTS = 2,
    BTRC_PITCH_CLARITY = 3,
    BTRC_PITCH_LEVEL = 4,
    BTRC_PITCH_VOICED = 5,
    BTRC_PITCH_FIELD_COUNT = 6
};

/* The longest window a detector takes. */
#define BTRC_PITCH_MAX_WINDOW 1048576

/* The shortest lag (sampleRate / maximumHz, at least 2) and the longest
 * (sampleRate / minimumHz, rounded up) a detector searches. */
int btrcPitchMinimumLag(int sampleRate, float maximumHz);
int btrcPitchMaximumLag(int sampleRate, float minimumHz);
/* The shortest window that can hold two of the longest periods. */
int btrcPitchMinimumWindow(int sampleRate, float minimumHz);

/* Opens a detector, or returns NULL for an argument out of range or no
 * memory. window must be at least btrcPitchMinimumWindow; minimumHz below
 * maximumHz, both positive and below half the sample rate. */
BtrcPitchDetector btrcPitchDetectorOpen(int sampleRate, int window, float minimumHz, float maximumHz, int method, float yinThreshold,
                                        float mpmCutoff, float minimumClarity, float minimumLevel, int isa);
void btrcPitchDetectorClose(BtrcPitchDetector detector);
int btrcPitchDetectorWindow(BtrcPitchDetector detector);
int btrcPitchDetectorIsa(BtrcPitchDetector detector);

/* Analyzes the first min(count, window) samples and writes
 * BTRC_PITCH_FIELD_COUNT floats to fields. Returns 1 when the estimate is
 * voiced, else 0. */
int btrcPitchDetect(BtrcPitchDetector detector, const float *samples, int count, float *fields);

#endif
