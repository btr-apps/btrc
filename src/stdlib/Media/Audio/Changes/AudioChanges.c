/* Platform waits and the report counter used by AudioChangesPolicy. */
#if !defined(_WIN32) && !defined(__APPLE__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif
#include "AudioChangesPrivate.h"
#include <stdatomic.h>

static atomic_ullong reports;

static inline unsigned long long audioChangesCount(void) { return atomic_load(&reports); }

#if defined(__EMSCRIPTEN__)
/* A single-threaded page can poll but must never wait. */
static inline void watchEnter(void) {}
static inline void watchLeave(void) {}
static inline void enter(void) {}
static inline void leave(void) {}
static inline void wake(void) {}
static inline void sleepOn(long long milliseconds) { (void)milliseconds; }
static inline long long nowMillis(void) { return -1; }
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
static void wake(void) { pthread_cond_broadcast(&moved); }
static void sleepOn(long long remainingMillis) {
    struct timespec span = {(time_t)(remainingMillis / 1000), (long)(remainingMillis % 1000) * 1000000L};
#if defined(__APPLE__)
    pthread_cond_timedwait_relative_np(&moved, &lock, &span);
#else
    struct timespec until;
    if (clock_gettime(CLOCK_MONOTONIC, &until) != 0) return;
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
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return -1;
    return (long long)now.tv_sec * 1000LL + now.tv_nsec / 1000000L;
}
#endif
#endif

#include "AudioChangesPolicy.generated.h"

static AudioChangeSubscription feed;

int btrcAudioChangesWatch(unsigned long long *seen) {
    watchEnter();
    int result = audioChangeWatch(&feed, seen);
    watchLeave();
    return result;
}

void btrcAudioChangesUnwatch(void) {
    watchEnter();
    audioChangeUnwatch(&feed);
    watchLeave();
}

void btrcAudioChangesReport(void) {
    atomic_fetch_add(&reports, 1);
    enter();
    wake();
    leave();
}

int btrcAudioChangesAwait(unsigned long long *seen, int timeoutMillis) {
    return audioChangeAwait(seen, timeoutMillis);
}
