/* Shared regions on macOS, iOS, Linux and Android.
 *
 * macOS, iOS and Linux name a region with shm_open. Android has no POSIX
 * shared memory: a region there is an ASharedMemory descriptor that reaches
 * the other process over Binder or a socket, so only the unnamed forms work.
 * Waiting is a futex on Linux and Android, and os_sync_wait_on_address on
 * macOS 14.4 and iOS 17.4 or later; before those a waiter sleeps a
 * millisecond at a time. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#if defined(__APPLE__) && !defined(_DARWIN_C_SOURCE)
#define _DARWIN_C_SOURCE 1
#endif

#include "../ShmRing.h"
#include "../ShmRingPlatform.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#if defined(__APPLE__)
#include <TargetConditionals.h>
#include <dlfcn.h>
#include <sys/sysctl.h>
#elif defined(__linux__)
#include <linux/futex.h>
#include <sys/eventfd.h>
#include <sys/syscall.h>
#endif

#include <poll.h>

#if defined(__ANDROID__)
#include <android/sharedmem.h>
#endif

/* ---- regions ---- */

static int regionStyle(void);
static int regionProcessStart(uint32_t processId, uint64_t *start);
static int regionPoll(int consumerEnd, int timeout);
static void regionTemporary(char *name, size_t capacity) {
	static _Atomic unsigned counter;
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	snprintf(name, capacity, "/btrc-%x-%x-%05x", (unsigned)getpid(),
		atomic_fetch_add(&counter, 1u) & 0xffffu, (unsigned)(now.tv_nsec & 0xfffff));
}

static int regionSize(int descriptor, size_t bytes, int *systemError);
static int regionAcquire(const char *path, int create, size_t bytes, int *descriptor, int *systemError);
static int regionRemove(const char *path, int *systemError);
static int descriptorBytes(int descriptor, size_t *bytes, int *systemError);
static int regionDuplicate(int descriptor, int *systemError);
static int regionMap(int descriptor, size_t bytes, void **base, int *systemError);
static int regionDoorbell(int *ends, int *systemError);
static int regionNonblocking(int descriptor, int *systemError);
static int kernelWait(void);

#include "ShmRegionPolicy.generated.h"

_Static_assert(REGION_NAME_LIMIT == BTRC_SHM_NAME_LIMIT, "shared memory name limit");
_Static_assert(REGION_PATH_BYTES == BTRC_SHM_NAME_LIMIT + 4, "shared memory path capacity");
#define REGION_CHECK(name) _Static_assert((int)REGION_##name == (int)BTRC_SHM_RING_##name, "shared memory ABI: " #name)
REGION_CHECK(ERROR_NONE);
REGION_CHECK(ERROR_NAME);
REGION_CHECK(ERROR_EXISTS);
REGION_CHECK(ERROR_ABSENT);
REGION_CHECK(ERROR_UNSUPPORTED);
REGION_CHECK(ERROR_SYSTEM);
REGION_CHECK(ERROR_FORMAT);
REGION_CHECK(CAN_NAME);
REGION_CHECK(CAN_CROSS_PROCESS);
REGION_CHECK(CAN_DESCRIPTOR);
REGION_CHECK(CAN_BLOCK);
REGION_CHECK(CAN_DETECT_CRASH);
REGION_CHECK(CAN_PERSIST);
REGION_CHECK(CAN_KERNEL_WAIT);
#undef REGION_CHECK

static int regionStyle(void) {
#if defined(__ANDROID__)
	return REGION_DESCRIPTOR_ONLY;
#elif defined(__APPLE__) && TARGET_OS_IPHONE && !TARGET_OS_SIMULATOR
	return REGION_GROUPS;
#else
	return REGION_NAMED;
#endif
}

static int regionDuplicate(int descriptor, int *systemError) {
	int own = fcntl(descriptor, F_DUPFD_CLOEXEC, 0);
	if (own < 0) { *systemError = errno; }
	return own;
}

static int regionMap(int descriptor, size_t bytes, void **base, int *systemError) {
	*base = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED, descriptor, 0);
	if (*base != MAP_FAILED) { return 1; }
	*systemError = errno;
	return 0;
}

static int descriptorBytes(int descriptor, size_t *bytes, int *systemError) {
#if defined(__ANDROID__)
	size_t size = ASharedMemory_getSize(descriptor);
	if (size != 0) {
		*bytes = size;
		return 1;
	}
#endif
	struct stat status;
	if (fstat(descriptor, &status) != 0) {
		*systemError = errno;
		return 0;
	}
	*bytes = status.st_size > 0 ? (size_t)status.st_size : 0;
	return 1;
}

static int regionAcquire(const char *path, int create, size_t bytes, int *descriptor, int *systemError) {
#if defined(__ANDROID__)
	(void)path;
	(void)create;
	*descriptor = ASharedMemory_create("btrc-shm-ring", bytes);
	if (*descriptor < 0) {
		*systemError = errno;
		return BTRC_SHM_RING_ERROR_SYSTEM;
	}
#else
	(void)bytes;
	*descriptor = shm_open(path, create ? O_CREAT | O_EXCL | O_RDWR : O_RDWR, create ? 0600 : 0);
	if (*descriptor < 0) {
		*systemError = errno;
		if (create && *systemError == EEXIST) { return BTRC_SHM_RING_ERROR_EXISTS; }
		if (!create && *systemError == ENOENT) { return BTRC_SHM_RING_ERROR_ABSENT; }
		return BTRC_SHM_RING_ERROR_SYSTEM;
	}
#endif
	fcntl(*descriptor, F_SETFD, FD_CLOEXEC);
	return BTRC_SHM_RING_ERROR_NONE;
}

static int regionSize(int descriptor, size_t bytes, int *systemError) {
	/* macOS sizes a shared-memory object exactly once. */
	if (ftruncate(descriptor, (off_t)bytes) != 0) {
		*systemError = errno;
		return 0;
	}
#if defined(__linux__) && !defined(__ANDROID__)
	/* Reserve tmpfs pages now so a full /dev/shm reports an error instead
	 * of raising SIGBUS on the first write. */
	int reserved = posix_fallocate(descriptor, 0, (off_t)bytes);
	if (reserved == ENOSPC || reserved == EFBIG) {
		*systemError = reserved;
		return 0;
	}
#endif
	return 1;
}

static int regionRemove(const char *path, int *systemError) {
#if defined(__ANDROID__)
	(void)path;
	(void)systemError;
	return BTRC_SHM_RING_ERROR_UNSUPPORTED;
#else
	if (shm_unlink(path) == 0) { return BTRC_SHM_RING_ERROR_NONE; }
	*systemError = errno;
	return *systemError == ENOENT ? BTRC_SHM_RING_ERROR_ABSENT : BTRC_SHM_RING_ERROR_SYSTEM;
#endif
}

/* ---- processes ---- */

uint32_t btrcShmPlatformProcessId(void) { return (uint32_t)getpid(); }

static int regionProcessStart(uint32_t processId, uint64_t *start) {
	if (kill((pid_t)processId, 0) != 0 && errno == ESRCH) { return REGION_PROCESS_ABSENT; }
#if defined(__APPLE__)
	/* kill reports a zombie as present. The process table tells it apart. */
	struct kinfo_proc entry;
	size_t length = sizeof entry;
	int query[4] = {CTL_KERN, KERN_PROC, KERN_PROC_PID, (int)processId};
	if (sysctl(query, 4, &entry, &length, NULL, 0) != 0 || length != sizeof entry) { return REGION_PROCESS_UNKNOWN; }
	if (entry.kp_proc.p_stat == SZOMB) { return REGION_PROCESS_ABSENT; }
	*start = (uint64_t)entry.kp_proc.p_starttime.tv_sec * UINT64_C(1000000) + (uint64_t)entry.kp_proc.p_starttime.tv_usec;
	return REGION_PROCESS_KNOWN;
#else
	char path[40];
	snprintf(path, sizeof path, "/proc/%u/stat", (unsigned)processId);
	int descriptor = open(path, O_RDONLY | O_CLOEXEC);
	return descriptor < 0 ? REGION_PROCESS_UNKNOWN : regionReadStat(descriptor, start);
#endif
}

uint64_t btrcShmPlatformNowMilliseconds(void) {
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	return (uint64_t)now.tv_sec * 1000u + (uint64_t)now.tv_nsec / 1000000u;
}

/* ---- waiting ---- */

#if defined(__APPLE__)
/* os_sync_wait_on_address_with_timeout and os_sync_wake_by_address_all exist
 * from macOS 14.4 and iOS 17.4, later than the systems this builds for, so
 * they are looked up when first needed instead of linked. The flag 1 is
 * OS_SYNC_WAIT_ON_ADDRESS_SHARED and OS_SYNC_WAKE_BY_ADDRESS_SHARED, which
 * make the address mean the same in every process that maps the region; the
 * clock 32 is OS_CLOCK_MACH_ABSOLUTE_TIME. */
typedef int (*AddressWait)(void *address, uint64_t value, size_t size, uint32_t flags, uint32_t clock, uint64_t nanoseconds);
typedef int (*AddressWake)(void *address, size_t size, uint32_t flags);

static _Atomic uintptr_t addressWait;
static _Atomic uintptr_t addressWake;
static _Atomic int addressLookup; /* 0 not looked up, 1 found, 2 missing */

static int kernelWait(void) {
	int state = atomic_load(&addressLookup);
	if (state == 0) {
		void *wait = dlsym(RTLD_DEFAULT, "os_sync_wait_on_address_with_timeout");
		void *wake = dlsym(RTLD_DEFAULT, "os_sync_wake_by_address_all");
		state = wait != NULL && wake != NULL ? 1 : 2;
		atomic_store(&addressWait, (uintptr_t)wait);
		atomic_store(&addressWake, (uintptr_t)wake);
		atomic_store(&addressLookup, state);
	}
	return state == 1;
}
#else
static int kernelWait(void) { return 1; }
#endif

void btrcShmPlatformWait(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word, uint32_t expected, int milliseconds) {
	(void)mapping;
	(void)which;
#if defined(__APPLE__)
	if (kernelWait()) {
		/* dlsym returns an object pointer; ISO C has no cast from it to a
		 * function pointer, so the bits are copied. */
		uintptr_t address = atomic_load(&addressWait);
		AddressWait wait;
		memcpy(&wait, &address, sizeof wait);
		wait((void *)word, expected, sizeof(uint32_t), 1u, 32u, (uint64_t)milliseconds * UINT64_C(1000000));
		return;
	}
	if (atomic_load(word) != expected) { return; }
	struct timespec nap = {0, 1000000L};
	nanosleep(&nap, NULL);
#else
	struct timespec limit = {milliseconds / 1000, (long)(milliseconds % 1000) * 1000000L};
	syscall(SYS_futex, (void *)word, FUTEX_WAIT, expected, &limit, NULL, 0);
#endif
}

void btrcShmPlatformWake(BtrcShmMapping *mapping, int which, _Atomic uint32_t *word) {
	(void)mapping;
	(void)which;
#if defined(__APPLE__)
	if (kernelWait()) {
		uintptr_t address = atomic_load(&addressWake);
		AddressWake wake;
		memcpy(&wake, &address, sizeof wake);
		wake((void *)word, sizeof(uint32_t), 1u);
	}
#else
	syscall(SYS_futex, (void *)word, FUTEX_WAKE, INT_MAX, NULL, NULL, 0);
#endif
}

/* ---- doorbells ---- */

static int regionNonblocking(int descriptor, int *systemError) {
	int flags = fcntl(descriptor, F_GETFL);
	if (flags >= 0 && fcntl(descriptor, F_SETFL, flags | O_NONBLOCK) == 0
		&& fcntl(descriptor, F_SETFD, FD_CLOEXEC) == 0) { return 1; }
	*systemError = errno;
	return 0;
}

static int regionDoorbell(int *ends, int *systemError) {
#if defined(__linux__)
	ends[0] = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
	if (ends[0] >= 0) { return REGION_EVENTFD; }
#else
	if (pipe(ends) == 0) { return REGION_PIPE; }
#endif
	*systemError = errno;
	return REGION_NO_BELL;
}

static int regionPoll(int consumerEnd, int timeout) {
	struct pollfd entry = {consumerEnd, POLLIN, 0};
	return poll(&entry, 1, timeout);
}
