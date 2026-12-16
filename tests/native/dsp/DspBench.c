/* Independent direct baselines for the kernels in DspBench.btrc.
 *
 * Each line is the median time of one call over several timed trials, in
 * microseconds. The baselines are the direct forms the kernels replace: an
 * O(n^2) DFT, the O(window * lag) autocorrelation and YIN difference
 * function, and the transport's WSOLA lag search, which runs whole in the
 * callback that needs the next grain. "short" runs each body once, to check
 * the program in a test; "cpu" times by the thread's CPU clock instead of the
 * monotonic one, for a machine under other load. */

#define _POSIX_C_SOURCE 199309L
#if defined(__APPLE__)
#define _DARWIN_C_SOURCE
#endif

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define PI 3.14159265358979323846
#define RATE 48000
#define WINDOW 2048
#define MAX_LAG 800
#define TRIALS 9

static int quick;
/* With "cpu", the clock is the thread's CPU time, for a loaded machine. */
static int cpuClock;
static volatile float sink;

static double nowNanoseconds(void) {
    struct timespec time;
    if (cpuClock) {
        clock_gettime(CLOCK_THREAD_CPUTIME_ID, &time);
        return (double)time.tv_sec * 1e9 + (double)time.tv_nsec;
    }
#if defined(CLOCK_MONOTONIC_RAW)
    /* Nanosecond resolution on macOS, where CLOCK_MONOTONIC has microseconds. */
    clock_gettime(CLOCK_MONOTONIC_RAW, &time);
#else
    clock_gettime(CLOCK_MONOTONIC, &time);
#endif
    return (double)time.tv_sec * 1e9 + (double)time.tv_nsec;
}

static int compareDoubles(const void *left, const void *right) {
    double a = *(const double *)left;
    double b = *(const double *)right;
    return (a > b) - (a < b);
}

typedef void (*Body)(void *context);

/* The median over TRIALS of the mean time of one call, in microseconds. */
static double measure(Body body, void *context, int repeats) {
    double trials[TRIALS];
    int count = quick ? 1 : TRIALS;
    if (quick) { repeats = 1; }
    body(context);
    for (int trial = 0; trial < count; trial++) {
        double start = nowNanoseconds();
        for (int repeat = 0; repeat < repeats; repeat++) { body(context); }
        trials[trial] = (nowNanoseconds() - start) / (double)repeats / 1000.0;
    }
    qsort(trials, (size_t)count, sizeof(double), compareDoubles);
    return trials[count / 2];
}

static float tone[4 * WINDOW];
static float spectrum[2 * (2 * WINDOW + 1)];
static float work[4 * WINDOW];
static float cosines[WINDOW];
static float sines[WINDOW];

/* The direct real DFT: n/2 + 1 bins of n multiply-adds each. */
static void naiveDft(void *context) {
    (void)context;
    for (int k = 0; k <= WINDOW / 2; k++) {
        float re = 0.0f;
        float im = 0.0f;
        for (int j = 0; j < WINDOW; j++) {
            int turn = (k * j) & (WINDOW - 1);
            re += tone[j] * cosines[turn];
            im -= tone[j] * sines[turn];
        }
        spectrum[2 * k] = re;
        spectrum[2 * k + 1] = im;
    }
    sink = spectrum[2];
}

/* The direct autocorrelation over lags 0 to MAX_LAG + 1, as MPM needs it. */
static void naiveAutocorrelation(void *context) {
    (void)context;
    for (int tau = 0; tau <= MAX_LAG + 1; tau++) {
        float sum = 0.0f;
        for (int j = 0; j + tau < WINDOW; j++) { sum += tone[j] * tone[j + tau]; }
        work[tau] = sum;
    }
    sink = work[100];
}

/* YIN's difference function and its cumulative mean normalization by the
 * direct sum, as CPUDSP.computeYinCmndf computes it (without its per-call
 * allocation and channel mixing). */
static void naiveYin(void *context) {
    (void)context;
    int span = WINDOW - MAX_LAG - 2;
    float running = 0.0f;
    for (int tau = 1; tau <= MAX_LAG + 1; tau++) {
        float sum = 0.0f;
        for (int j = 0; j < span; j++) {
            float delta = tone[j] - tone[j + tau];
            sum += delta * delta;
        }
        running += sum;
        work[tau] = running > 0.0f ? sum * (float)tau / running : 1.0f;
    }
    sink = work[100];
}

/* The transport's lag search (RealtimeClipTransportRuntime's FindBestLag)
 * over a hop of 1008 and a radius of 504 at 48 kHz: every second lag on every
 * fourth sample, then a refinement around the best. */
#define HOP 1008
#define RADIUS 504

static void transportEvaluate(const float *reference, const float *search, int offset, int lag, int decimate, double *numerator, double *denominator) {
    double dot = 0.0;
    double energy = 0.0;
    int step = decimate ? 4 : 1;
    for (int i = 0; i < HOP; i += step) {
        double a = (double)reference[i];
        double b = (double)search[offset + i];
        dot += a * b;
        energy += b * b;
    }
    double penalty = 0.02 * (double)(lag < 0 ? -lag : lag) / (double)RADIUS;
    if (energy <= 1e-12) {
        *numerator = -penalty;
        *denominator = 1.0;
        return;
    }
    *numerator = dot >= 0.0 ? dot * dot * (1.0 - penalty) : -dot * dot * (1.0 + penalty);
    *denominator = energy;
}

static int transportSearch(int coarse) {
    const float *reference = tone;
    const float *search = tone + 300;
    int best = 0;
    double bestNumerator = 0.0;
    double bestDenominator = 1.0;
    int have = 0;
    int step = coarse ? 2 : 1;
    for (int lag = -RADIUS; lag <= RADIUS; lag += step) {
        double numerator;
        double denominator;
        transportEvaluate(reference, search, lag + RADIUS, lag, coarse, &numerator, &denominator);
        if (!have || numerator * bestDenominator > bestNumerator * denominator) {
            have = 1;
            best = lag;
            bestNumerator = numerator;
            bestDenominator = denominator;
        }
    }
    if (coarse) {
        have = 0;
        for (int lag = best - 2; lag <= best + 2; lag++) {
            if (lag < -RADIUS || lag > RADIUS) { continue; }
            double numerator;
            double denominator;
            transportEvaluate(reference, search, lag + RADIUS, lag, 0, &numerator, &denominator);
            if (!have || numerator * bestDenominator > bestNumerator * denominator) {
                have = 1;
                best = lag;
                bestNumerator = numerator;
                bestDenominator = denominator;
            }
        }
    }
    return best;
}

static void transportCoarseSearch(void *context) {
    (void)context;
    sink = (float)transportSearch(1);
}

static void transportFullSearch(void *context) {
    (void)context;
    sink = (float)transportSearch(0);
}

static void report(const char *what, double microseconds) {
    printf("%-10s %-44s %10.2f us\n", "direct", what, microseconds);
}

int main(int argc, char **argv) {
    quick = argc > 1 && strcmp(argv[1], "short") == 0;
    cpuClock = argc > 1 && strcmp(argv[1], "cpu") == 0;
    for (int index = 0; index < 4 * WINDOW; index++) {
        double time = (double)index / RATE;
        tone[index] = (float)(0.4 * sin(2.0 * PI * 196.0 * time) + 0.2 * sin(2.0 * PI * 392.0 * time + 0.5) + 0.05 * sin(2.0 * PI * 1500.0 * time));
    }
    for (int index = 0; index < WINDOW; index++) {
        cosines[index] = (float)cos(2.0 * PI * index / WINDOW);
        sines[index] = (float)sin(2.0 * PI * index / WINDOW);
    }
    printf("clock: %s\n", cpuClock ? "thread CPU time" : "monotonic");
    report("real DFT, 2048 points", measure(naiveDft, NULL, 3));
    report("autocorrelation, 2048 window, 802 lags", measure(naiveAutocorrelation, NULL, 20));
    report("YIN difference + CMNDF, 2048 window, 801 lags", measure(naiveYin, NULL, 10));
    report("WSOLA lag search (coarse), hop 1008, +-504", measure(transportCoarseSearch, NULL, 50));
    report("WSOLA lag search (every lag), hop 1008, +-504", measure(transportFullSearch, NULL, 5));
    printf("PASS: benchmarks ran\n");
    return 0;
}
