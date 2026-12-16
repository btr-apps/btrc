/* The worker pool on Linux and Android: pthreads, futex waits, and realtime
 * scheduling.
 *
 * Linux: a worker asks for SCHED_FIFO at priority 75 (above the stdlib's ALSA
 * device thread at 70 so fan-out DSP render workers are not preempted by or
 * tied below the audio callback thread), clamping to RLIMIT_RTPRIO when the
 * limit permits realtime scheduling below 75. Workers it refused are promoted
 * through RealtimeKit when the system runs it, at the highest priority the
 * service allows. SCHED_FIFO has no period, so the pool's period only bounds
 * how long idle workers spin. Linux has no audio workgroup: the workgroup
 * calls report none.
 *
 * Android: an app may not use SCHED_FIFO (AAudio gives its own callback thread
 * realtime scheduling), so a worker takes the urgent-audio nice level, -19.
 * When the device period is known the pool opens an ADPF performance hint
 * session over its workers (Android 13 and later, loaded at run time) with the
 * period as the target, and worker 1 reports each period's measured duration
 * while it is idle, off the audio thread.
 *
 * RLIMIT_RTTIME: Linux kills a realtime thread that uses more CPU time than
 * the hard limit without blocking, and sends SIGXCPU at the soft limit first.
 * RealtimeKit requires a finite limit. A worker therefore blocks for a moment
 * whenever it has run 10 ms without sleeping, however busy
 * the pool is. Opening a pool installs a SIGXCPU handler when the signal still
 * has its default action, and sets a finite soft limit (half the hard one, or
 * 200 ms when the hard one is infinite). The handler moves the
 * thread that overran to SCHED_OTHER instead of letting the process die, and
 * the pool then counts that worker as no longer realtime. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "../Native/WorkerPool.h"
#include "../Native/WorkerPoolPlatform.h"

#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <linux/futex.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#if defined(__ANDROID__)
#include <dlfcn.h>
#else
#include "../Linux/RealtimeKit.h"
#endif
#include <stdbool.h>

static inline int pxSetFifo(int priority);
static inline int pxAllowed(void);
struct WorkerPriority;
static inline struct WorkerPriority pxGetNice(int tid);
static inline int pxSetNice(int tid, int priority);
static inline int pxGrant(int* ids, int count, int priority, int* promoted);
static inline long long pxFrequency(int cpu);
static inline int pxNap(int nanoseconds);
static inline int pxRealtime(void);

struct WorkerSleep;
static inline struct WorkerSleep wtNap(struct WorkerSleep duration);
static inline int wtCreate(BtrcRealtimePlatform *platform, int slot, struct WorkerThreadStart *start);
static inline void wtJoin(BtrcRealtimePlatform *platform, int slot);
static inline void wtWake(BtrcRealtimePlatform *platform, void *word, int count);

#include "WorkerThreadsPolicy.generated.h"

_Static_assert(WORKER_THREADS == BTRC_REALTIME_MAX_WORKERS, "worker slot capacity");

#if defined(__ANDROID__)
#define BTRC_WORKER_ANDROID true
#else
#define BTRC_WORKER_ANDROID false
#endif

#if defined(__ANDROID__)
typedef void *(*HintManagerGet)(void);
typedef void *(*HintSessionCreate)(void *manager, const int32_t *threadIds, size_t count, int64_t targetNanoseconds);
typedef int (*HintSessionReport)(void *session, int64_t actualNanoseconds);
typedef void (*HintSessionClose)(void *session);
#endif

struct BtrcRealtimePlatform {
    WorkerThreads roster;
    /* Published with each startup flag. RealtimeKit and ADPF take a dense array. */
    int threadIds[WORKER_THREADS];
#if defined(__ANDROID__)
    void *hintLibrary;
    _Atomic(void *) hintSession;
    HintSessionReport report;
    HintSessionClose closeSession;
    long long periodStart;
    _Atomic long long unreported;
#endif
    pthread_t threads[];
};

static long long readClock(clockid_t clockId) {
    struct timespec now;
    if (clock_gettime(clockId, &now) != 0) { return 0; }
    return (long long)now.tv_sec * 1000000000LL + (long long)now.tv_nsec;
}

long long btrcRealtimePlatformNow(void) { return readClock(CLOCK_MONOTONIC); }
long long btrcRealtimeMonotonicNanoseconds(void) { return btrcRealtimePlatformNow(); }
long long btrcRealtimeCpuNanoseconds(int process) {
    return readClock(process ? CLOCK_PROCESS_CPUTIME_ID : CLOCK_THREAD_CPUTIME_ID);
}

static inline WorkerSleep wtNap(WorkerSleep duration) {
    struct timespec nap = {(time_t)duration.seconds, (long)duration.nanoseconds};
    if (nanosleep(&nap, &nap) != 0 && errno == EINTR) {
        return (WorkerSleep){(long long)nap.tv_sec, (int)nap.tv_nsec};
    }
    return (WorkerSleep){0};
}

void btrcRealtimePlatformSleep(long long nanoseconds) { workerThreadSleep(nanoseconds); }

static int currentThreadId(void) { return (int)syscall(SYS_gettid); }

static _Thread_local long long lastBlocked;

#if !defined(__ANDROID__)
static _Atomic long long cpuLimitDemotions;
static _Atomic long long guardedSoftLimit;
static pthread_once_t cpuLimitHandlerOnce = PTHREAD_ONCE_INIT;
static int cpuLimitHandlerInstalled;

static void onCpuLimit(int signal) {
    (void)signal;
    int saved = errno;
    int policy = sched_getscheduler(0);
    if (policy == SCHED_FIFO || policy == SCHED_RR) {
        struct sched_param parameters;
        memset(&parameters, 0, sizeof parameters);
        if (sched_setscheduler(0, SCHED_OTHER, &parameters) == 0) {
            atomic_fetch_add_explicit(&cpuLimitDemotions, 1LL, memory_order_relaxed);
        }
    }
    /* Sending SIGXCPU raised the process's soft limit by a second; lower it
     * again so the next overrun is also warned before the hard limit. */
    long long soft = atomic_load_explicit(&guardedSoftLimit, memory_order_relaxed);
    struct rlimit limit;
    if (soft > 0 && getrlimit(RLIMIT_RTTIME, &limit) == 0 && limit.rlim_cur != (rlim_t)soft) {
        limit.rlim_cur = (rlim_t)soft;
        setrlimit(RLIMIT_RTTIME, &limit);
    }
    errno = saved;
}

static void installCpuLimitHandler(void) {
    struct sigaction current;
    if (sigaction(SIGXCPU, NULL, &current) != 0 || (current.sa_flags & SA_SIGINFO) != 0 || current.sa_handler != SIG_DFL) {
        return;
    }
    struct sigaction handler;
    memset(&handler, 0, sizeof handler);
    handler.sa_handler = onCpuLimit;
    sigemptyset(&handler.sa_mask);
    handler.sa_flags = SA_RESTART;
    if (sigaction(SIGXCPU, &handler, NULL) == 0) { cpuLimitHandlerInstalled = 1; }
}

/* Installs the handler once, then keeps the soft limit finite and below the
 * hard one. Without our handler, a soft limit would only make SIGXCPU kill the
 * process sooner, so the limit is left alone. */
static void guardCpuLimit(void) {
    pthread_once(&cpuLimitHandlerOnce, installCpuLimitHandler);
    if (!cpuLimitHandlerInstalled) { return; }
    struct rlimit limit;
    if (getrlimit(RLIMIT_RTTIME, &limit) != 0) { return; }
    rlim_t soft = (rlim_t)posixLimit((uint64_t)limit.rlim_cur, (uint64_t)limit.rlim_max, (uint64_t)RLIM_INFINITY);
    if (soft != limit.rlim_cur) {
        limit.rlim_cur = soft;
        if (setrlimit(RLIMIT_RTTIME, &limit) != 0) { return; }
    }
    atomic_store_explicit(&guardedSoftLimit, (long long)limit.rlim_cur, memory_order_relaxed);
}
#endif

static inline int pxSetFifo(int priority) {
    struct sched_param parameters = {0};
    parameters.sched_priority = priority;
    return pthread_setschedparam(pthread_self(), SCHED_FIFO, &parameters) == 0;
}

static inline int pxAllowed(void) {
#if defined(RLIMIT_RTPRIO)
    struct rlimit limit;
    if (getrlimit(RLIMIT_RTPRIO, &limit) == 0 && limit.rlim_cur != RLIM_INFINITY && limit.rlim_cur <= (rlim_t)INT_MAX) {
        return (int)limit.rlim_cur;
    }
#endif
    return 0;
}

static inline WorkerPriority pxGetNice(int tid) {
    errno = 0;
    int priority = getpriority(PRIO_PROCESS, (id_t)tid);
    return (WorkerPriority){priority, errno == 0};
}

static inline int pxSetNice(int tid, int priority) {
    return setpriority(PRIO_PROCESS, (id_t)tid, priority) == 0;
}

static inline int pxGrant(int *ids, int count, int priority, int *promoted) {
#if defined(__ANDROID__)
    (void)ids;
    (void)count;
    (void)priority;
    (void)promoted;
    return 0;
#else
    guardCpuLimit();
    int granted = btrcRealtimeKitPromote(ids, count, priority, promoted);
    guardCpuLimit();
    return granted;
#endif
}

static _Thread_local PosixDriver driver;

int btrcRealtimeDemoteCurrentThread(void) {
#if defined(__ANDROID__)
    if (!posixRestore(&driver, currentThreadId())) { return 0; }
#endif
    struct sched_param normal = {0};
    return pthread_setschedparam(pthread_self(), SCHED_OTHER, &normal) == 0;
}

int btrcRealtimePlatformPromoteCurrent(long long periodNanoseconds) {
    (void)periodNanoseconds;
    return posixPromote(&driver, currentThreadId(), BTRC_WORKER_ANDROID,
                        sched_get_priority_min(SCHED_FIFO), sched_get_priority_max(SCHED_FIFO));
}

static inline long long pxFrequency(int cpu) {
    char path[96];
    snprintf(path, sizeof path, "/sys/devices/system/cpu/cpu%d/cpufreq/cpuinfo_max_freq", cpu);
    FILE *file = fopen(path, "r");
    if (file == NULL) { return 0; }
    long frequency = 0;
    int readCount = fscanf(file, "%ld", &frequency);
    fclose(file);
    return readCount == 1 ? (long long)frequency : 0;
}

int btrcRealtimePlatformPerformanceCores(void) {
    return posixCores((int)sysconf(_SC_NPROCESSORS_ONLN));
}

BtrcRealtimePlatform *btrcRealtimePlatformOpen(int workers, long long periodNanoseconds) {
#if !defined(__ANDROID__)
    guardCpuLimit();
#endif
    BtrcRealtimePlatform *platform = workerThreadStorage(workers, sizeof *platform, sizeof(pthread_t));
    if (platform == NULL) { return NULL; }
#if defined(__ANDROID__)
    atomic_init(&platform->hintSession, NULL);
    atomic_init(&platform->unreported, 0LL);
#endif
    platform->roster = workerThreads(workers, periodNanoseconds);
    return platform;
}

void btrcRealtimePlatformClose(BtrcRealtimePlatform *platform) {
    if (platform == NULL) { return; }
#if defined(__ANDROID__)
    void *session = atomic_load_explicit(&platform->hintSession, memory_order_acquire);
    if (session != NULL) { platform->closeSession(session); }
    if (platform->hintLibrary != NULL) { dlclose(platform->hintLibrary); }
#endif
    free(platform);
}

static inline int wtCreate(BtrcRealtimePlatform *platform, int slot, struct WorkerThreadStart *start) {
    return pthread_create(&platform->threads[slot], NULL, start->entry, start->argument);
}

static inline void wtJoin(BtrcRealtimePlatform *platform, int slot) {
    pthread_join(platform->threads[slot], NULL);
}

int btrcRealtimePlatformStart(BtrcRealtimePlatform *platform, int index, void *(*entry)(void *), void *argument) {
    struct WorkerThreadStart start = {entry, argument};
    return workerThreadStart(&platform->roster, platform, index, &start);
}

void btrcRealtimePlatformJoin(BtrcRealtimePlatform *platform, int index) {
    workerThreadJoin(&platform->roster, platform, index);
}

int btrcRealtimePlatformWorkerBegin(BtrcRealtimePlatform *platform, int index) {
    char name[16];
    snprintf(name, sizeof name, "btrc-rt-%d", index);
    pthread_setname_np(pthread_self(), name);
    platform->threadIds[index - 1] = currentThreadId();
    return posixPromote(NULL, platform->threadIds[index - 1], BTRC_WORKER_ANDROID,
                        sched_get_priority_min(SCHED_FIFO), sched_get_priority_max(SCHED_FIFO));
}

void btrcRealtimePlatformWorkerEnd(BtrcRealtimePlatform *platform, int index) {
    (void)platform;
    (void)index;
}

void btrcRealtimePlatformAfterStart(BtrcRealtimePlatform *platform, int workers, int *promoted) {
#if defined(__ANDROID__)
    (void)promoted;
    if (!posixHintEnabled(workers, platform->roster.period)) { return; }
    platform->hintLibrary = dlopen("libandroid.so", RTLD_NOW | RTLD_LOCAL);
    if (platform->hintLibrary == NULL) { return; }
    /* dlsym returns an object pointer; ISO C has no cast from it to a function
     * pointer, so the bits are copied. */
    void *symbols[4] = {
        dlsym(platform->hintLibrary, "APerformanceHint_getManager"),
        dlsym(platform->hintLibrary, "APerformanceHint_createSession"),
        dlsym(platform->hintLibrary, "APerformanceHint_reportActualWorkDuration"),
        dlsym(platform->hintLibrary, "APerformanceHint_closeSession"),
    };
    if (symbols[0] == NULL || symbols[1] == NULL || symbols[2] == NULL || symbols[3] == NULL) { return; }
    HintManagerGet getManager;
    HintSessionCreate createSession;
    memcpy(&getManager, &symbols[0], sizeof getManager);
    memcpy(&createSession, &symbols[1], sizeof createSession);
    memcpy(&platform->report, &symbols[2], sizeof platform->report);
    memcpy(&platform->closeSession, &symbols[3], sizeof platform->closeSession);
    void *manager = getManager();
    if (manager != NULL) {
        void *session = createSession(manager, platform->threadIds, (size_t)workers, (int64_t)platform->roster.period);
        /* Worker one may already be idle. Publish the report function with the session. */
        atomic_store_explicit(&platform->hintSession, session, memory_order_release);
    }
#else
    posixGrant(platform->threadIds, workers, promoted);
#endif
}

void btrcRealtimePlatformWorkerIdle(BtrcRealtimePlatform *platform, int index) {
#if defined(__ANDROID__)
    if (index != 1) { return; }
    void *session = atomic_load_explicit(&platform->hintSession, memory_order_acquire);
    if (session == NULL) { return; }
    long long duration = atomic_exchange_explicit(&platform->unreported, 0LL, memory_order_acquire);
    if (duration > 0) { platform->report(session, (int64_t)duration); }
#else
    (void)platform;
    (void)index;
#endif
}

/* EAGAIN means the word had changed and the thread never slept. */
static inline int waitWord(void *word, uint32_t expected, long long nanoseconds) {
    WorkerSleep duration = workerSleepTime(nanoseconds);
    struct timespec timeout = {(time_t)duration.seconds, duration.nanoseconds};
    return syscall(SYS_futex, word, FUTEX_WAIT_PRIVATE, expected, &timeout, NULL, 0) == 0 || errno == ETIMEDOUT;
}

static inline int pxNap(int nanoseconds) {
    uint32_t never = 0u;
    return waitWord(&never, 0u, nanoseconds);
}

void btrcRealtimePlatformWait(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, uint32_t expected, long long timeoutNanoseconds) {
    (void)platform;
    if (waitWord(word, expected, timeoutNanoseconds)) { lastBlocked = btrcRealtimePlatformNow(); }
}

void btrcRealtimePlatformWorkerYield(BtrcRealtimePlatform *platform, long long now) {
    (void)platform;
    lastBlocked = posixYield(lastBlocked, now);
}

static inline int pxRealtime(void) {
    int policy = sched_getscheduler(0);
    return policy == SCHED_FIFO || policy == SCHED_RR;
}

int btrcRealtimePlatformWorkerRealtime(BtrcRealtimePlatform *platform) {
    (void)platform;
#if defined(__ANDROID__)
    return 1;
#else
    static _Thread_local long long seenDemotions;
    long long demotions = atomic_load_explicit(&cpuLimitDemotions, memory_order_relaxed);
    int realtime = posixCheck(seenDemotions, demotions);
    seenDemotions = demotions;
    return realtime;
#endif
}

static inline void wtWake(BtrcRealtimePlatform *platform, void *word, int count) {
    (void)platform;
    syscall(SYS_futex, word, FUTEX_WAKE_PRIVATE, count, NULL, NULL, 0);
}

void btrcRealtimePlatformWake(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, int count) {
    workerThreadWake(platform, word, count, platform->roster.capacity, WORKER_FUTEX);
}

int btrcRealtimePlatformUseDevice(BtrcRealtimePlatform *platform, const char *deviceId) {
    (void)platform;
    (void)deviceId;
    return 0;
}

int btrcRealtimePlatformUseInterval(BtrcRealtimePlatform *platform) {
    (void)platform;
    return 0;
}

void btrcRealtimePlatformClearWorkgroup(BtrcRealtimePlatform *platform) { (void)platform; }

int btrcRealtimePlatformWorkgroupKind(BtrcRealtimePlatform *platform) {
    (void)platform;
    return BTRC_REALTIME_WORKGROUP_NONE;
}

void btrcRealtimePlatformPeriodBegin(BtrcRealtimePlatform *platform, long long now) {
#if defined(__ANDROID__)
    platform->periodStart = now;
#else
    (void)platform;
    (void)now;
#endif
}

void btrcRealtimePlatformPeriodEnd(BtrcRealtimePlatform *platform, long long now) {
#if defined(__ANDROID__)
    if (atomic_load_explicit(&platform->hintSession, memory_order_acquire) != NULL) {
        long long duration = posixDuration(platform->periodStart, now);
        if (duration > 0) { atomic_store_explicit(&platform->unreported, duration, memory_order_release); }
    }
#else
    (void)platform;
    (void)now;
#endif
}
