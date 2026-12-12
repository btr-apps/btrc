#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* Deterministic heap allocation counter for pool A/B benchmarks.
 * Linux builds link with -Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc,--wrap=free.
 * macOS builds install a libmalloc malloc_logger callback at startup.
 *
 * Attribution: `program_allocs` counts the allocations the program's own
 * code made (generated C, the GPU front and backends linked into it), and
 * `system_allocs` those system libraries made for it (Metal's command
 * buffers, Foundation). Linux's --wrap only sees calls from the program's
 * objects, so everything it counts is the program's. macOS walks the stack
 * of each allocation and asks whether the first frame past libmalloc lies in
 * the executable's __TEXT segment. */

static _Atomic uint64_t g_malloc_calls = 0;
static _Atomic uint64_t g_calloc_calls = 0;
static _Atomic uint64_t g_realloc_calls = 0;
static _Atomic uint64_t g_free_calls = 0;
static _Atomic uint64_t g_alloc_bytes = 0;
static _Atomic uint64_t g_program_allocs = 0;
static _Atomic uint64_t g_system_allocs = 0;
static _Atomic int g_reporting = 0;

static void btrc_alloc_report(void) {
    atomic_store_explicit(&g_reporting, 1, memory_order_release);
    uint64_t m = atomic_load_explicit(&g_malloc_calls, memory_order_relaxed);
    uint64_t c = atomic_load_explicit(&g_calloc_calls, memory_order_relaxed);
    uint64_t r = atomic_load_explicit(&g_realloc_calls, memory_order_relaxed);
    uint64_t f = atomic_load_explicit(&g_free_calls, memory_order_relaxed);
    uint64_t b = atomic_load_explicit(&g_alloc_bytes, memory_order_relaxed);
#if defined(__APPLE__)
    uint64_t program = atomic_load_explicit(&g_program_allocs, memory_order_relaxed);
    uint64_t system = atomic_load_explicit(&g_system_allocs, memory_order_relaxed);
#else
    uint64_t program = m + c + r;
    uint64_t system = 0;
#endif
    fprintf(stderr, "ALLOC_STATS|malloc=%llu|calloc=%llu|realloc=%llu|free=%llu|total_allocs=%llu|bytes=%llu|program_allocs=%llu|system_allocs=%llu\n",
            (unsigned long long)m, (unsigned long long)c, (unsigned long long)r,
            (unsigned long long)f, (unsigned long long)(m + c + r), (unsigned long long)b,
            (unsigned long long)program, (unsigned long long)system);
}

#if defined(__APPLE__)
#include <dlfcn.h>
#include <execinfo.h>
#include <mach-o/dyld.h>
#include <mach-o/getsect.h>
#include <string.h>

static uintptr_t g_program_low, g_program_high, g_malloc_low, g_malloc_high;

/* BTRC_ALLOC_TRACE=FIRST,COUNT prints the callers of system allocations
 * FIRST to FIRST + COUNT - 1, to find what a system library allocates per
 * frame. */
static uint64_t g_trace_first = 0, g_trace_last = 0;
static _Thread_local int g_tracing = 0;

static void btrc_trace_system(void** frames, int count, int index, uint64_t ordinal) {
    if (g_trace_last == 0u || ordinal < g_trace_first || ordinal >= g_trace_last || g_tracing) { return; }
    g_tracing = 1;
    fprintf(stderr, "ALLOC_TRACE|%llu", (unsigned long long)ordinal);
    for (int frame = index; frame < count && frame < index + 8; frame++) {
        Dl_info info;
        if (dladdr(frames[frame], &info) != 0 && info.dli_sname != NULL) {
            fprintf(stderr, "|%s", info.dli_sname);
        } else {
            fprintf(stderr, "|%p", frames[frame]);
        }
    }
    fprintf(stderr, "\n");
    g_tracing = 0;
}

static void btrc_text_range(uint32_t image, uintptr_t* low, uintptr_t* high) {
    unsigned long size = 0;
    const uint8_t* text = getsegmentdata((const struct mach_header_64*)(const void*)_dyld_get_image_header(image), "__TEXT", &size);
    *low = (uintptr_t)text;
    *high = (uintptr_t)text + size;
}

/* Whether the code that called malloc is the program's own. */
static int btrc_program_caller(void) {
    void* frames[32];
    int count = backtrace(frames, 32);
    int index = 0;
    while (index < count && !((uintptr_t)frames[index] >= g_malloc_low && (uintptr_t)frames[index] < g_malloc_high)) { index++; }
    while (index < count && (uintptr_t)frames[index] >= g_malloc_low && (uintptr_t)frames[index] < g_malloc_high) { index++; }
    if (index >= count) {
        if (g_trace_last != 0u) { btrc_trace_system(frames, count, 0, atomic_load_explicit(&g_system_allocs, memory_order_relaxed)); }
        return 0;
    }
    uintptr_t caller = (uintptr_t)frames[index];
    int program = caller >= g_program_low && caller < g_program_high;
    if (!program && g_trace_last != 0u) {
        btrc_trace_system(frames, count, index, atomic_load_explicit(&g_system_allocs, memory_order_relaxed));
    }
    return program;
}

typedef void (*btrc_malloc_logger_t)(uint32_t type_flags, uintptr_t zone_ptr, uintptr_t arg2,
                                     uintptr_t arg3, uintptr_t return_val, uint32_t num_hot_to_skip);
extern btrc_malloc_logger_t malloc_logger;

enum {
    BTRC_MALLOC_LOG_TYPE_ALLOCATE = 2,
    BTRC_MALLOC_LOG_TYPE_DEALLOCATE = 4,
    BTRC_MALLOC_LOG_TYPE_HAS_ZONE = 8,
    BTRC_MALLOC_LOG_TYPE_CLEARED = 64
};

static void btrc_apple_malloc_logger(uint32_t type_flags, uintptr_t zone_ptr, uintptr_t arg2,
                                     uintptr_t arg3, uintptr_t return_val, uint32_t num_hot_to_skip) {
    (void)zone_ptr;
    (void)return_val;
    (void)num_hot_to_skip;
    if (atomic_load_explicit(&g_reporting, memory_order_acquire)) {
        return;
    }
    uint32_t base = type_flags & ~(uint32_t)BTRC_MALLOC_LOG_TYPE_HAS_ZONE;
    if ((base & BTRC_MALLOC_LOG_TYPE_ALLOCATE) != 0u && g_malloc_high != 0u) {
        atomic_fetch_add_explicit(btrc_program_caller() ? &g_program_allocs : &g_system_allocs, 1, memory_order_relaxed);
    }
    if (base == (BTRC_MALLOC_LOG_TYPE_ALLOCATE | BTRC_MALLOC_LOG_TYPE_DEALLOCATE)) {
        atomic_fetch_add_explicit(&g_realloc_calls, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_alloc_bytes, (uint64_t)arg3, memory_order_relaxed);
    } else if (base == (BTRC_MALLOC_LOG_TYPE_ALLOCATE | BTRC_MALLOC_LOG_TYPE_CLEARED)) {
        atomic_fetch_add_explicit(&g_calloc_calls, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_alloc_bytes, (uint64_t)arg2, memory_order_relaxed);
    } else if ((base & BTRC_MALLOC_LOG_TYPE_ALLOCATE) != 0u) {
        atomic_fetch_add_explicit(&g_malloc_calls, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_alloc_bytes, (uint64_t)arg2, memory_order_relaxed);
    } else if ((base & BTRC_MALLOC_LOG_TYPE_DEALLOCATE) != 0u) {
        atomic_fetch_add_explicit(&g_free_calls, 1, memory_order_relaxed);
    }
}

__attribute__((constructor)) static void btrc_alloc_counter_init(void) {
    atexit(btrc_alloc_report);
    btrc_text_range(0, &g_program_low, &g_program_high);
    for (uint32_t image = 0; image < _dyld_image_count(); image++) {
        const char* name = _dyld_get_image_name(image);
        if (name != NULL && strstr(name, "libsystem_malloc") != NULL) { btrc_text_range(image, &g_malloc_low, &g_malloc_high); }
    }
    const char* trace = getenv("BTRC_ALLOC_TRACE");
    if (trace != NULL) {
        char* rest = NULL;
        g_trace_first = strtoull(trace, &rest, 10);
        g_trace_last = g_trace_first + (rest != NULL && *rest == ',' ? strtoull(rest + 1, NULL, 10) : 50u);
    }
    malloc_logger = btrc_apple_malloc_logger;
}
#elif defined(__linux__)
extern void *__real_malloc(size_t size);
extern void *__real_calloc(size_t nmemb, size_t size);
extern void *__real_realloc(void *ptr, size_t size);
extern void __real_free(void *ptr);

void *__wrap_malloc(size_t size) {
    if (!atomic_load_explicit(&g_reporting, memory_order_acquire)) {
        atomic_fetch_add_explicit(&g_malloc_calls, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_alloc_bytes, (uint64_t)size, memory_order_relaxed);
    }
    return __real_malloc(size);
}

void *__wrap_calloc(size_t nmemb, size_t size) {
    if (!atomic_load_explicit(&g_reporting, memory_order_acquire)) {
        atomic_fetch_add_explicit(&g_calloc_calls, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_alloc_bytes, (uint64_t)nmemb * (uint64_t)size, memory_order_relaxed);
    }
    return __real_calloc(nmemb, size);
}

void *__wrap_realloc(void *ptr, size_t size) {
    if (!atomic_load_explicit(&g_reporting, memory_order_acquire)) {
        atomic_fetch_add_explicit(&g_realloc_calls, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&g_alloc_bytes, (uint64_t)size, memory_order_relaxed);
    }
    return __real_realloc(ptr, size);
}

void __wrap_free(void *ptr) {
    if (ptr != NULL && !atomic_load_explicit(&g_reporting, memory_order_acquire)) {
        atomic_fetch_add_explicit(&g_free_calls, 1, memory_order_relaxed);
    }
    __real_free(ptr);
}

__attribute__((constructor)) static void btrc_alloc_counter_init(void) {
    atexit(btrc_alloc_report);
}
#endif
