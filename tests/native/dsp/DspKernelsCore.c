/* Test-only allocator interception. DspConformance.btrc owns the
 * reference transforms, calls and assertions for every instruction set. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <stdatomic.h>
#include <stdlib.h>

#if defined(COUNT_ALLOCATIONS)
#if !defined(__GLIBC__)
#error "COUNT_ALLOCATIONS replaces glibc's allocator entry points"
#endif
extern void *__libc_malloc(size_t size);
extern void *__libc_calloc(size_t count, size_t size);
extern void *__libc_realloc(void *pointer, size_t size);
extern void *__libc_memalign(size_t alignment, size_t size);
extern void __libc_free(void *pointer);

static _Atomic int armed;
static _Atomic long allocations;

static void noteAllocation(void) {
    if (atomic_load_explicit(&armed, memory_order_relaxed)) { atomic_fetch_add_explicit(&allocations, 1L, memory_order_relaxed); }
}

void *malloc(size_t size) {
    noteAllocation();
    return __libc_malloc(size);
}

void *calloc(size_t count, size_t size) {
    noteAllocation();
    return __libc_calloc(count, size);
}

void *realloc(void *pointer, size_t size) {
    noteAllocation();
    return __libc_realloc(pointer, size);
}

void *aligned_alloc(size_t alignment, size_t size) {
    noteAllocation();
    return __libc_memalign(alignment, size);
}

void *memalign(size_t alignment, size_t size) {
    noteAllocation();
    return __libc_memalign(alignment, size);
}

int posix_memalign(void **out, size_t alignment, size_t size) {
    noteAllocation();
    void *pointer = __libc_memalign(alignment, size);
    if (pointer == NULL) { return 12; }
    *out = pointer;
    return 0;
}

void free(void *pointer) {
    noteAllocation();
    __libc_free(pointer);
}

void dspBeginAllocationCount(void) {
    atomic_store(&allocations, 0L);
    atomic_store(&armed, 1);
}

int dspEndAllocationCount(void) {
    atomic_store(&armed, 0);
    return atomic_load(&allocations) != 0;
}
#else
void dspBeginAllocationCount(void) {}
int dspEndAllocationCount(void) { return 0; }
#endif
