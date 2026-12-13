/* The report count and the wait on it. The platform files register the
 * listeners that call btrcAudioChangesReport. */
#if !defined(_WIN32) && !defined(__APPLE__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include "AudioChangesPrivate.h"
#include <stdatomic.h>

static atomic_ullong reports;

#if defined(__EMSCRIPTEN__)

/* One thread: a wait would only stall the page, so it checks and returns. */
static int watchers, started;

int btrcAudioChangesWatch(unsigned long long *seen) {
    if (seen) *seen = atomic_load(&reports);
    if (watchers++ == 0) started = btrcPlatformAudioChangesStart();
    return started;
}

void btrcAudioChangesUnwatch(void) {
    if (watchers > 0 && --watchers == 0 && started) {
        btrcPlatformAudioChangesStop();
        started = 0;
    }
}

void btrcAudioChangesReport(void) { atomic_fetch_add(&reports, 1); }

int btrcAudioChangesAwait(unsigned long long *seen, int timeoutMillis) {
    (void)timeoutMillis;
    if (!seen) return 0;
    unsigned long long now = atomic_load(&reports);
    if (now == *seen) return 0;
    *seen = now;
    return 1;
}

#else

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
static SRWLOCK lock = SRWLOCK_INIT, watchLock = SRWLOCK_INIT;
static void watchEnter(void) { AcquireSRWLockExclusive(&watchLock); }
static void watchLeave(void) { ReleaseSRWLockExclusive(&watchLock); }
static CONDITION_VARIABLE moved = CONDITION_VARIABLE_INIT;
static void enter(void) { AcquireSRWLockExclusive(&lock); }
static void leave(void) { ReleaseSRWLockExclusive(&lock); }
static void wake(void) { WakeAllConditionVariable(&moved); }
/* Returns once woken or after the remaining time; the caller rechecks. */
static void sleepOn(long long remainingMillis) {
    SleepConditionVariableSRW(&moved, &lock, (DWORD)remainingMillis, 0);
}
static long long nowMillis(void) { return (long long)GetTickCount64(); }
#else
#include <pthread.h>
#include <time.h>
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER, watchLock = PTHREAD_MUTEX_INITIALIZER;
static void watchEnter(void) { pthread_mutex_lock(&watchLock); }
static void watchLeave(void) { pthread_mutex_unlock(&watchLock); }
static pthread_cond_t moved;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static void prepare(void) {
    pthread_condattr_t attributes;
    pthread_condattr_init(&attributes);
#if !defined(__APPLE__)
    pthread_condattr_setclock(&attributes, CLOCK_MONOTONIC);
#endif
    pthread_cond_init(&moved, &attributes);
    pthread_condattr_destroy(&attributes);
}
static void enter(void) {
    pthread_once(&once, prepare);
    pthread_mutex_lock(&lock);
}
static void leave(void) { pthread_mutex_unlock(&lock); }
static void wake(void) {
    pthread_once(&once, prepare);
    pthread_mutex_lock(&lock);
    pthread_cond_broadcast(&moved);
    pthread_mutex_unlock(&lock);
}
static void sleepOn(long long remainingMillis) {
    struct timespec span = {(time_t)(remainingMillis / 1000), (long)(remainingMillis % 1000) * 1000000L};
#if defined(__APPLE__)
    pthread_cond_timedwait_relative_np(&moved, &lock, &span);
#else
    struct timespec until;
    clock_gettime(CLOCK_MONOTONIC, &until);
    until.tv_sec += span.tv_sec;
    until.tv_nsec += span.tv_nsec;
    if (until.tv_nsec >= 1000000000L) {
        until.tv_sec++;
        until.tv_nsec -= 1000000000L;
    }
    pthread_cond_timedwait(&moved, &lock, &until);
#endif
}
static long long nowMillis(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (long long)now.tv_sec * 1000LL + now.tv_nsec / 1000000L;
}
#endif

/* Watching has its own lock: a listener may report while the platform
 * registers or removes it, and a report takes only the wait's lock. */
static int watchers, started;

int btrcAudioChangesWatch(unsigned long long *seen) {
    watchEnter();
    if (seen) *seen = atomic_load(&reports);
    if (watchers++ == 0) started = btrcPlatformAudioChangesStart();
    int result = started;
    watchLeave();
    return result;
}

void btrcAudioChangesUnwatch(void) {
    watchEnter();
    if (watchers > 0 && --watchers == 0 && started) {
        btrcPlatformAudioChangesStop();
        started = 0;
    }
    watchLeave();
}

#if defined(_WIN32)
void btrcAudioChangesReport(void) {
    atomic_fetch_add(&reports, 1);
    enter();
    wake();
    leave();
}
#else
void btrcAudioChangesReport(void) {
    atomic_fetch_add(&reports, 1);
    wake();
}
#endif

int btrcAudioChangesAwait(unsigned long long *seen, int timeoutMillis) {
    if (!seen) return 0;
    unsigned long long now = atomic_load(&reports);
    if (now != *seen || timeoutMillis <= 0) {
        if (now == *seen) return 0;
        *seen = now;
        return 1;
    }
    long long deadline = nowMillis() + timeoutMillis;
    enter();
    for (;;) {
        now = atomic_load(&reports);
        long long remaining = deadline - nowMillis();
        if (now != *seen || remaining <= 0) break;
        sleepOn(remaining);
    }
    leave();
    if (now == *seen) return 0;
    *seen = now;
    return 1;
}

#endif
