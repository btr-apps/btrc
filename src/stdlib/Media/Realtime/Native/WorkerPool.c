/* Native ABI and atomic storage for RealtimeWorkerPool.
 * WorkerPoolPolicy.btrc owns the dependency graph, range selection,
 * ready list, dispatch and thread lifetime. The generated calls below are static inline. */
#include "WorkerPool.h"
#include "WorkerPoolPlatform.h"

#include <limits.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

#define CLOSED 0xffffffffu

struct RunJob;
struct WorkerWord { _Atomic uint64_t value; };

/* Keep the ready publication's release order distinct
 * from the countdown's acquire-release chain. */
static inline uint64_t wpAcquire(struct WorkerWord *words, int index) {
    return atomic_load_explicit(&words[index].value, memory_order_acquire);
}

static inline uint64_t wpRelaxed(struct WorkerWord *words, int index) {
    return atomic_load_explicit(&words[index].value, memory_order_relaxed);
}

static inline void wpStore(struct WorkerWord *words, int index, uint64_t value) {
    atomic_store_explicit(&words[index].value, value, memory_order_relaxed);
}

static inline int wpTake(struct WorkerWord *claim, uint64_t expected, uint64_t value) {
    return atomic_compare_exchange_weak_explicit(&claim->value, &expected, value,
                                                  memory_order_acq_rel, memory_order_acquire);
}

struct WorkerExchange;
static inline struct WorkerExchange wpUpdate(struct WorkerWord *words, int index, uint64_t expected, uint64_t value);
static inline struct WorkerExchange wpPublish(struct WorkerWord *words, int index, uint64_t expected, uint64_t value);
static inline void wpInitialize(BtrcRealtimePool pool, BtrcRealtimePlatform *platform, long long period, long long spin);
static inline void wpLaunched(BtrcRealtimePool pool, int started);
static inline int wpBusy(struct RunJob *job, int task);
static inline void wpSkipped(struct RunJob *job);
static inline void wpRelease(struct RunJob *job, int task);
static inline void wpAcquireFence(void) { atomic_thread_fence(memory_order_acquire); }
static inline void wpInvoke(struct RunJob *job, int task, int worker);
static inline void wpYield(struct RunJob *job, long long now);
static inline void cpuRelax(void);
struct WorkerQueue;
static inline struct WorkerQueue *wpGraphInit(BtrcRealtimeGraph graph);
static inline struct WorkerQueue *wpGraphQueue(BtrcRealtimeGraph graph);
struct WorkerRange;
static inline uint64_t wpOrdered(struct WorkerWord *words, int index);
static inline int wpSlots(BtrcRealtimeGraph graph, size_t count);
static inline void wpFreeSlots(BtrcRealtimeGraph graph);
static inline void wpArm(struct RunJob *job, struct WorkerRange run, uint64_t closed);
static inline void wpCommit(struct RunJob *job, uint64_t tag);
static inline void wpWithdraw(struct RunJob *job, uint64_t closed);
static inline void wpCountRun(struct RunJob *job, int timeout);
static inline int wpSleepers(struct RunJob *job);
static inline void wpWake(struct RunJob *job, int count);
static inline int wpActive(BtrcRealtimePool pool);
static inline int wpRunning(BtrcRealtimePool pool);
static inline struct WorkerQueue* wpHold(struct RunJob *job);
static inline struct WorkerRange wpSnapshot(struct RunJob *job);
static inline void wpDrop(struct RunJob *job);
static inline uint32_t wpRegisterWait(BtrcRealtimePool pool);
static inline int wpStopping(BtrcRealtimePool pool);
static inline void wpWait(BtrcRealtimePool pool, uint32_t expected, long long duration);
static inline void wpUnregisterWait(BtrcRealtimePool pool);
static inline void wpAnnounce(BtrcRealtimePool pool, int index, int promoted);
static inline void wpAddTasks(BtrcRealtimePool pool, int index, int tasks);
static inline int wpStart(BtrcRealtimePool pool, int index);
static inline int wpStarted(BtrcRealtimePool pool, int index);
static inline int wpPromotion(BtrcRealtimePool pool, int index);
static inline void wpSetPromotion(BtrcRealtimePool pool, int index, int value);
static inline long long wpTasks(BtrcRealtimePool pool, int index);
static inline int wpHolding(BtrcRealtimePool pool, int index);
static inline int wpPublished(BtrcRealtimePool pool);
static inline void wpNudge(BtrcRealtimePool pool, int quit);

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
    _Atomic int *busy;
    char claimLine[64];
    WorkerWord claim;
    char tailLine[64];
    WorkerWord tail;
    char doneLine[64];
    WorkerWord done;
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
typedef struct RunJob {
    BtrcRealtimePool pool;
    BtrcRealtimeGraph graph;
    BtrcRealtimeTask task;
    void *context;
    WorkerRecord *self;
} RunJob;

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
    atomic_init(&graph->claim.value, (uint64_t)CLOSED);
    atomic_init(&graph->tail.value, (uint64_t)CLOSED);
    atomic_init(&graph->done.value, (uint64_t)0);
    atomic_init(&graph->task, (BtrcRealtimeTask)NULL);
    atomic_init(&graph->context, (void *)NULL);
    atomic_init(&graph->runLevel, -1);
    atomic_init(&graph->target, 0);
    atomic_init(&graph->chunk, 1);
    return &graph->queue;
}

int btrcRealtimeGraphDepend(BtrcRealtimeGraph graph, int task, int prerequisite) {
    return graph != NULL ? workerDepend(&graph->queue.plan, task, prerequisite) : BTRC_REALTIME_GRAPH_INVALID;
}

static inline void wpFreeSlots(BtrcRealtimeGraph graph) {
    free(graph->queue.pending);
    free(graph->busy);
    free(graph->queue.ready);
    graph->queue.pending = NULL;
    graph->busy = NULL;
    graph->queue.ready = NULL;
}

static inline int wpSlots(BtrcRealtimeGraph graph, size_t count) {
    WorkerWord *pending = calloc(count, sizeof *pending);
    WorkerWord *ready = calloc(count, sizeof *ready);
    graph->queue.pending = pending;
    graph->queue.ready = ready;
    graph->busy = calloc(count, sizeof *graph->busy);
    if (pending == NULL || graph->busy == NULL || ready == NULL) return 0;
    for (size_t i = 0; i < count; i++) {
        atomic_init(&pending[i].value, (uint64_t)0);
        atomic_init(&graph->busy[i], 0);
        atomic_init(&ready[i].value, (uint64_t)0);
    }
    return 1;
}

int btrcRealtimeGraphSeal(BtrcRealtimeGraph graph) {
    return workerPrepare(graph);
}

int btrcRealtimeGraphSealed(BtrcRealtimeGraph graph) { return graph != NULL && graph->queue.plan.sealed ? 1 : 0; }

int btrcRealtimeGraphTaskCount(BtrcRealtimeGraph graph) { return graph != NULL ? graph->queue.plan.taskCount : 0; }

int btrcRealtimeGraphDependencyCount(BtrcRealtimeGraph graph) { return graph != NULL ? graph->queue.plan.edgeCount : 0; }

int btrcRealtimeGraphLevelCount(BtrcRealtimeGraph graph) { return graph != NULL ? graph->queue.plan.levelCount : 0; }

int btrcRealtimeGraphLevelOf(BtrcRealtimeGraph graph, int task) {
    return workerLevelOf(graph != NULL ? &graph->queue.plan : NULL, task);
}

int btrcRealtimeGraphLevelSize(BtrcRealtimeGraph graph, int level) {
    return graph != NULL ? workerLevelSize(&graph->queue.plan, level) : 0;
}

int btrcRealtimeGraphTaskAt(BtrcRealtimeGraph graph, int level, int index) {
    return graph != NULL ? workerTaskAt(&graph->queue.plan, level, index) : -1;
}

void btrcRealtimeGraphClose(BtrcRealtimeGraph graph) {
    workerGraphClose(graph);
}

/* ---- the run protocol ---- */

static inline int wpSleepers(struct RunJob *job) {
    atomic_thread_fence(memory_order_seq_cst);
    return atomic_load_explicit(&job->pool->sleepers, memory_order_relaxed);
}

static inline void wpWake(struct RunJob *job, int count) {
    BtrcRealtimePool pool = job->pool;
    atomic_fetch_add_explicit(&pool->wake, 1u, memory_order_release);
    btrcRealtimePlatformWake(pool->platform, &pool->wake, count);
}

static inline WorkerExchange wpUpdate(struct WorkerWord *words, int index, uint64_t expected, uint64_t value) {
    WorkerExchange result;
    result.exchanged = atomic_compare_exchange_weak_explicit(&words[index].value,
        &expected, value, memory_order_acq_rel, memory_order_relaxed);
    result.observed = expected;
    return result;
}

static inline WorkerExchange wpPublish(struct WorkerWord *words, int index, uint64_t expected, uint64_t value) {
    WorkerExchange result;
    result.exchanged = atomic_compare_exchange_weak_explicit(&words[index].value,
        &expected, value, memory_order_release, memory_order_relaxed);
    result.observed = expected;
    return result;
}

static inline int wpBusy(struct RunJob *job, int task) {
    return atomic_exchange_explicit(&job->graph->busy[task], 1, memory_order_acq_rel);
}

static inline void wpSkipped(struct RunJob *job) {
    BtrcRealtimePool pool = job->pool;
    if (pool != NULL) atomic_fetch_add_explicit(&pool->skipped, 1LL, memory_order_relaxed);
}

static inline void wpInvoke(struct RunJob *job, int task, int worker) {
    job->task(job->context, task, worker);
}

static inline void wpRelease(struct RunJob *job, int task) {
    atomic_store_explicit(&job->graph->busy[task], 0, memory_order_release);
}

static inline void wpYield(struct RunJob *job, long long now) {
    btrcRealtimePlatformWorkerYield(job->pool->platform, now);
}

static inline void wpArm(struct RunJob *job, WorkerRange range, uint64_t closed) {
    BtrcRealtimeGraph graph = job->graph;
    atomic_store_explicit(&graph->claim.value, closed, memory_order_relaxed);
    atomic_store_explicit(&graph->tail.value, closed, memory_order_relaxed);
    atomic_thread_fence(memory_order_release);
    atomic_store_explicit(&graph->task, job->task, memory_order_relaxed);
    atomic_store_explicit(&graph->context, job->context, memory_order_relaxed);
    atomic_store_explicit(&graph->runLevel, range.level, memory_order_relaxed);
    atomic_store_explicit(&graph->target, range.target, memory_order_relaxed);
    atomic_store_explicit(&graph->chunk, range.chunk, memory_order_relaxed);
}

static inline void wpCommit(struct RunJob *job, uint64_t tag) {
    atomic_store_explicit(&job->pool->graph, job->graph, memory_order_release);
    atomic_store_explicit(&job->graph->claim.value, tag, memory_order_release);
}

static inline void wpWithdraw(struct RunJob *job, uint64_t closed) {
    atomic_store_explicit(&job->graph->claim.value, closed, memory_order_release);
    atomic_store_explicit(&job->pool->graph, (BtrcRealtimeGraph)NULL, memory_order_seq_cst);
}

static inline void wpCountRun(struct RunJob *job, int timeout) {
    BtrcRealtimePool pool = job->pool;
    if (pool == NULL) return;
    atomic_fetch_add_explicit(&pool->runs, 1LL, memory_order_relaxed);
    if (timeout) atomic_fetch_add_explicit(&pool->timeouts, 1LL, memory_order_relaxed);
}

int btrcRealtimePoolRun(BtrcRealtimePool pool, BtrcRealtimeGraph graph, int level, BtrcRealtimeTask task, void *context,
                        long long timeoutNanoseconds) {
    RunJob job = {pool, graph, task, context, NULL};
    return workerDispatch(graph, task != NULL ? &job : NULL, btrcRealtimePoolWorkers(pool), level, timeoutNanoseconds);
}

int btrcRealtimePoolRunTimed(BtrcRealtimePool pool, BtrcRealtimeGraph graph, int level, BtrcRealtimeTask task,
                             void *context, long long timeoutNanoseconds) {
    if (timeoutNanoseconds <= 0) { return BTRC_REALTIME_RUN_INVALID; }
    return btrcRealtimePoolRun(pool, graph, level, task, context, timeoutNanoseconds);
}

void btrcRealtimePoolBeginPeriod(BtrcRealtimePool pool) {
    if (pool == NULL) { return; }
    atomic_store_explicit(&pool->periodActive, 1, memory_order_release);
    btrcRealtimePlatformPeriodBegin(pool->platform, btrcRealtimePlatformNow());
}

void btrcRealtimePoolEndPeriod(BtrcRealtimePool pool) {
    if (pool == NULL) { return; }
    atomic_store_explicit(&pool->periodActive, 0, memory_order_release);
    btrcRealtimePlatformPeriodEnd(pool->platform, btrcRealtimePlatformNow());
}

long long btrcRealtimeNowNanoseconds(void) { return btrcRealtimePlatformNow(); }

/* ---- workers ---- */

static inline uint64_t wpOrdered(struct WorkerWord *words, int index) {
    return atomic_load_explicit(&words[index].value, memory_order_seq_cst);
}

static inline WorkerQueue *wpHold(struct RunJob *job) {
    atomic_store_explicit(&job->self->holding, 1, memory_order_seq_cst);
    job->graph = atomic_load_explicit(&job->pool->graph, memory_order_seq_cst);
    return job->graph != NULL ? &job->graph->queue : NULL;
}

static inline WorkerRange wpSnapshot(struct RunJob *job) {
    WorkerRange range = {0};
    BtrcRealtimeGraph graph = job->graph;
    job->task = atomic_load_explicit(&graph->task, memory_order_relaxed);
    job->context = atomic_load_explicit(&graph->context, memory_order_relaxed);
    range.level = atomic_load_explicit(&graph->runLevel, memory_order_relaxed);
    range.target = atomic_load_explicit(&graph->target, memory_order_relaxed);
    range.chunk = atomic_load_explicit(&graph->chunk, memory_order_relaxed);
    if (job->task == NULL) range.chunk = 0;
    return range;
}

static inline void wpDrop(struct RunJob *job) {
    atomic_store_explicit(&job->self->holding, 0, memory_order_release);
}

static inline int wpActive(BtrcRealtimePool pool) {
    return atomic_load_explicit(&pool->periodActive, memory_order_acquire);
}

static inline int wpRunning(BtrcRealtimePool pool) {
    return atomic_load_explicit(&pool->graph, memory_order_acquire) != NULL;
}

static inline int wpPublished(BtrcRealtimePool pool) {
    return atomic_load_explicit(&pool->graph, memory_order_seq_cst) != NULL;
}

static inline int wpStopping(BtrcRealtimePool pool) {
    return atomic_load_explicit(&pool->quit, memory_order_seq_cst);
}

static inline uint32_t wpRegisterWait(BtrcRealtimePool pool) {
    uint32_t seen = atomic_load_explicit(&pool->wake, memory_order_acquire);
    atomic_fetch_add_explicit(&pool->sleepers, 1, memory_order_seq_cst);
    return seen;
}

static inline void wpWait(BtrcRealtimePool pool, uint32_t expected, long long duration) {
    btrcRealtimePlatformWait(pool->platform, &pool->wake, expected, duration);
}

static inline void wpUnregisterWait(BtrcRealtimePool pool) {
    atomic_fetch_sub_explicit(&pool->sleepers, 1, memory_order_release);
}

static inline void wpNudge(BtrcRealtimePool pool, int quit) {
    if (quit) atomic_store_explicit(&pool->quit, 1, memory_order_seq_cst);
    atomic_fetch_add_explicit(&pool->wake, 1u, memory_order_seq_cst);
    btrcRealtimePlatformWake(pool->platform, &pool->wake, INT_MAX);
}

static inline WorkerRecord *recordAt(BtrcRealtimePool pool, int index) {
    return &pool->workers[index - 1];
}

static inline void wpAnnounce(BtrcRealtimePool pool, int index, int promoted) {
    WorkerRecord *worker = recordAt(pool, index);
    atomic_store_explicit(&worker->promoted, promoted, memory_order_relaxed);
    atomic_store_explicit(&worker->began, 1, memory_order_release);
}

static inline int wpStarted(BtrcRealtimePool pool, int index) {
    return atomic_load_explicit(&recordAt(pool, index)->began, memory_order_acquire);
}

static inline int wpPromotion(BtrcRealtimePool pool, int index) {
    return atomic_load_explicit(&recordAt(pool, index)->promoted, memory_order_relaxed);
}

static inline void wpSetPromotion(BtrcRealtimePool pool, int index, int value) {
    atomic_store_explicit(&recordAt(pool, index)->promoted, value, memory_order_relaxed);
}

static inline int wpHolding(BtrcRealtimePool pool, int index) {
    return atomic_load_explicit(&recordAt(pool, index)->holding, memory_order_seq_cst);
}

static inline long long wpTasks(BtrcRealtimePool pool, int index) {
    return atomic_load_explicit(&recordAt(pool, index)->tasks, memory_order_relaxed);
}

static inline void wpAddTasks(BtrcRealtimePool pool, int index, int tasks) {
    WorkerRecord *record = recordAt(pool, index);
    long long total = atomic_load_explicit(&record->tasks, memory_order_relaxed);
    atomic_store_explicit(&record->tasks, total + tasks, memory_order_relaxed);
}

static void *workerMain(void *argument) {
    WorkerRecord *self = argument;
    BtrcRealtimePool pool = self->pool;
    RunJob job = {pool, NULL, NULL, NULL, self};
    workerLoop(pool, pool->platform, &job, self->index, pool->spinNanoseconds);
    return NULL;
}

static inline int wpStart(BtrcRealtimePool pool, int index) {
    WorkerRecord *record = recordAt(pool, index);
    record->pool = pool;
    record->index = index;
    atomic_init(&record->began, 0);
    atomic_init(&record->promoted, 0);
    atomic_init(&record->holding, 0);
    atomic_init(&record->tasks, 0LL);
    return btrcRealtimePlatformStart(pool->platform, index, workerMain, record);
}

static inline void wpInitialize(BtrcRealtimePool pool, BtrcRealtimePlatform *platform, long long period, long long spin) {
    pool->platform = platform;
    pool->periodNanoseconds = period;
    pool->spinNanoseconds = spin;
    atomic_init(&pool->graph, (BtrcRealtimeGraph)NULL);
    atomic_init(&pool->periodActive, 0);
    atomic_init(&pool->quit, 0);
    atomic_init(&pool->wake, 0u);
    atomic_init(&pool->sleepers, 0);
    atomic_init(&pool->runs, 0LL);
    atomic_init(&pool->timeouts, 0LL);
    atomic_init(&pool->skipped, 0LL);
}

static inline void wpLaunched(BtrcRealtimePool pool, int started) {
    pool->workerCount = started;
}

BtrcRealtimePool btrcRealtimePoolOpen(int workers, long long periodNanoseconds) {
    return workerOpen(workers, periodNanoseconds, sizeof(struct BtrcRealtimePoolStorage), sizeof(WorkerRecord));
}

int btrcRealtimePoolWorkers(BtrcRealtimePool pool) { return pool != NULL ? pool->workerCount : 0; }

int btrcRealtimePoolPromotedWorkers(BtrcRealtimePool pool) {
    return workerPromoted(pool, btrcRealtimePoolWorkers(pool));
}

long long btrcRealtimePoolPeriodNanoseconds(BtrcRealtimePool pool) { return pool != NULL ? pool->periodNanoseconds : 0; }

long long btrcRealtimePoolRuns(BtrcRealtimePool pool) {
    return pool != NULL ? atomic_load_explicit(&pool->runs, memory_order_relaxed) : 0;
}

long long btrcRealtimePoolTimeouts(BtrcRealtimePool pool) {
    return pool != NULL ? atomic_load_explicit(&pool->timeouts, memory_order_relaxed) : 0;
}

long long btrcRealtimePoolSkippedTasks(BtrcRealtimePool pool) {
    return pool != NULL ? atomic_load_explicit(&pool->skipped, memory_order_relaxed) : 0;
}

long long btrcRealtimePoolWorkerTasks(BtrcRealtimePool pool) {
    return workerTasks(pool, btrcRealtimePoolWorkers(pool));
}

int btrcRealtimePoolIsIdle(BtrcRealtimePool pool) {
    return workerIdle(pool, btrcRealtimePoolWorkers(pool));
}

int btrcRealtimePoolWaitIdle(BtrcRealtimePool pool, int milliseconds) {
    return workerWaitIdle(pool, btrcRealtimePoolWorkers(pool), milliseconds);
}

int btrcRealtimePoolJoinDeviceWorkgroup(BtrcRealtimePool pool, const char *deviceId) {
    return pool != NULL ? btrcRealtimePlatformUseDevice(pool->platform, deviceId) : 0;
}

int btrcRealtimePoolJoinNewWorkInterval(BtrcRealtimePool pool) {
    return pool != NULL ? btrcRealtimePlatformUseInterval(pool->platform) : 0;
}

void btrcRealtimePoolLeaveWorkgroup(BtrcRealtimePool pool) {
    if (pool != NULL) { btrcRealtimePlatformClearWorkgroup(pool->platform); }
}

int btrcRealtimePoolWorkgroup(BtrcRealtimePool pool) {
    return pool != NULL ? btrcRealtimePlatformWorkgroupKind(pool->platform) : BTRC_REALTIME_WORKGROUP_NONE;
}

void btrcRealtimePoolClose(BtrcRealtimePool pool) {
    if (pool != NULL) workerShutdown(pool, pool->platform, pool->workerCount);
}

/* ---- threads ---- */

int btrcRealtimePromoteCurrentThread(long long periodNanoseconds) {
    return btrcRealtimePlatformPromoteCurrent(workerPeriod(periodNanoseconds));
}

int btrcRealtimePerformanceCores(void) {
    int cores = btrcRealtimePlatformPerformanceCores();
    return cores > 0 ? cores : 1;
}
