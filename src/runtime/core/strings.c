/* btrc-runtime-helper:begin __btrc_storage_slab */
#ifdef BTRC_BATCH_FAST_RUNTIME
/* Targets without C11 aligned allocation reserve alignment slack. The
 * provider selects the aligned address within this process-lifetime block. */
static inline void* __btrc_storage_slab(size_t bytes) {
#if defined(__STDC_VERSION__) && __STDC_VERSION__ >= 201112L \
        && !defined(_WIN32) && !defined(BTRC_FREESTANDING) \
        && (!defined(__ANDROID_API__) || __ANDROID_API__ >= 28)
    return aligned_alloc(bytes, bytes);
#else
    return malloc(bytes * 2u);
#endif
}
#endif
/* btrc-runtime-helper:end __btrc_storage_slab */
/* btrc-runtime-helper:begin __btrc_string_registry */
#define __BTRC_STRING_SHARD_COUNT 256
#ifndef BTRC_BATCH_FAST_RUNTIME
static BtrcStringShard __btrc_string_shards[__BTRC_STRING_SHARD_COUNT];
#endif
/* btrc-runtime-helper:end __btrc_string_registry */
/* btrc-runtime-helper:begin __btrc_string_batch_state */
#ifdef BTRC_BATCH_FAST_RUNTIME
static BtrcStringBatch __btrc_fast_str;
#endif
/* btrc-runtime-helper:end __btrc_string_batch_state */
/* btrc-runtime-helper:begin __btrc_string_registry_lock_state */
#ifndef __BTRC_STRING_SHARD_COUNT
#define __BTRC_STRING_SHARD_COUNT 256
#endif
#ifdef BTRC_SINGLE_THREADED
typedef struct __btrc_string_shard_lock {
    size_t count;
} __btrc_string_shard_lock;

#ifndef BTRC_BATCH_FAST_RUNTIME
static __btrc_string_shard_lock __btrc_string_shard_locks[__BTRC_STRING_SHARD_COUNT];
#endif
#define __BTRC_STR_LOAD(p, mo) (*(p))
#define __BTRC_STR_STORE(p, v, mo) ((void)(*(p) = (v)))
#else
typedef struct __btrc_string_shard_lock {
    _Alignas(128) _Atomic int word;
    _Atomic size_t count;
} __btrc_string_shard_lock;

static __btrc_string_shard_lock __btrc_string_shard_locks[__BTRC_STRING_SHARD_COUNT];
#if defined(__GNUC__) && !defined(__clang__)
#define __BTRC_STR_LOAD(p, mo) __atomic_load_n((p), (mo))
#define __BTRC_STR_STORE(p, v, mo) __atomic_store_n((p), (v), (mo))
#else
#define __BTRC_STR_LOAD(p, mo) atomic_load_explicit((p), (mo))
#define __BTRC_STR_STORE(p, v, mo) atomic_store_explicit((p), (v), (mo))
#endif
#endif
/* btrc-runtime-helper:end __btrc_string_registry_lock_state */
/* btrc-runtime-helper:begin __btrc_string_registry_lock */
/* The address bounds belong with the lock: every helper that reads them
 * takes it, and a program that roots only the lock state leaves them out. */
#ifdef BTRC_SINGLE_THREADED
#ifndef BTRC_BATCH_FAST_RUNTIME
static uintptr_t __btrc_string_addr_bounds[2];
#endif
#else
static _Atomic uintptr_t __btrc_string_addr_bounds[2];
#endif
#ifdef BTRC_SINGLE_THREADED
#define __btrc_string_lock_relax() ((void)0)
#ifdef BTRC_BATCH_FAST_RUNTIME
#define __btrc_string_shard_acquire(shard) ((void)(shard))
#else
#define __btrc_string_shard_acquire(shard) ((void)(shard), (void)__btrc_string_addr_bounds)
#endif
#define __btrc_string_shard_release(shard) ((void)(shard))
#else
static inline void __btrc_string_lock_relax(void) {
#if defined(__aarch64__) || defined(__arm__)
    __asm__ __volatile__("yield" ::: "memory");
#elif (defined(__x86_64__) || defined(__i386__)) && (defined(__GNUC__) || defined(__clang__))
    __asm__ __volatile__("pause" ::: "memory");
#else
    atomic_signal_fence(memory_order_seq_cst);
#endif
}

static inline void __btrc_string_shard_acquire(size_t shard) {
    (void)__btrc_string_addr_bounds;
    _Atomic int* word = &__btrc_string_shard_locks[shard].word;
    for (;;) {
        if (!atomic_exchange_explicit(word, 1, memory_order_acquire))
            return;
        while (atomic_load_explicit(word, memory_order_relaxed))
            __btrc_string_lock_relax();
    }
}

static inline void __btrc_string_shard_release(size_t shard) {
    atomic_store_explicit(
        &__btrc_string_shard_locks[shard].word, 0, memory_order_release);
}
#endif
/* btrc-runtime-helper:end __btrc_string_registry_lock */
/* btrc-runtime-helper:begin __btrc_string_acquire_shard */
#ifndef BTRC_BATCH_FAST_RUNTIME
/* Bounds and the shard population are monotonic or atomic hints. A
 * candidate still requires a locked lookup, even after both checks. */
static inline BtrcStringShard* __btrc_string_acquire_shard(const char* value, int inserting) {
    if (!value) return NULL;
    uintptr_t addr = (uintptr_t)(const void*)value;
    if (!inserting && (addr > __BTRC_STR_LOAD(&__btrc_string_addr_bounds[0], memory_order_acquire)
            || (~addr) > __BTRC_STR_LOAD(&__btrc_string_addr_bounds[1], memory_order_acquire))) return NULL;
    size_t index = __btrc_string_shard_index(value, __BTRC_STRING_SHARD_COUNT);
    if (!inserting && !__BTRC_STR_LOAD(&__btrc_string_shard_locks[index].count, memory_order_acquire)) return NULL;
    __btrc_string_shard_acquire(index);
    return &__btrc_string_shards[index];
}
#endif
/* btrc-runtime-helper:end __btrc_string_acquire_shard */
/* btrc-runtime-helper:begin __btrc_string_unlock_shard */
#ifndef BTRC_BATCH_FAST_RUNTIME
static inline void __btrc_string_publish_bound(size_t i, uintptr_t addr) {
#ifdef BTRC_SINGLE_THREADED
    if (addr > __btrc_string_addr_bounds[i]) __btrc_string_addr_bounds[i] = addr;
#else
    uintptr_t observed = atomic_load_explicit(&__btrc_string_addr_bounds[i], memory_order_relaxed);
    while (addr > observed && !atomic_compare_exchange_weak_explicit(
            &__btrc_string_addr_bounds[i], &observed, addr,
            memory_order_release, memory_order_relaxed)) {}
#endif
}
static inline void __btrc_string_unlock_shard(BtrcStringShard* shard, int changed, const char* inserted) {
    size_t index = (size_t)(shard - __btrc_string_shards);
    if (changed) {
        if (inserted) {
            uintptr_t addr = (uintptr_t)(const void*)inserted;
            __btrc_string_publish_bound(0, addr);
            __btrc_string_publish_bound(1, ~addr);
        }
        __BTRC_STR_STORE(&__btrc_string_shard_locks[index].count, shard->count, memory_order_release);
    }
    __btrc_string_shard_release(index);
}
#endif
/* btrc-runtime-helper:end __btrc_string_unlock_shard */
/* btrc-runtime-helper:begin __btrc_string_adopt */
static inline char* __btrc_string_adopt(char* value) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_string_batch_adopt(&__btrc_fast_str, value);
#else
    return __btrc_string_standard_register(value, 0);
#endif
}
/* btrc-runtime-helper:end __btrc_string_adopt */
/* btrc-runtime-helper:begin __btrc_string_retain */
static inline char* __btrc_string_retain(const char* value) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_string_batch_retain(&__btrc_fast_str, value);
#else
    return __btrc_string_standard_retain(value);
#endif
}
/* btrc-runtime-helper:end __btrc_string_retain */
/* btrc-runtime-helper:begin __btrc_string_release */
static inline void __btrc_string_release(const char* value) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_string_batch_release(&__btrc_fast_str, value);
#else
    __btrc_string_standard_release(value);
#endif
}
/* btrc-runtime-helper:end __btrc_string_release */
/* btrc-runtime-helper:begin __btrc_string_live_count */
static inline size_t __btrc_string_live_count(void) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_fast_str.large.count;
#else
    size_t result = 0;
    for (size_t i = 0; i < __BTRC_STRING_SHARD_COUNT; i++) {
        result += __BTRC_STR_LOAD(
            &__btrc_string_shard_locks[i].count, memory_order_acquire);
    }
    return result;
#endif
}
/* btrc-runtime-helper:end __btrc_string_live_count */
/* btrc-runtime-helper:begin __btrc_string_length */
static inline int __btrc_string_length(const char* s) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_string_batch_length(&__btrc_fast_str, s);
#else
    return __btrc_string_standard_length(s);
#endif
}
/* btrc-runtime-helper:end __btrc_string_length */
/* btrc-runtime-helper:begin __btrc_string_alloc */
static inline char* __btrc_string_alloc(int length) {
    (void)__btrc_string_adopt;
    if (length < 0) {
        fprintf(stderr, "btrc: negative string allocation\n"); exit(1);
    }
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_string_batch_allocate(&__btrc_fast_str, (size_t)length);
#else
    /* A single block holds both the registry entry and the bytes. Keep
     * the volatile handoff so GCC 16 cannot misdiagnose indexing a
     * variable-length result as indexing an empty string. */
    char* volatile unsized = __btrc_string_standard_register(NULL, (size_t)length + 1);
    return unsized;
#endif
}
/* btrc-runtime-helper:end __btrc_string_alloc */
/* btrc-runtime-helper:begin __btrc_floatToString */
static inline char* __btrc_floatToString(float f) {
    char* buf = __btrc_string_alloc(63);
    snprintf(buf, 64, "%g", (double)f);
    return buf;
}
/* btrc-runtime-helper:end __btrc_floatToString */
/* btrc-runtime-helper:begin __btrc_doubleToString */
static inline char* __btrc_doubleToString(double d) {
    char* buf = __btrc_string_alloc(63);
    snprintf(buf, 64, "%g", d);
    return buf;
}
/* btrc-runtime-helper:end __btrc_doubleToString */
/* btrc-runtime-helper:begin __btrc_longDoubleToString */
static inline char* __btrc_longDoubleToString(long double d) {
    char* buf = __btrc_string_alloc(63);
    snprintf(buf, 64, "%Lg", d);
    return buf;
}
/* btrc-runtime-helper:end __btrc_longDoubleToString */
