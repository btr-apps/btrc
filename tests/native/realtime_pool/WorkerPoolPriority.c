/* Linux SCHED_FIFO priority selection and RLIMIT_RTPRIO fallback for
 * RealtimeWorkerPool workers and btrcRealtimePromoteCurrentThread. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "WorkerPool.h"

#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <sys/resource.h>

#if defined(__linux__)

static _Atomic int simulatedRtprioLimit;
static _Atomic int simulatedCapSysNice;
static _Atomic int setschedCalls;
static _Atomic int setschedSuccesses;
static _Atomic int lastGrantedPriority;
static _Atomic int sawInvalidPriority;
static _Atomic int busSocketCalls;

static void resetCounters(int rtprioLimit, int capSysNice) {
    atomic_store(&simulatedRtprioLimit, rtprioLimit);
    atomic_store(&simulatedCapSysNice, capSysNice);
    atomic_store(&setschedCalls, 0);
    atomic_store(&setschedSuccesses, 0);
    atomic_store(&lastGrantedPriority, 0);
    atomic_store(&sawInvalidPriority, 0);
    atomic_store(&busSocketCalls, 0);
}

int __wrap_pthread_setschedparam(pthread_t thread, int policy, const struct sched_param *param) {
    (void)thread;
    if (policy != SCHED_FIFO || param == NULL) { return EINVAL; }
    int priority = param->sched_priority;
    atomic_fetch_add(&setschedCalls, 1);
    if (priority <= 0) { atomic_store(&sawInvalidPriority, 1); }
    int privileged = atomic_load(&simulatedCapSysNice);
    int limit = atomic_load(&simulatedRtprioLimit);
    if (priority >= 1 && (privileged || (limit > 0 && priority <= limit))) {
        atomic_fetch_add(&setschedSuccesses, 1);
        atomic_store(&lastGrantedPriority, priority);
        return 0;
    }
    return EPERM;
}

#if defined(__GLIBC__)
int __real_getrlimit(__rlimit_resource_t resource, struct rlimit *rlim);
int __wrap_getrlimit(__rlimit_resource_t resource, struct rlimit *rlim)
#else
int __real_getrlimit(int resource, struct rlimit *rlim);
int __wrap_getrlimit(int resource, struct rlimit *rlim)
#endif
{
    if (resource == RLIMIT_RTPRIO && rlim != NULL) {
        int limit = atomic_load(&simulatedRtprioLimit);
        rlim->rlim_cur = (rlim_t)limit;
        rlim->rlim_max = (rlim_t)limit;
        return 0;
    }
    return __real_getrlimit(resource, rlim);
}

int __wrap_socket(int domain, int type, int protocol) {
    (void)domain;
    (void)type;
    (void)protocol;
    atomic_fetch_add(&busSocketCalls, 1);
    errno = ECONNREFUSED;
    return -1;
}

int main(void) {
    /* 1. RLIMIT_RTPRIO permits priority above ALSA (70): prefer 75 directly. */
    resetCounters(95, 0);
    if (btrcRealtimePromoteCurrentThread(1000000LL) != 1) { return 1; }
    if (atomic_load(&lastGrantedPriority) != 75) { return 2; }
    if (atomic_load(&setschedCalls) != 1 || atomic_load(&busSocketCalls) != 0) { return 3; }

    /* 2. RLIMIT_RTPRIO capped at 70: fall back cleanly to 70 without RealtimeKit. */
    resetCounters(70, 0);
    if (btrcRealtimePromoteCurrentThread(1000000LL) != 1) { return 4; }
    if (atomic_load(&lastGrantedPriority) != 70) { return 5; }
    if (atomic_load(&setschedCalls) != 2 || atomic_load(&busSocketCalls) != 0) { return 6; }

    /* 3. RLIMIT_RTPRIO capped below 70 (e.g. 50): clamp cleanly to 50. */
    resetCounters(50, 0);
    if (btrcRealtimePromoteCurrentThread(1000000LL) != 1) { return 7; }
    if (atomic_load(&lastGrantedPriority) != 50) { return 8; }
    if (atomic_load(&setschedCalls) != 2 || atomic_load(&busSocketCalls) != 0) { return 9; }

    /* 4. RLIMIT_RTPRIO == 0 and unprivileged: never retry <= 0, fall through to RealtimeKit. */
    resetCounters(0, 0);
    if (btrcRealtimePromoteCurrentThread(1000000LL) != 0) { return 10; }
    if (atomic_load(&setschedCalls) != 1 || atomic_load(&sawInvalidPriority) != 0) { return 11; }
    if (atomic_load(&busSocketCalls) != 1) { return 12; }

    /* 5. RLIMIT_RTPRIO == 0 with CAP_SYS_NICE: first attempt succeeds at 75. */
    resetCounters(0, 1);
    if (btrcRealtimePromoteCurrentThread(1000000LL) != 1) { return 13; }
    if (atomic_load(&lastGrantedPriority) != 75) { return 14; }
    if (atomic_load(&setschedCalls) != 1 || atomic_load(&busSocketCalls) != 0) { return 15; }

    /* 6. Worker pool threads prefer 75 when RLIMIT_RTPRIO permits it. */
    resetCounters(95, 0);
    BtrcRealtimePool pool = btrcRealtimePoolOpen(2, 1000000LL);
    if (pool == NULL) { return 16; }
    if (btrcRealtimePoolPromotedWorkers(pool) != 2) {
        btrcRealtimePoolClose(pool);
        return 17;
    }
    btrcRealtimePoolClose(pool);
    if (atomic_load(&setschedSuccesses) != 2 || atomic_load(&lastGrantedPriority) != 75 ||
        atomic_load(&busSocketCalls) != 0) {
        return 18;
    }

    /* 7. Worker pool threads clamp cleanly to 70 when RLIMIT_RTPRIO is 70. */
    resetCounters(70, 0);
    pool = btrcRealtimePoolOpen(2, 1000000LL);
    if (pool == NULL) { return 19; }
    if (btrcRealtimePoolPromotedWorkers(pool) != 2) {
        btrcRealtimePoolClose(pool);
        return 20;
    }
    btrcRealtimePoolClose(pool);
    if (atomic_load(&setschedSuccesses) != 2 || atomic_load(&lastGrantedPriority) != 70 ||
        atomic_load(&busSocketCalls) != 0) {
        return 21;
    }

    puts("PASS");
    return 0;
}

#else

int main(void) {
    puts("PASS");
    return 0;
}

#endif
