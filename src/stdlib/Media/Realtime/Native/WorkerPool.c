/* btrc-native-justification: abi — the cache-line-separated atomic storage a realtime run shares across threads, the worker entry trampoline and the cpu pause hint; no btrc type yet gives atomics a stable, noncopyable array owner.
 *
 * Native ABI and atomic storage for RealtimeWorkerPool.
 * WorkerPoolPolicy.btrc owns the dependency graph, range selection,
 * ready list, dispatch and thread lifetime. */
#include "WorkerPool.h"
#include "WorkerPoolPlatform.h"

#include <limits.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

struct RunJob;
struct WorkerSignals;
struct PoolSignals;
static inline struct WorkerSignals wpSignals(BtrcRealtimePool pool, int index);
static inline struct PoolSignals wpPoolSignals(BtrcRealtimePool pool);
static inline void wpInitialize(BtrcRealtimePool pool, BtrcRealtimePlatform *platform, long long period, long long spin);
static inline void wpLaunched(BtrcRealtimePool pool, int started);
static inline void wpWakeFence(void) { atomic_thread_fence(memory_order_seq_cst); }
static inline void wpAcquireFence(void) { atomic_thread_fence(memory_order_acquire); }
static inline BtrcRealtimePlatform *wpPlatform(BtrcRealtimePool pool);
static inline void cpuRelax(void);
struct WorkerQueue;
static inline struct WorkerQueue *wpGraphInit(BtrcRealtimeGraph graph);
static inline struct WorkerQueue *wpGraphQueue(BtrcRealtimeGraph graph);
struct WorkerRange;
static inline void wpArm(struct RunJob *job, struct WorkerRange run);
static inline struct WorkerRange wpSnapshot(struct RunJob *job);
static inline int wpStart(BtrcRealtimePool pool, int index);

#include "WorkerPoolPolicy.generated.h"

_Static_assert((int)WORKER_GRAPH_OK == (int)BTRC_REALTIME_GRAPH_OK &&
               (int)WORKER_GRAPH_INVALID == (int)BTRC_REALTIME_GRAPH_INVALID &&
               (int)WORKER_GRAPH_SEALED == (int)BTRC_REALTIME_GRAPH_SEALED &&
               (int)WORKER_GRAPH_MEMORY == (int)BTRC_REALTIME_GRAPH_OUT_OF_MEMORY &&
               (int)WORKER_GRAPH_CYCLE == (int)BTRC_REALTIME_GRAPH_CYCLE, "graph status ABI");
_Static_assert((int)WORKER_COMPLETE == (int)BTRC_REALTIME_RUN_COMPLETE &&
               (int)WORKER_TIMED_OUT == (int)BTRC_REALTIME_RUN_TIMED_OUT &&
               (int)WORKER_INVALID == (int)BTRC_REALTIME_RUN_INVALID, "worker status ABI");
_Static_assert(WORKER_CAPACITY == BTRC_REALTIME_MAX_WORKERS && WORKER_TASKS == BTRC_REALTIME_MAX_TASKS,
               "worker capacity ABI");

struct BtrcRealtimeGraphStorage {
    WorkerQueue queue;
    char claimLine[64];
    _Atomic uint64_t claim;
    char tailLine[64];
    _Atomic uint64_t tail;
    char doneLine[64];
    _Atomic uint64_t done;
    char jobLine[64];
    /* The open run, read under the claim word's sequence. */
    _Atomic(BtrcRealtimeTask) task;
    _Atomic(void *) context;
    _Atomic int runLevel;
    _Atomic int target;
    _Atomic int chunk;
    char endLine[64];
};

typedef struct WorkerRecord {
    struct BtrcRealtimePoolStorage *pool;
    int index;
    _Atomic int began;
    _Atomic int promoted;
    /* Set while the worker may read a graph, so WaitIdle knows none does. */
    _Atomic int holding;
    _Atomic long long tasks;
    char line[64];
} WorkerRecord;

struct BtrcRealtimePoolStorage {
    BtrcRealtimePlatform *platform;
    int workerCount;
    long long periodNanoseconds;
    long long spinNanoseconds;
    char graphLine[64];
    _Atomic(struct BtrcRealtimeGraphStorage *) graph;
    _Atomic int periodActive;
    _Atomic int quit;
    char wakeLine[64];
    _Atomic uint32_t wake;
    _Atomic int sleepers;
    char statsLine[64];
    _Atomic long long runs;
    _Atomic long long timeouts;
    _Atomic long long skipped;
    char endLine[64];
    WorkerRecord workers[];
};

/* The fields of one run, as a thread in it holds them. */
static inline BtrcRealtimePlatform *wpPlatform(BtrcRealtimePool pool) {
    return pool->platform;
}

static inline void cpuRelax(void) {
#if defined(__x86_64__) || defined(__i386__)
    __asm__ __volatile__("pause");
#elif defined(__aarch64__) || defined(__arm__)
    __asm__ __volatile__("yield");
#endif
}

/* ---- graphs ---- */

BtrcRealtimeGraph btrcRealtimeGraphOpen(int taskCount) {
    return workerGraphOpen(taskCount, sizeof(struct BtrcRealtimeGraphStorage));
}

static inline WorkerQueue *wpGraphQueue(BtrcRealtimeGraph graph) { return &graph->queue; }

static inline WorkerQueue *wpGraphInit(BtrcRealtimeGraph graph) {
    graph->queue.claim = &graph->claim;
    graph->queue.tail = &graph->tail;
    graph->queue.done = &graph->done;
    atomic_init(&graph->task, (BtrcRealtimeTask)NULL);
    atomic_init(&graph->context, (void *)NULL);
    atomic_init(&graph->runLevel, -1);
    atomic_init(&graph->target, 0);
    atomic_init(&graph->chunk, 1);
    return &graph->queue;
}

/* ---- the run protocol ---- */

static inline void wpArm(struct RunJob *job, WorkerRange range) {
    BtrcRealtimeGraph graph = job->graph;
    atomic_thread_fence(memory_order_release);
    atomic_store_explicit(&graph->task, job->task, memory_order_relaxed);
    atomic_store_explicit(&graph->context, job->context, memory_order_relaxed);
    atomic_store_explicit(&graph->runLevel, range.level, memory_order_relaxed);
    atomic_store_explicit(&graph->target, range.target, memory_order_relaxed);
    atomic_store_explicit(&graph->chunk, range.chunk, memory_order_relaxed);
}

/* ---- workers ---- */

static inline WorkerRange wpSnapshot(struct RunJob *job) {
    WorkerRange range = {0};
    BtrcRealtimeGraph graph = job->graph;
    job->task = atomic_load_explicit(&graph->task, memory_order_relaxed);
    job->context = atomic_load_explicit(&graph->context, memory_order_relaxed);
    range.level = atomic_load_explicit(&graph->runLevel, memory_order_relaxed);
    range.target = atomic_load_explicit(&graph->target, memory_order_relaxed);
    range.chunk = atomic_load_explicit(&graph->chunk, memory_order_relaxed);
    return range;
}

static inline WorkerRecord *recordAt(BtrcRealtimePool pool, int index) {
    return &pool->workers[index - 1];
}

static inline WorkerSignals wpSignals(BtrcRealtimePool pool, int index) {
    WorkerRecord *worker = recordAt(pool, index);
    return (WorkerSignals){&worker->began, &worker->promoted, &worker->holding, &worker->tasks};
}

static inline PoolSignals wpPoolSignals(BtrcRealtimePool pool) {
    return (PoolSignals){&pool->periodActive, &pool->quit, &pool->runs, &pool->timeouts, &pool->skipped,
                         &pool->graph, &pool->wake, &pool->sleepers};
}

static void *workerMain(void *argument) {
    WorkerRecord *self = argument;
    BtrcRealtimePool pool = self->pool;
    RunJob job = {pool, NULL, NULL, NULL, &self->holding};
    workerLoop(pool, pool->platform, &job, self->index, pool->spinNanoseconds);
    return NULL;
}

static inline int wpStart(BtrcRealtimePool pool, int index) {
    WorkerRecord *record = recordAt(pool, index);
    record->pool = pool;
    record->index = index;
    return btrcRealtimePlatformStart(pool->platform, index, workerMain, record);
}

static inline void wpInitialize(BtrcRealtimePool pool, BtrcRealtimePlatform *platform, long long period, long long spin) {
    pool->platform = platform;
    pool->periodNanoseconds = period;
    pool->spinNanoseconds = spin;
}

static inline void wpLaunched(BtrcRealtimePool pool, int started) {
    pool->workerCount = started;
}

BtrcRealtimePool btrcRealtimePoolOpen(int workers, long long periodNanoseconds) {
    return workerOpen(workers, periodNanoseconds, sizeof(struct BtrcRealtimePoolStorage), sizeof(WorkerRecord));
}

int btrcRealtimePoolWorkers(BtrcRealtimePool pool) { return pool != NULL ? pool->workerCount : 0; }

long long btrcRealtimePoolPeriodNanoseconds(BtrcRealtimePool pool) { return pool != NULL ? pool->periodNanoseconds : 0; }

/* ---- service promotion ---- */

static inline WorkerRecord *startedRecord(BtrcRealtimePool pool, int index) {
    if (pool == NULL || index < 1 || index > pool->workerCount) { return NULL; }
    WorkerRecord *worker = recordAt(pool, index);
    /* The worker publishes its startup state with this release. */
    return atomic_load_explicit(&worker->began, memory_order_acquire) ? worker : NULL;
}

int btrcRealtimePoolWorkerThreadId(BtrcRealtimePool pool, int index) {
#if defined(__linux__) && !defined(__ANDROID__)
    return startedRecord(pool, index) != NULL ? btrcRealtimePlatformThreadId(pool->platform, index) : 0;
#else
    (void)pool;
    (void)index;
    return 0;
#endif
}

int btrcRealtimePoolWorkerPromoted(BtrcRealtimePool pool, int index) {
    WorkerRecord *worker = startedRecord(pool, index);
    return worker != NULL ? atomic_load_explicit(&worker->promoted, memory_order_relaxed) : 0;
}

void btrcRealtimePoolMarkPromoted(BtrcRealtimePool pool, int index) {
    WorkerRecord *worker = startedRecord(pool, index);
    if (worker != NULL) { atomic_store_explicit(&worker->promoted, 1, memory_order_relaxed); }
}
