/* btrc-native-justification: abi — the C entry points of the realtime worker pool that RealtimeWorkerPool.btrc binds and realtime C callers use. */
#ifndef BTRC_REALTIME_WORKER_POOL_H
#define BTRC_REALTIME_WORKER_POOL_H

/* A fixed pool of realtime worker threads that runs the tasks of a dependency
 * graph alongside the thread that asks for the run (an audio callback).
 *
 * Graphs and pools are built, sized and closed on a control thread. A run, the
 * period brackets and the clock are for the realtime thread: they do not
 * allocate, lock or make a call that can block. Idle workers spin for a bounded
 * time and then sleep on a futex (Linux, Android), os_sync_wait_on_address or a
 * Mach semaphore (macOS, iOS) or WaitOnAddress (Windows); waking them is one
 * wake call by the thread that has work for them. WorkerPool.c is the portable
 * core; each platform's file supplies the hooks in WorkerPoolPlatform.h. */

typedef struct BtrcRealtimeGraphStorage *BtrcRealtimeGraph;
typedef struct BtrcRealtimePoolStorage *BtrcRealtimePool;

/* One task of a run: the caller's context, the task's index in the graph, and
 * the worker slot running it (0 for the thread that called the run, 1 to the
 * pool's worker count for the pool's own threads). */
typedef void (*BtrcRealtimeTask)(void *context, int task, int worker);

enum {
    BTRC_REALTIME_RUN_COMPLETE,
    BTRC_REALTIME_RUN_TIMED_OUT,
    BTRC_REALTIME_RUN_INVALID
};

enum {
    BTRC_REALTIME_GRAPH_OK,
    BTRC_REALTIME_GRAPH_INVALID,
    BTRC_REALTIME_GRAPH_SEALED,
    BTRC_REALTIME_GRAPH_OUT_OF_MEMORY,
    BTRC_REALTIME_GRAPH_CYCLE
};

enum {
    BTRC_REALTIME_WORKGROUP_NONE,
    BTRC_REALTIME_WORKGROUP_DEVICE,
    BTRC_REALTIME_WORKGROUP_INTERVAL
};

/* The most tasks one graph holds and the most workers one pool starts. */
#define BTRC_REALTIME_MAX_TASKS 1048576
#define BTRC_REALTIME_MAX_WORKERS 64

/* Graphs, on a control thread. A graph takes dependencies until it is sealed;
 * sealing orders the tasks into levels and allocates what a run needs. */
BtrcRealtimeGraph btrcRealtimeGraphOpen(int taskCount);
int btrcRealtimeGraphDepend(BtrcRealtimeGraph graph, int task, int prerequisite);
int btrcRealtimeGraphSeal(BtrcRealtimeGraph graph);
int btrcRealtimeGraphSealed(BtrcRealtimeGraph graph);
int btrcRealtimeGraphTaskCount(BtrcRealtimeGraph graph);
int btrcRealtimeGraphDependencyCount(BtrcRealtimeGraph graph);
int btrcRealtimeGraphLevelCount(BtrcRealtimeGraph graph);
int btrcRealtimeGraphLevelOf(BtrcRealtimeGraph graph, int task);
int btrcRealtimeGraphLevelSize(BtrcRealtimeGraph graph, int level);
int btrcRealtimeGraphTaskAt(BtrcRealtimeGraph graph, int level, int index);
void btrcRealtimeGraphClose(BtrcRealtimeGraph graph);

/* Pools, on a control thread. Open starts the workers and returns once each
 * has asked for realtime scheduling. */
BtrcRealtimePool btrcRealtimePoolOpen(int workers, long long periodNanoseconds);
int btrcRealtimePoolWorkers(BtrcRealtimePool pool);
int btrcRealtimePoolPromotedWorkers(BtrcRealtimePool pool);
long long btrcRealtimePoolPeriodNanoseconds(BtrcRealtimePool pool);
long long btrcRealtimePoolRuns(BtrcRealtimePool pool);
long long btrcRealtimePoolTimeouts(BtrcRealtimePool pool);
long long btrcRealtimePoolSkippedTasks(BtrcRealtimePool pool);
long long btrcRealtimePoolWorkerTasks(BtrcRealtimePool pool);
/* After the caller has stopped submitting runs, 1 means no worker can
 * still use their graphs, contexts or scratch. Reads only atomics. */
int btrcRealtimePoolIsIdle(BtrcRealtimePool pool);
int btrcRealtimePoolWaitIdle(BtrcRealtimePool pool, int milliseconds);
int btrcRealtimePoolJoinDeviceWorkgroup(BtrcRealtimePool pool, const char *deviceId);
int btrcRealtimePoolJoinNewWorkInterval(BtrcRealtimePool pool);
void btrcRealtimePoolLeaveWorkgroup(BtrcRealtimePool pool);
int btrcRealtimePoolWorkgroup(BtrcRealtimePool pool);
void btrcRealtimePoolClose(BtrcRealtimePool pool);

/* Control thread, after open: what a system service (RealtimeKit on Linux)
 * needs to promote the workers SCHED_FIFO refused. ThreadId is the kernel id
 * of a worker that has begun, else 0 (and 0 on every other system). */
int btrcRealtimePoolWorkerThreadId(BtrcRealtimePool pool, int index);
int btrcRealtimePoolWorkerPromoted(BtrcRealtimePool pool, int index);
void btrcRealtimePoolMarkPromoted(BtrcRealtimePool pool, int index);

/* Offline compatibility entry. Zero waits for every worker, so this entry
 * must not be used by a realtime callback. */
int btrcRealtimePoolRun(BtrcRealtimePool pool, BtrcRealtimeGraph graph, int level, BtrcRealtimeTask task, void *context, long long timeoutNanoseconds);

/* The realtime thread. A null pool, or one with no workers, runs every task on
 * the calling thread in level order. Level -1 runs the whole graph. A positive
 * timeout bounds the wait for workers, never a task on the calling thread. */
int btrcRealtimePoolRunTimed(BtrcRealtimePool pool, BtrcRealtimeGraph graph, int level, BtrcRealtimeTask task, void *context, long long timeoutNanoseconds);
void btrcRealtimePoolBeginPeriod(BtrcRealtimePool pool);
void btrcRealtimePoolEndPeriod(BtrcRealtimePool pool);
long long btrcRealtimeNowNanoseconds(void);
/* Clock identifiers and CPU accounting records belong to the target ABI. */
long long btrcRealtimeMonotonicNanoseconds(void);
long long btrcRealtimeCpuNanoseconds(int process);

/* Linux only, control thread: sets the SIGXCPU guard again after a service
 * changed RLIMIT_RTTIME, and the calling thread's kernel id. */
void btrcRealtimeGuardCpuLimit(void);
int btrcRealtimeCurrentThreadId(void);

/* Any thread. */
int btrcRealtimePromoteCurrentThread(long long periodNanoseconds);
int btrcRealtimeDemoteCurrentThread(void);
int btrcRealtimePerformanceCores(void);

#endif
