/* The allocation probe of the thumbnail grid benchmark. See AllocationProbe.h. */

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include "AllocationProbe.h"

#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>

static _Atomic int armed;
static _Atomic long allCalls;
static _Atomic long threadCalls;
/* The arming thread, compared by pthread_self: thread-local storage can
 * itself allocate on first use, which an allocator hook must not do. */
static _Atomic uintptr_t armingThread;

static void note(void) {
    if (!atomic_load_explicit(&armed, memory_order_relaxed)) { return; }
    atomic_fetch_add_explicit(&allCalls, 1L, memory_order_relaxed);
    if ((uintptr_t)pthread_self() == atomic_load_explicit(&armingThread, memory_order_relaxed)) { atomic_fetch_add_explicit(&threadCalls, 1L, memory_order_relaxed); }
}

#if defined(__GLIBC__)
extern void *__libc_malloc(size_t size);
extern void *__libc_calloc(size_t count, size_t size);
extern void *__libc_realloc(void *pointer, size_t size);
extern void *__libc_memalign(size_t alignment, size_t size);
extern void __libc_free(void *pointer);

void *malloc(size_t size) {
    note();
    return __libc_malloc(size);
}

void *calloc(size_t count, size_t size) {
    note();
    return __libc_calloc(count, size);
}

void *realloc(void *pointer, size_t size) {
    note();
    return __libc_realloc(pointer, size);
}

void *aligned_alloc(size_t alignment, size_t size) {
    note();
    return __libc_memalign(alignment, size);
}

void *memalign(size_t alignment, size_t size) {
    note();
    return __libc_memalign(alignment, size);
}

int posix_memalign(void **out, size_t alignment, size_t size) {
    note();
    void *pointer = __libc_memalign(alignment, size);
    if (pointer == NULL) { return 12; }
    *out = pointer;
    return 0;
}

void free(void *pointer) {
    __libc_free(pointer);
}

int thumbnailProbeAvailable(void) { return 1; }
#elif defined(__APPLE__)
typedef void (*ThumbnailMallocLogger)(uint32_t type, uintptr_t zone, uintptr_t first, uintptr_t second, uintptr_t result, uint32_t skip);
extern ThumbnailMallocLogger malloc_logger;

/* libmalloc reports an allocation with bit 2 set; a reallocation sets both
 * the allocate (2) and deallocate (4) bits and counts as one call. */
static void thumbnailLogger(uint32_t type, uintptr_t zone, uintptr_t first, uintptr_t second, uintptr_t result, uint32_t skip) {
    (void)zone;
    (void)first;
    (void)second;
    (void)result;
    (void)skip;
    if ((type & 2u) != 0u) { note(); }
}

int thumbnailProbeAvailable(void) { return 1; }
#else
int thumbnailProbeAvailable(void) { return 0; }
#endif

void thumbnailProbeArm(void) {
    atomic_store(&allCalls, 0L);
    atomic_store(&threadCalls, 0L);
    atomic_store(&armingThread, (uintptr_t)pthread_self());
#if defined(__APPLE__) && !defined(__GLIBC__)
    malloc_logger = thumbnailLogger;
#endif
    atomic_store(&armed, 1);
}

void thumbnailProbeDisarm(void) {
    atomic_store(&armed, 0);
#if defined(__APPLE__) && !defined(__GLIBC__)
    malloc_logger = NULL;
#endif
}

long thumbnailProbeThreadCalls(void) { return atomic_load(&threadCalls); }

long thumbnailProbeAllCalls(void) { return atomic_load(&allCalls); }

long long thumbnailProbeThreadCpuNanos(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &now) != 0) { return -1; }
    return (long long)now.tv_sec * 1000000000LL + (long long)now.tv_nsec;
}
