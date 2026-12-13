/* YIN and MPM pitch detection through the real FFT. See PitchDetector.h. */

#include "PitchDetector.h"

#include "RealFft.h"

#include <math.h>
#include <stddef.h>
#include <string.h>

struct BtrcPitchDetectorStorage {
    int sampleRate;
    int window;
    int method;
    int minimumLag;
    int maximumLag;
    float yinThreshold;
    float mpmCutoff;
    float minimumClarity;
    float minimumLevel;
    const BtrcDspKernels *kernels;
    BtrcRealFft fft;
    int fftSize;
    /* fftSize reals: the zero-padded window going into the FFT. */
    float *frame;
    /* fftSize / 2 + 1 interleaved bins each. */
    float *spectrumA;
    float *spectrumB;
    /* fftSize reals: the correlation coming out. */
    float *correlation;
    /* window + 1 running sums of squares, in double. */
    double *prefix;
    /* maximumLag + 2 points of the curve the lag is picked from. */
    float *curve;
    /* The lags of MPM's key maxima. */
    int *peaks;
    void *block;
};

int btrcPitchMinimumLag(int sampleRate, float maximumHz) {
    if (sampleRate <= 0 || !(maximumHz > 0.0f)) { return 0; }
    double lag = floor((double)sampleRate / (double)maximumHz);
    return lag < 2.0 ? 2 : (lag > (double)BTRC_PITCH_MAX_WINDOW ? BTRC_PITCH_MAX_WINDOW : (int)lag);
}

int btrcPitchMaximumLag(int sampleRate, float minimumHz) {
    if (sampleRate <= 0 || !(minimumHz > 0.0f)) { return 0; }
    double lag = ceil((double)sampleRate / (double)minimumHz);
    return lag > (double)BTRC_PITCH_MAX_WINDOW ? BTRC_PITCH_MAX_WINDOW : (int)lag;
}

int btrcPitchMinimumWindow(int sampleRate, float minimumHz) {
    int lag = btrcPitchMaximumLag(sampleRate, minimumHz);
    return lag <= 0 ? 0 : 2 * lag + 4;
}

static size_t pitchAlign(size_t bytes) { return (bytes + 63u) & ~(size_t)63u; }

BtrcPitchDetector btrcPitchDetectorOpen(int sampleRate, int window, float minimumHz, float maximumHz, int method, float yinThreshold,
                                        float mpmCutoff, float minimumClarity, float minimumLevel, int isa) {
    if (sampleRate <= 0 || sampleRate > 1000000 || window <= 0 || window > BTRC_PITCH_MAX_WINDOW) { return NULL; }
    if (!(minimumHz > 0.0f) || !(maximumHz > minimumHz) || !isfinite(maximumHz)) { return NULL; }
    if (method != BTRC_PITCH_MPM && method != BTRC_PITCH_YIN) { return NULL; }
    if (!(yinThreshold > 0.0f && yinThreshold <= 1.0f) || !(mpmCutoff > 0.0f && mpmCutoff <= 1.0f)) { return NULL; }
    if (!(minimumClarity >= 0.0f && minimumClarity <= 1.0f) || !(minimumLevel >= 0.0f) || !isfinite(minimumLevel)) { return NULL; }
    int minimumLag = btrcPitchMinimumLag(sampleRate, maximumHz);
    int maximumLag = btrcPitchMaximumLag(sampleRate, minimumHz);
    if (minimumLag <= 0 || maximumLag <= minimumLag || window < btrcPitchMinimumWindow(sampleRate, minimumHz)) { return NULL; }
    const BtrcDspKernels *kernels = btrcDspKernels(isa);
    if (kernels == NULL) { return NULL; }
    int fftSize = btrcDspNextPowerOfTwo(method == BTRC_PITCH_YIN ? window : window + maximumLag + 2);
    if (fftSize < 2) { return NULL; }
    int bins = fftSize / 2 + 1;
    size_t bytes = pitchAlign(sizeof(struct BtrcPitchDetectorStorage));
    size_t frameAt = bytes;
    bytes += pitchAlign((size_t)fftSize * sizeof(float));
    size_t spectrumAt = bytes;
    bytes += 2u * pitchAlign((size_t)bins * 2u * sizeof(float));
    size_t correlationAt = bytes;
    bytes += pitchAlign((size_t)fftSize * sizeof(float));
    size_t prefixAt = bytes;
    bytes += pitchAlign((size_t)(window + 1) * sizeof(double));
    size_t curveAt = bytes;
    bytes += pitchAlign((size_t)(maximumLag + 2) * sizeof(float));
    size_t peaksAt = bytes;
    bytes += pitchAlign((size_t)(maximumLag / 2 + 2) * sizeof(int));
    unsigned char *block = (unsigned char *)btrcDspAllocate((unsigned long long)bytes);
    if (block == NULL) { return NULL; }
    BtrcRealFft fft = btrcRealFftOpen(fftSize, kernels->isa);
    if (fft == NULL) {
        btrcDspFree(block);
        return NULL;
    }
    BtrcPitchDetector detector = (BtrcPitchDetector)block;
    detector->block = block;
    detector->sampleRate = sampleRate;
    detector->window = window;
    detector->method = method;
    detector->minimumLag = minimumLag;
    detector->maximumLag = maximumLag;
    detector->yinThreshold = yinThreshold;
    detector->mpmCutoff = mpmCutoff;
    detector->minimumClarity = minimumClarity;
    detector->minimumLevel = minimumLevel;
    detector->kernels = kernels;
    detector->fft = fft;
    detector->fftSize = fftSize;
    detector->frame = (float *)(block + frameAt);
    detector->spectrumA = (float *)(block + spectrumAt);
    detector->spectrumB = (float *)(block + spectrumAt + pitchAlign((size_t)bins * 2u * sizeof(float)));
    detector->correlation = (float *)(block + correlationAt);
    detector->prefix = (double *)(block + prefixAt);
    detector->curve = (float *)(block + curveAt);
    detector->peaks = (int *)(block + peaksAt);
    return detector;
}

void btrcPitchDetectorClose(BtrcPitchDetector detector) {
    if (detector == NULL) { return; }
    btrcRealFftClose(detector->fft);
    btrcDspFree(detector->block);
}

int btrcPitchDetectorWindow(BtrcPitchDetector detector) { return detector == NULL ? 0 : detector->window; }

int btrcPitchDetectorIsa(BtrcPitchDetector detector) { return detector == NULL ? BTRC_DSP_ISA_SCALAR : detector->kernels->isa; }

/* Copies count samples into the frame and zeroes the rest of it. */
static void pitchLoadFrame(BtrcPitchDetector detector, const float *samples, int count) {
    memcpy(detector->frame, samples, (size_t)count * sizeof(float));
    memset(detector->frame + count, 0, (size_t)(detector->fftSize - count) * sizeof(float));
}

/* The vertex of the parabola through (-1, y0), (0, y1), (1, y2): its offset
 * from the middle point and its value. */
static void pitchParabola(float y0, float y1, float y2, float *offset, float *value) {
    float curvature = y0 - 2.0f * y1 + y2;
    float shift = 0.0f;
    if (curvature != 0.0f) {
        shift = 0.5f * (y0 - y2) / curvature;
        if (shift > 1.0f) { shift = 1.0f; }
        if (shift < -1.0f) { shift = -1.0f; }
    }
    *offset = shift;
    *value = y1 - 0.25f * (y0 - y2) * shift;
}

/* YIN: the cumulative mean normalized difference d'(tau), its first dip under
 * the threshold, else its lowest point. */
static int pitchYin(BtrcPitchDetector detector, const float *samples, int count, int lagLimit, float *period, float *clarity) {
    const double *prefix = detector->prefix;
    float *curve = detector->curve;
    int bins = detector->fftSize / 2 + 1;
    int span = count - lagLimit - 2;
    /* c(tau) = sum_{j < span} x[j] x[j + tau], from conj(A) B. */
    pitchLoadFrame(detector, samples, span);
    btrcRealFftForward(detector->fft, detector->frame, detector->spectrumA);
    pitchLoadFrame(detector, samples, count);
    btrcRealFftForward(detector->fft, detector->frame, detector->spectrumB);
    detector->kernels->conjugateMultiply(detector->spectrumA, detector->spectrumB, detector->spectrumA, bins);
    btrcRealFftInverse(detector->fft, detector->spectrumA, detector->correlation);
    const float *correlation = detector->correlation;
    double head = prefix[span];
    double running = 0.0;
    curve[0] = 1.0f;
    for (int tau = 1; tau <= lagLimit + 1; tau++) {
        double difference = head + (prefix[tau + span] - prefix[tau]) - 2.0 * (double)correlation[tau];
        if (difference < 0.0) { difference = 0.0; }
        running += difference;
        curve[tau] = running > 1e-20 ? (float)(difference * (double)tau / running) : 1.0f;
    }
    int lag = -1;
    for (int tau = detector->minimumLag; tau <= lagLimit; tau++) {
        if (curve[tau] < detector->yinThreshold) {
            while (tau + 1 <= lagLimit && curve[tau + 1] < curve[tau]) { tau++; }
            lag = tau;
            break;
        }
    }
    int found = lag >= 0;
    if (!found) {
        lag = detector->minimumLag;
        for (int tau = detector->minimumLag + 1; tau <= lagLimit; tau++) {
            if (curve[tau] < curve[lag]) { lag = tau; }
        }
    }
    float offset = 0.0f;
    float value = curve[lag];
    pitchParabola(curve[lag - 1], curve[lag], curve[lag + 1], &offset, &value);
    if (value > curve[lag]) { value = curve[lag]; }
    *period = (float)lag + offset;
    float score = 1.0f - value;
    *clarity = score < 0.0f ? 0.0f : (score > 1.0f ? 1.0f : score);
    return found;
}

/* MPM: the normalized square difference n(tau) = 2 r(tau) / m(tau), its key
 * maxima (the highest point of each positive lobe after the first), and the
 * first key maximum within the cutoff of the highest. */
static int pitchMpm(BtrcPitchDetector detector, const float *samples, int count, int lagLimit, float *period, float *clarity) {
    const double *prefix = detector->prefix;
    float *curve = detector->curve;
    int bins = detector->fftSize / 2 + 1;
    pitchLoadFrame(detector, samples, count);
    btrcRealFftForward(detector->fft, detector->frame, detector->spectrumA);
    detector->kernels->conjugateMultiply(detector->spectrumA, detector->spectrumA, detector->spectrumA, bins);
    btrcRealFftInverse(detector->fft, detector->spectrumA, detector->correlation);
    const float *correlation = detector->correlation;
    double total = prefix[count];
    for (int tau = 0; tau <= lagLimit + 1; tau++) {
        double energy = prefix[count - tau] + total - prefix[tau];
        curve[tau] = energy > 1e-20 ? (float)(2.0 * (double)correlation[tau] / energy) : 0.0f;
    }
    int tau = 1;
    while (tau <= lagLimit && curve[tau] > 0.0f) { tau++; }
    int peakCount = 0;
    float highest = 0.0f;
    while (tau <= lagLimit) {
        while (tau <= lagLimit && curve[tau] <= 0.0f) { tau++; }
        int peak = -1;
        while (tau <= lagLimit && curve[tau] > 0.0f) {
            if (tau >= detector->minimumLag && (peak < 0 || curve[tau] > curve[peak])) { peak = tau; }
            tau++;
        }
        if (peak >= 0) {
            detector->peaks[peakCount++] = peak;
            if (curve[peak] > highest) { highest = curve[peak]; }
        }
    }
    if (peakCount == 0) { return 0; }
    float cutoff = detector->mpmCutoff * highest;
    int lag = detector->peaks[peakCount - 1];
    for (int index = 0; index < peakCount; index++) {
        if (curve[detector->peaks[index]] >= cutoff) {
            lag = detector->peaks[index];
            break;
        }
    }
    float offset = 0.0f;
    float value = curve[lag];
    pitchParabola(curve[lag - 1], curve[lag], curve[lag + 1], &offset, &value);
    if (value < curve[lag]) { value = curve[lag]; }
    *period = (float)lag + offset;
    *clarity = value < 0.0f ? 0.0f : (value > 1.0f ? 1.0f : value);
    return 1;
}

int btrcPitchDetect(BtrcPitchDetector detector, const float *samples, int count, float *fields) {
    if (fields == NULL) { return 0; }
    for (int field = 0; field < BTRC_PITCH_FIELD_COUNT; field++) { fields[field] = 0.0f; }
    if (detector == NULL || samples == NULL || count <= 0) { return 0; }
    if (count > detector->window) { count = detector->window; }
    double *prefix = detector->prefix;
    prefix[0] = 0.0;
    for (int index = 0; index < count; index++) { prefix[index + 1] = prefix[index] + (double)samples[index] * (double)samples[index]; }
    float level = (float)sqrt(prefix[count] / (double)count);
    fields[BTRC_PITCH_LEVEL] = level;
    int lagLimit = (count - 4) / 2;
    if (lagLimit > detector->maximumLag) { lagLimit = detector->maximumLag; }
    if (lagLimit <= detector->minimumLag || level < detector->minimumLevel || !(level > 0.0f)) { return 0; }
    float period = 0.0f;
    float clarity = 0.0f;
    int found = detector->method == BTRC_PITCH_YIN ? pitchYin(detector, samples, count, lagLimit, &period, &clarity)
                                                   : pitchMpm(detector, samples, count, lagLimit, &period, &clarity);
    if (!(period > 0.0f)) { return 0; }
    double hz = (double)detector->sampleRate / (double)period;
    double note = 69.0 + 12.0 * log2(hz / 440.0);
    double nearest = floor(note + 0.5);
    int voiced = found && clarity >= detector->minimumClarity;
    fields[BTRC_PITCH_HZ] = (float)hz;
    fields[BTRC_PITCH_MIDI_NOTE] = (float)nearest;
    fields[BTRC_PITCH_CENTS] = (float)(100.0 * (note - nearest));
    fields[BTRC_PITCH_CLARITY] = clarity;
    fields[BTRC_PITCH_VOICED] = voiced ? 1.0f : 0.0f;
    return voiced;
}
