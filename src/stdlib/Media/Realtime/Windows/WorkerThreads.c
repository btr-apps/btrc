/* The worker pool on Windows.
 *
 * Every worker registers with MMCSS under the "Pro Audio" task, the task WASAPI
 * audio threads use, at critical priority. The first worker's registration
 * makes the pool's task and the others join it, so MMCSS schedules the pool as
 * one task; a thread MMCSS refuses falls back to time-critical priority. MMCSS
 * has no period, so the pool's period only bounds how long idle workers spin.
 * There is no audio workgroup to join: the workgroup calls report none. Idle
 * workers sleep in WaitOnAddress. */

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0602
#endif

#include "../Native/WorkerPool.h"
#include "../Native/WorkerPoolPlatform.h"

#include <windows.h>
#include <avrt.h>
#include <stdlib.h>
#include <stdbool.h>
#include <stddef.h>

typedef BOOL(WINAPI *BtrcWaitOnAddressFn)(volatile VOID *, PVOID, SIZE_T, DWORD);
typedef VOID(WINAPI *BtrcWakeByAddressSingleFn)(PVOID);
typedef VOID(WINAPI *BtrcWakeByAddressAllFn)(PVOID);

static inline int wtOnline(void);
static inline unsigned int wtTopology(unsigned char* records, unsigned int capacity);
struct WinCore;
struct WinEnrollment;
struct WorkerPriority;
static inline struct WinCore wtCore(const unsigned char *records, unsigned int offset, unsigned int remaining);
static inline struct WinEnrollment wtRegister(uint32_t task);
static inline int wtRevert(void* handle);
static inline struct WorkerPriority wtPriority(void);
static inline int wtCritical(void);
static inline int wtRestore(int priority);
static inline uint32_t wtTask(BtrcRealtimePlatform* platform);
static inline void wtPublish(BtrcRealtimePlatform* platform, uint32_t task);
static inline void wtSleep(unsigned int milliseconds);

struct WorkerSleep;
static inline struct WorkerSleep wtNap(struct WorkerSleep duration);
static inline int wtCreate(BtrcRealtimePlatform *platform, int slot, struct WorkerThreadStart *start);
static inline void wtJoin(BtrcRealtimePlatform *platform, int slot);
static inline void wtWake(BtrcRealtimePlatform *platform, void *word, int count);

#include "WorkerThreadsPolicy.generated.h"

_Static_assert(WORKER_THREADS == BTRC_REALTIME_MAX_WORKERS, "worker slot capacity");

typedef struct WorkerSlot {
    HANDLE thread;
    HANDLE mmcss;
    struct WorkerThreadStart start;
} WorkerSlot;

struct BtrcRealtimePlatform {
    WorkerThreads roster;
    /* The MMCSS task the first worker made; 0 until then. */
    volatile LONG task;
    /* WaitOnAddress / WakeByAddress* resolved once at open from the already-
     * loaded kernelbase module so MinGW/zig and MSVC link identically without
     * requiring MSVC's synchronization.lib or an extra LoadLibrary. */
    BtrcWaitOnAddressFn waitOnAddress;
    BtrcWakeByAddressSingleFn wakeByAddressSingle;
    BtrcWakeByAddressAllFn wakeByAddressAll;
    WorkerSlot slots[];
};

/* QueryPerformanceFrequency and QueryPerformanceCounter read shared memory and
 * cannot fail on Windows XP and later. */
long long btrcRealtimePlatformNow(void) {
    LARGE_INTEGER frequency;
    LARGE_INTEGER counter;
    QueryPerformanceFrequency(&frequency);
    QueryPerformanceCounter(&counter);
    LONGLONG ticks = frequency.QuadPart > 0 ? frequency.QuadPart : 1;
    LONGLONG seconds = counter.QuadPart / ticks;
    LONGLONG rest = counter.QuadPart % ticks;
    return (long long)(seconds * 1000000000LL + rest * 1000000000LL / ticks);
}

long long btrcRealtimeMonotonicNanoseconds(void) { return btrcRealtimePlatformNow(); }

long long btrcRealtimeCpuNanoseconds(int process) {
    FILETIME created, exited, kernel, user;
    BOOL ok = process ? GetProcessTimes(GetCurrentProcess(), &created, &exited, &kernel, &user)
                      : GetThreadTimes(GetCurrentThread(), &created, &exited, &kernel, &user);
    if (!ok) return 0;
    return winCpuTime(kernel.dwHighDateTime, kernel.dwLowDateTime, user.dwHighDateTime, user.dwLowDateTime);
}

static inline void wtSleep(unsigned int milliseconds) { Sleep(milliseconds); }

static inline WorkerSleep wtNap(WorkerSleep duration) {
    wtSleep(winMilliseconds(duration));
    return (WorkerSleep){0};
}

void btrcRealtimePlatformSleep(long long nanoseconds) { workerThreadSleep(nanoseconds); }

static inline WinEnrollment wtRegister(uint32_t task) {
    DWORD id = (DWORD)task;
    HANDLE handle = AvSetMmThreadCharacteristicsW(L"Pro Audio", &id);
    if (handle != NULL) { AvSetMmThreadPriority(handle, AVRT_PRIORITY_CRITICAL); }
    return (WinEnrollment){handle, (uint32_t)id, handle != NULL};
}

static inline int wtRevert(void *handle) { return AvRevertMmThreadCharacteristics(handle) != FALSE; }

static inline WorkerPriority wtPriority(void) {
    int previous = GetThreadPriority(GetCurrentThread());
    return (WorkerPriority){previous, previous != THREAD_PRIORITY_ERROR_RETURN};
}

static inline int wtCritical(void) { return SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL) != FALSE; }
static inline int wtRestore(int priority) { return SetThreadPriority(GetCurrentThread(), priority) != FALSE; }

static inline uint32_t wtTask(BtrcRealtimePlatform *platform) {
    return (uint32_t)InterlockedCompareExchange(&platform->task, 0, 0);
}

static inline void wtPublish(BtrcRealtimePlatform *platform, uint32_t task) {
    InterlockedExchange(&platform->task, (LONG)task);
}

static _Thread_local WinThreadState driver;

int btrcRealtimePlatformPromoteCurrent(long long periodNanoseconds) {
    (void)periodNanoseconds;
    return winPromote(&driver);
}

int btrcRealtimeDemoteCurrentThread(void) { return winDemote(&driver); }

static inline int wtOnline(void) {
    SYSTEM_INFO info;
    GetSystemInfo(&info);
    return (int)info.dwNumberOfProcessors;
}

static inline unsigned int wtTopology(unsigned char *records, unsigned int capacity) {
    DWORD bytes = (DWORD)capacity;
    BOOL ok = GetLogicalProcessorInformationEx(RelationProcessorCore,
        (PSYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX)records, &bytes);
    return ok || records == NULL ? (unsigned int)bytes : 0u;
}

static inline WinCore wtCore(const unsigned char *records, unsigned int offset, unsigned int remaining) {
    const SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX *entry = (const SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX *)(records + offset);
    size_t minimum = offsetof(SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX, Processor) + sizeof(PROCESSOR_RELATIONSHIP);
    if (remaining < minimum || entry->Size < minimum) { return (WinCore){0}; }
    return (WinCore){(unsigned int)entry->Size, entry->Processor.EfficiencyClass};
}

int btrcRealtimePlatformPerformanceCores(void) { return winCores(); }

BtrcRealtimePlatform *btrcRealtimePlatformOpen(int workers, long long periodNanoseconds) {
    BtrcRealtimePlatform *platform = workerThreadStorage(workers, sizeof *platform, sizeof(WorkerSlot));
    if (platform == NULL) { return NULL; }
    platform->roster = workerThreads(workers, periodNanoseconds);
    HMODULE synch = GetModuleHandleW(L"kernelbase.dll");
    if (synch == NULL) { synch = GetModuleHandleW(L"api-ms-win-core-synch-l1-2-0.dll"); }
    if (synch != NULL) {
        platform->waitOnAddress = (BtrcWaitOnAddressFn)(void (*)(void))GetProcAddress(synch, "WaitOnAddress");
        platform->wakeByAddressSingle = (BtrcWakeByAddressSingleFn)(void (*)(void))GetProcAddress(synch, "WakeByAddressSingle");
        platform->wakeByAddressAll = (BtrcWakeByAddressAllFn)(void (*)(void))GetProcAddress(synch, "WakeByAddressAll");
    }
    return platform;
}

void btrcRealtimePlatformClose(BtrcRealtimePlatform *platform) {
    if (platform == NULL) { return; }
    free(platform);
}

static DWORD WINAPI workerThread(LPVOID raw) {
    struct WorkerThreadStart *start = raw;
    start->entry(start->argument);
    return 0;
}

static inline int wtCreate(BtrcRealtimePlatform *platform, int slot, struct WorkerThreadStart *start) {
    WorkerSlot *worker = &platform->slots[slot];
    worker->start = *start;
    worker->thread = CreateThread(NULL, 0, workerThread, &worker->start, 0, NULL);
    return worker->thread != NULL ? 0 : -1;
}

static inline void wtJoin(BtrcRealtimePlatform *platform, int slot) {
    HANDLE thread = platform->slots[slot].thread;
    WaitForSingleObject(thread, INFINITE);
    CloseHandle(thread);
}

int btrcRealtimePlatformStart(BtrcRealtimePlatform *platform, int index, void *(*entry)(void *), void *argument) {
    struct WorkerThreadStart start = {entry, argument};
    return workerThreadStart(&platform->roster, platform, index, &start);
}

void btrcRealtimePlatformJoin(BtrcRealtimePlatform *platform, int index) {
    workerThreadJoin(&platform->roster, platform, index);
}

int btrcRealtimePlatformWorkerBegin(BtrcRealtimePlatform *platform, int index) {
    WinEnrollment worker = winEnroll(platform, index);
    platform->slots[index - 1].mmcss = worker.handle;
    return worker.promoted;
}

void btrcRealtimePlatformWorkerEnd(BtrcRealtimePlatform *platform, int index) {
    winLeave(platform->slots[index - 1].mmcss);
    platform->slots[index - 1].mmcss = NULL;
}

void btrcRealtimePlatformAfterStart(BtrcRealtimePlatform *platform, int workers, int *promoted) {
    (void)platform;
    (void)workers;
    (void)promoted;
}

void btrcRealtimePlatformWorkerIdle(BtrcRealtimePlatform *platform, int index) {
    (void)platform;
    (void)index;
}

void btrcRealtimePlatformWait(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, uint32_t expected, long long timeoutNanoseconds) {
    DWORD milliseconds = (DWORD)winMilliseconds(workerSleepTime(timeoutNanoseconds));
    if (platform != NULL && platform->waitOnAddress != NULL) {
        platform->waitOnAddress((volatile VOID *)word, &expected, sizeof expected, milliseconds);
        return;
    }
    Sleep(milliseconds > 0u ? 1u : 0u);
}

void btrcRealtimePlatformWorkerYield(BtrcRealtimePlatform *platform, long long now) {
    (void)platform;
    (void)now;
}

int btrcRealtimePlatformWorkerRealtime(BtrcRealtimePlatform *platform) {
    (void)platform;
    return 1;
}

static inline void wtWake(BtrcRealtimePlatform *platform, void *word, int count) {
    if (count == WORKER_BROADCAST) {
        if (platform->wakeByAddressAll != NULL) { platform->wakeByAddressAll(word); }
    } else if (platform->wakeByAddressSingle != NULL) {
        platform->wakeByAddressSingle(word);
    }
}

void btrcRealtimePlatformWake(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, int count) {
    if (platform != NULL) { workerThreadWake(platform, word, count, platform->roster.capacity, WORKER_ADDRESS); }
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
    (void)platform;
    (void)now;
}

void btrcRealtimePlatformPeriodEnd(BtrcRealtimePlatform *platform, long long now) {
    (void)platform;
    (void)now;
}
