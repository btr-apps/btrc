/* The DSP kernels' C core on every instruction set this machine runs.
 *
 * Each table (scalar, SSE2, AVX2, NEON, WebAssembly SIMD) is checked against
 * references and against the scalar table: the FFT against a direct DFT in
 * double, for round trips and for Parseval's identity; YIN and MPM on sines
 * across the range, a harmonic tone, noise and silence; WSOLA for its length,
 * pitch, spread search and speed-1 identity. Built with -DCOUNT_ALLOCATIONS on
 * glibc, the program replaces malloc and its relatives with counting versions
 * and arms them around every hot call: any allocation fails the check. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "PitchDetector.h"
#include "RealFft.h"
#include "TimeStretcher.h"

#include <math.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(COUNT_ALLOCATIONS)
#if !defined(__GLIBC__)
#error "COUNT_ALLOCATIONS replaces glibc's allocator entry points"
#endif
extern void *__libc_malloc(size_t size);
extern void *__libc_calloc(size_t count, size_t size);
extern void *__libc_realloc(void *pointer, size_t size);
extern void *__libc_memalign(size_t alignment, size_t size);
extern void __libc_free(void *pointer);

static _Atomic int armed;
static _Atomic long allocations;

static void noteAllocation(void) {
    if (atomic_load_explicit(&armed, memory_order_relaxed)) { atomic_fetch_add_explicit(&allocations, 1L, memory_order_relaxed); }
}

void *malloc(size_t size) {
    noteAllocation();
    return __libc_malloc(size);
}

void *calloc(size_t count, size_t size) {
    noteAllocation();
    return __libc_calloc(count, size);
}

void *realloc(void *pointer, size_t size) {
    noteAllocation();
    return __libc_realloc(pointer, size);
}

void *aligned_alloc(size_t alignment, size_t size) {
    noteAllocation();
    return __libc_memalign(alignment, size);
}

void *memalign(size_t alignment, size_t size) {
    noteAllocation();
    return __libc_memalign(alignment, size);
}

int posix_memalign(void **out, size_t alignment, size_t size) {
    noteAllocation();
    void *pointer = __libc_memalign(alignment, size);
    if (pointer == NULL) { return 12; }
    *out = pointer;
    return 0;
}

void free(void *pointer) {
    noteAllocation();
    __libc_free(pointer);
}

#define ARM() atomic_store(&armed, 1)
#define DISARM() atomic_store(&armed, 0)
#else
#define ARM() ((void)0)
#define DISARM() ((void)0)
#endif

#define PI 3.14159265358979323846

static int failures;
static long checks;

#define CHECK(condition, ...)                                                                                          \
    do {                                                                                                               \
        checks++;                                                                                                      \
        if (!(condition)) {                                                                                            \
            failures++;                                                                                                \
            fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__);                                                     \
            fprintf(stderr, __VA_ARGS__);                                                                              \
            fputc('\n', stderr);                                                                                       \
        }                                                                                                              \
    } while (0)

static const char *isaName(int isa) {
    static const char *const names[BTRC_DSP_ISA_COUNT] = {"scalar", "sse2", "avx2", "neon", "wasm-simd"};
    return isa >= 0 && isa < BTRC_DSP_ISA_COUNT ? names[isa] : "?";
}

static unsigned long long randomState = 0x9e3779b97f4a7c15ULL;

static float randomSample(void) {
    randomState = randomState * 6364136223846793005ULL + 1442695040888963407ULL;
    return (float)((double)(randomState >> 11) / 9007199254740992.0 - 0.5);
}

static float *allocateFloats(int count) {
    float *values = (float *)calloc((size_t)count, sizeof(float));
    if (values == NULL) {
        fprintf(stderr, "out of memory\n");
        exit(2);
    }
    return values;
}

/* The FFT against a direct DFT in double, a round trip, Parseval and the
 * power spectrum; and against the scalar table. */
static void checkFft(int isa) {
    for (int size = 2; size <= 8192; size *= 2) {
        int bins = size / 2 + 1;
        float *input = allocateFloats(size);
        float *spectrum = allocateFloats(2 * bins);
        float *reference = allocateFloats(2 * bins);
        float *back = allocateFloats(size);
        float *power = allocateFloats(bins);
        double *cosines = (double *)calloc((size_t)size, sizeof(double));
        double *sines = (double *)calloc((size_t)size, sizeof(double));
        if (cosines == NULL || sines == NULL) { exit(2); }
        for (int index = 0; index < size; index++) {
            input[index] = randomSample();
            cosines[index] = cos(2.0 * PI * (double)index / (double)size);
            sines[index] = sin(2.0 * PI * (double)index / (double)size);
        }
        BtrcRealFft fft = btrcRealFftOpen(size, isa);
        BtrcRealFft scalar = btrcRealFftOpen(size, BTRC_DSP_ISA_SCALAR);
        CHECK(fft != NULL && scalar != NULL && btrcRealFftIsa(fft) == isa, "%s: open %d", isaName(isa), size);
        ARM();
        btrcRealFftForward(fft, input, spectrum);
        btrcRealFftInverse(fft, spectrum, back);
        btrcRealFftPowerSpectrum(fft, input, power);
        DISARM();
        btrcRealFftForward(scalar, input, reference);
        double error = 0.0;
        double largest = 1.0;
        double parity = 0.0;
        double energy = 0.0;
        double spectral = 0.0;
        for (int k = 0; k < bins; k++) {
            double re = 0.0;
            double im = 0.0;
            for (int j = 0; j < size; j++) {
                int turn = (int)(((long long)k * (long long)j) % size);
                re += (double)input[j] * cosines[turn];
                im -= (double)input[j] * sines[turn];
            }
            error = fmax(error, fmax(fabs(re - spectrum[2 * k]), fabs(im - spectrum[2 * k + 1])));
            largest = fmax(largest, hypot(re, im));
            parity = fmax(parity, fmax(fabs(spectrum[2 * k] - reference[2 * k]), fabs(spectrum[2 * k + 1] - reference[2 * k + 1])));
            double squared = (double)spectrum[2 * k] * spectrum[2 * k] + (double)spectrum[2 * k + 1] * spectrum[2 * k + 1];
            spectral += (k == 0 || k == bins - 1) ? squared : 2.0 * squared;
            CHECK(fabs((double)power[k] - squared) <= 1e-5 * fmax(1.0, squared), "%s: power bin %d of %d", isaName(isa), k, size);
        }
        double roundTrip = 0.0;
        for (int index = 0; index < size; index++) {
            energy += (double)input[index] * input[index];
            roundTrip = fmax(roundTrip, fabs((double)back[index] - input[index]));
        }
        CHECK(error <= 2e-6 * largest, "%s: size %d differs from the DFT by %g (largest bin %g)", isaName(isa), size, error, largest);
        CHECK(parity <= 2e-6 * largest, "%s: size %d differs from scalar by %g", isaName(isa), size, parity);
        CHECK(roundTrip <= 1e-6, "%s: size %d round trip is off by %g", isaName(isa), size, roundTrip);
        CHECK(fabs(spectral / (double)size - energy) <= 1e-5 * energy, "%s: size %d breaks Parseval: %g against %g", isaName(isa), size,
              spectral / (double)size, energy);
        btrcRealFftClose(fft);
        btrcRealFftClose(scalar);
        free(input);
        free(spectrum);
        free(reference);
        free(back);
        free(power);
        free(cosines);
        free(sines);
    }
    CHECK(btrcRealFftOpen(3, isa) == NULL && btrcRealFftOpen(0, isa) == NULL && btrcRealFftOpen(BTRC_REAL_FFT_MAX_SIZE * 2, isa) == NULL,
          "%s: bad sizes open", isaName(isa));
}

static void fillSine(float *samples, int count, double hz, int sampleRate, double amplitude, double phase) {
    for (int index = 0; index < count; index++) {
        samples[index] = (float)(amplitude * sin(2.0 * PI * hz * (double)index / (double)sampleRate + phase));
    }
}

static double cents(double hz, double reference) { return 1200.0 * log2(hz / reference); }

/* Sines every quarter semitone over the range, a harmonic tone whose
 * fundamental is its weakest partial, noise and silence. */
static void checkPitch(int isa) {
    static const int rates[2] = {48000, 44100};
    for (int method = BTRC_PITCH_MPM; method <= BTRC_PITCH_YIN; method++) {
        for (int rateIndex = 0; rateIndex < 2; rateIndex++) {
            int rate = rates[rateIndex];
            int window = 2048;
            BtrcPitchDetector detector = btrcPitchDetectorOpen(rate, window, 60.0f, 1400.0f, method, 0.15f, 0.93f, 0.5f, 0.001f, isa);
            BtrcPitchDetector scalar = btrcPitchDetectorOpen(rate, window, 60.0f, 1400.0f, method, 0.15f, 0.93f, 0.5f, 0.001f, BTRC_DSP_ISA_SCALAR);
            CHECK(detector != NULL && scalar != NULL, "%s: open detector", isaName(isa));
            float samples[2048];
            float fields[BTRC_PITCH_FIELD_COUNT];
            float scalarFields[BTRC_PITCH_FIELD_COUNT];
            double worst = 0.0;
            double parity = 0.0;
            int tones = 0;
            for (double hz = 60.0; hz <= 1400.0; hz *= pow(2.0, 1.0 / 48.0)) {
                fillSine(samples, window, hz, rate, 0.5, 0.25 * (double)tones);
                ARM();
                int voiced = btrcPitchDetect(detector, samples, window, fields);
                DISARM();
                btrcPitchDetect(scalar, samples, window, scalarFields);
                double error = fabs(cents(fields[BTRC_PITCH_HZ], hz));
                worst = fmax(worst, error);
                parity = fmax(parity, fabs(cents(fields[BTRC_PITCH_HZ], scalarFields[BTRC_PITCH_HZ])));
                CHECK(voiced && error <= 2.0 && fields[BTRC_PITCH_CLARITY] >= 0.9f, "%s %s %d: %.2f Hz read as %.3f Hz (voiced %d, clarity %.3f)",
                      isaName(isa), method == BTRC_PITCH_YIN ? "yin" : "mpm", rate, hz, fields[BTRC_PITCH_HZ], voiced, fields[BTRC_PITCH_CLARITY]);
                double note = 69.0 + 12.0 * log2(hz / 440.0);
                CHECK(fabs(fields[BTRC_PITCH_MIDI_NOTE] - floor(note + 0.5)) < 0.5 || fabs(fabs(note - floor(note)) - 0.5) < 0.01,
                      "%s: %.2f Hz is not note %.0f", isaName(isa), hz, fields[BTRC_PITCH_MIDI_NOTE]);
                CHECK(fabs(fields[BTRC_PITCH_LEVEL] - 0.5f / sqrtf(2.0f)) < 0.01f, "%s: level %.4f", isaName(isa), fields[BTRC_PITCH_LEVEL]);
                tones++;
            }
            CHECK(parity <= 0.05, "%s: pitch differs from scalar by %.4f cents", isaName(isa), parity);
            /* A fundamental weaker than its second and third harmonics. */
            for (int index = 0; index < window; index++) {
                double time = (double)index / (double)rate;
                samples[index] = (float)(0.15 * sin(2.0 * PI * 110.0 * time) + 0.5 * sin(2.0 * PI * 220.0 * time + 0.7) + 0.4 * sin(2.0 * PI * 330.0 * time + 1.9));
            }
            int voiced = btrcPitchDetect(detector, samples, window, fields);
            CHECK(voiced && fabs(cents(fields[BTRC_PITCH_HZ], 110.0)) <= 2.0 && fields[BTRC_PITCH_MIDI_NOTE] == 45.0f, "%s: harmonic 110 Hz read as %.3f",
                  isaName(isa), fields[BTRC_PITCH_HZ]);
            for (int index = 0; index < window; index++) { samples[index] = randomSample(); }
            voiced = btrcPitchDetect(detector, samples, window, fields);
            CHECK(!voiced && fields[BTRC_PITCH_CLARITY] < 0.5f, "%s: noise voiced at %.1f Hz, clarity %.2f", isaName(isa), fields[BTRC_PITCH_HZ],
                  fields[BTRC_PITCH_CLARITY]);
            memset(samples, 0, sizeof(samples));
            voiced = btrcPitchDetect(detector, samples, window, fields);
            CHECK(!voiced && fields[BTRC_PITCH_HZ] == 0.0f && fields[BTRC_PITCH_LEVEL] == 0.0f, "%s: silence", isaName(isa));
            /* Too few samples for any period: unvoiced, with the level. */
            fillSine(samples, 60, 440.0, rate, 0.5, 0.0);
            voiced = btrcPitchDetect(detector, samples, 60, fields);
            CHECK(!voiced && fields[BTRC_PITCH_HZ] == 0.0f && fields[BTRC_PITCH_LEVEL] > 0.2f, "%s: 60 samples", isaName(isa));
            if (method == BTRC_PITCH_MPM && rate == 48000) {
                printf("%s: pitch worst error %.3f cents (mpm) over %d tones\n", isaName(isa), worst, tones);
            } else if (rate == 48000) {
                printf("%s: pitch worst error %.3f cents (yin) over %d tones\n", isaName(isa), worst, tones);
            }
            btrcPitchDetectorClose(detector);
            btrcPitchDetectorClose(scalar);
        }
    }
    CHECK(btrcPitchDetectorOpen(48000, 1000, 60.0f, 1400.0f, BTRC_PITCH_MPM, 0.15f, 0.93f, 0.5f, 0.001f, isa) == NULL, "%s: short window opens",
          isaName(isa));
    CHECK(btrcPitchDetectorOpen(48000, 2048, 600.0f, 500.0f, BTRC_PITCH_MPM, 0.15f, 0.93f, 0.5f, 0.001f, isa) == NULL, "%s: empty range opens",
          isaName(isa));
}

/* Plays a sine through a stretcher in blocks and returns how many frames came
 * out; the output's left channel lands in left. */
static int stretchSine(BtrcTimeStretcher stretcher, double speed, int blocks, int block, double hz, int inverted, float *left, int *shortWrites) {
    int channels = btrcTimeStretcherChannels(stretcher);
    int capacity = btrcTimeStretcherCapacityFrames(stretcher);
    float *input = allocateFloats(capacity * channels);
    float *output = allocateFloats(block * channels);
    long long read = 0;
    int produced = 0;
    *shortWrites = 0;
    for (int call = 0; call < blocks; call++) {
        ARM();
        int needed = btrcTimeStretcherInputNeeded(stretcher, block, speed);
        DISARM();
        for (int frame = 0; frame < needed; frame++) {
            float sample = (float)(0.5 * sin(2.0 * PI * hz * (double)(read + frame) / 48000.0));
            for (int channel = 0; channel < channels; channel++) { input[frame * channels + channel] = (inverted && channel == 1) ? -sample : sample; }
        }
        read += needed;
        ARM();
        int written = btrcTimeStretcherProcess(stretcher, input, needed, output, block, speed);
        DISARM();
        if (written != block) { (*shortWrites)++; }
        for (int frame = 0; frame < written; frame++) { left[produced + frame] = output[frame * channels]; }
        produced += written;
    }
    free(input);
    free(output);
    return produced;
}

static void checkStretch(int isa) {
    static const double speeds[6] = {0.5, 0.75, 1.0, 1.25, 1.5, 2.0};
    const int block = 128;
    const int blocks = 600;
    float *left = allocateFloats(block * blocks);
    float *reference = allocateFloats(block * blocks);
    BtrcPitchDetector detector = btrcPitchDetectorOpen(48000, 2048, 60.0f, 1400.0f, BTRC_PITCH_MPM, 0.15f, 0.93f, 0.5f, 0.001f, BTRC_DSP_ISA_SCALAR);
    for (int speedIndex = 0; speedIndex < 6; speedIndex++) {
        double speed = speeds[speedIndex];
        for (int inverted = 0; inverted <= 1; inverted++) {
            BtrcTimeStretcher stretcher = btrcTimeStretcherOpen(48000, 2, 512, 4.0, isa);
            BtrcTimeStretcher scalar = btrcTimeStretcherOpen(48000, 2, 512, 4.0, BTRC_DSP_ISA_SCALAR);
            CHECK(stretcher != NULL && scalar != NULL && btrcTimeStretcherWindowFrames(stretcher) == 2016, "%s: open stretcher", isaName(isa));
            int shortWrites = 0;
            int scalarShort = 0;
            int produced = stretchSine(stretcher, speed, blocks, block, 440.0, inverted, left, &shortWrites);
            stretchSine(scalar, speed, blocks, block, 440.0, inverted, reference, &scalarShort);
            CHECK(produced == block * blocks && shortWrites == 0, "%s at %.2f: %d frames, %d short", isaName(isa), speed, produced, shortWrites);
            CHECK(btrcTimeStretcherPosition(stretcher) == speed * (double)produced, "%s at %.2f: position %.3f", isaName(isa), speed,
                  btrcTimeStretcherPosition(stretcher));
            CHECK(btrcTimeStretcherLateSteps(stretcher) == 0 && btrcTimeStretcherMostStepsPerCall(stretcher) <= 1,
                  "%s at %.2f: %lld late search steps, at most %d a call", isaName(isa), speed, btrcTimeStretcherLateSteps(stretcher),
                  btrcTimeStretcherMostStepsPerCall(stretcher));
            CHECK(btrcTimeStretcherDroppedFrames(stretcher) == 0, "%s at %.2f: dropped input", isaName(isa), speed);
            long long expectedGrains = (long long)(produced + btrcTimeStretcherHopFrames(stretcher) - 1) / btrcTimeStretcherHopFrames(stretcher);
            CHECK(btrcTimeStretcherGrains(stretcher) == expectedGrains, "%s at %.2f: %lld grains", isaName(isa), speed, btrcTimeStretcherGrains(stretcher));
            float fields[BTRC_PITCH_FIELD_COUNT];
            double worstPitch = 0.0;
            for (int start = 4096; start + 2048 <= produced; start += 7919) {
                btrcPitchDetect(detector, left + start, 2048, fields);
                worstPitch = fmax(worstPitch, fabs(cents(fields[BTRC_PITCH_HZ], 440.0)));
            }
            CHECK(worstPitch <= 5.0, "%s at %.2f: pitch off by %.2f cents", isaName(isa), speed, worstPitch);
            double parity = 0.0;
            double identity = 0.0;
            double steepest = 0.0;
            for (int frame = 0; frame < produced; frame++) {
                parity = fmax(parity, fabs(left[frame] - reference[frame]));
                identity = fmax(identity, fabs(left[frame] - 0.5 * sin(2.0 * PI * 440.0 * (double)frame / 48000.0)));
                if (frame > 0) { steepest = fmax(steepest, fabs(left[frame] - left[frame - 1])); }
            }
            CHECK(parity <= 1e-4, "%s at %.2f: differs from scalar by %g", isaName(isa), speed, parity);
            /* A splice that broke the waveform would step further than a 440 Hz
             * sine at 0.5 can in one frame. */
            CHECK(steepest <= 1.02 * 0.5 * 2.0 * PI * 440.0 / 48000.0, "%s at %.2f: a step of %g", isaName(isa), speed, steepest);
            if (speed == 1.0) { CHECK(identity <= 1e-6, "%s at 1: differs from the input by %g", isaName(isa), identity); }
            if (!inverted && isa != BTRC_DSP_ISA_SCALAR && speedIndex == 1) {
                printf("%s: stretch at %.2f within %.2f cents, %lld grains, at most %d search step a call\n", isaName(isa), speed, worstPitch,
                       btrcTimeStretcherGrains(stretcher), btrcTimeStretcherMostStepsPerCall(stretcher));
            }
            btrcTimeStretcherClose(stretcher);
            btrcTimeStretcherClose(scalar);
        }
    }
    /* Blocks of every size up to the maximum and a speed that changes every
     * call: every frame is written and the position is the sum. */
    BtrcTimeStretcher stretcher = btrcTimeStretcherOpen(44100, 3, 512, 4.0, isa);
    int capacity = btrcTimeStretcherCapacityFrames(stretcher);
    float *input = allocateFloats(capacity * 3);
    float *output = allocateFloats(512 * 3);
    double expected = 0.0;
    int missing = 0;
    for (int call = 0; call < 3000; call++) {
        int frames = 1 + (int)((randomSample() + 0.5f) * 511.0f);
        double speed = 0.1 + (double)(randomSample() + 0.5f) * 3.9;
        int needed = btrcTimeStretcherInputNeeded(stretcher, frames, speed);
        for (int index = 0; index < needed * 3; index++) { input[index] = randomSample(); }
        ARM();
        int written = btrcTimeStretcherProcess(stretcher, input, needed, output, frames, speed);
        DISARM();
        if (written != frames) { missing++; }
        expected += speed * (double)written;
        if (call == 1500) {
            ARM();
            btrcTimeStretcherReset(stretcher);
            DISARM();
            expected = 0.0;
        }
    }
    CHECK(missing == 0 && btrcTimeStretcherDroppedFrames(stretcher) == 0, "%s: %d short blocks, %lld dropped frames", isaName(isa), missing,
          btrcTimeStretcherDroppedFrames(stretcher));
    CHECK(fabs(btrcTimeStretcherPosition(stretcher) - expected) <= 1e-6 * expected, "%s: position %.3f, expected %.3f", isaName(isa),
          btrcTimeStretcherPosition(stretcher), expected);
    /* Starved of input it writes what it can and recovers when fed. */
    btrcTimeStretcherReset(stretcher);
    int written = btrcTimeStretcherProcess(stretcher, input, 100, output, 512, 1.0);
    CHECK(written == 0, "%s: wrote %d frames from 100 of input", isaName(isa), written);
    int needed = btrcTimeStretcherInputNeeded(stretcher, 512, 1.0);
    written = btrcTimeStretcherProcess(stretcher, input, needed, output, 512, 1.0);
    CHECK(written == 512, "%s: wrote %d frames once fed", isaName(isa), written);
    /* More input than the buffer holds is dropped and counted. */
    float *flood = allocateFloats(capacity * 3 * 2);
    btrcTimeStretcherProcess(stretcher, flood, capacity * 2, NULL, 0, 1.0);
    CHECK(btrcTimeStretcherDroppedFrames(stretcher) > 0, "%s: a flood dropped nothing", isaName(isa));
    free(flood);
    btrcTimeStretcherClose(stretcher);
    free(input);
    free(output);
    CHECK(btrcTimeStretcherOpen(48000, 0, 512, 4.0, isa) == NULL && btrcTimeStretcherOpen(48000, 2, 512, 9.0, isa) == NULL, "%s: bad options open",
          isaName(isa));
    btrcPitchDetectorClose(detector);
    free(left);
    free(reference);
}

int main(void) {
    int tested = 0;
    for (int isa = 0; isa < BTRC_DSP_ISA_COUNT; isa++) {
        if (!btrcDspIsaAvailable(isa)) { continue; }
        checkFft(isa);
        checkPitch(isa);
        checkStretch(isa);
        tested++;
    }
    CHECK(btrcDspIsaAvailable(btrcDspBestIsa()), "the best table is not available");
#if defined(COUNT_ALLOCATIONS)
    printf("allocations during hot calls: %ld\n", atomic_load(&allocations));
    CHECK(atomic_load(&allocations) == 0, "hot calls allocated");
#endif
    if (failures != 0) {
        fprintf(stderr, "%d of %ld checks failed\n", failures, checks);
        return 1;
    }
    printf("PASS: %ld checks on %d instruction sets, best %s\n", checks, tested, isaName(btrcDspBestIsa()));
    return 0;
}
