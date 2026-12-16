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

typedef BOOL(WINAPI *BtrcWaitOnAddressFn)(volatile VOID *, PVOID, SIZE_T, DWORD);
typedef VOID(WINAPI *BtrcWakeByAddressSingleFn)(PVOID);
typedef VOID(WINAPI *BtrcWakeByAddressAllFn)(PVOID);

/* Worker thread state, handed to the thread so the platform can wrap entry. */
typedef struct WorkerStart {
    void *(*entry)(void *);
    void *argument;
} WorkerStart;

struct BtrcRealtimePlatform {
    int workers;
    long long periodNanoseconds;
    HANDLE *threads;
    WorkerStart *starts;
    HANDLE *mmcss;
    /* The MMCSS task the first worker made; 0 until then. */
    volatile LONG task;
    /* WaitOnAddress / WakeByAddress* resolved once at open from the already-
     * loaded kernelbase module so MinGW/zig and MSVC link identically without
     * requiring MSVC's synchronization.lib or an extra LoadLibrary. */
    BtrcWaitOnAddressFn waitOnAddress;
    BtrcWakeByAddressSingleFn wakeByAddressSingle;
    BtrcWakeByAddressAllFn wakeByAddressAll;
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
    uint64_t k = ((uint64_t)kernel.dwHighDateTime << 32) | kernel.dwLowDateTime;
    uint64_t u = ((uint64_t)user.dwHighDateTime << 32) | user.dwLowDateTime;
    return (long long)((k + u) * 100ULL);
}

void btrcRealtimePlatformSleep(long long nanoseconds) {
    if (nanoseconds <= 0) { return; }
    DWORD milliseconds = (DWORD)((nanoseconds + 999999LL) / 1000000LL);
    Sleep(milliseconds);
}

static HANDLE registerProAudio(DWORD *task) {
    HANDLE handle = AvSetMmThreadCharacteristicsW(L"Pro Audio", task);
    if (handle != NULL) { AvSetMmThreadPriority(handle, AVRT_PRIORITY_CRITICAL); }
    return handle;
}

/* Unlike a pool worker, an external driver owns its own MMCSS registration. */
static _Thread_local HANDLE driverTask;
static _Thread_local int driverPriority = THREAD_PRIORITY_ERROR_RETURN;

int btrcRealtimePlatformPromoteCurrent(long long periodNanoseconds) {
    (void)periodNanoseconds;
    if (driverTask || driverPriority != THREAD_PRIORITY_ERROR_RETURN) return 1;
    DWORD task = 0;
    driverTask = registerProAudio(&task);
    if (driverTask) return 1;
    int previous = GetThreadPriority(GetCurrentThread());
    if (previous == THREAD_PRIORITY_ERROR_RETURN || !SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL)) return 0;
    driverPriority = previous;
    return 1;
}

int btrcRealtimeDemoteCurrentThread(void) {
    if (driverTask) {
        if (!AvRevertMmThreadCharacteristics(driverTask)) return 0;
        driverTask = NULL;
    } else if (driverPriority != THREAD_PRIORITY_ERROR_RETURN) {
        if (!SetThreadPriority(GetCurrentThread(), driverPriority)) return 0;
        driverPriority = THREAD_PRIORITY_ERROR_RETURN;
    }
    return 1;
}

int btrcRealtimePlatformPerformanceCores(void) {
    DWORD bytes = 0;
    GetLogicalProcessorInformationEx(RelationProcessorCore, NULL, &bytes);
    if (bytes == 0u) {
        SYSTEM_INFO info;
        GetSystemInfo(&info);
        return info.dwNumberOfProcessors > 0u ? (int)info.dwNumberOfProcessors : 1;
    }
    unsigned char *buffer = malloc(bytes);
    if (buffer == NULL || !GetLogicalProcessorInformationEx(RelationProcessorCore, (PSYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX)buffer, &bytes)) {
        free(buffer);
        return 1;
    }
    /* Cores of the highest efficiency class are the performance cores. */
    int best = -1;
    int count = 0;
    for (DWORD at = 0; at < bytes;) {
        PSYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX entry = (PSYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX)(buffer + at);
        int efficiency = entry->Processor.EfficiencyClass;
        if (efficiency > best) {
            best = efficiency;
            count = 1;
        } else if (efficiency == best) {
            count++;
        }
        at += entry->Size;
    }
    free(buffer);
    return count > 0 ? count : 1;
}

BtrcRealtimePlatform *btrcRealtimePlatformOpen(int workers, long long periodNanoseconds) {
    BtrcRealtimePlatform *platform = calloc(1, sizeof *platform);
    if (platform == NULL) { return NULL; }
    size_t slots = workers > 0 ? (size_t)workers : 1u;
    platform->threads = calloc(slots, sizeof(HANDLE));
    platform->starts = calloc(slots, sizeof(WorkerStart));
    platform->mmcss = calloc(slots, sizeof(HANDLE));
    if (platform->threads == NULL || platform->starts == NULL || platform->mmcss == NULL) {
        btrcRealtimePlatformClose(platform);
        return NULL;
    }
    platform->workers = workers;
    platform->periodNanoseconds = periodNanoseconds;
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
    free(platform->threads);
    free(platform->starts);
    free(platform->mmcss);
    free(platform);
}

static DWORD WINAPI workerThread(LPVOID raw) {
    WorkerStart *start = raw;
    start->entry(start->argument);
    return 0;
}

int btrcRealtimePlatformStart(BtrcRealtimePlatform *platform, int index, void *(*entry)(void *), void *argument) {
    if (index < 1 || index > platform->workers) { return -1; }
    WorkerStart *start = &platform->starts[index - 1];
    start->entry = entry;
    start->argument = argument;
    HANDLE thread = CreateThread(NULL, 0, workerThread, start, 0, NULL);
    if (thread == NULL) { return -1; }
    platform->threads[index - 1] = thread;
    return 0;
}

void btrcRealtimePlatformJoin(BtrcRealtimePlatform *platform, int index) {
    if (index < 1 || index > platform->workers || platform->threads[index - 1] == NULL) { return; }
    WaitForSingleObject(platform->threads[index - 1], INFINITE);
    CloseHandle(platform->threads[index - 1]);
    platform->threads[index - 1] = NULL;
}

int btrcRealtimePlatformWorkerBegin(BtrcRealtimePlatform *platform, int index) {
    /* Worker 1 makes the task; the others wait for it and join it. */
    DWORD task = 0;
    if (index > 1) {
        for (int waited = 0; waited < 2000 && InterlockedCompareExchange(&platform->task, 0, 0) == 0; waited++) { Sleep(1); }
        task = (DWORD)InterlockedCompareExchange(&platform->task, 0, 0);
    }
    HANDLE handle = registerProAudio(&task);
    if (handle == NULL && task != 0) {
        task = 0;
        handle = registerProAudio(&task);
    }
    if (index == 1) { InterlockedExchange(&platform->task, handle != NULL && task != 0 ? (LONG)task : -1); }
    platform->mmcss[index - 1] = handle;
    if (handle != NULL) { return 1; }
    return SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL) ? 1 : 0;
}

void btrcRealtimePlatformWorkerEnd(BtrcRealtimePlatform *platform, int index) {
    if (platform->mmcss[index - 1] != NULL) {
        AvRevertMmThreadCharacteristics(platform->mmcss[index - 1]);
        platform->mmcss[index - 1] = NULL;
    }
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
    DWORD milliseconds = (DWORD)((timeoutNanoseconds + 999999LL) / 1000000LL);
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

void btrcRealtimePlatformWake(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, int count) {
    if (platform == NULL) { return; }
    if (count >= platform->workers) {
        if (platform->wakeByAddressAll != NULL) { platform->wakeByAddressAll((PVOID)word); }
        return;
    }
    if (platform->wakeByAddressSingle == NULL) { return; }
    for (int i = 0; i < count; i++) { platform->wakeByAddressSingle((PVOID)word); }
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
