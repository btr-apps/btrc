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
#define __BTRC_STRING_INLINE_BUCKETS 8

/* The registry provider defines the records and all table operations.
 * The target provides process-wide roots, aligned storage and atomics. */
typedef BtrcStringEntry __btrc_string_entry;

typedef struct __btrc_string_shard {
    __btrc_string_entry** buckets;
    size_t bucket_count;
    __btrc_string_entry* inline_buckets[__BTRC_STRING_INLINE_BUCKETS];
} __btrc_string_shard;

#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __btrc_string_shard __btrc_string_shards[__BTRC_STRING_SHARD_COUNT];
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
/* btrc-runtime-helper:begin __btrc_string_registry_slot */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static inline size_t __btrc_string_shard_index(const char* value) {
    return (__btrc_string_address_hash(value) >> 6) & (__BTRC_STRING_SHARD_COUNT - 1);
}

static inline __btrc_string_entry** __btrc_string_bucket(const char* value) {
    size_t shard_index = __btrc_string_shard_index(value);
    __btrc_string_shard* shard = &__btrc_string_shards[shard_index];
    size_t bucket_count = shard->buckets ? shard->bucket_count : __BTRC_STRING_INLINE_BUCKETS;
    __btrc_string_entry** buckets = shard->buckets ? shard->buckets : shard->inline_buckets;
    size_t index = __btrc_string_registry_hash(value, bucket_count);
    return &buckets[index];
}

static inline __btrc_string_entry** __btrc_string_slot(const char* value) {
    return __btrc_string_chain_slot(__btrc_string_bucket(value), value);
}
#endif
/* btrc-runtime-helper:end __btrc_string_registry_slot */
/* btrc-runtime-helper:begin __btrc_string_registry_resize */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static inline void __btrc_string_shard_resize(size_t shard_index, size_t capacity) {
    __btrc_string_shard* shard = &__btrc_string_shards[shard_index];
    size_t old_capacity = shard->buckets ? shard->bucket_count : __BTRC_STRING_INLINE_BUCKETS;
    __btrc_string_entry** old_buckets = shard->buckets ? shard->buckets : shard->inline_buckets;
    shard->buckets = __btrc_string_chain_resize(
        old_buckets, old_capacity, shard->inline_buckets, &capacity);
    shard->bucket_count = capacity;
}
#endif
/* btrc-runtime-helper:end __btrc_string_registry_resize */
/* btrc-runtime-helper:begin __btrc_string_adopt */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static inline char* __btrc_register_string(char* value, size_t storage) {
    __btrc_string_entry* candidate = __btrc_string_chain_prepare(value, storage);
    value = __btrc_string_entry_data(candidate);
    size_t shard_index = __btrc_string_shard_index(value);
    __btrc_string_shard* shard = &__btrc_string_shards[shard_index];
    __btrc_string_shard_acquire(shard_index);
    /* A fresh allocation cannot alias a live string. Only external buffers
     * can already be registered, and only those need a chain walk. */
    if (!storage && *__btrc_string_slot(value)) {
        __btrc_string_shard_release(shard_index);
        free(candidate);
        return value;
    }
    size_t bucket_count = shard->buckets ? shard->bucket_count : __BTRC_STRING_INLINE_BUCKETS;
    size_t count = __BTRC_STR_LOAD(
        &__btrc_string_shard_locks[shard_index].count, memory_order_relaxed);
    if (count >= bucket_count - bucket_count / 4) {
        __btrc_string_shard_resize(shard_index, bucket_count + 1);
    }
    __btrc_string_entry** slot = __btrc_string_bucket(value);
    candidate->next = *slot;
    *slot = candidate;
    uintptr_t addr = (uintptr_t)(const void*)value;
    uintptr_t inv = ~addr;
#ifdef BTRC_SINGLE_THREADED
    if (addr > __btrc_string_addr_bounds[0]) __btrc_string_addr_bounds[0] = addr;
    if (inv > __btrc_string_addr_bounds[1]) __btrc_string_addr_bounds[1] = inv;
#else
    uintptr_t cur_max = atomic_load_explicit(&__btrc_string_addr_bounds[0], memory_order_relaxed);
    while (addr > cur_max && !atomic_compare_exchange_weak_explicit(
            &__btrc_string_addr_bounds[0], &cur_max, addr,
            memory_order_release, memory_order_relaxed)) {}
    uintptr_t cur_inv = atomic_load_explicit(&__btrc_string_addr_bounds[1], memory_order_relaxed);
    while (inv > cur_inv && !atomic_compare_exchange_weak_explicit(
            &__btrc_string_addr_bounds[1], &cur_inv, inv,
            memory_order_release, memory_order_relaxed)) {}
#endif
    __BTRC_STR_STORE(
        &__btrc_string_shard_locks[shard_index].count, count + 1, memory_order_release);
    __btrc_string_shard_release(shard_index);
    return value;
}
#endif
static inline char* __btrc_string_adopt(char* value) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_string_batch_adopt(&__btrc_fast_str, value);
#else
    return value ? __btrc_register_string(value, 0) : NULL;
#endif
}
/* btrc-runtime-helper:end __btrc_string_adopt */
/* btrc-runtime-helper:begin __btrc_string_retain */
static inline char* __btrc_string_retain(const char* value) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_string_batch_retain(&__btrc_fast_str, value);
#else
    if (!value) return NULL;
    uintptr_t addr = (uintptr_t)(const void*)value;
    if (addr > __BTRC_STR_LOAD(&__btrc_string_addr_bounds[0], memory_order_acquire)
            || (~addr) > __BTRC_STR_LOAD(&__btrc_string_addr_bounds[1], memory_order_acquire))
        return (char*)value;
    size_t shard_index = __btrc_string_shard_index(value);
    if (__BTRC_STR_LOAD(
            &__btrc_string_shard_locks[shard_index].count, memory_order_acquire) == 0)
        return (char*)value;
    __btrc_string_shard_acquire(shard_index);
    __btrc_string_entry* entry = *__btrc_string_slot(value);
    if (entry) {
        if (entry->references == SIZE_MAX) {
            __btrc_string_shard_release(shard_index);
            fprintf(stderr, "btrc: string reference overflow\n");
            exit(1);
        }
        entry->references++;
    }
    __btrc_string_shard_release(shard_index);
    return (char*)value;
#endif
}
/* btrc-runtime-helper:end __btrc_string_retain */
/* btrc-runtime-helper:begin __btrc_string_release */
static inline void __btrc_string_release(const char* value) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_string_batch_release(&__btrc_fast_str, value);
#else
    if (!value) return;
    uintptr_t addr = (uintptr_t)(const void*)value;
    if (addr > __BTRC_STR_LOAD(&__btrc_string_addr_bounds[0], memory_order_acquire)
            || (~addr) > __BTRC_STR_LOAD(&__btrc_string_addr_bounds[1], memory_order_acquire))
        return;
    size_t shard_index = __btrc_string_shard_index(value);
    if (__BTRC_STR_LOAD(
            &__btrc_string_shard_locks[shard_index].count, memory_order_acquire) == 0)
        return;
    __btrc_string_entry* removed = NULL;
    __btrc_string_entry** retired_buckets = NULL;
    __btrc_string_shard* shard = &__btrc_string_shards[shard_index];
    __btrc_string_shard_acquire(shard_index);
    removed = __btrc_string_chain_release(__btrc_string_slot(value));
    if (removed) {
        size_t next_count = __BTRC_STR_LOAD(
            &__btrc_string_shard_locks[shard_index].count, memory_order_relaxed) - 1;
        __BTRC_STR_STORE(
            &__btrc_string_shard_locks[shard_index].count, next_count, memory_order_release);
        if (next_count == 0 && shard->buckets != NULL) {
            retired_buckets = shard->buckets;
            shard->buckets = NULL;
            shard->bucket_count = 0;
            memset(shard->inline_buckets, 0, sizeof(shard->inline_buckets));
        }
    }
    __btrc_string_shard_release(shard_index);
    __btrc_string_chain_dispose(removed);
    if (retired_buckets) free(retired_buckets);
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
    if (!s) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_string_batch_length(&__btrc_fast_str, s);
#else
    /* Short strings are measured directly. A long tracked string is measured
     * once and the answer kept on its registry entry, so a lexer or a line
     * splitter walking a large text stays linear. */
    size_t length = 0;
    while (length < 64 && s[length] != '\0') length++;
    if (length >= 64) {
        length = 0;
        uintptr_t addr = (uintptr_t)(const void*)s;
        if (addr <= __BTRC_STR_LOAD(&__btrc_string_addr_bounds[0], memory_order_acquire)
                && (~addr) <= __BTRC_STR_LOAD(&__btrc_string_addr_bounds[1], memory_order_acquire)) {
            size_t shard_index = __btrc_string_shard_index(s);
            if (__BTRC_STR_LOAD(
                    &__btrc_string_shard_locks[shard_index].count, memory_order_acquire) != 0) {
                __btrc_string_shard_acquire(shard_index);
                __btrc_string_entry* entry = *__btrc_string_slot(s);
                if (entry) {
                    if (entry->length == 0) entry->length = strlen(s);
                    length = entry->length;
                }
                __btrc_string_shard_release(shard_index);
            }
        }
        if (length == 0) length = strlen(s);
    }
    return __btrc_string_checked_length(length);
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
    char* volatile unsized = __btrc_register_string(NULL, (size_t)length + 1);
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
