/* A failed monotonic clock must not turn a timed callback into an
 * unbounded wait. Only fail the calling thread's clock, after pool open. */
#include "WorkerPool.h"
#include <stdatomic.h>
#include <stdio.h>

static _Thread_local int failClock;
long long __real_btrcRealtimePlatformNow(void);

long long __wrap_btrcRealtimePlatformNow(void) {
    return failClock ? 0 : __real_btrcRealtimePlatformNow();
}

static void count(void *raw, int task, int worker) {
    (void)task;
    (void)worker;
    atomic_fetch_add((atomic_int *)raw, 1);
}

int main(void) {
    BtrcRealtimePool pool = btrcRealtimePoolOpen(1, 2666667LL);
    BtrcRealtimeGraph graph = btrcRealtimeGraphOpen(1);
    if (!pool || !graph || btrcRealtimeGraphSeal(graph) != BTRC_REALTIME_GRAPH_OK) return 1;
    atomic_int calls = 0;
    failClock = 1;
    int timed = btrcRealtimePoolRunTimed(pool, graph, -1, count, &calls, 2000000LL);
    if (timed != BTRC_REALTIME_RUN_INVALID || atomic_load(&calls) || btrcRealtimePoolRuns(pool)) return 2;
    int offline = btrcRealtimePoolRun(pool, graph, -1, count, &calls, 0);
    if (offline != BTRC_REALTIME_RUN_COMPLETE || atomic_load(&calls) != 1) return 3;
    failClock = 0;
    if (btrcRealtimePoolRunTimed(pool, graph, -1, count, &calls, 2000000LL) != BTRC_REALTIME_RUN_COMPLETE) return 4;
    btrcRealtimePoolClose(pool);
    btrcRealtimeGraphClose(graph);
    if (atomic_load(&calls) != 2) return 5;
    puts("PASS");
    return 0;
}
