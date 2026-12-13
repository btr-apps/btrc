/* WSOLA time-stretch with an FFT lag search spread over a hop. See
 * TimeStretcher.h. */

#include "TimeStretcher.h"

#include "RealFft.h"

#include <math.h>
#include <stddef.h>
#include <string.h>

#define BTRC_DSP_PI 3.14159265358979323846

/* The search runs as four steps: the reference's transform, the search
 * region's transform and running energies, the inverse of their product, and
 * the scan for the best lag. */
enum { STRETCH_STEPS = 4 };

enum {
    STRETCH_MIX = 0,
    STRETCH_FIRST_CHANNEL = 1
};

struct BtrcTimeStretcherStorage {
    const BtrcDspKernels *kernels;
    int channels;
    int maximumBlock;
    double maximumSpeed;
    int window;
    int hop;
    int radius;
    int fftSize;
    int capacity;
    float *hann;
    /* Input frames [base, base + buffered), one run of capacity per channel. */
    float *input;
    long long base;
    int buffered;
    /* The hop being played and the windowed second half of the last grain,
     * hop frames per channel. */
    float *output;
    float *tail;
    float *grainScratch;
    int outIndex;
    int primed;
    double position;
    long long grain;
    /* The search for the next grain: centred on center, lags from
     * minimumLag to radius, at step `step` (STRETCH_STEPS when done). */
    int step;
    long long center;
    int minimumLag;
    int mode;
    int lag;
    BtrcRealFft fft;
    float *reference;
    float *search;
    float *spectrumReference;
    float *spectrumSearch;
    float *correlation;
    double *prefix;
    long long grains;
    long long lateSteps;
    long long dropped;
    int mostSteps;
    void *block;
};

int btrcTimeStretchWindow(int sampleRate) {
    if (sampleRate <= 0 || sampleRate > 1000000) { return 0; }
    int window = (int)(((long long)sampleRate * 42LL) / 1000LL);
    window = (window / 8) * 8;
    if (window < 64) { window = 64; }
    if (window > 2048) { window = 2048; }
    return window;
}

static size_t stretchAlign(size_t bytes) { return (bytes + 63u) & ~(size_t)63u; }

static double stretchClampSpeed(BtrcTimeStretcher stretcher, double speed) {
    if (!(speed >= BTRC_TIME_STRETCH_MIN_SPEED)) { return BTRC_TIME_STRETCH_MIN_SPEED; }
    return speed > stretcher->maximumSpeed ? stretcher->maximumSpeed : speed;
}

static long long stretchRound(double value) { return (long long)floor(value + 0.5); }

BtrcTimeStretcher btrcTimeStretcherOpen(int sampleRate, int channels, int maximumBlock, double maximumSpeed, int isa) {
    int window = btrcTimeStretchWindow(sampleRate);
    if (window == 0 || channels < 1 || channels > BTRC_TIME_STRETCH_MAX_CHANNELS) { return NULL; }
    if (maximumBlock < 1 || maximumBlock > BTRC_TIME_STRETCH_MAX_BLOCK) { return NULL; }
    if (!(maximumSpeed >= 1.0 && maximumSpeed <= (double)BTRC_TIME_STRETCH_MAX_SPEED)) { return NULL; }
    const BtrcDspKernels *kernels = btrcDspKernels(isa);
    if (kernels == NULL) { return NULL; }
    int hop = window / 2;
    int radius = window / 4;
    int fftSize = btrcDspNextPowerOfTwo(window);
    int bins = fftSize / 2 + 1;
    /* Room from the earliest frame a search can reach, a hop and a radius
     * behind the playhead, to the latest the next block's grains need. */
    int capacity = (int)ceil((double)(maximumBlock + 3 * hop) * maximumSpeed) + 2 * radius + window + 64;
    size_t channelBytes = stretchAlign((size_t)capacity * sizeof(float));
    size_t hopBytes = stretchAlign((size_t)channels * (size_t)hop * sizeof(float));
    size_t bytes = stretchAlign(sizeof(struct BtrcTimeStretcherStorage));
    size_t hannAt = bytes;
    bytes += stretchAlign((size_t)window * sizeof(float));
    size_t inputAt = bytes;
    bytes += (size_t)channels * channelBytes;
    size_t outputAt = bytes;
    bytes += 2u * hopBytes;
    size_t scratchAt = bytes;
    bytes += stretchAlign((size_t)window * sizeof(float));
    size_t searchAt = bytes;
    bytes += 3u * stretchAlign((size_t)fftSize * sizeof(float));
    size_t spectrumAt = bytes;
    bytes += 2u * stretchAlign((size_t)bins * 2u * sizeof(float));
    size_t prefixAt = bytes;
    bytes += stretchAlign((size_t)(fftSize + 1) * sizeof(double));
    unsigned char *block = (unsigned char *)btrcDspAllocate((unsigned long long)bytes);
    if (block == NULL) { return NULL; }
    BtrcRealFft fft = btrcRealFftOpen(fftSize, kernels->isa);
    if (fft == NULL) {
        btrcDspFree(block);
        return NULL;
    }
    BtrcTimeStretcher stretcher = (BtrcTimeStretcher)block;
    stretcher->block = block;
    stretcher->kernels = kernels;
    stretcher->channels = channels;
    stretcher->maximumBlock = maximumBlock;
    stretcher->maximumSpeed = maximumSpeed;
    stretcher->window = window;
    stretcher->hop = hop;
    stretcher->radius = radius;
    stretcher->fftSize = fftSize;
    stretcher->capacity = capacity;
    stretcher->fft = fft;
    stretcher->hann = (float *)(block + hannAt);
    stretcher->input = (float *)(block + inputAt);
    stretcher->output = (float *)(block + outputAt);
    stretcher->tail = (float *)(block + outputAt + hopBytes);
    stretcher->grainScratch = (float *)(block + scratchAt);
    size_t realBytes = stretchAlign((size_t)fftSize * sizeof(float));
    stretcher->reference = (float *)(block + searchAt);
    stretcher->search = (float *)(block + searchAt + realBytes);
    stretcher->correlation = (float *)(block + searchAt + 2u * realBytes);
    stretcher->spectrumReference = (float *)(block + spectrumAt);
    stretcher->spectrumSearch = (float *)(block + spectrumAt + stretchAlign((size_t)bins * 2u * sizeof(float)));
    stretcher->prefix = (double *)(block + prefixAt);
    /* A periodic Hann window: grains half a window apart sum to one. */
    for (int index = 0; index < window; index++) {
        stretcher->hann[index] = (float)(0.5 * (1.0 - cos(2.0 * BTRC_DSP_PI * (double)index / (double)window)));
    }
    btrcTimeStretcherReset(stretcher);
    return stretcher;
}

void btrcTimeStretcherClose(BtrcTimeStretcher stretcher) {
    if (stretcher == NULL) { return; }
    btrcRealFftClose(stretcher->fft);
    btrcDspFree(stretcher->block);
}

void btrcTimeStretcherReset(BtrcTimeStretcher stretcher) {
    if (stretcher == NULL) { return; }
    stretcher->base = 0;
    stretcher->buffered = 0;
    stretcher->outIndex = 0;
    stretcher->primed = 0;
    stretcher->position = 0.0;
    stretcher->grain = 0;
    stretcher->step = STRETCH_STEPS;
    stretcher->center = 0;
    stretcher->minimumLag = 0;
    stretcher->mode = STRETCH_MIX;
    stretcher->lag = 0;
}

/* Frames [start, start + count) of one channel: a pointer into the buffer
 * when they are all there, else a copy with zeros for the frames that are not. */
static const float *stretchSpan(BtrcTimeStretcher stretcher, int channel, long long start, int count, float *scratch) {
    long long end = stretcher->base + stretcher->buffered;
    const float *source = stretcher->input + (size_t)channel * (size_t)stretcher->capacity;
    if (start >= stretcher->base && start + count <= end) { return source + (start - stretcher->base); }
    for (int index = 0; index < count; index++) {
        long long frame = start + index;
        scratch[index] = frame >= stretcher->base && frame < end ? source[frame - stretcher->base] : 0.0f;
    }
    return scratch;
}

/* The channels' mean (or the first channel alone) over [start, start + count). */
static void stretchMono(BtrcTimeStretcher stretcher, long long start, int count, float *destination, int mode) {
    long long end = stretcher->base + stretcher->buffered;
    int channels = mode == STRETCH_FIRST_CHANNEL ? 1 : stretcher->channels;
    float scale = 1.0f / (float)channels;
    for (int index = 0; index < count; index++) {
        long long frame = start + index;
        float value = 0.0f;
        if (frame >= stretcher->base && frame < end) {
            size_t offset = (size_t)(frame - stretcher->base);
            for (int channel = 0; channel < channels; channel++) { value += stretcher->input[(size_t)channel * (size_t)stretcher->capacity + offset]; }
            value *= scale;
        }
        destination[index] = value;
    }
}

/* The first frame anything still to come can read. */
static long long stretchKeepFrom(BtrcTimeStretcher stretcher) {
    long long keep = stretchRound(stretcher->position);
    if (stretcher->primed) {
        keep = stretcher->grain + stretcher->hop;
        if (stretcher->center - stretcher->radius < keep) { keep = stretcher->center - stretcher->radius; }
    }
    if (keep < stretcher->base) { keep = stretcher->base; }
    if (keep > stretcher->base + stretcher->buffered) { keep = stretcher->base + stretcher->buffered; }
    return keep;
}

static void stretchAppend(BtrcTimeStretcher stretcher, const float *input, int frames) {
    if (stretcher->buffered + frames > stretcher->capacity) {
        long long keep = stretchKeepFrom(stretcher);
        int discard = (int)(keep - stretcher->base);
        if (discard > 0) {
            int kept = stretcher->buffered - discard;
            for (int channel = 0; channel < stretcher->channels; channel++) {
                float *run = stretcher->input + (size_t)channel * (size_t)stretcher->capacity;
                memmove(run, run + discard, (size_t)kept * sizeof(float));
            }
            stretcher->base = keep;
            stretcher->buffered = kept;
        }
    }
    int room = stretcher->capacity - stretcher->buffered;
    int taken = frames < room ? frames : room;
    stretcher->dropped += (long long)(frames - taken);
    int channels = stretcher->channels;
    for (int channel = 0; channel < channels; channel++) {
        float *run = stretcher->input + (size_t)channel * (size_t)stretcher->capacity + stretcher->buffered;
        for (int index = 0; index < taken; index++) { run[index] = input[(size_t)index * (size_t)channels + (size_t)channel]; }
    }
    stretcher->buffered += taken;
}

/* Starts the next search, or skips it when the speed puts the next grain
 * exactly where the last one continues. */
static void stretchSchedule(BtrcTimeStretcher stretcher, double speed) {
    long long center = stretchRound(stretcher->position + (double)stretcher->hop * speed);
    if (center < 0) { center = 0; }
    stretcher->center = center;
    stretcher->minimumLag = center < (long long)stretcher->radius ? -(int)center : -stretcher->radius;
    stretcher->lag = 0;
    stretcher->mode = STRETCH_MIX;
    stretcher->step = center == stretcher->grain + stretcher->hop ? STRETCH_STEPS : 0;
}

static int stretchStepReady(BtrcTimeStretcher stretcher) {
    if (stretcher->step != 1) { return 1; }
    return stretcher->center + stretcher->radius + stretcher->hop <= stretcher->base + stretcher->buffered;
}

static void stretchStep(BtrcTimeStretcher stretcher) {
    int hop = stretcher->hop;
    int radius = stretcher->radius;
    int fftSize = stretcher->fftSize;
    switch (stretcher->step) {
    case 0: {
        /* The reference: how the last grain goes on past its end. A mix that
         * cancels out falls back to the first channel. */
        stretchMono(stretcher, stretcher->grain + hop, hop, stretcher->reference, STRETCH_MIX);
        float energy = stretcher->kernels->dot(stretcher->reference, stretcher->reference, hop);
        if (energy <= 1e-12f && stretcher->channels > 1) {
            stretcher->mode = STRETCH_FIRST_CHANNEL;
            stretchMono(stretcher, stretcher->grain + hop, hop, stretcher->reference, STRETCH_FIRST_CHANNEL);
            energy = stretcher->kernels->dot(stretcher->reference, stretcher->reference, hop);
        }
        if (energy <= 1e-12f) {
            stretcher->lag = 0;
            stretcher->step = STRETCH_STEPS;
            return;
        }
        memset(stretcher->reference + hop, 0, (size_t)(fftSize - hop) * sizeof(float));
        btrcRealFftForward(stretcher->fft, stretcher->reference, stretcher->spectrumReference);
        stretcher->step = 1;
        return;
    }
    case 1: {
        /* The region every candidate grain start reads from. */
        int length = hop + 2 * radius;
        stretchMono(stretcher, stretcher->center - radius, length, stretcher->search, stretcher->mode);
        memset(stretcher->search + length, 0, (size_t)(fftSize - length) * sizeof(float));
        double *prefix = stretcher->prefix;
        prefix[0] = 0.0;
        for (int index = 0; index < length; index++) {
            prefix[index + 1] = prefix[index] + (double)stretcher->search[index] * (double)stretcher->search[index];
        }
        btrcRealFftForward(stretcher->fft, stretcher->search, stretcher->spectrumSearch);
        stretcher->step = 2;
        return;
    }
    case 2: {
        /* c(tau) = sum_j reference[j] search[j + tau]. */
        int bins = fftSize / 2 + 1;
        stretcher->kernels->conjugateMultiply(stretcher->spectrumReference, stretcher->spectrumSearch, stretcher->spectrumReference, bins);
        btrcRealFftInverse(stretcher->fft, stretcher->spectrumReference, stretcher->correlation);
        stretcher->step = 3;
        return;
    }
    default: {
        /* The lag with the best normalized correlation, a little against
         * straying from where the speed puts the grain. */
        const double *prefix = stretcher->prefix;
        double inverseRadius = 1.0 / (double)radius;
        int best = 0;
        double bestNumerator = 0.0;
        double bestDenominator = 1.0;
        int have = 0;
        for (int lag = stretcher->minimumLag; lag <= radius; lag++) {
            int tau = lag + radius;
            double dot = (double)stretcher->correlation[tau];
            double energy = prefix[tau + hop] - prefix[tau];
            double penalty = 0.02 * (double)(lag < 0 ? -lag : lag) * inverseRadius;
            double numerator = -penalty;
            double denominator = 1.0;
            if (energy > 1e-12) {
                numerator = dot >= 0.0 ? dot * dot * (1.0 - penalty) : -dot * dot * (1.0 + penalty);
                denominator = energy;
            }
            if (!have || numerator * bestDenominator > bestNumerator * denominator) {
                have = 1;
                best = lag;
                bestNumerator = numerator;
                bestDenominator = denominator;
            }
        }
        stretcher->lag = best;
        stretcher->step = STRETCH_STEPS;
        return;
    }
    }
}

/* The first hop plays the input as it is; the second half of the first
 * window fades into the next grain. */
static void stretchPrime(BtrcTimeStretcher stretcher, long long start) {
    int hop = stretcher->hop;
    for (int channel = 0; channel < stretcher->channels; channel++) {
        const float *grain = stretchSpan(stretcher, channel, start, stretcher->window, stretcher->grainScratch);
        memcpy(stretcher->output + (size_t)channel * (size_t)hop, grain, (size_t)hop * sizeof(float));
        stretcher->kernels->multiply(grain + hop, stretcher->hann + hop, stretcher->tail + (size_t)channel * (size_t)hop, hop);
    }
    stretcher->grain = start;
    stretcher->outIndex = 0;
    stretcher->primed = 1;
    stretcher->grains++;
}

/* Overlap-adds the grain at start onto the last one's tail. */
static void stretchSynthesize(BtrcTimeStretcher stretcher, long long start) {
    int hop = stretcher->hop;
    for (int channel = 0; channel < stretcher->channels; channel++) {
        const float *grain = stretchSpan(stretcher, channel, start, stretcher->window, stretcher->grainScratch);
        float *tail = stretcher->tail + (size_t)channel * (size_t)hop;
        stretcher->kernels->multiplyAdd(grain, stretcher->hann, tail, stretcher->output + (size_t)channel * (size_t)hop, hop);
        stretcher->kernels->multiply(grain + hop, stretcher->hann + hop, tail, hop);
    }
    stretcher->grain = start;
    stretcher->outIndex = 0;
    stretcher->grains++;
}

int btrcTimeStretcherInputNeeded(BtrcTimeStretcher stretcher, int outputFrames, double speed) {
    if (stretcher == NULL || outputFrames <= 0) { return 0; }
    speed = stretchClampSpeed(stretcher, speed);
    int hop = stretcher->hop;
    long long reach = (long long)stretcher->radius + (long long)stretcher->window;
    double hopSpan = (double)hop * speed;
    long long end = stretcher->base + stretcher->buffered;
    long long required = end;
    long long offset = 0;
    if (!stretcher->primed) {
        long long start = stretchRound(stretcher->position);
        if (start + stretcher->window > required) { required = start + stretcher->window; }
        long long first = stretchRound(stretcher->position + hopSpan) + reach;
        if (first > required) { required = first; }
        offset = hop;
    } else {
        if (stretcher->center + reach > required) { required = stretcher->center + reach; }
        offset = hop - stretcher->outIndex;
    }
    for (; offset < outputFrames; offset += hop) {
        long long next = stretchRound(stretcher->position + (double)offset * speed + hopSpan) + reach;
        if (next > required) { required = next; }
    }
    long long room = (long long)stretcher->capacity - (end - stretchKeepFrom(stretcher));
    long long need = required - end;
    if (need > room) { need = room; }
    return need < 0 ? 0 : (int)need;
}

int btrcTimeStretcherProcess(BtrcTimeStretcher stretcher, const float *input, int inputFrames, float *output, int outputFrames, double speed) {
    if (stretcher == NULL) { return 0; }
    speed = stretchClampSpeed(stretcher, speed);
    if (input != NULL && inputFrames > 0) { stretchAppend(stretcher, input, inputFrames); }
    if (output == NULL || outputFrames <= 0) { return 0; }
    int hop = stretcher->hop;
    int channels = stretcher->channels;
    int written = 0;
    int steps = 0;
    while (written < outputFrames) {
        long long end = stretcher->base + stretcher->buffered;
        if (!stretcher->primed) {
            long long start = stretchRound(stretcher->position);
            if (end < start + stretcher->window) { break; }
            stretchPrime(stretcher, start);
            stretchSchedule(stretcher, speed);
        } else if (stretcher->outIndex >= hop) {
            if (end < stretcher->center + stretcher->radius + stretcher->window) { break; }
            while (stretcher->step < STRETCH_STEPS) {
                stretchStep(stretcher);
                steps++;
                stretcher->lateSteps++;
            }
            stretchSynthesize(stretcher, stretcher->center + stretcher->lag);
            stretchSchedule(stretcher, speed);
        }
        int frames = hop - stretcher->outIndex;
        if (frames > outputFrames - written) { frames = outputFrames - written; }
        for (int frame = 0; frame < frames; frame++) {
            float *destination = output + (size_t)(written + frame) * (size_t)channels;
            for (int channel = 0; channel < channels; channel++) {
                destination[channel] = stretcher->output[(size_t)channel * (size_t)hop + (size_t)(stretcher->outIndex + frame)];
            }
        }
        written += frames;
        stretcher->outIndex += frames;
        stretcher->position += speed * (double)frames;
        int due = (STRETCH_STEPS * stretcher->outIndex + hop - 1) / hop;
        while (stretcher->step < due && stretcher->step < STRETCH_STEPS && stretchStepReady(stretcher)) {
            stretchStep(stretcher);
            steps++;
        }
    }
    if (steps > stretcher->mostSteps) { stretcher->mostSteps = steps; }
    return written;
}

double btrcTimeStretcherPosition(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0.0 : stretcher->position; }

int btrcTimeStretcherChannels(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->channels; }

int btrcTimeStretcherWindowFrames(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->window; }

int btrcTimeStretcherHopFrames(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->hop; }

int btrcTimeStretcherSearchFrames(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->radius; }

int btrcTimeStretcherCapacityFrames(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->capacity; }

int btrcTimeStretcherIsa(BtrcTimeStretcher stretcher) { return stretcher == NULL ? BTRC_DSP_ISA_SCALAR : stretcher->kernels->isa; }

long long btrcTimeStretcherGrains(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->grains; }

long long btrcTimeStretcherLateSteps(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->lateSteps; }

int btrcTimeStretcherMostStepsPerCall(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->mostSteps; }

long long btrcTimeStretcherDroppedFrames(BtrcTimeStretcher stretcher) { return stretcher == NULL ? 0 : stretcher->dropped; }
