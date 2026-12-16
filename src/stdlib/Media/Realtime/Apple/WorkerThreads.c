/* The worker pool on macOS and iOS.
 *
 * Each worker takes the Mach time-constraint policy CoreAudio gives its own IO
 * thread, sized to the pool's period: computation is three quarters of the
 * period and the constraint is the whole period. Idle workers sleep in
 * os_sync_wait_on_address (macOS 14.4 and iOS 17.4 or later, looked up at run
 * time) or, before those, on a Mach semaphore.
 *
 * Apple silicon schedules threads that share an audio deadline together only
 * when they are in the device IO thread's os_workgroup. On macOS the pool can
 * join the workgroup of a CoreAudio device; on both systems it can make its own
 * audio work interval, which the thread that calls the runs joins and brackets
 * each period with. Workers join a new workgroup the next time they are idle.
 * Before retaining a published workgroup a worker protects it for the short
 * interval between lookup and ownership. */

#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE 1
#endif

#include "../Native/WorkerPool.h"
#include "../Native/WorkerPoolPlatform.h"

#include <TargetConditionals.h>
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <mach/semaphore.h>
#include <mach/thread_policy.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <time.h>

#include <AudioToolbox/AudioWorkInterval.h>
#include <os/workgroup.h>
#if TARGET_OS_OSX
#include <CoreAudio/CoreAudio.h>
#endif

#include <stdbool.h>

static inline int awCpuCount(const char* key);
static inline void* awExchange(BtrcRealtimePlatform* platform, void* group);
static inline void* awCurrent(BtrcRealtimePlatform* platform);
static inline uint32_t awGeneration(BtrcRealtimePlatform* platform);
static inline void awPublish(BtrcRealtimePlatform* platform, int kind);
static inline void awProtect(BtrcRealtimePlatform* platform, int index, void* group);
static inline void* awProtected(BtrcRealtimePlatform* platform, int index);
static inline void awLeave(BtrcRealtimePlatform* platform, int index);
static inline int awJoin(BtrcRealtimePlatform* platform, int index, void* group);
static inline void awRetain(void* group);
static inline void awRelease(void* group);
static inline unsigned int awDeviceCount(void);
static inline unsigned int awDevices(uint32_t* devices, unsigned int capacity);
static inline int awUid(uint32_t device, char* text, int capacity);
static inline uint32_t awFindDevice(const char* uid);
static inline uint32_t awDefaultDevice(void);
static inline void* awDeviceGroup(uint32_t device);
static inline void* awNewInterval(void);

struct WorkerSleep;
static inline struct WorkerSleep wtNap(struct WorkerSleep duration);
static inline int wtCreate(BtrcRealtimePlatform *platform, int slot, struct WorkerThreadStart *start);
static inline void wtJoin(BtrcRealtimePlatform *platform, int slot);
static inline void wtWake(BtrcRealtimePlatform *platform, void *word, int count);

#include "WorkerThreadsPolicy.generated.h"

_Static_assert(WORKER_THREADS == BTRC_REALTIME_MAX_WORKERS, "worker slot capacity");

typedef int (*AddressWait)(void *address, uint64_t value, size_t size, uint32_t flags, uint32_t clock, uint64_t timeout);
typedef int (*AddressWake)(void *address, size_t size, uint32_t flags);

/* What one worker joined. */
typedef struct WorkerJoin {
    pthread_t thread;
    os_workgroup_t workgroup;
    os_workgroup_join_token_s token;
    _Atomic(os_workgroup_t) protectedGroup;
    uint32_t generation;
} WorkerJoin;

struct BtrcRealtimePlatform {
    WorkerThreads roster;
    uint64_t periodTicks;
    semaphore_t semaphore;
    int hasSemaphore;
    AddressWait addressWait;
    AddressWake addressWake;
    AddressWake addressWakeAll;
    _Atomic(os_workgroup_t) workgroup;
    _Atomic uint32_t workgroupGeneration;
    int workgroupKind;
    AppleGroups groups;
    /* The interval the calling thread joined, and its token. */
    os_workgroup_t intervalJoined;
    os_workgroup_join_token_s intervalToken;
    WorkerJoin joins[];
};

long long btrcRealtimePlatformNow(void) { return (long long)clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

long long btrcRealtimeMonotonicNanoseconds(void) { return (long long)clock_gettime_nsec_np(CLOCK_MONOTONIC); }

long long btrcRealtimeCpuNanoseconds(int process) {
    return (long long)clock_gettime_nsec_np(process ? CLOCK_PROCESS_CPUTIME_ID : CLOCK_THREAD_CPUTIME_ID);
}

int btrcRealtimeDemoteCurrentThread(void) {
    thread_standard_policy_data_t policy = {0};
    return thread_policy_set(pthread_mach_thread_np(pthread_self()), THREAD_STANDARD_POLICY,
        (thread_policy_t)&policy, THREAD_STANDARD_POLICY_COUNT) == KERN_SUCCESS;
}

static inline WorkerSleep wtNap(WorkerSleep duration) {
    struct timespec nap = {(time_t)duration.seconds, (long)duration.nanoseconds};
    if (nanosleep(&nap, &nap) != 0 && errno == EINTR) {
        return (WorkerSleep){(long long)nap.tv_sec, (int)nap.tv_nsec};
    }
    return (WorkerSleep){0};
}

void btrcRealtimePlatformSleep(long long nanoseconds) { workerThreadSleep(nanoseconds); }

static uint64_t nanosecondsToTicks(long long nanoseconds) {
    mach_timebase_info_data_t timebase;
    if (mach_timebase_info(&timebase) != KERN_SUCCESS || timebase.numer == 0u) { return 0u; }
    return appleTicks(nanoseconds, timebase.numer, timebase.denom);
}

int btrcRealtimePlatformPromoteCurrent(long long periodNanoseconds) {
    mach_timebase_info_data_t timebase;
    if (mach_timebase_info(&timebase) != KERN_SUCCESS) { return 0; }
    AppleSchedule schedule = appleSchedule(periodNanoseconds, timebase.numer, timebase.denom);
    thread_time_constraint_policy_data_t policy;
    policy.period = schedule.period;
    policy.computation = schedule.computation;
    policy.constraint = policy.period;
    policy.preemptible = 1;
    if (policy.period == 0u) { return 0; }
    mach_port_t thread = pthread_mach_thread_np(pthread_self());
    kern_return_t result =
        thread_policy_set(thread, THREAD_TIME_CONSTRAINT_POLICY, (thread_policy_t)&policy, THREAD_TIME_CONSTRAINT_POLICY_COUNT);
    return result == KERN_SUCCESS ? 1 : 0;
}

static inline int awCpuCount(const char *key) {
    int count = 0;
    size_t length = sizeof count;
    return sysctlbyname(key, &count, &length, NULL, 0) == 0 ? count : 0;
}

int btrcRealtimePlatformPerformanceCores(void) { return appleCores(); }

BtrcRealtimePlatform *btrcRealtimePlatformOpen(int workers, long long periodNanoseconds) {
    BtrcRealtimePlatform *platform = workerThreadStorage(workers, sizeof *platform, sizeof(WorkerJoin));
    if (platform == NULL) { return NULL; }
    atomic_init(&platform->workgroup, (os_workgroup_t)NULL);
    atomic_init(&platform->workgroupGeneration, 0u);
    platform->roster = workerThreads(workers, periodNanoseconds);
    platform->groups.workers = workers;
    for (int i = 0; i < workers; i++) { atomic_init(&platform->joins[i].protectedGroup, (os_workgroup_t)NULL); }
    platform->periodTicks = nanosecondsToTicks(periodNanoseconds);
    /* dlsym returns an object pointer; ISO C has no cast from it to a function
     * pointer, so the bits are copied. */
    void *wait = dlsym(RTLD_DEFAULT, "os_sync_wait_on_address_with_timeout");
    void *wake = dlsym(RTLD_DEFAULT, "os_sync_wake_by_address_any");
    void *wakeAll = dlsym(RTLD_DEFAULT, "os_sync_wake_by_address_all");
    if (wait != NULL && wake != NULL && wakeAll != NULL) {
        memcpy(&platform->addressWait, &wait, sizeof platform->addressWait);
        memcpy(&platform->addressWake, &wake, sizeof platform->addressWake);
        memcpy(&platform->addressWakeAll, &wakeAll, sizeof platform->addressWakeAll);
    } else if (semaphore_create(mach_task_self(), &platform->semaphore, SYNC_POLICY_FIFO, 0) == KERN_SUCCESS) {
        platform->hasSemaphore = 1;
    } else {
        btrcRealtimePlatformClose(platform);
        return NULL;
    }
    return platform;
}

void btrcRealtimePlatformClose(BtrcRealtimePlatform *platform) {
    if (platform == NULL) { return; }
    btrcRealtimePlatformClearWorkgroup(platform);
    if (platform->hasSemaphore) { semaphore_destroy(mach_task_self(), platform->semaphore); }
    free(platform);
}

static inline int wtCreate(BtrcRealtimePlatform *platform, int slot, struct WorkerThreadStart *start) {
    return pthread_create(&platform->joins[slot].thread, NULL, start->entry, start->argument);
}

static inline void wtJoin(BtrcRealtimePlatform *platform, int slot) {
    pthread_join(platform->joins[slot].thread, NULL);
}

int btrcRealtimePlatformStart(BtrcRealtimePlatform *platform, int index, void *(*entry)(void *), void *argument) {
    struct WorkerThreadStart start = {entry, argument};
    return workerThreadStart(&platform->roster, platform, index, &start);
}

void btrcRealtimePlatformJoin(BtrcRealtimePlatform *platform, int index) {
    workerThreadJoin(&platform->roster, platform, index);
}

int btrcRealtimePlatformWorkerBegin(BtrcRealtimePlatform *platform, int index) {
    char name[32];
    snprintf(name, sizeof name, "btrc.realtime.%d", index);
    pthread_setname_np(name);
    return btrcRealtimePlatformPromoteCurrent(platform->roster.period);
}

static inline void *awExchange(BtrcRealtimePlatform *platform, void *group) {
    return atomic_exchange_explicit(&platform->workgroup, (os_workgroup_t)group, memory_order_seq_cst);
}

static inline void *awCurrent(BtrcRealtimePlatform *platform) {
    return atomic_load_explicit(&platform->workgroup, memory_order_seq_cst);
}

static inline uint32_t awGeneration(BtrcRealtimePlatform *platform) {
    return atomic_load_explicit(&platform->workgroupGeneration, memory_order_acquire);
}

static inline void awPublish(BtrcRealtimePlatform *platform, int kind) {
    platform->workgroupKind = kind;
    atomic_fetch_add_explicit(&platform->workgroupGeneration, 1u, memory_order_acq_rel);
}

static inline void awProtect(BtrcRealtimePlatform *platform, int index, void *group) {
    atomic_store_explicit(&platform->joins[index].protectedGroup, (os_workgroup_t)group, memory_order_seq_cst);
}

static inline void *awProtected(BtrcRealtimePlatform *platform, int index) {
    return atomic_load_explicit(&platform->joins[index].protectedGroup, memory_order_seq_cst);
}

static inline void awLeave(BtrcRealtimePlatform *platform, int index) {
    if (index < 0) {
        if (platform->intervalJoined != NULL) {
            os_workgroup_leave(platform->intervalJoined, &platform->intervalToken);
            platform->intervalJoined = NULL;
        }
        return;
    }
    WorkerJoin *join = &platform->joins[index];
    if (join->workgroup != NULL) {
        os_workgroup_leave(join->workgroup, &join->token);
        os_release(join->workgroup);
        join->workgroup = NULL;
    }
}

void btrcRealtimePlatformWorkerEnd(BtrcRealtimePlatform *platform, int index) {
    awLeave(platform, index - 1);
}

static inline int awJoin(BtrcRealtimePlatform *platform, int index, void *group) {
    os_workgroup_t workgroup = group;
    WorkerJoin *join = index < 0 ? NULL : &platform->joins[index];
    os_workgroup_join_token_s *token = join ? &join->token : &platform->intervalToken;
    if (os_workgroup_join(workgroup, token) != 0) { return 0; }
    if (join) { join->workgroup = workgroup; }
    else { platform->intervalJoined = workgroup; }
    return 1;
}

static inline void awRetain(void *raw) {
    os_workgroup_t group = raw;
    os_retain(group);
}

static inline void awRelease(void *raw) {
    os_workgroup_t group = raw;
    os_release(group);
}

void btrcRealtimePlatformAfterStart(BtrcRealtimePlatform *platform, int workers, int *promoted) {
    (void)platform;
    (void)workers;
    (void)promoted;
}

void btrcRealtimePlatformWorkerIdle(BtrcRealtimePlatform *platform, int index) {
    WorkerJoin *join = &platform->joins[index - 1];
    join->generation = appleRefresh(platform, index - 1, join->generation);
}

void btrcRealtimePlatformWait(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, uint32_t expected, long long timeoutNanoseconds) {
    if (platform->addressWait != NULL) {
        platform->addressWait((void *)word, expected, sizeof(uint32_t), 0u, (uint32_t)OS_CLOCK_MACH_ABSOLUTE_TIME, (uint64_t)timeoutNanoseconds);
        return;
    }
    if (atomic_load_explicit(word, memory_order_acquire) != expected) { return; }
    WorkerSleep duration = workerSleepTime(timeoutNanoseconds);
    mach_timespec_t limit = {(unsigned int)duration.seconds, (clock_res_t)duration.nanoseconds};
    semaphore_timedwait(platform->semaphore, limit);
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
    if (platform->hasSemaphore) { semaphore_signal(platform->semaphore); }
    else if (count == WORKER_BROADCAST) { platform->addressWakeAll(word, sizeof(uint32_t), 0u); }
    else { platform->addressWake(word, sizeof(uint32_t), 0u); }
}

void btrcRealtimePlatformWake(BtrcRealtimePlatform *platform, _Atomic uint32_t *word, int count) {
    workerThreadWake(platform, word, count, platform->roster.capacity, platform->hasSemaphore ? WORKER_SEMAPHORE : WORKER_ADDRESS);
}

#if TARGET_OS_OSX
static inline unsigned int awDeviceCount(void) {
    AudioObjectPropertyAddress list = {kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    UInt32 bytes = 0;
    if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &list, 0, NULL, &bytes) != noErr) { return 0; }
    return bytes / (UInt32)sizeof(AudioObjectID);
}

static inline unsigned int awDevices(uint32_t *devices, unsigned int capacity) {
    AudioObjectPropertyAddress list = {kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    UInt32 bytes = capacity * (UInt32)sizeof(AudioObjectID);
    if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &list, 0, NULL, &bytes, devices) != noErr) { return 0; }
    return bytes / (UInt32)sizeof(AudioObjectID);
}

static inline int awUid(uint32_t device, char *text, int capacity) {
    AudioObjectPropertyAddress address = {kAudioDevicePropertyDeviceUID, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    CFStringRef uid = NULL;
    UInt32 size = (UInt32)sizeof uid;
    if (AudioObjectGetPropertyData(device, &address, 0, NULL, &size, &uid) != noErr || uid == NULL) { return 0; }
    int ok = CFStringGetCString(uid, text, (CFIndex)capacity, kCFStringEncodingUTF8);
    CFRelease(uid);
    return ok;
}

static inline uint32_t awFindDevice(const char *text) {
    CFStringRef uid = CFStringCreateWithCString(kCFAllocatorDefault, text, kCFStringEncodingUTF8);
    if (uid == NULL) { return kAudioObjectUnknown; }
    AudioObjectPropertyAddress address = {kAudioHardwarePropertyTranslateUIDToDevice, kAudioObjectPropertyScopeGlobal,
                                          kAudioObjectPropertyElementMain};
    AudioObjectID device = kAudioObjectUnknown;
    UInt32 size = (UInt32)sizeof device;
    OSStatus result = AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, (UInt32)sizeof uid, &uid, &size, &device);
    CFRelease(uid);
    return result == noErr ? device : kAudioObjectUnknown;
}

static inline uint32_t awDefaultDevice(void) {
    AudioObjectPropertyAddress address = {kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyScopeGlobal,
                                          kAudioObjectPropertyElementMain};
    AudioObjectID device = kAudioObjectUnknown;
    UInt32 size = (UInt32)sizeof device;
    return AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, 0, NULL, &size, &device) == noErr ? device : kAudioObjectUnknown;
}

static inline void *awDeviceGroup(uint32_t device) {
    AudioObjectPropertyAddress address = {kAudioDevicePropertyIOThreadOSWorkgroup, kAudioObjectPropertyScopeGlobal,
                                          kAudioObjectPropertyElementMain};
    os_workgroup_t group = NULL;
    UInt32 size = (UInt32)sizeof group;
    return AudioObjectGetPropertyData(device, &address, 0, NULL, &size, &group) == noErr ? group : NULL;
}
#else
static inline unsigned int awDeviceCount(void) { return 0; }
static inline unsigned int awDevices(uint32_t *devices, unsigned int capacity) { (void)devices; (void)capacity; return 0; }
static inline int awUid(uint32_t device, char *text, int capacity) { (void)device; (void)text; (void)capacity; return 0; }
static inline uint32_t awFindDevice(const char *text) { (void)text; return 0; }
static inline uint32_t awDefaultDevice(void) { return 0; }
static inline void *awDeviceGroup(uint32_t device) { (void)device; return NULL; }
#endif

int btrcRealtimePlatformUseDevice(BtrcRealtimePlatform *platform, const char *deviceId) {
#if TARGET_OS_OSX
    return appleDevice(platform, &platform->groups, deviceId);
#else
    (void)platform;
    (void)deviceId;
    return 0;
#endif
}

static inline void *awNewInterval(void) {
    return AudioWorkIntervalCreate("btrc.realtime", OS_CLOCK_MACH_ABSOLUTE_TIME, NULL);
}

int btrcRealtimePlatformUseInterval(BtrcRealtimePlatform *platform) {
    return appleInterval(platform, &platform->groups);
}

void btrcRealtimePlatformClearWorkgroup(BtrcRealtimePlatform *platform) {
    appleClear(platform, &platform->groups);
}

int btrcRealtimePlatformWorkgroupKind(BtrcRealtimePlatform *platform) { return platform->workgroupKind; }

void btrcRealtimePlatformPeriodBegin(BtrcRealtimePlatform *platform, long long now) {
    (void)now;
    if (platform->workgroupKind != BTRC_REALTIME_WORKGROUP_INTERVAL || platform->periodTicks == 0u) { return; }
    os_workgroup_t workgroup = atomic_load_explicit(&platform->workgroup, memory_order_relaxed);
    if (workgroup == NULL) { return; }
    uint64_t start = mach_absolute_time();
    (void)os_workgroup_interval_start((os_workgroup_interval_t)workgroup, start, start + platform->periodTicks, NULL);
}

void btrcRealtimePlatformPeriodEnd(BtrcRealtimePlatform *platform, long long now) {
    (void)now;
    if (platform->workgroupKind != BTRC_REALTIME_WORKGROUP_INTERVAL) { return; }
    os_workgroup_t workgroup = atomic_load_explicit(&platform->workgroup, memory_order_relaxed);
    if (workgroup != NULL) { (void)os_workgroup_interval_finish((os_workgroup_interval_t)workgroup, NULL); }
}
