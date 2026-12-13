#ifndef BTRC_DSP_TIME_STRETCHER_H
#define BTRC_DSP_TIME_STRETCHER_H

/* Pitch-preserving time-stretch of a stream by WSOLA.
 *
 * Grains of a 42 ms Hann window (rounded down to a multiple of 8 and kept
 * from 64 to 2048 frames) overlap by half. Each grain starts within a quarter
 * window of where the speed puts it, at the offset whose samples best match
 * the natural continuation of the grain before. That search is a
 * cross-correlation through a real FFT, split into four steps spread over the
 * callbacks that play the hop before the grain, so no single callback does it
 * all unless its block is as long as the hop.
 *
 * Input and output are interleaved frames. process takes input into a buffer
 * sized when the stretcher is opened and writes output from it; it touches
 * only the stretcher and the caller's arrays: no allocation, lock or call that
 * can block. One stretcher serves one thread at a time. */

#include "DspSimd.h"

typedef struct BtrcTimeStretcherStorage *BtrcTimeStretcher;

/* The slowest and fastest speeds a stretcher plays at; others are clamped. */
#define BTRC_TIME_STRETCH_MIN_SPEED 0.05
#define BTRC_TIME_STRETCH_MAX_SPEED 8
/* The most channels and the longest block a stretcher takes. */
#define BTRC_TIME_STRETCH_MAX_CHANNELS 64
#define BTRC_TIME_STRETCH_MAX_BLOCK 65536

/* The grain length the stretcher uses at a sample rate, or 0 for a rate out
 * of range (1 to 1,000,000). */
int btrcTimeStretchWindow(int sampleRate);

/* Opens a stretcher for blocks of up to maximumBlock output frames at speeds
 * up to maximumSpeed, or returns NULL for an argument out of range or no
 * memory. */
BtrcTimeStretcher btrcTimeStretcherOpen(int sampleRate, int channels, int maximumBlock, double maximumSpeed, int isa);
void btrcTimeStretcherClose(BtrcTimeStretcher stretcher);

/* How many more input frames process needs to write outputFrames frames at
 * speed, at most what the buffer has room for. */
int btrcTimeStretcherInputNeeded(BtrcTimeStretcher stretcher, int outputFrames, double speed);
/* Takes inputFrames frames (frames the buffer has no room for are dropped and
 * counted), then writes up to outputFrames frames at speed and returns how
 * many it wrote: all of them when the input asked for was given. */
int btrcTimeStretcherProcess(BtrcTimeStretcher stretcher, const float *input, int inputFrames, float *output, int outputFrames, double speed);
/* Forgets all input and output, for a seek or a new stream. */
void btrcTimeStretcherReset(BtrcTimeStretcher stretcher);
/* The input frame, counted from the last reset, that the next output frame
 * plays. */
double btrcTimeStretcherPosition(BtrcTimeStretcher stretcher);

int btrcTimeStretcherChannels(BtrcTimeStretcher stretcher);
int btrcTimeStretcherWindowFrames(BtrcTimeStretcher stretcher);
int btrcTimeStretcherHopFrames(BtrcTimeStretcher stretcher);
int btrcTimeStretcherSearchFrames(BtrcTimeStretcher stretcher);
int btrcTimeStretcherCapacityFrames(BtrcTimeStretcher stretcher);
int btrcTimeStretcherIsa(BtrcTimeStretcher stretcher);
/* Grains placed since the stretcher was opened. */
long long btrcTimeStretcherGrains(BtrcTimeStretcher stretcher);
/* Search steps that ran when the next grain was due rather than spread over
 * the hop before it, since the stretcher was opened. */
long long btrcTimeStretcherLateSteps(BtrcTimeStretcher stretcher);
/* The most search steps one process call ran. */
int btrcTimeStretcherMostStepsPerCall(BtrcTimeStretcher stretcher);
/* Input frames dropped for want of room since the stretcher was opened. */
long long btrcTimeStretcherDroppedFrames(BtrcTimeStretcher stretcher);

#endif
