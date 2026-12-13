/* Keep one task alive across the caller's 1 ns timeout. Stop another worker
 * inside the platform wait, after it has run graph tasks. The old context
 * must remain live for the first worker but be reclaimable while the second
 * worker is parked. The callback's probes must not enter the platform. */
#include "WorkerPool.h"
#include "WorkerPoolPlatform.h"

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>

#define CHECK(test) do { if (!(test)) { fprintf(stderr, "line %d: %s\n", __LINE__, #test); abort(); } } while (0)

static _Thread_local int probing;
static _Thread_local int parking;
static atomic_int owner;
static atomic_int pinned;
static atomic_int parked;
static atomic_int finishTask;
static atomic_int releaseWait;

long long __real_btrcRealtimePlatformNow(void);
void __real_btrcRealtimePlatformSleep(long long nanoseconds);
void __real_btrcRealtimePlatformWake(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, int count);
void __real_btrcRealtimePlatformWait(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, uint32_t expected, long long timeout);

static void awaitFlag(atomic_int *flag) {
    long long end = __real_btrcRealtimePlatformNow() + 5000000000LL;
    while (!atomic_load(flag)) {
        CHECK(__real_btrcRealtimePlatformNow() < end);
        __real_btrcRealtimePlatformSleep(50000LL);
    }
}

long long __wrap_btrcRealtimePlatformNow(void) {
    CHECK(!probing);
    return __real_btrcRealtimePlatformNow();
}

void __wrap_btrcRealtimePlatformSleep(long long nanoseconds) {
    CHECK(!probing);
    __real_btrcRealtimePlatformSleep(nanoseconds);
}

void __wrap_btrcRealtimePlatformWake(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, int count) {
    CHECK(!probing);
    __real_btrcRealtimePlatformWake(platform, word, count);
}

void __wrap_btrcRealtimePlatformWait(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, uint32_t expected, long long timeout) {
    CHECK(!probing);
    if (parking) {
        parking = 0;
        atomic_store(&parked, 1);
        awaitFlag(&releaseWait);
        return;
    }
    __real_btrcRealtimePlatformWait(platform, word, expected, timeout);
}

static int idle(BtrcRealtimePool pool) {
    probing = 1;
    int value = btrcRealtimePoolIsIdle(pool);
    probing = 0;
    return value;
}

static int zeroWait(BtrcRealtimePool pool) {
    probing = 1;
    int value = btrcRealtimePoolWaitIdle(pool, 0);
    probing = 0;
    return value;
}

typedef struct Scratch {
    BtrcRealtimePool pool;
    int bank;
    int result;
} Scratch;

static void render(void *opaque, int task, int worker) {
    Scratch *scratch = opaque;
    CHECK(task < 12);
    CHECK(!idle(scratch->pool));
    if (worker == 0) {
        atomic_store(&owner, 1);
        awaitFlag(&parked);
    } else if (!atomic_exchange(&pinned, 1)) {
        awaitFlag(&finishTask);
        scratch->result = scratch->bank;
    } else {
        awaitFlag(&owner);
        parking = 1;
    }
}

static void checkLease(BtrcRealtimePool pool) {
    BtrcRealtimeGraph graph = btrcRealtimeGraphOpen(13);
    CHECK(graph != NULL);
    for (int i = 0; i < 12; i++) {
        CHECK(btrcRealtimeGraphDepend(graph, 12, i) == BTRC_REALTIME_GRAPH_OK);
    }
    CHECK(btrcRealtimeGraphSeal(graph) == BTRC_REALTIME_GRAPH_OK);
    Scratch *scratch = malloc(sizeof *scratch);
    CHECK(scratch != NULL);
    *scratch = (Scratch){pool, 901, 0};
    CHECK(btrcRealtimePoolRun(pool, graph, -1, render, scratch, 1LL) == BTRC_REALTIME_RUN_TIMED_OUT);
    CHECK(atomic_load(&pinned) && atomic_load(&parked));
    for (int i = 0; i < 1024; i++) { CHECK(!idle(pool) && !zeroWait(pool)); }
    atomic_store(&finishTask, 1);
    long long end = __real_btrcRealtimePlatformNow() + 2000000000LL;
    while (!idle(pool)) {
        CHECK(__real_btrcRealtimePlatformNow() < end);
        __real_btrcRealtimePlatformSleep(50000LL);
    }
    CHECK(scratch->result == 901);
    free(scratch);
    btrcRealtimeGraphClose(graph);
    atomic_store(&releaseWait, 1);
}

int main(void) {
    CHECK(idle(NULL) && zeroWait(NULL));
    BtrcRealtimePool pool = btrcRealtimePoolOpen(2, 2666667LL);
    CHECK(pool != NULL && btrcRealtimePoolWorkers(pool) == 2);
    checkLease(pool);
    btrcRealtimePoolClose(pool);
    puts("PASS");
    return 0;
}
