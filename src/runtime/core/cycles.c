/* btrc-runtime-helper:begin __btrc_arc_callback_types */
/* Type-erased ARC metadata shared by ownership paths. Macro parameters use
 * reserved names: this helper is always emitted, and the reference compiler
 * reads its text for the type names it keeps alive. */
#ifdef BTRC_SINGLE_THREADED
typedef int __btrc_arc_count;
#define __BTRC_ARC_AT(__btrc_t) __btrc_t
#define __BTRC_AL(__btrc_p, __btrc_mo) (*(__btrc_p))
#define __BTRC_AS(__btrc_p, __btrc_v, __btrc_mo) ((void)(*(__btrc_p) = (__btrc_v)))
#else
typedef _Atomic int __btrc_arc_count;
#define __BTRC_ARC_AT(__btrc_t) _Atomic(__btrc_t)
#if defined(__GNUC__) && !defined(__clang__)
#define __BTRC_AL(__btrc_p, __btrc_mo) __atomic_load_n((__btrc_p), (__btrc_mo))
#define __BTRC_AS(__btrc_p, __btrc_v, __btrc_mo) __atomic_store_n((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFA(__btrc_p, __btrc_v, __btrc_mo) __atomic_fetch_add((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFS(__btrc_p, __btrc_v, __btrc_mo) __atomic_fetch_sub((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFO(__btrc_p, __btrc_v, __btrc_mo) __atomic_fetch_or((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFN(__btrc_p, __btrc_v, __btrc_mo) __atomic_fetch_and((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AX(__btrc_p, __btrc_v, __btrc_mo) __atomic_exchange_n((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_ACASW(__btrc_p, __btrc_e, __btrc_d, __btrc_s, __btrc_f) __atomic_compare_exchange_n((__btrc_p), (__btrc_e), (__btrc_d), 1, (__btrc_s), (__btrc_f))
#define __BTRC_ACASS(__btrc_p, __btrc_e, __btrc_d, __btrc_s, __btrc_f) __atomic_compare_exchange_n((__btrc_p), (__btrc_e), (__btrc_d), 0, (__btrc_s), (__btrc_f))
#else
#define __BTRC_AL(__btrc_p, __btrc_mo) atomic_load_explicit((__btrc_p), (__btrc_mo))
#define __BTRC_AS(__btrc_p, __btrc_v, __btrc_mo) atomic_store_explicit((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFA(__btrc_p, __btrc_v, __btrc_mo) atomic_fetch_add_explicit((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFS(__btrc_p, __btrc_v, __btrc_mo) atomic_fetch_sub_explicit((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFO(__btrc_p, __btrc_v, __btrc_mo) atomic_fetch_or_explicit((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AFN(__btrc_p, __btrc_v, __btrc_mo) atomic_fetch_and_explicit((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_AX(__btrc_p, __btrc_v, __btrc_mo) atomic_exchange_explicit((__btrc_p), (__btrc_v), (__btrc_mo))
#define __BTRC_ACASW(__btrc_p, __btrc_e, __btrc_d, __btrc_s, __btrc_f) atomic_compare_exchange_weak_explicit((__btrc_p), (__btrc_e), (__btrc_d), (__btrc_s), (__btrc_f))
#define __BTRC_ACASS(__btrc_p, __btrc_e, __btrc_d, __btrc_s, __btrc_f) atomic_compare_exchange_strong_explicit((__btrc_p), (__btrc_e), (__btrc_d), (__btrc_s), (__btrc_f))
#endif
#endif
#if !defined(BTRC_SINGLE_THREADED) && !defined(BTRC_FREESTANDING) && !defined(__EMSCRIPTEN__)
#define __BTRC_ARC_BIASED 1
#define __BTRC_BIAS_UNCLAIMED 0u
#define __BTRC_BIAS_OWNED 1u
#define __BTRC_BIAS_MERGING 2u
#define __BTRC_BIAS_CLAIMING 3u
#define __BTRC_BIAS_STATE_MASK 3u
#define __BTRC_BIAS_SHARED 0xFFFFFFFEu
#endif
#if defined(__GNUC__) || defined(__clang__)
#define __BTRC_ARC_BIAS_UNUSED __attribute__((unused))
#define __BTRC_ARC_BIAS_COLD __attribute__((cold, noinline, unused))
#define __BTRC_ARC_NOINLINE __attribute__((noinline, unused))
#define __BTRC_ARC_LIKELY(__btrc_x) __builtin_expect(!!(__btrc_x), 1)
#define __BTRC_ARC_UNLIKELY(__btrc_x) __builtin_expect(!!(__btrc_x), 0)
#else
#define __BTRC_ARC_BIAS_UNUSED
#define __BTRC_ARC_BIAS_COLD
#define __BTRC_ARC_NOINLINE
#define __BTRC_ARC_LIKELY(__btrc_x) (__btrc_x)
#define __BTRC_ARC_UNLIKELY(__btrc_x) (__btrc_x)
#endif
typedef struct __btrc_arc_type __btrc_arc_type;
typedef struct __btrc_arc_incoming __btrc_arc_incoming;
typedef enum {
    __BTRC_ARC_LIVE = 1,
    __BTRC_ARC_QUEUED = 2,
    __BTRC_ARC_DESTROYING = 3
} __btrc_arc_state;
typedef struct __btrc_arc_header {
    __btrc_arc_count rc;
    __btrc_arc_count edge_rc;
    /* One current incoming-edge owner, or self as a full-snapshot sentinel. */
    __BTRC_ARC_AT(void*) live_witness;
    const __btrc_arc_type* type;
    __btrc_arc_incoming* incoming;
    void* deferred_next;
    unsigned char suppress_hook;
    __BTRC_ARC_AT(unsigned char) in_suspects;
    /* Bit 15: per-object edge spinlock; bits 0..14: active witness-walk pins. */
    __BTRC_ARC_AT(unsigned short) pin_lock;
    __BTRC_ARC_AT(int) state;
    __BTRC_ARC_AT(unsigned char) witness_root;
    /* Guarded by obj_lock: 1 while object holds a +1 pin in owner's merge queue. */
    unsigned char bias_queued;
    /* Owner-thread biased strong reference delta (relaxed R/W by live owner). */
    __BTRC_ARC_AT(unsigned short) biased_rc;
    /* 0=UNCLAIMED, (tid<<2)|1=OWNED, (tid<<2)|2=MERGING, (tid<<2)|3=CLAIMING, ~0u=SHARED. */
    __BTRC_ARC_AT(unsigned int) bias_owner;
    __BTRC_ARC_AT(unsigned long long) live_epoch;
} __btrc_arc_header;
struct __btrc_arc_incoming {
    void* owner;
    __btrc_arc_incoming* next;
};
typedef void (*__btrc_destroy_fn)(void*);
typedef void* (*__btrc_arc_slot_access_fn)(
    volatile void*, void*, void*, int);
typedef void (*__btrc_field_visit_fn)(
    volatile void*, __btrc_arc_slot_access_fn,
    const __btrc_arc_type*, void*);
typedef void (*__btrc_visit_fn)(
    void*, __btrc_field_visit_fn, void*);
typedef void (*__btrc_hook_fn)(void*);
typedef int (*__btrc_hook_guard_fn)(
    __btrc_hook_fn, void*, char*, size_t);
typedef void (*__btrc_raise_fn)(const char*);
typedef struct {
    const char* name;
    const void* methods;
} __btrc_interface_entry;
struct __btrc_arc_type {
    __btrc_visit_fn visit;
    __btrc_destroy_fn destroy;
    __btrc_hook_fn hook;
    __btrc_hook_guard_fn guard;
    __btrc_raise_fn raise;
    const __btrc_interface_entry* interfaces;
    size_t interface_count;
};
/* btrc-runtime-helper:end __btrc_arc_callback_types */
/* btrc-runtime-helper:begin __btrc_arc_header_of */
static inline __BTRC_ARC_BIAS_UNUSED __btrc_arc_header* __btrc_arc_header_of(void* object) {
    return (__btrc_arc_header*)object;
}
/* btrc-runtime-helper:end __btrc_arc_header_of */
/* btrc-runtime-helper:begin __btrc_arc_type_of */
static inline __BTRC_ARC_BIAS_UNUSED const __btrc_arc_type* __btrc_arc_type_of(
        void* object, const __btrc_arc_type* fallback) {
    if (object && __btrc_arc_header_of(object)->type)
        return __btrc_arc_header_of(object)->type;
    return fallback;
}
/* btrc-runtime-helper:end __btrc_arc_type_of */
/* btrc-runtime-helper:begin __btrc_interface_try_methods */
static inline __BTRC_ARC_BIAS_UNUSED const void* __btrc_interface_try_methods(void* object, const char* name) {
    const __btrc_arc_type* type = __btrc_arc_type_of(object, NULL);
    size_t first = 0;
    size_t last = type ? type->interface_count : 0;
    while (first < last) {
        size_t middle = first + (last - first) / 2;
        int order = strcmp(type->interfaces[middle].name, name);
        if (order == 0) return type->interfaces[middle].methods;
        if (order < 0) first = middle + 1;
        else last = middle;
    }
    return NULL;
}
/* btrc-runtime-helper:end __btrc_interface_try_methods */
/* btrc-runtime-helper:begin __btrc_interface_methods */
static inline __BTRC_ARC_BIAS_UNUSED const void* __btrc_interface_methods(void* object, const char* name) {
    const void* methods = __btrc_interface_try_methods(object, name);
    if (methods) return methods;
    fprintf(stderr, "btrc: invalid interface receiver for %s\n", name);
    abort();
}
/* btrc-runtime-helper:end __btrc_interface_methods */
/* btrc-runtime-helper:begin __btrc_arc_validate */
/* Header invariants are checked on every retain, release and edge move.
 * That is a debugging aid, not a memory-safety boundary: the checks cost
 * about a twentieth of a compiled program's time, so they stay on under a
 * sanitizer or BTRC_ARC_CHECKS and are compiled out otherwise. */
#if defined(BTRC_ARC_CHECKS) || defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_THREAD__)
#define __BTRC_ARC_CHECKS 1
#elif defined(__has_feature)
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#define __BTRC_ARC_CHECKS 1
#endif
#endif
#if !defined(__BTRC_ARC_CHECKS) || (defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME))
#define __btrc_arc_validate(object) ((void)(object))
#else
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_validate(void* object) {
    if (!object) return;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int state = __BTRC_AL(&header->state, memory_order_acquire);
    int erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
    int rc = __BTRC_AL(&header->rc, memory_order_acquire);
    void* witness = __BTRC_AL(&header->live_witness, memory_order_relaxed);
    /* A live object may carry suppress_hook: a failed construction that
     * escaped keeps it until the object is destroyed. */
#ifdef __BTRC_ARC_BIASED
    unsigned int bias_owner = __BTRC_AL(&header->bias_owner, memory_order_acquire);
    int bias_merging = bias_owner != __BTRC_BIAS_SHARED
        && (bias_owner & __BTRC_BIAS_STATE_MASK) == __BTRC_BIAS_MERGING;
#else
    int bias_merging = 0;
#endif
    int live = state == __BTRC_ARC_LIVE
        && (rc > 0 || bias_merging) && erc >= 0
        && (erc <= rc || bias_merging)
        && header->deferred_next == NULL;
    int queued = state == __BTRC_ARC_QUEUED
        && rc == 0 && erc == 0
        && witness == NULL && header->incoming == NULL;
    int destroying = state == __BTRC_ARC_DESTROYING
        && rc == 0 && erc == 0
        && witness == NULL && header->incoming == NULL
        && header->deferred_next == NULL && !header->suppress_hook;
    if ((!live && !queued && !destroying) || !header->type
            || !header->type->destroy
            || (header->type->hook
                && (!header->type->guard || !header->type->raise))) {
        fprintf(stderr, "btrc: invalid ARC header\n");
        exit(1);
    }
}
#endif
/* btrc-runtime-helper:end __btrc_arc_validate */
/* The unlocked check is a row of its own: a unit can carry the collector,
 * which validates headers, without any ARC mutation, the only code that
 * checks them unlocked, and clang rejects an unused function. */
/* btrc-runtime-helper:begin __btrc_arc_validate_unlocked */
#if !defined(__BTRC_ARC_CHECKS) || (defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME))
#define __btrc_arc_validate_unlocked(object) ((void)(object))
#else
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_validate_unlocked(void* object) {
    if (!object) return;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int state = __BTRC_AL(&header->state, memory_order_acquire);
    int rc = __BTRC_AL(&header->rc, memory_order_acquire);
    int erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
#ifdef __BTRC_ARC_BIASED
    unsigned int bias_owner = __BTRC_AL(&header->bias_owner, memory_order_acquire);
    int bias_merging = bias_owner != __BTRC_BIAS_SHARED
        && (bias_owner & __BTRC_BIAS_STATE_MASK) == __BTRC_BIAS_MERGING;
#else
    int bias_merging = 0;
#endif
    int live = state == __BTRC_ARC_LIVE
        && (rc > 0 || bias_merging) && erc >= 0
        && header->deferred_next == NULL;
    int queued = state == __BTRC_ARC_QUEUED && rc == 0 && erc == 0;
    int destroying = state == __BTRC_ARC_DESTROYING
        && rc == 0 && erc == 0
        && header->deferred_next == NULL && !header->suppress_hook;
    if ((!live && !queued && !destroying) || !header->type
            || !header->type->destroy
            || (header->type->hook
                && (!header->type->guard || !header->type->raise))) {
        fprintf(stderr, "btrc: invalid ARC header\n");
        exit(1);
    }
}
#endif
/* btrc-runtime-helper:end __btrc_arc_validate_unlocked */
/* btrc-runtime-helper:begin __btrc_suspect_state */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_arc_auto_cycles_due() (0)
#else
/* ARC cycle detection: suspect buffer */
static __BTRC_ARC_BIAS_UNUSED void** __btrc_suspects = NULL;
static __BTRC_ARC_BIAS_UNUSED int __btrc_suspect_count = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_suspect_count_atomic = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(unsigned long long) __btrc_s_adds = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(unsigned long long) __btrc_s_last = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(unsigned long long) __btrc_cycle_collections_atomic = 0;
static __BTRC_ARC_BIAS_UNUSED __btrc_visit_fn* __btrc_visit_table = NULL;
static __BTRC_ARC_BIAS_UNUSED __btrc_destroy_fn* __btrc_destroy_table = NULL;
#ifndef BTRC_SINGLE_THREADED
static __BTRC_ARC_BIAS_UNUSED void** __btrc_suspect_owners = NULL;
#endif
static __BTRC_ARC_BIAS_UNUSED void** __btrc_suspect_keys = NULL;
/* Buffer index of the suspect held at each hash slot, so forgetting one never
 * scans the buffer. */
static __BTRC_ARC_BIAS_UNUSED int* __btrc_suspect_slots = NULL;
static __BTRC_ARC_BIAS_UNUSED int __btrc_suspect_key_cap = 0;
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_auto_cycles_due(void) {
    int n = __BTRC_AL(&__btrc_suspect_count_atomic, memory_order_relaxed);
    if (n <= 0) return 0;
    if (n >= 256) return 1;
    unsigned long long a = __BTRC_AL(&__btrc_s_adds, memory_order_acquire), l = __BTRC_AL(&__btrc_s_last, memory_order_acquire);
    return a >= l && (a - l) >= 128ULL;
}
#endif
/* btrc-runtime-helper:end __btrc_suspect_state */
/* btrc-runtime-helper:begin __btrc_suspect_capacity */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED int __btrc_suspect_cap = 0;
#endif
/* btrc-runtime-helper:end __btrc_suspect_capacity */
/* btrc-runtime-helper:begin __btrc_ptr_hash */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_ptr_hash(ptr) \
    ((size_t)(((((uintptr_t)(ptr)) ^ (((uintptr_t)(ptr)) >> 17)) \
        ^ ((((uintptr_t)(ptr)) ^ (((uintptr_t)(ptr)) >> 17)) >> 9))))
#else
static inline __BTRC_ARC_BIAS_UNUSED size_t __btrc_ptr_hash(const void* ptr) {
    uintptr_t value = (uintptr_t)ptr;
    value ^= value >> 17;
    value ^= value >> 9;
    return (size_t)value;
}
#endif
/* btrc-runtime-helper:end __btrc_ptr_hash */
/* btrc-runtime-helper:begin __btrc_suspect_locked */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_suspect_locked(obj, visit, destroy) \
    ((void)(obj), (void)(visit), (void)(destroy), \
        (void)__btrc_safe_realloc, (void)__btrc_arc_type_of)
#else
static __BTRC_ARC_BIAS_UNUSED int __btrc_suspect_next_capacity(
        int capacity, const char* message) {
    if (capacity < 0 || capacity > INT_MAX / 2) {
        fprintf(stderr, "btrc: %s\n", message);
        exit(1);
    }
    return capacity ? capacity * 2 : 256;
}
static __BTRC_ARC_BIAS_UNUSED size_t __btrc_suspect_capacity_bytes(
        int capacity, size_t element_size, const char* message) {
    if (capacity < 0 || (element_size != 0
            && (size_t)capacity > SIZE_MAX / element_size)) {
        fprintf(stderr, "btrc: %s\n", message);
        exit(1);
    }
    return (size_t)capacity * element_size;
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_grow_suspect_keys_locked(void) {
    int cap = __btrc_suspect_next_capacity(
        __btrc_suspect_key_cap, "cycle suspect hash overflow");
    size_t bytes = __btrc_suspect_capacity_bytes(
        cap, sizeof(void*), "cycle suspect hash size overflow");
    size_t slot_bytes = __btrc_suspect_capacity_bytes(
        cap, sizeof(int), "cycle suspect hash size overflow");
    void** keys = (void**)__btrc_safe_calloc(1, bytes);
    int* slots = (int*)__btrc_safe_calloc(1, slot_bytes);
    for (int i = 0; i < __btrc_suspect_count; i++) {
        size_t index = __btrc_ptr_hash(__btrc_suspects[i]) & ((size_t)cap - 1);
        while (keys[index]) index = (index + 1) & ((size_t)cap - 1);
        keys[index] = __btrc_suspects[i];
        slots[index] = i;
    }
    free(__btrc_suspect_keys);
    free(__btrc_suspect_slots);
    __btrc_suspect_keys = keys;
    __btrc_suspect_slots = slots;
    __btrc_suspect_key_cap = cap;
}
static __BTRC_ARC_BIAS_COLD void __btrc_suspect_locked_owned(void* obj, __btrc_visit_fn visit,
                           __btrc_destroy_fn destroy, void* owner) {
#ifdef BTRC_SINGLE_THREADED
    (void)owner;
#endif
    if (!obj) return;
    __btrc_arc_validate(obj);
    __btrc_arc_header* header = __btrc_arc_header_of(obj);
#ifdef __BTRC_ARC_BIASED
    {
        unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_acquire);
        if (bo != __BTRC_BIAS_SHARED && bo != __BTRC_BIAS_UNCLAIMED) return;
    }
#endif
    if (__BTRC_AL(&header->rc, memory_order_acquire)
            > __BTRC_AL(&header->edge_rc, memory_order_acquire))
        return;
    __btrc_arc_type fallback = {
        .visit = visit, .destroy = destroy,
        .hook = NULL, .guard = NULL, .raise = NULL};
    const __btrc_arc_type* type = __btrc_arc_type_of(obj, &fallback);
    if (!type || !type->visit || !type->destroy) return;
    if (__btrc_suspect_count < 0 || __btrc_suspect_count == INT_MAX
            || __btrc_suspect_cap < 0
            || __btrc_suspect_count > __btrc_suspect_cap) {
        fprintf(stderr, "btrc: cycle suspect overflow\n");
        exit(1);
    }
    if (__btrc_suspect_key_cap == 0
            || __btrc_suspect_count >= __btrc_suspect_key_cap / 2)
        __btrc_grow_suspect_keys_locked();
    size_t key = __btrc_ptr_hash(obj)
        & ((size_t)__btrc_suspect_key_cap - 1);
    while (__btrc_suspect_keys[key]) {
        if (__btrc_suspect_keys[key] == obj) return;
        key = (key + 1) & ((size_t)__btrc_suspect_key_cap - 1);
    }
    if (__btrc_suspect_count >= __btrc_suspect_cap) {
        int new_cap = __btrc_suspect_next_capacity(
            __btrc_suspect_cap, "cycle suspect overflow");
        size_t object_bytes = __btrc_suspect_capacity_bytes(
            new_cap, sizeof(void*), "cycle suspect size overflow");
        size_t visit_bytes = __btrc_suspect_capacity_bytes(
            new_cap, sizeof(__btrc_visit_fn),
            "cycle suspect size overflow");
        size_t destroy_bytes = __btrc_suspect_capacity_bytes(
            new_cap, sizeof(__btrc_destroy_fn),
            "cycle suspect size overflow");
        __btrc_suspects = (void**)__btrc_safe_realloc(
            __btrc_suspects, object_bytes);
        __btrc_visit_table = (__btrc_visit_fn*)__btrc_safe_realloc(
            __btrc_visit_table, visit_bytes);
        __btrc_destroy_table = (__btrc_destroy_fn*)__btrc_safe_realloc(
            __btrc_destroy_table, destroy_bytes);
#ifndef BTRC_SINGLE_THREADED
        __btrc_suspect_owners = (void**)__btrc_safe_realloc(
            __btrc_suspect_owners, object_bytes);
#endif
        __btrc_suspect_cap = new_cap;
    }
    __btrc_suspects[__btrc_suspect_count] = obj;
    __btrc_visit_table[__btrc_suspect_count] = type->visit;
    __btrc_destroy_table[__btrc_suspect_count] = type->destroy;
#ifndef BTRC_SINGLE_THREADED
    __btrc_suspect_owners[__btrc_suspect_count] = owner;
#endif
    __btrc_suspect_keys[key] = obj;
    __btrc_suspect_slots[key] = __btrc_suspect_count;
    __btrc_suspect_count++;
    __BTRC_AS(&header->in_suspects, 1, memory_order_release);
#ifdef BTRC_SINGLE_THREADED
    __btrc_s_adds++;
#else
    __BTRC_AFA(&__btrc_s_adds, 1ULL, memory_order_release);
#endif
    __BTRC_AS(
        &__btrc_suspect_count_atomic, __btrc_suspect_count, memory_order_release);
}
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_suspect_locked(
        void* obj, __btrc_visit_fn visit, __btrc_destroy_fn destroy) {
    __btrc_suspect_locked_owned(obj, visit, destroy, NULL);
}
#endif
/* btrc-runtime-helper:end __btrc_suspect_locked */
/* btrc-runtime-helper:begin __btrc_suspect */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_suspect(
        void* obj, __btrc_visit_fn visit, __btrc_destroy_fn destroy) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)obj; (void)visit; (void)destroy;
#else
    if (!obj) return;
    __BTRC_AS(&__btrc_arc_shared.cycle_step, __btrc_arc_cycle_step, memory_order_release);
#ifdef __BTRC_ARC_BIASED
    void* suspect_owner = __btrc_arc_suspect_owner_self();
#endif
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_obj_lock(obj);
#ifdef __BTRC_ARC_BIASED
    if (__btrc_arc_bias_unbias_locked(obj) == __BTRC_BIAS_SHARED) {
        __btrc_arc_suspect_lock();
        __btrc_suspect_locked_owned(obj, visit, destroy, suspect_owner);
        __btrc_arc_suspect_unlock();
    }
#else
    __btrc_arc_suspect_lock();
    __btrc_suspect_locked(obj, visit, destroy);
    __btrc_arc_suspect_unlock();
#endif
    __btrc_arc_obj_unlock(obj);
    __btrc_arc_mutator_leave(stripe);
#endif
}
/* btrc-runtime-helper:end __btrc_suspect */
/* btrc-runtime-helper:begin __btrc_arc_lock_state */
/* Striped snapshot gate + per-object locks (order: gate < slot < obj < suspect). */
#if defined(UINTPTR_MAX) && UINTPTR_MAX == 0xFFFFFFFFFFFFFFFFULL
_Static_assert(sizeof(__btrc_arc_header) == 64, "btrc ARC header must remain 64 bytes");
#endif
#define __BTRC_ARC_STRIPE_COUNT 64
#define __BTRC_ARC_SLOT_LOCK_STRIPES 512
#define __BTRC_ARC_OBJ_LOCK_BIT ((unsigned short)0x8000u)
#define __BTRC_ARC_PIN_MASK ((unsigned short)0x7FFFu)

typedef int (*__btrc_arc_cycle_step_fn)(
    int, int, int, int*, long long*, unsigned long long*, unsigned long long*);

#ifdef BTRC_SINGLE_THREADED
typedef struct __btrc_arc_shared_locks {
    unsigned long long live_epoch;
    void (*candidate_changed)(void*);
    __BTRC_ARC_AT(__btrc_arc_cycle_step_fn) cycle_step;
} __btrc_arc_shared_locks;

#ifndef BTRC_BATCH_FAST_RUNTIME
static __BTRC_ARC_BIAS_UNUSED __btrc_arc_shared_locks __btrc_arc_shared;
#endif

#define __btrc_arc_lock_relax() ((void)0)
#define __btrc_arc_lock_backoff(spins) ((void)(spins))
#define __btrc_arc_spin_lock(word) ((void)(word))
#define __btrc_arc_spin_unlock(word) ((void)(word))
#define __btrc_arc_lock_raw() ((void)0)
#define __btrc_arc_unlock_raw() ((void)0)
#define __btrc_arc_my_stripe() ((size_t)0)

#ifdef BTRC_BATCH_FAST_RUNTIME
#define __btrc_arc_cur_epoch() (1ULL)
#define __btrc_arc_bump_epoch() ((void)0)
#else
#define __btrc_arc_cur_epoch() (__btrc_arc_shared.live_epoch + 1ULL)
#define __btrc_arc_bump_epoch() ((void)(++__btrc_arc_shared.live_epoch))
#endif
#define __btrc_arc_stripe_for(tls_ptr) ((void)(tls_ptr), (size_t)0)
#define __btrc_arc_witness_repoint(header, owner) do { \
    __btrc_arc_header* __btrc_wh = (header); \
    if (__btrc_wh->witness_root & 2u) { \
        __btrc_wh->witness_root &= (unsigned char)~2u; \
        __btrc_arc_bump_epoch(); \
    } \
    __btrc_wh->live_witness = (owner); \
} while (0)

#define __btrc_arc_drain_all_mutators() ((void)0)
#define __btrc_arc_any_topology_active() (__btrc_tls.arc_topology_depth > 0)

#define __btrc_arc_suspect_lock() ((void)0)
#define __btrc_arc_suspect_unlock() ((void)0)
#define __btrc_arc_slot_stripe(ptr) ((void)(ptr), (size_t)0)
#define __btrc_arc_slot_lock(stripe) ((void)(stripe))
#define __btrc_arc_slot_unlock(stripe) ((void)(stripe))
#define __btrc_arc_obj_lock(object) ((void)(object))
#define __btrc_arc_obj_unlock(object) ((void)(object))
#define __btrc_arc_lock_objs(a, b, c, out, count_out) do { \
    (void)(a); (void)(b); (void)(c); (void)(out); \
    (count_out) = 0; \
} while (0)
#define __btrc_arc_unlock_objs(objs, count) do { \
    (void)(objs); (void)(count); \
} while (0)
#else
typedef struct __btrc_arc_stripe {
    _Alignas(128) _Atomic int active;
    _Atomic int topo_entering;
    _Atomic int topology;
    _Atomic int drains;
} __btrc_arc_stripe;

typedef struct __btrc_arc_pad_lock {
    _Alignas(128) _Atomic int word;
} __btrc_arc_pad_lock;

#ifdef __BTRC_ARC_BIASED
#define __BTRC_ARC_BIAS_BLOCKS 2048u
#define __BTRC_ARC_BIAS_BLOCK_SIZE 256u
#define __BTRC_ARC_BIAS_MAX_TIDS (__BTRC_ARC_BIAS_BLOCKS * __BTRC_ARC_BIAS_BLOCK_SIZE)
#define __BTRC_ARC_BIAS_INLINE_SLOTS 64u

typedef struct __btrc_arc_bias_node {
    void* obj;
    void (*drop)(void*);
    struct __btrc_arc_bias_node* next;
} __btrc_arc_bias_node;

typedef struct __btrc_arc_bias_ctx {
    /* Pad rather than over-aligning with _Alignas(128) so heap overflow slots
     * allocated with calloc stay UBSan-clean while still isolating merge_head
     * on its own 64/128B cache line. */
    char pad_before[64];
    _Atomic(__btrc_arc_bias_node*) merge_head;
    _Atomic int exited;
    unsigned int tid;
    char pad_after[64];
} __btrc_arc_bias_ctx;

typedef _Atomic(__btrc_arc_bias_ctx*) __btrc_arc_bias_ctx_slot;
#endif

typedef struct __btrc_arc_shared_locks {
    __btrc_arc_stripe stripes[__BTRC_ARC_STRIPE_COUNT];
    __btrc_arc_pad_lock slot_locks[__BTRC_ARC_SLOT_LOCK_STRIPES];
    _Alignas(128) _Atomic int suspect_lock;
    _Atomic unsigned int next_stripe;
    _Atomic unsigned long long live_epoch;
    /* Installed under the snapshot gate only while a scan is suspended. */
    void (*candidate_changed)(void*);
    __BTRC_ARC_AT(__btrc_arc_cycle_step_fn) cycle_step;
#ifdef __BTRC_ARC_BIASED
    _Atomic(__btrc_arc_bias_ctx_slot*) bias_tid_blocks[__BTRC_ARC_BIAS_BLOCKS];
    __btrc_arc_bias_ctx_slot bias_block0[__BTRC_ARC_BIAS_BLOCK_SIZE];
    __btrc_arc_bias_ctx bias_inline_ctxs[__BTRC_ARC_BIAS_INLINE_SLOTS];
    _Atomic unsigned int bias_next_tid;
#if defined(PTHREAD_ONCE_INIT)
    _Atomic int bias_key_state;
    pthread_key_t bias_exit_key;
#endif
#endif
} __btrc_arc_shared_locks;

static __BTRC_ARC_BIAS_UNUSED _Atomic int __btrc_arc_lock_word = 0;
static __BTRC_ARC_BIAS_UNUSED __btrc_arc_shared_locks __btrc_arc_shared;

#if !defined(BTRC_FREESTANDING)
#if defined(_WIN32)
#if !defined(_WINBASE_) && !defined(_SYNCHAPI_H_) && !defined(_PROCESSTHREADSAPI_H_)
extern int SwitchToThread(void);
extern void Sleep(unsigned long dwMilliseconds);
#endif
#else
extern int sched_yield(void);
#endif
#endif
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_lock_relax(void) {
#if defined(__aarch64__) || defined(__arm__)
    __asm__ __volatile__("yield" ::: "memory");
#elif (defined(__x86_64__) || defined(__i386__)) && (defined(__GNUC__) || defined(__clang__))
    __asm__ __volatile__("pause" ::: "memory");
#endif
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_lock_backoff(unsigned int* spins) {
    unsigned int s = *spins;
    if (s < 32u) { for (unsigned int i = 0u, r = 1u << (s < 3u ? s : 3u); i < r; i++) __btrc_arc_lock_relax(); *spins = s + 1u; return; }
#if defined(BTRC_FREESTANDING)
    __btrc_arc_lock_relax();
#elif defined(_WIN32)
    if (s < 64u) { (void)SwitchToThread(); *spins = s + 1u; } else Sleep(1u);
#else
    if (s < 64u) { (void)sched_yield(); *spins = s + 1u; }
#if defined(CLOCK_REALTIME)
    else { long ns = 50000L << (s - 64u < 4u ? s - 64u : 4u); struct timespec req = { .tv_sec = 0, .tv_nsec = ns > 1000000L ? 1000000L : ns }; (void)nanosleep(&req, NULL); if (s < 68u) *spins = s + 1u; }
#else
    else (void)sched_yield();
#endif
#endif
}
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_spin_lock(_Atomic int* word) {
    for (unsigned int spins = 0u;;) {
        if (!__BTRC_AX(word, 1, memory_order_acquire))
            return;
        while (__BTRC_AL(word, memory_order_relaxed))
            __btrc_arc_lock_backoff(&spins);
    }
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_spin_unlock(_Atomic int* word) {
    __BTRC_AS(word, 0, memory_order_release);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_lock_raw(void) {
    __btrc_arc_spin_lock(&__btrc_arc_lock_word);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_unlock_raw(void) {
    __btrc_arc_spin_unlock(&__btrc_arc_lock_word);
}

/* A thread takes its stripe with a sequentially consistent increment before
 * it first enters a gate, so a snapshot that has published its flag and then
 * reads the count sees every stripe a thread can still enter unwarned:
 * stripes past the count are unused and stay zero. */
static inline __BTRC_ARC_BIAS_UNUSED size_t __btrc_arc_my_stripe(void) {
    int stripe = __btrc_tls.arc_stripe;
    if (stripe > 0) return (size_t)(stripe - 1);
    size_t assigned = (size_t)__BTRC_AFA(
        &__btrc_arc_shared.next_stripe, 1u, memory_order_seq_cst)
        & (__BTRC_ARC_STRIPE_COUNT - 1);
    __btrc_tls.arc_stripe = (int)(assigned + 1);
    return assigned;
}

static inline __BTRC_ARC_BIAS_UNUSED size_t __btrc_arc_stripes_in_use(void) {
    unsigned int taken = __BTRC_AL(
        &__btrc_arc_shared.next_stripe, memory_order_seq_cst);
    return taken < __BTRC_ARC_STRIPE_COUNT ? (size_t)taken : __BTRC_ARC_STRIPE_COUNT;
}

#define __btrc_arc_cur_epoch() \
    (__BTRC_AL(&__btrc_arc_shared.live_epoch, memory_order_seq_cst) + 1ULL)
#define __btrc_arc_bump_epoch() \
    ((void)__BTRC_AFA(&__btrc_arc_shared.live_epoch, 1ULL, memory_order_seq_cst))
#define __btrc_arc_stripe_for(tls_ptr) \
    ((tls_ptr)->arc_stripe > 0 ? (size_t)((tls_ptr)->arc_stripe - 1) : __btrc_arc_my_stripe())
/* Point a witness at another current owner. A liveness proof cached through
 * the old witness edge (bit 1 of witness_root) is invalidated only when that
 * edge goes, which a moved witness no longer reports, so the epoch moves
 * first. The caller holds the object's edge lock. */
#define __btrc_arc_witness_repoint(header, owner) do { \
    __btrc_arc_header* __btrc_wh = (header); \
    if (__BTRC_AL(&__btrc_wh->witness_root, memory_order_acquire) & 2u) { \
        __BTRC_AFN(&__btrc_wh->witness_root, (unsigned char)~2u, memory_order_relaxed); \
        __btrc_arc_bump_epoch(); \
    } \
    __BTRC_AS(&__btrc_wh->live_witness, (owner), memory_order_release); \
} while (0)

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drain_all_mutators(void) {
    size_t used = __btrc_arc_stripes_in_use();
    for (size_t i = 0; i < used; i++)
        for (unsigned int spins = 0u; __BTRC_AL(
                &__btrc_arc_shared.stripes[i].active, memory_order_seq_cst) != 0;)
            __btrc_arc_lock_backoff(&spins);
}

static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_any_topology_active(void) {
    size_t used = __btrc_arc_stripes_in_use();
    for (size_t i = 0; i < used; i++) {
        for (unsigned int spins = 0u; __BTRC_AL(
                &__btrc_arc_shared.stripes[i].topo_entering, memory_order_seq_cst) != 0;)
            __btrc_arc_lock_backoff(&spins);
        if (__BTRC_AL(
                &__btrc_arc_shared.stripes[i].topology, memory_order_seq_cst) != 0)
            return 1;
    }
    return 0;
}

#define __btrc_arc_suspect_lock() \
    __btrc_arc_spin_lock(&__btrc_arc_shared.suspect_lock)
#define __btrc_arc_suspect_unlock() \
    __btrc_arc_spin_unlock(&__btrc_arc_shared.suspect_lock)
#define __btrc_arc_slot_stripe(ptr) \
    ((size_t)((((uintptr_t)(ptr) >> 4) ^ ((uintptr_t)(ptr) >> 13) \
        ^ ((uintptr_t)(ptr) >> 22)) & (__BTRC_ARC_SLOT_LOCK_STRIPES - 1)))
#define __btrc_arc_slot_lock(stripe) \
    __btrc_arc_spin_lock(&__btrc_arc_shared.slot_locks[(stripe)].word)
#define __btrc_arc_slot_unlock(stripe) \
    __btrc_arc_spin_unlock(&__btrc_arc_shared.slot_locks[(stripe)].word)
#define __btrc_arc_obj_lock(object) do { \
    _Atomic unsigned short* __btrc_pl = &__btrc_arc_header_of(object)->pin_lock; \
    for (unsigned int __btrc_spins = 0u;;) { \
        if (!(__BTRC_AFO( \
                __btrc_pl, __BTRC_ARC_OBJ_LOCK_BIT, memory_order_acquire) \
                & __BTRC_ARC_OBJ_LOCK_BIT)) \
            break; \
        while (__BTRC_AL(__btrc_pl, memory_order_relaxed) \
                & __BTRC_ARC_OBJ_LOCK_BIT) \
            __btrc_arc_lock_backoff(&__btrc_spins); \
    } \
} while (0)
#define __btrc_arc_obj_unlock(object) \
    ((void)__BTRC_AFN( \
        &__btrc_arc_header_of(object)->pin_lock, \
        __BTRC_ARC_PIN_MASK, memory_order_release))
#define __btrc_arc_lock_objs(a, b, c, out, count_out) do { \
    void* __btrc_raw[3]; \
    int __btrc_n = 0; \
    if ((a)) __btrc_raw[__btrc_n++] = (a); \
    if ((b)) __btrc_raw[__btrc_n++] = (b); \
    if ((c)) __btrc_raw[__btrc_n++] = (c); \
    for (int __btrc_i = 1; __btrc_i < __btrc_n; __btrc_i++) { \
        void* __btrc_key = __btrc_raw[__btrc_i]; \
        int __btrc_j = __btrc_i - 1; \
        while (__btrc_j >= 0 \
                && (uintptr_t)__btrc_raw[__btrc_j] > (uintptr_t)__btrc_key) { \
            __btrc_raw[__btrc_j + 1] = __btrc_raw[__btrc_j]; \
            __btrc_j--; \
        } \
        __btrc_raw[__btrc_j + 1] = __btrc_key; \
    } \
    int __btrc_cnt = 0; \
    for (int __btrc_i = 0; __btrc_i < __btrc_n; __btrc_i++) { \
        if (__btrc_cnt == 0 || __btrc_raw[__btrc_i] != (out)[__btrc_cnt - 1]) { \
            (out)[__btrc_cnt] = __btrc_raw[__btrc_i]; \
            __btrc_arc_obj_lock((out)[__btrc_cnt]); \
            __btrc_cnt++; \
        } \
    } \
    (count_out) = __btrc_cnt; \
} while (0)
#define __btrc_arc_unlock_objs(objs, count) do { \
    for (int __btrc_i = (count) - 1; __btrc_i >= 0; __btrc_i--) \
        __btrc_arc_obj_unlock((objs)[__btrc_i]); \
} while (0)
#ifdef __BTRC_ARC_BIASED
static inline __BTRC_ARC_BIAS_UNUSED __btrc_arc_bias_ctx* __btrc_arc_bias_ctx_for_tid(unsigned int tid) {
    if (tid == 0u || tid >= __BTRC_ARC_BIAS_MAX_TIDS) return NULL;
    unsigned int blk = tid / __BTRC_ARC_BIAS_BLOCK_SIZE;
    unsigned int idx = tid % __BTRC_ARC_BIAS_BLOCK_SIZE;
    __btrc_arc_bias_ctx_slot* table = __BTRC_AL(
        &__btrc_arc_shared.bias_tid_blocks[blk], memory_order_acquire);
    if (!table) return NULL;
    return __BTRC_AL(&table[idx], memory_order_acquire);
}

static inline __BTRC_ARC_BIAS_UNUSED unsigned int __btrc_arc_bias_load_settled(__btrc_arc_header* header) {
    unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_acquire);
    if (bo != __BTRC_BIAS_SHARED && (bo & __BTRC_BIAS_STATE_MASK) == __BTRC_BIAS_CLAIMING) {
        for (unsigned int spins = 0u;;) {
            __btrc_arc_lock_backoff(&spins);
            bo = __BTRC_AL(&header->bias_owner, memory_order_acquire);
            if (bo == __BTRC_BIAS_SHARED || (bo & __BTRC_BIAS_STATE_MASK) != __BTRC_BIAS_CLAIMING)
                break;
        }
    }
    return bo;
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_drain_ctx(__btrc_arc_bias_ctx* ctx) {
    if (!ctx) return;
    __btrc_arc_bias_node* head = __BTRC_AX(
        &ctx->merge_head, NULL, memory_order_seq_cst);
    while (head) {
        __btrc_arc_bias_node* next = head->next;
        void* obj = head->obj;
        void (*drop)(void*) = head->drop;
        free(head);
        drop(obj);
        head = next;
    }
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_poll_drain(__btrc_tls_record* tls) {
    __btrc_arc_bias_ctx* ctx = (__btrc_arc_bias_ctx*)tls->arc_bias_ctx;
    if (ctx && __BTRC_AL(&ctx->merge_head, memory_order_relaxed) != NULL)
        __btrc_arc_bias_drain_ctx(ctx);
}

#if defined(PTHREAD_ONCE_INIT)
static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_pthread_exit(void* raw) {
    __btrc_arc_bias_ctx* ctx = (__btrc_arc_bias_ctx*)raw;
    if (!ctx) return;
    __btrc_tls_record* tls = &__btrc_tls;
    if (tls->arc_bias_ctx == (void*)ctx) {
        tls->arc_bias_ctx = NULL;
        tls->arc_bias_tag = __BTRC_BIAS_SHARED;
    }
    __BTRC_AS(&ctx->exited, 1, memory_order_seq_cst);
    __btrc_arc_bias_drain_ctx(ctx);
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_ensure_pthread_key(void) {
    int st = __BTRC_AL(&__btrc_arc_shared.bias_key_state, memory_order_acquire);
    if (st == 2 || st == -1) return;
    int expected = 0;
    if (__BTRC_ACASS(
            &__btrc_arc_shared.bias_key_state, &expected, 1,
            memory_order_acq_rel, memory_order_acquire)) {
        int rc = pthread_key_create(
            &__btrc_arc_shared.bias_exit_key, __btrc_arc_bias_pthread_exit);
        __BTRC_AS(
            &__btrc_arc_shared.bias_key_state, rc == 0 ? 2 : -1, memory_order_release);
        return;
    }
    for (unsigned int spins = 0u;
            __BTRC_AL(&__btrc_arc_shared.bias_key_state, memory_order_acquire) == 1;)
        __btrc_arc_lock_backoff(&spins);
}
#endif

static __BTRC_ARC_BIAS_COLD unsigned int __btrc_arc_bias_init_thread(__btrc_tls_record* tls) {
    unsigned int tid = __BTRC_AFA(
        &__btrc_arc_shared.bias_next_tid, 1u, memory_order_acq_rel) + 1u;
    if (tid >= __BTRC_ARC_BIAS_MAX_TIDS) {
        tls->arc_bias_tag = __BTRC_BIAS_SHARED;
        return __BTRC_BIAS_SHARED;
    }
    __btrc_arc_bias_ctx* ctx = tid < __BTRC_ARC_BIAS_INLINE_SLOTS
        ? &__btrc_arc_shared.bias_inline_ctxs[tid]
        : (__btrc_arc_bias_ctx*)__btrc_safe_calloc(
            1, sizeof(__btrc_arc_bias_ctx));
    ctx->tid = tid;
    unsigned int blk = tid / __BTRC_ARC_BIAS_BLOCK_SIZE;
    unsigned int idx = tid % __BTRC_ARC_BIAS_BLOCK_SIZE;
    __btrc_arc_bias_ctx_slot* table = __BTRC_AL(
        &__btrc_arc_shared.bias_tid_blocks[blk], memory_order_acquire);
    if (!table) {
        __btrc_arc_bias_ctx_slot* fresh = blk == 0u
            ? __btrc_arc_shared.bias_block0
            : (__btrc_arc_bias_ctx_slot*)__btrc_safe_calloc(
                __BTRC_ARC_BIAS_BLOCK_SIZE, sizeof(__btrc_arc_bias_ctx_slot));
        __btrc_arc_bias_ctx_slot* expected = NULL;
        if (__BTRC_ACASS(
                &__btrc_arc_shared.bias_tid_blocks[blk], &expected, fresh,
                memory_order_release, memory_order_acquire)) {
            table = fresh;
        } else {
            if (blk != 0u) free(fresh);
            table = expected;
        }
    }
    __BTRC_AS(&table[idx], ctx, memory_order_release);
    tls->arc_bias_ctx = (void*)ctx;
    unsigned int tag = (tid << 2) | __BTRC_BIAS_OWNED;
    tls->arc_bias_tag = tag;
#if defined(PTHREAD_ONCE_INIT)
    __btrc_arc_bias_ensure_pthread_key();
    if (__BTRC_AL(&__btrc_arc_shared.bias_key_state, memory_order_acquire) == 2)
        (void)pthread_setspecific(__btrc_arc_shared.bias_exit_key, ctx);
#endif
    return tag;
}

static inline __BTRC_ARC_BIAS_UNUSED void* __btrc_arc_suspect_owner_self(void) {
    __btrc_tls_record* tls = &__btrc_tls;
    if (tls->arc_bias_ctx) return tls->arc_bias_ctx;
    if (tls->arc_bias_tag == __BTRC_BIAS_SHARED) return NULL;
    (void)__btrc_arc_bias_init_thread(tls);
    return tls->arc_bias_ctx;
}

static __BTRC_ARC_BIAS_COLD unsigned int __btrc_arc_bias_unbias_locked(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    unsigned int tag = __btrc_tls.arc_bias_tag;
    for (;;) {
        unsigned int bo = __btrc_arc_bias_load_settled(header);
        if (bo == __BTRC_BIAS_SHARED) return __BTRC_BIAS_SHARED;
        if (bo == __BTRC_BIAS_UNCLAIMED) {
            unsigned int expected = __BTRC_BIAS_UNCLAIMED;
            if (__BTRC_ACASS(
                    &header->bias_owner, &expected, __BTRC_BIAS_SHARED,
                    memory_order_acq_rel, memory_order_acquire))
                return __BTRC_BIAS_SHARED;
            continue;
        }
        int is_owner = (tag != 0u && tag != __BTRC_BIAS_SHARED
            && (bo & ~__BTRC_BIAS_STATE_MASK) == (tag & ~__BTRC_BIAS_STATE_MASK));
        if (!is_owner) {
            if ((bo & __BTRC_BIAS_STATE_MASK) == __BTRC_BIAS_OWNED) {
                unsigned int merging = (bo & ~__BTRC_BIAS_STATE_MASK) | __BTRC_BIAS_MERGING;
                if (!__BTRC_ACASS(
                        &header->bias_owner, &bo, merging,
                        memory_order_acq_rel, memory_order_acquire))
                    continue;
                bo = merging;
            }
            __btrc_arc_bias_ctx* owner = __btrc_arc_bias_ctx_for_tid(bo >> 2);
            if (!owner || !__BTRC_AL(&owner->exited, memory_order_seq_cst))
                return bo;
        }
        unsigned short b = __BTRC_AL(
            &header->biased_rc, is_owner ? memory_order_relaxed : memory_order_acquire);
        if (b > 0u) {
            __BTRC_AS(&header->biased_rc, 0u, memory_order_relaxed);
            __BTRC_AFA(&header->rc, (int)b, memory_order_acq_rel);
        }
        __BTRC_AS(&header->bias_owner, __BTRC_BIAS_SHARED, memory_order_release);
        return __BTRC_BIAS_SHARED;
    }
}


static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_bias_unbias_obj(void* object) {
    __btrc_arc_obj_lock(object);
    (void)__btrc_arc_bias_unbias_locked(object);
    __btrc_arc_obj_unlock(object);
}

static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_bias_snapshot_shared(void* object) {
    return __btrc_arc_bias_unbias_locked(object) != __BTRC_BIAS_SHARED;
}

static __BTRC_ARC_BIAS_COLD __btrc_arc_bias_ctx* __btrc_arc_bias_queue_merge_locked(
        void* object, unsigned int owner_tid, void (*drop)(void*)) {
    __btrc_arc_bias_ctx* owner = __btrc_arc_bias_ctx_for_tid(owner_tid);
    if (!owner) abort();
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    header->bias_queued = 1u;
    __BTRC_AFA(&header->rc, 1, memory_order_relaxed);
    __btrc_arc_bias_node* node = (__btrc_arc_bias_node*)__btrc_safe_calloc(
        1, sizeof(__btrc_arc_bias_node));
    node->obj = object;
    node->drop = drop;
    __btrc_arc_bias_node* old_head = __BTRC_AL(&owner->merge_head, memory_order_relaxed);
    do {
        node->next = old_head;
    } while (!__BTRC_ACASW(
        &owner->merge_head, &old_head, node,
        memory_order_seq_cst, memory_order_relaxed));
    if (__BTRC_AL(&owner->exited, memory_order_seq_cst))
        return owner;
    return NULL;
}
#endif
#endif
/* btrc-runtime-helper:end __btrc_arc_lock_state */
/* btrc-runtime-helper:begin __btrc_arc_shutdown_state */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_shutdown = 0;
#endif
/* btrc-runtime-helper:end __btrc_arc_shutdown_state */
/* btrc-runtime-helper:begin __btrc_arc_active_drains_state */
/* Per-stripe drain counts live in __btrc_arc_shared.stripes[i].drains. */
/* btrc-runtime-helper:end __btrc_arc_active_drains_state */
/* btrc-runtime-helper:begin __btrc_arc_snapshot_state */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_snapshotting = 0;
#endif
/* btrc-runtime-helper:end __btrc_arc_snapshot_state */
/* btrc-runtime-helper:begin __btrc_arc_mutation_lock */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_arc_mutator_enter(stripe) ((void)(stripe))
#define __btrc_arc_mutator_leave(stripe) ((void)(stripe))
#elif defined(BTRC_SINGLE_THREADED)
#define __btrc_arc_mutator_enter(stripe) do { \
    (void)(stripe); \
    if (__btrc_tls.arc_topology_depth <= 0 && __btrc_arc_shutdown) { \
        fprintf(stderr, "btrc: ARC operation after shutdown\n"); \
        exit(1); \
    } \
} while (0)
#define __btrc_arc_mutator_leave(stripe) ((void)(stripe))
#else
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_mutator_enter(size_t stripe) {
    if (__btrc_tls.arc_topology_depth > 0) return;
    for (unsigned int spins = 0u;;) {
        if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_relaxed)) {
            fprintf(stderr, "btrc: ARC operation after shutdown\n");
            exit(1);
        }
        __BTRC_AFA(
            &__btrc_arc_shared.stripes[stripe].active, 1, memory_order_seq_cst);
        if (!__BTRC_AL(
                &__btrc_arc_snapshotting, memory_order_seq_cst))
            return;
        __BTRC_AFS(
            &__btrc_arc_shared.stripes[stripe].active, 1, memory_order_release);
        while (__BTRC_AL(
                &__btrc_arc_snapshotting, memory_order_acquire))
            __btrc_arc_lock_backoff(&spins);
    }
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_mutator_leave(size_t stripe) {
    if (__btrc_tls.arc_topology_depth > 0) return;
    __BTRC_AFS(
        &__btrc_arc_shared.stripes[stripe].active, 1, memory_order_release);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_mutation_lock */
/* btrc-runtime-helper:begin __btrc_arc_topology_state */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_topology_active = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_topology_flush_pending = 0;
#endif
/* btrc-runtime-helper:end __btrc_arc_topology_state */
/* btrc-runtime-helper:begin __btrc_arc_topology_depth_state */
/* __btrc_tls.arc_topology_depth and __btrc_tls.arc_draining live in the thread-local record __btrc_tls. */
/* btrc-runtime-helper:end __btrc_arc_topology_depth_state */
/* btrc-runtime-helper:begin __btrc_arc_topology_begin */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void* __btrc_arc_topology_begin(void) {
    __btrc_tls.arc_topology_depth++;
    return (void*)&__btrc_tls;
}
#else
static __BTRC_ARC_BIAS_UNUSED void* __btrc_arc_topology_begin(void) {
#ifdef BTRC_SINGLE_THREADED
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    if (__btrc_tls.arc_topology_depth == INT_MAX) {
        fprintf(stderr, "btrc: ARC topology scope overflow\n");
        exit(1);
    }
    __btrc_tls.arc_topology_depth++;
    return (void*)&__btrc_arc_topology_active;
#else
    if (__btrc_tls.arc_topology_depth > 0) {
        if (__btrc_tls.arc_topology_depth == INT_MAX) {
            fprintf(stderr, "btrc: ARC topology scope overflow\n");
            exit(1);
        }
        __btrc_tls.arc_topology_depth++;
        return (void*)&__btrc_arc_topology_active;
    }
    size_t stripe = __btrc_arc_my_stripe();
    for (unsigned int spins = 0u;;) {
        if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
            fprintf(stderr, "btrc: ARC operation after shutdown\n");
            exit(1);
        }
        while (__BTRC_AL(
                    &__btrc_arc_snapshot_pending, memory_order_acquire)
                || __BTRC_AL(
                    &__btrc_arc_snapshotting, memory_order_acquire)
                || (__BTRC_AL(
                    &__btrc_arc_topology_flush_pending, memory_order_acquire)
                    && !__btrc_tls.arc_draining)) {
            if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
                fprintf(stderr, "btrc: ARC operation after shutdown\n");
                exit(1);
            }
            __btrc_arc_lock_backoff(&spins);
        }
        __BTRC_AFA(
            &__btrc_arc_shared.stripes[stripe].topo_entering, 1, memory_order_seq_cst);
        if (!__BTRC_AL(
                &__btrc_arc_snapshotting, memory_order_seq_cst)
                && !__BTRC_AL(
                    &__btrc_arc_snapshot_pending, memory_order_seq_cst)
                && (!__BTRC_AL(
                    &__btrc_arc_topology_flush_pending, memory_order_seq_cst)
                    || __btrc_tls.arc_draining)) {
            __BTRC_AFA(
                &__btrc_arc_shared.stripes[stripe].topology, 1, memory_order_seq_cst);
            __BTRC_AFS(
                &__btrc_arc_shared.stripes[stripe].topo_entering, 1, memory_order_release);
            __btrc_tls.arc_topology_depth = 1;
            return (void*)&__btrc_arc_topology_active;
        }
        __BTRC_AFS(
            &__btrc_arc_shared.stripes[stripe].topo_entering, 1, memory_order_release);
    }
#endif
}
#endif
/* btrc-runtime-helper:end __btrc_arc_topology_begin */
/* btrc-runtime-helper:begin __btrc_arc_topology_leave */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_topology_leave(void* token) {
    if (!token) return 0;
    __btrc_tls.arc_topology_depth--;
    if (__btrc_tls.arc_topology_depth > 0) return 0;
    return __btrc_tls.arc_deferred_head != NULL ? 2 : 0;
}
#else
static __BTRC_ARC_BIAS_UNUSED int __btrc_arc_topology_leave(void* token) {
    if (!token) return 0;
    if (token != (void*)&__btrc_arc_topology_active
            || __btrc_tls.arc_topology_depth <= 0) {
        fprintf(stderr, "btrc: invalid ARC topology scope\n");
        exit(1);
    }
    __btrc_tls.arc_topology_depth--;
    if (__btrc_tls.arc_topology_depth > 0) return 0;
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
#ifdef BTRC_SINGLE_THREADED
    if (__btrc_arc_topology_flush_pending) return 1;
    return __btrc_tls.arc_deferred_head != NULL ? 2 : 0;
#else
    size_t stripe = __btrc_arc_my_stripe();
    if (__BTRC_AFS(
            &__btrc_arc_shared.stripes[stripe].topology, 1, memory_order_seq_cst) <= 0) {
        fprintf(stderr, "btrc: invalid ARC topology scope\n");
        exit(1);
    }
    if (__BTRC_AL(
            &__btrc_arc_topology_flush_pending, memory_order_seq_cst))
        return !__btrc_arc_any_topology_active() ? 1 : 0;
    return __btrc_tls.arc_deferred_head != NULL ? 2 : 0;
#endif
}
#endif
/* btrc-runtime-helper:end __btrc_arc_topology_leave */
/* btrc-runtime-helper:begin __btrc_arc_topology_cleanup */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_topology_cleanup(void* token) {
    (void)__btrc_arc_topology_leave(token);
    __btrc_arc_drain_pending_abandons();
    __btrc_arc_drain_deferred(0);
}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_topology_cleanup(void* token) {
    int should_flush = __btrc_arc_topology_leave(token);
    __btrc_arc_drain_pending_abandons();
    if (should_flush == 1)
        (void)__btrc_flush_cycles();
    __btrc_arc_drain_deferred(0);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_topology_cleanup */
/* btrc-runtime-helper:begin __btrc_arc_topology_complete */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_topology_complete(
        void* volatile* token_ref) {
    if (!token_ref || !*token_ref) return;
    void* token = *token_ref;
    *token_ref = NULL;
    (void)__btrc_arc_topology_leave(token);
    __btrc_arc_drain_pending_abandons();
    __btrc_arc_drain_deferred(0);
}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_topology_complete(
        void* volatile* token_ref) {
    if (!token_ref || !*token_ref) return;
    void* token = *token_ref;
    *token_ref = NULL;
    int should_flush = __btrc_arc_topology_leave(token);
    __btrc_arc_drain_pending_abandons();
    if (should_flush == 1)
        (void)__btrc_flush_cycles();
    __btrc_arc_drain_deferred(0);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_topology_complete */
/* btrc-runtime-helper:begin __btrc_arc_deferred_state */
/* Per-thread intrusive FIFO for terminal ARC work. */
/* __btrc_tls.arc_deferred_head and __btrc_tls.arc_deferred_tail live in the thread-local record __btrc_tls. */

#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED _Noreturn void __btrc_arc_raise_unlocked(
        const __btrc_arc_type* type, const char* message) {
    (void)type;
    fprintf(stderr, "Unhandled exception: %s\n", message);
    exit(1);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_enqueue_locked(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    header->state = __BTRC_ARC_QUEUED;
    if (__btrc_tls.arc_deferred_tail) {
        __btrc_arc_header_of(__btrc_tls.arc_deferred_tail)->deferred_next = object;
    } else {
        __btrc_tls.arc_deferred_head = object;
    }
    __btrc_tls.arc_deferred_tail = object;
}
#else
static __BTRC_ARC_BIAS_UNUSED _Noreturn void __btrc_arc_raise_unlocked(
        const __btrc_arc_type* type, const char* message) {
    (void)type;
    fprintf(stderr, "Unhandled exception: %s\n", message);
    exit(1);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_enqueue_locked(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE
            || __BTRC_AL(&header->rc, memory_order_acquire) != 0
            || __BTRC_AL(&header->edge_rc, memory_order_acquire) != 0
            || header->incoming != NULL || header->deferred_next != NULL) {
        fprintf(stderr, "btrc: invalid ARC enqueue\n");
        exit(1);
    }
    __BTRC_AS(&header->live_witness, NULL, memory_order_relaxed);
    __BTRC_AS(&header->state, __BTRC_ARC_QUEUED, memory_order_release);
    if (__btrc_tls.arc_deferred_tail) {
        __btrc_arc_header_of(__btrc_tls.arc_deferred_tail)->deferred_next = object;
    } else {
        __btrc_tls.arc_deferred_head = object;
    }
    __btrc_tls.arc_deferred_tail = object;
}
#endif
/* btrc-runtime-helper:end __btrc_arc_deferred_state */
/* btrc-runtime-helper:begin __btrc_arc_snapshot_gate_state */
/* Publish snapshot intent before waiting for topology owners. */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_snapshot_pending = 0;
#endif
/* btrc-runtime-helper:end __btrc_arc_snapshot_gate_state */
/* btrc-runtime-helper:begin __btrc_arc_exclusive_snapshot */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_exclusive_snapshot_begin(void) {
#ifdef BTRC_SINGLE_THREADED
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    if (__btrc_tls.arc_topology_depth != 0) {
        fprintf(stderr, "btrc: ARC snapshot inside topology mutation\n");
        exit(1);
    }
    __btrc_arc_snapshotting = 1;
#else
    for (unsigned int spins = 0u;;) {
        __btrc_arc_lock_raw();
        if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
            __btrc_arc_unlock_raw();
            fprintf(stderr, "btrc: ARC operation after shutdown\n");
            exit(1);
        }
        if (__btrc_tls.arc_topology_depth != 0) {
            __btrc_arc_unlock_raw();
            fprintf(stderr, "btrc: ARC snapshot inside topology mutation\n");
            exit(1);
        }
        if (!__BTRC_AL(
                    &__btrc_arc_snapshot_pending, memory_order_acquire)
                && !__BTRC_AL(
                    &__btrc_arc_snapshotting, memory_order_acquire)) {
            __BTRC_AS(
                &__btrc_arc_snapshot_pending, 1, memory_order_seq_cst);
            __btrc_arc_unlock_raw();
            break;
        }
        __btrc_arc_unlock_raw();
        while (__BTRC_AL(
                    &__btrc_arc_snapshot_pending, memory_order_acquire)
                || __BTRC_AL(
                    &__btrc_arc_snapshotting, memory_order_acquire))
            __btrc_arc_lock_backoff(&spins);
    }
    for (unsigned int spins = 0u;;) {
        if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
            fprintf(stderr, "btrc: ARC operation after shutdown\n");
            exit(1);
        }
        if (!__btrc_arc_any_topology_active()) {
            __btrc_arc_lock_raw();
            if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
                __btrc_arc_unlock_raw();
                fprintf(stderr, "btrc: ARC operation after shutdown\n");
                exit(1);
            }
            if (!__btrc_arc_any_topology_active()) {
                __BTRC_AS(
                    &__btrc_arc_snapshotting, 1, memory_order_seq_cst);
                __BTRC_AS(
                    &__btrc_arc_snapshot_pending, 0, memory_order_release);
                __btrc_arc_unlock_raw();
                __btrc_arc_drain_all_mutators();
                return;
            }
            __btrc_arc_unlock_raw();
        }
        __btrc_arc_lock_backoff(&spins);
    }
#endif
}

static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_exclusive_snapshot_end(void) {
#ifdef BTRC_SINGLE_THREADED
    if (!__btrc_arc_snapshotting) {
        fprintf(stderr, "btrc: invalid ARC snapshot completion\n");
        exit(1);
    }
    __btrc_arc_snapshotting = 0;
#else
    __btrc_arc_lock_raw();
    if (!__BTRC_AL(
            &__btrc_arc_snapshotting, memory_order_acquire)) {
        __btrc_arc_unlock_raw();
        fprintf(stderr, "btrc: invalid ARC snapshot completion\n");
        exit(1);
    }
    __BTRC_AS(
        &__btrc_arc_snapshotting, 0, memory_order_release);
    __btrc_arc_unlock_raw();
#endif
}
#endif
/* btrc-runtime-helper:end __btrc_arc_exclusive_snapshot */
/* btrc-runtime-helper:begin __btrc_arc_reverse_state */
/* Scratch state for exact reverse-root classification. */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED void** __btrc_reverse_queue = NULL;
/* For each queued object, the index of the object it owns an edge to, the
 * one whose incoming list queued it; -1 for the start of the search. */
static __BTRC_ARC_BIAS_UNUSED int* __btrc_reverse_from = NULL;
static __BTRC_ARC_BIAS_UNUSED int __btrc_reverse_queue_cap = 0;
static __BTRC_ARC_BIAS_UNUSED void** __btrc_reverse_keys = NULL;
static __BTRC_ARC_BIAS_UNUSED unsigned int* __btrc_reverse_marks = NULL;
static __BTRC_ARC_BIAS_UNUSED int __btrc_reverse_key_cap = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_reverse_count = 0;
static __BTRC_ARC_BIAS_UNUSED unsigned int __btrc_reverse_epoch = 0;
/* Queue index of the root the last search found, or -1. */
static __BTRC_ARC_BIAS_UNUSED int __btrc_reverse_live = -1;
#endif
/* btrc-runtime-helper:end __btrc_arc_reverse_state */
/* btrc-runtime-helper:begin __btrc_arc_register_incoming */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_COLD void __btrc_arc_register_incoming(
        void* object, void* owner) {
    if (!owner) {
        fprintf(stderr, "btrc: managed edge requires an owner\n");
        exit(1);
    }
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (!header->type || !header->type->visit) return;
    if (__btrc_arc_shared.candidate_changed) __btrc_arc_shared.candidate_changed(object);
    __btrc_arc_incoming* incoming;
    __btrc_tls_record* tls = &__btrc_tls;
    if (tls->arc_incoming_free) {
        incoming = (__btrc_arc_incoming*)tls->arc_incoming_free;
        tls->arc_incoming_free = incoming->next;
        tls->arc_incoming_free_count--;
    } else {
        incoming = (__btrc_arc_incoming*)
            __btrc_safe_realloc(NULL, sizeof(__btrc_arc_incoming));
    }
    incoming->owner = owner;
    incoming->next = header->incoming;
    header->incoming = incoming;
    if (owner != object) {
        void* cur_witness = __BTRC_AL(
            &header->live_witness, memory_order_relaxed);
        if (!cur_witness || cur_witness == object) {
            __BTRC_AS(
                &header->live_witness, owner, memory_order_release);
        } else if (__BTRC_AL(&__btrc_arc_header_of(cur_witness)->live_witness,
                    memory_order_relaxed) == object
                && __BTRC_AL(&__btrc_arc_header_of(owner)->live_witness,
                    memory_order_relaxed) != object) {
            /* The witness and the object witness each other, the pair a
             * view and its node form, so a liveness walk would step into
             * the pair and stop. The new owner leads somewhere else. */
            __btrc_arc_witness_repoint(header, owner);
        }
    }
}
#endif
/* btrc-runtime-helper:end __btrc_arc_register_incoming */
/* btrc-runtime-helper:begin __btrc_arc_unregister_incoming */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_COLD void __btrc_arc_unregister_incoming(
        void* object, void* owner) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (!owner) {
        void* prev_w = __BTRC_AL(&header->live_witness, memory_order_relaxed);
        __BTRC_AS(&header->live_witness, NULL, memory_order_release);
        __BTRC_AS(&header->live_epoch, 0ULL, memory_order_relaxed);
        if (prev_w && prev_w != object
                && (__BTRC_AL(&header->witness_root, memory_order_acquire) & 2u)) {
#ifdef BTRC_SINGLE_THREADED
            header->witness_root &= (unsigned char)~2u;
#else
            __BTRC_AFN(&header->witness_root, (unsigned char)~2u, memory_order_relaxed);
#endif
            __btrc_arc_bump_epoch();
        }
        return;
    }
    if (!header->type || !header->type->visit) return;
    if (__btrc_arc_shared.candidate_changed) __btrc_arc_shared.candidate_changed(object);
    __btrc_arc_incoming** link = &header->incoming;
    while (*link && (*link)->owner != owner) link = &(*link)->next;
    if (!*link) {
        fprintf(stderr, "btrc: missing managed incoming edge\n");
        exit(1);
    }
    __btrc_arc_incoming* removed = *link;
    *link = removed->next;
    __btrc_tls_record* tls = &__btrc_tls;
    if (tls->arc_incoming_free_count < 256) {
        removed->next = (__btrc_arc_incoming*)tls->arc_incoming_free;
        tls->arc_incoming_free = removed;
        tls->arc_incoming_free_count++;
    } else {
        free(removed);
    }
    void* witness = __BTRC_AL(&header->live_witness, memory_order_relaxed);
    if (witness == object || witness == owner) {
        __BTRC_AS(&header->live_epoch, 0ULL, memory_order_relaxed);
        if (witness == owner
                && (__BTRC_AL(&header->witness_root, memory_order_acquire) & 2u)) {
#ifdef BTRC_SINGLE_THREADED
            header->witness_root &= (unsigned char)~2u;
#else
            __BTRC_AFN(&header->witness_root, (unsigned char)~2u, memory_order_relaxed);
#endif
            __btrc_arc_bump_epoch();
        }
        /* Prefer an owner that does not witness the object back. */
        void* replacement = NULL;
        for (__btrc_arc_incoming* edge = header->incoming;
                edge; edge = edge->next) {
            if (edge->owner == object) continue;
            if (!replacement) replacement = edge->owner;
            if (__BTRC_AL(&__btrc_arc_header_of(edge->owner)->live_witness,
                    memory_order_relaxed) != object) {
                replacement = edge->owner;
                break;
            }
        }
        __BTRC_AS(&header->live_witness, replacement, memory_order_release);
    }
}
#endif
/* btrc-runtime-helper:end __btrc_arc_unregister_incoming */
/* btrc-runtime-helper:begin __btrc_arc_incoming_teardown_pending */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED int __btrc_arc_incoming_teardown_pending(
        void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (!header->incoming) return 0;
    for (__btrc_arc_incoming* edge = header->incoming;
            edge; edge = edge->next) {
        void* owner = edge->owner;
        if (!owner || owner == object) return 0;
        __btrc_arc_validate_unlocked(owner);
        int owner_state = __BTRC_AL(
                &__btrc_arc_header_of(owner)->state, memory_order_acquire);
        if (owner_state != __BTRC_ARC_DESTROYING
                && owner_state != __BTRC_ARC_QUEUED)
            return 0;
    }
    return 1;
}
#endif
/* btrc-runtime-helper:end __btrc_arc_incoming_teardown_pending */
/* btrc-runtime-helper:begin __btrc_arc_reverse_proves_live */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED int __btrc_reverse_next_capacity(
        int capacity, const char* message) {
    if (capacity < 0 || capacity > INT_MAX / 2) {
        fprintf(stderr, "btrc: %s\n", message);
        exit(1);
    }
    return capacity ? capacity * 2 : 256;
}
static __BTRC_ARC_BIAS_UNUSED size_t __btrc_reverse_capacity_bytes(
        int capacity, size_t element_size, const char* message) {
    if (capacity < 0 || (element_size != 0
            && (size_t)capacity > SIZE_MAX / element_size)) {
        fprintf(stderr, "btrc: %s\n", message);
        exit(1);
    }
    return (size_t)capacity * element_size;
}
static __BTRC_ARC_BIAS_COLD void __btrc_reverse_reserve_queue(int needed) {
    if (needed < 0 || __btrc_reverse_queue_cap < 0) {
        fprintf(stderr, "btrc: reverse ARC queue overflow\n");
        exit(1);
    }
    if (needed <= __btrc_reverse_queue_cap) return;
    int cap = __btrc_reverse_queue_cap;
    while (cap < needed)
        cap = __btrc_reverse_next_capacity(
            cap, "reverse ARC queue overflow");
    size_t bytes = __btrc_reverse_capacity_bytes(
        cap, sizeof(void*), "reverse ARC queue size overflow");
    size_t from_bytes = __btrc_reverse_capacity_bytes(
        cap, sizeof(int), "reverse ARC queue size overflow");
    __btrc_reverse_queue = (void**)__btrc_safe_realloc(
        __btrc_reverse_queue, bytes);
    __btrc_reverse_from = (int*)__btrc_safe_realloc(
        __btrc_reverse_from, from_bytes);
    __btrc_reverse_queue_cap = cap;
}
static __BTRC_ARC_BIAS_COLD void __btrc_reverse_grow_keys(int count) {
    int cap = __btrc_reverse_next_capacity(
        __btrc_reverse_key_cap, "reverse ARC hash overflow");
    size_t key_bytes = __btrc_reverse_capacity_bytes(
        cap, sizeof(void*), "reverse ARC hash size overflow");
    size_t mark_bytes = __btrc_reverse_capacity_bytes(
        cap, sizeof(unsigned int), "reverse ARC hash size overflow");
    void** keys = (void**)__btrc_safe_calloc(1, key_bytes);
    unsigned int* marks = (unsigned int*)__btrc_safe_calloc(1, mark_bytes);
    for (int i = 0; i < count; i++) {
        void* object = __btrc_reverse_queue[i];
        size_t slot = __btrc_ptr_hash(object) & ((size_t)cap - 1);
        while (marks[slot] == __btrc_reverse_epoch)
            slot = (slot + 1) & ((size_t)cap - 1);
        marks[slot] = __btrc_reverse_epoch;
        keys[slot] = object;
    }
    free(__btrc_reverse_keys);
    free(__btrc_reverse_marks);
    __btrc_reverse_keys = keys;
    __btrc_reverse_marks = marks;
    __btrc_reverse_key_cap = cap;
}
static __BTRC_ARC_BIAS_UNUSED int __btrc_reverse_add(void* object, int from, int* count_ref) {
    if (!object) return 0;
    int count = *count_ref;
    if (count < 0 || count == INT_MAX) {
        fprintf(stderr, "btrc: reverse ARC count overflow\n");
        exit(1);
    }
    if (__btrc_reverse_key_cap == 0
            || count >= __btrc_reverse_key_cap / 2)
        __btrc_reverse_grow_keys(count);
    size_t slot = __btrc_ptr_hash(object)
        & ((size_t)__btrc_reverse_key_cap - 1);
    while (__btrc_reverse_marks[slot] == __btrc_reverse_epoch) {
        if (__btrc_reverse_keys[slot] == object) return 0;
        slot = (slot + 1) & ((size_t)__btrc_reverse_key_cap - 1);
    }
    __btrc_reverse_reserve_queue(count + 1);
    __btrc_reverse_marks[slot] = __btrc_reverse_epoch;
    __btrc_reverse_keys[slot] = object;
    __btrc_reverse_from[count] = from;
    __btrc_reverse_queue[count++] = object;
    *count_ref = count;
    __BTRC_AS(&__btrc_reverse_count, count, memory_order_relaxed);
    return 1;
}
static __BTRC_ARC_BIAS_COLD int __btrc_arc_reverse_proves_live(void* object) {
    int count = 0;
    __btrc_reverse_live = -1;
    __BTRC_AS(&__btrc_reverse_count, 0, memory_order_relaxed);
    __btrc_reverse_epoch++;
    if (__btrc_reverse_epoch == 0) {
        if (__btrc_reverse_marks) {
            size_t bytes = __btrc_reverse_capacity_bytes(
                __btrc_reverse_key_cap, sizeof(unsigned int),
                "reverse ARC hash size overflow");
            memset(__btrc_reverse_marks, 0, bytes);
        }
        __btrc_reverse_epoch = 1;
    }
    void* preferred = object;
    while (preferred && __btrc_reverse_add(preferred, count - 1, &count)) {
        __btrc_arc_validate(preferred);
        __btrc_arc_header* header = __btrc_arc_header_of(preferred);
#ifdef __BTRC_ARC_BIASED
        {
            unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_acquire);
            if (bo != __BTRC_BIAS_SHARED && bo != __BTRC_BIAS_UNCLAIMED)
                return 1;
        }
#endif
        if (__BTRC_AL(&header->rc, memory_order_acquire)
                > __BTRC_AL(&header->edge_rc, memory_order_acquire))
            return 1;
        void* witness = __BTRC_AL(&header->live_witness, memory_order_acquire);
        if (witness == preferred) break;
        preferred = witness;
    }
    for (int head = 0; head < count; head++) {
        void* current = __btrc_reverse_queue[head];
        __btrc_arc_validate(current);
        __btrc_arc_header* header = __btrc_arc_header_of(current);
#ifdef __BTRC_ARC_BIASED
        {
            unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_acquire);
            if (bo != __BTRC_BIAS_SHARED && bo != __BTRC_BIAS_UNCLAIMED) {
                __btrc_reverse_live = head;
                return 1;
            }
        }
#endif
        if (__BTRC_AL(&header->rc, memory_order_acquire)
                > __BTRC_AL(&header->edge_rc, memory_order_acquire)) {
            __btrc_reverse_live = head;
            return 1;
        }
        for (__btrc_arc_incoming* edge = header->incoming;
                edge; edge = edge->next)
            __btrc_reverse_add(edge->owner, head, &count);
    }
    return 0;
}
#endif
/* btrc-runtime-helper:end __btrc_arc_reverse_proves_live */
/* btrc-runtime-helper:begin __btrc_arc_retain_checked */
/* The retain behind both forms. On a destroying object the plain form does not
 * return; the try form (`recoverable`) unlocks and returns 1, and
 * __btrc_arc_try_retain raises. */
#ifndef BTRC_SINGLE_THREADED
static __BTRC_ARC_BIAS_COLD int __btrc_arc_retain_slow(void* object, int recoverable) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* fast_type = header->type;
    if (!recoverable && fast_type && fast_type->destroy
            && (!fast_type->visit
                || (!__BTRC_AL(&__btrc_arc_snapshotting, memory_order_acquire)
                    && __BTRC_AL(&header->live_witness, memory_order_relaxed) != object))) {
#ifdef __BTRC_ARC_BIASED
        __btrc_tls_record* tls = &__btrc_tls;
        unsigned int tag = tls->arc_bias_tag;
        if (tag == 0u) tag = __btrc_arc_bias_init_thread(tls);
        unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_relaxed);
        if (bo == tag && (tag & 1u) != 0u) {
            unsigned short b = __BTRC_AL(&header->biased_rc, memory_order_relaxed);
            if (b < 0xFFFFu) {
                __BTRC_AS(&header->biased_rc, (unsigned short)(b + 1u), memory_order_relaxed);
                return 0;
            }
        } else if (bo == __BTRC_BIAS_UNCLAIMED && (tag & 1u) != 0u) {
            if (__BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE) {
                unsigned int expected = __BTRC_BIAS_UNCLAIMED;
                unsigned int claiming = (tag & ~__BTRC_BIAS_STATE_MASK) | __BTRC_BIAS_CLAIMING;
                if (__BTRC_ACASS(
                        &header->bias_owner, &expected, claiming,
                        memory_order_acq_rel, memory_order_relaxed)) {
                    __BTRC_AS(&header->biased_rc, 1u, memory_order_relaxed);
                    __BTRC_AS(&header->bias_owner, tag, memory_order_release);
                    return 0;
                }
            }
        } else if (bo == __BTRC_BIAS_SHARED) {
            int cur = __BTRC_AL(&header->rc, memory_order_relaxed);
            if (cur > 0 && cur < INT_MAX
                    && __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
                    && __BTRC_ACASS(
                        &header->rc, &cur, cur + 1,
                        memory_order_acq_rel, memory_order_relaxed)) {
                return 0;
            }
        }
#else
        int cur = __BTRC_AL(&header->rc, memory_order_relaxed);
        if (cur > 0 && cur < INT_MAX
                && __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
                && __BTRC_ACASS(
                    &header->rc, &cur, cur + 1,
                    memory_order_acq_rel, memory_order_relaxed)) {
            return 0;
        }
#endif
    }
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_obj_lock(object);
#ifdef __BTRC_ARC_BIASED
    (void)__btrc_arc_bias_unbias_locked(object);
#endif
    __btrc_arc_validate(object);
    const __btrc_arc_type* type = header->type;
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
        __btrc_arc_obj_unlock(object);
        __btrc_arc_mutator_leave(stripe);
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            type, "cannot retain destroying managed object");
    }
    int prev = __BTRC_AFA(&header->rc, 1, memory_order_relaxed);
    if (prev == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
    void* witness = __BTRC_AL(&header->live_witness, memory_order_relaxed);
    if (witness == object) {
        __BTRC_ACASS(
            &header->live_witness, &witness, NULL,
            memory_order_relaxed, memory_order_relaxed);
    }
    __btrc_arc_validate(object);
    __btrc_arc_obj_unlock(object);
    __btrc_arc_mutator_leave(stripe);
    return 0;
}
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_retain_checked(void* object, int recoverable) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (header->state != __BTRC_ARC_LIVE) {
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            header->type, "cannot retain destroying managed object");
    }
    header->rc++;
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_arc_validate(object);
    if (header->state != __BTRC_ARC_LIVE) {
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            header->type, "cannot retain destroying managed object");
    }
    if (header->rc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
    header->rc++;
    if (header->live_witness == object) header->live_witness = NULL;
    return 0;
#else
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (__BTRC_ARC_LIKELY(!recoverable)) {
        unsigned int tag = __btrc_tls.arc_bias_tag;
        unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_relaxed);
        if (__BTRC_ARC_LIKELY(bo == tag && (tag & 1u) != 0u)) {
            unsigned short b = __BTRC_AL(&header->biased_rc, memory_order_relaxed);
            if (__BTRC_ARC_LIKELY(b < 0xFFFFu)) {
                __BTRC_AS(&header->biased_rc, (unsigned short)(b + 1u), memory_order_relaxed);
                return 0;
            }
        }
    }
#endif
    return __btrc_arc_retain_slow(object, recoverable);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_retain_checked */
/* btrc-runtime-helper:begin __btrc_arc_retain */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_retain(void* object) {
    return __btrc_arc_retain_checked(object, 0);
}
/* btrc-runtime-helper:end __btrc_arc_retain */
/* btrc-runtime-helper:begin __btrc_arc_retain_edge_checked */
/* The edge retain behind both forms: see __btrc_arc_retain_checked. */
static __BTRC_ARC_NOINLINE int __btrc_arc_retain_edge_checked(
        void* object, void* owner, int recoverable) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (header->state != __BTRC_ARC_LIVE
            || (owner && __btrc_arc_header_of(owner)->state != __BTRC_ARC_LIVE)) {
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            header->type, "cannot retain destroying managed object");
    }
    header->rc++;
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_arc_validate(object);
    if (owner) __btrc_arc_validate(owner);
    const __btrc_arc_type* error_type = header->type;
    int owner_bad = owner && __btrc_arc_header_of(owner)->state != __BTRC_ARC_LIVE;
    if (header->state != __BTRC_ARC_LIVE || owner_bad) {
        if (owner_bad) error_type = __btrc_arc_header_of(owner)->type;
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
    }
    if (!owner) {
        fprintf(stderr, "btrc: managed edge requires an owner\n");
        exit(1);
    }
    if (header->rc == INT_MAX || header->edge_rc == INT_MAX) {
        fprintf(stderr, "btrc: reference count overflow\n");
        exit(1);
    }
    header->rc++;
    header->edge_rc++;
    if (!header->type || header->type->visit)
        __btrc_arc_register_incoming(object, owner);
    __btrc_arc_validate(object);
    return 0;
#else
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (header->type && !header->type->visit) {
        __btrc_arc_validate_unlocked(object);
        if (owner) __btrc_arc_validate_unlocked(owner);
        const __btrc_arc_type* error_type = header->type;
        int obj_state = __BTRC_AL(&header->state, memory_order_acquire);
        int owner_bad = owner && __BTRC_AL(
            &__btrc_arc_header_of(owner)->state, memory_order_acquire) != __BTRC_ARC_LIVE;
        if (obj_state != __BTRC_ARC_LIVE || owner_bad) {
            if (owner_bad) error_type = __btrc_arc_header_of(owner)->type;
            __btrc_arc_mutator_leave(stripe);
            if (recoverable) return 1;
            __btrc_arc_raise_unlocked(
                error_type, "cannot retain destroying managed object");
        }
        if (!owner) {
            fprintf(stderr, "btrc: managed edge requires an owner\n");
            exit(1);
        }
        int prev_rc = __BTRC_AFA(&header->rc, 1, memory_order_relaxed);
        if (prev_rc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
        int prev_erc = __BTRC_AFA(&header->edge_rc, 1, memory_order_release);
        if (prev_erc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
        __btrc_arc_mutator_leave(stripe);
        return 0;
    }
    void* locks[3];
    int lock_count = 0;
    __btrc_arc_lock_objs(object, owner, NULL, locks, lock_count);
    __btrc_arc_validate(object);
    if (owner) __btrc_arc_validate(owner);
    const __btrc_arc_type* error_type = header->type;
    int obj_state = __BTRC_AL(&header->state, memory_order_acquire);
    int owner_bad = owner && __BTRC_AL(
        &__btrc_arc_header_of(owner)->state, memory_order_acquire) != __BTRC_ARC_LIVE;
    if (obj_state != __BTRC_ARC_LIVE || owner_bad) {
        if (owner_bad) error_type = __btrc_arc_header_of(owner)->type;
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_mutator_leave(stripe);
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
    }
    if (!owner) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_mutator_leave(stripe);
        fprintf(stderr, "btrc: managed edge requires an owner\n");
        exit(1);
    }
    int prev_rc = __BTRC_AFA(&header->rc, 1, memory_order_relaxed);
    if (prev_rc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
    int prev_erc = __BTRC_AFA(&header->edge_rc, 1, memory_order_release);
    if (prev_erc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
    __btrc_arc_register_incoming(object, owner);
    __btrc_arc_validate(object);
    __btrc_arc_unlock_objs(locks, lock_count);
    __btrc_arc_mutator_leave(stripe);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_retain_edge_checked */
/* btrc-runtime-helper:begin __btrc_arc_retain_edge */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_retain_edge(
        void* object, void* owner) {
    return __btrc_arc_retain_edge_checked(object, owner, 0);
}
/* btrc-runtime-helper:end __btrc_arc_retain_edge */
/* btrc-runtime-helper:begin __btrc_arc_adopt_edge_checked */
/* The edge adoption behind both forms: see __btrc_arc_retain_checked. */
static __BTRC_ARC_NOINLINE int __btrc_arc_adopt_edge_checked(
        void* object, void* owner, int recoverable) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    if (recoverable) {
        if (__btrc_arc_header_of(object)->state != __BTRC_ARC_LIVE
                || (owner && __btrc_arc_header_of(owner)->state != __BTRC_ARC_LIVE))
            return 1;
    }
    (void)owner;
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_arc_validate(object);
    if (owner) __btrc_arc_validate(owner);
    const __btrc_arc_type* error_type = header->type;
    int owner_bad = owner && __btrc_arc_header_of(owner)->state != __BTRC_ARC_LIVE;
    if (header->state != __BTRC_ARC_LIVE || owner_bad) {
        if (owner_bad) error_type = __btrc_arc_header_of(owner)->type;
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
    }
    if (!owner) {
        fprintf(stderr, "btrc: managed edge requires an owner\n");
        exit(1);
    }
    if (header->edge_rc < 0 || header->edge_rc == INT_MAX || header->edge_rc >= header->rc) {
        fprintf(stderr, "btrc: invalid owned-edge adoption\n");
        exit(1);
    }
    if (!header->type || header->type->visit)
        __btrc_arc_register_incoming(object, owner);
    header->edge_rc++;
    if (header->edge_rc == header->rc && (header->witness_root & 1u)) {
        header->witness_root &= (unsigned char)~1u;
        __btrc_arc_bump_epoch();
    }
    __btrc_arc_validate(object);
    return 0;
#else
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (header->type && !header->type->visit
#ifdef __BTRC_ARC_BIASED
            && __BTRC_AL(&header->bias_owner, memory_order_acquire) == __BTRC_BIAS_SHARED
#endif
            ) {
        int lock_owner = owner && owner != object
            && (!__btrc_arc_header_of(owner)->type
                || __btrc_arc_header_of(owner)->type->visit != NULL);
        if (lock_owner) __btrc_arc_obj_lock(owner);
        __btrc_arc_validate_unlocked(object);
        if (owner) {
            if (lock_owner) __btrc_arc_validate(owner);
            else __btrc_arc_validate_unlocked(owner);
        }
        const __btrc_arc_type* error_type = header->type;
        int obj_state = __BTRC_AL(&header->state, memory_order_acquire);
        int owner_bad = owner && __BTRC_AL(
            &__btrc_arc_header_of(owner)->state, memory_order_acquire) != __BTRC_ARC_LIVE;
        if (obj_state != __BTRC_ARC_LIVE || owner_bad) {
            if (owner_bad) error_type = __btrc_arc_header_of(owner)->type;
            if (lock_owner) __btrc_arc_obj_unlock(owner);
            __btrc_arc_mutator_leave(stripe);
            if (recoverable) return 1;
            __btrc_arc_raise_unlocked(
                error_type, "cannot retain destroying managed object");
        }
        if (!owner) {
            if (lock_owner) __btrc_arc_obj_unlock(owner);
            fprintf(stderr, "btrc: managed edge requires an owner\n");
            exit(1);
        }
        int prev_erc = __BTRC_AFA(&header->edge_rc, 1, memory_order_seq_cst);
        if (prev_erc < 0 || prev_erc == INT_MAX) {
            fprintf(stderr, "btrc: invalid owned-edge adoption\n");
            exit(1);
        }
        if ((__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)
                && prev_erc + 1 >= __BTRC_AL(&header->rc, memory_order_acquire)) {
            __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
            __btrc_arc_bump_epoch();
        }
        __btrc_arc_validate_unlocked(object);
        if (lock_owner) __btrc_arc_obj_unlock(owner);
        __btrc_arc_mutator_leave(stripe);
        return 0;
    }
    void* locks[3];
    int lock_count = 0;
    __btrc_arc_lock_objs(object, owner, NULL, locks, lock_count);
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx* exited_owner = NULL;
#endif
    __btrc_arc_validate(object);
    if (owner) __btrc_arc_validate(owner);
    const __btrc_arc_type* error_type = header->type;
    int obj_state = __BTRC_AL(&header->state, memory_order_acquire);
    int owner_bad = owner && __BTRC_AL(
        &__btrc_arc_header_of(owner)->state, memory_order_acquire) != __BTRC_ARC_LIVE;
    if (obj_state != __BTRC_ARC_LIVE || owner_bad) {
        if (owner_bad) error_type = __btrc_arc_header_of(owner)->type;
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_mutator_leave(stripe);
        if (recoverable) return 1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
    }
    if (!owner) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_mutator_leave(stripe);
        fprintf(stderr, "btrc: managed edge requires an owner\n");
        exit(1);
    }
    int cur_erc = __BTRC_AL(&header->edge_rc, memory_order_relaxed);
    int cur_rc = __BTRC_AL(&header->rc, memory_order_acquire);
#ifdef __BTRC_ARC_BIASED
    unsigned int bo = __BTRC_BIAS_SHARED;
    if (cur_erc >= cur_rc || (!header->type || header->type->visit != NULL ? (cur_erc + 1 >= cur_rc) : 0)) {
        bo = __btrc_arc_bias_unbias_locked(object);
        cur_rc = __BTRC_AL(&header->rc, memory_order_acquire);
    }
    int invalid_adopt = (cur_erc == INT_MAX || (bo == __BTRC_BIAS_SHARED && cur_erc >= cur_rc));
#else
    int invalid_adopt = (cur_erc == INT_MAX || cur_erc >= cur_rc);
#endif
    if (invalid_adopt) {
        fprintf(stderr, "btrc: invalid owned-edge adoption\n");
        exit(1);
    }
    __btrc_arc_register_incoming(object, owner);
    __BTRC_AFA(&header->edge_rc, 1, memory_order_seq_cst);
    if (cur_erc + 1 >= cur_rc
            && (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)) {
        __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
        __btrc_arc_bump_epoch();
    }
#ifdef __BTRC_ARC_BIASED
    if (bo != __BTRC_BIAS_SHARED && cur_erc + 1 >= cur_rc && !header->bias_queued) {
        exited_owner = __btrc_arc_bias_queue_merge_locked(
            object, bo >> 2, __btrc_arc_bias_drop_general);
    }
#endif
    __btrc_arc_validate(object);
    __btrc_arc_unlock_objs(locks, lock_count);
    __btrc_arc_mutator_leave(stripe);
#ifdef __BTRC_ARC_BIASED
    if (exited_owner) __btrc_arc_bias_drain_ctx(exited_owner);
#endif
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_adopt_edge_checked */
/* btrc-runtime-helper:begin __btrc_arc_adopt_edge */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_adopt_edge(
        void* object, void* owner) {
    return __btrc_arc_adopt_edge_checked(object, owner, 0);
}
/* btrc-runtime-helper:end __btrc_arc_adopt_edge */
/* btrc-runtime-helper:begin __btrc_arc_unlink_edge */
static __BTRC_ARC_NOINLINE int __btrc_arc_unlink_edge(
        void* object, void* owner) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)owner;
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_arc_validate(object);
    if (owner) __btrc_arc_validate(owner);
    int owner_state = owner ? __btrc_arc_header_of(owner)->state : __BTRC_ARC_LIVE;
    if (header->state != __BTRC_ARC_LIVE
            || (owner && owner_state != __BTRC_ARC_LIVE
                && owner_state != __BTRC_ARC_DESTROYING)) {
        const __btrc_arc_type* type = header->type;
        if (owner && owner_state != __BTRC_ARC_LIVE
                && owner_state != __BTRC_ARC_DESTROYING)
            type = __btrc_arc_header_of(owner)->type;
        __btrc_arc_raise_unlocked(
            type, "cannot retain destroying managed object");
    }
    if (!header->type || header->type->visit)
        __btrc_arc_unregister_incoming(object, owner);
    return 0;
#else
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (header->type && !header->type->visit) {
        int lock_owner = owner && owner != object
            && (!__btrc_arc_header_of(owner)->type
                || __btrc_arc_header_of(owner)->type->visit != NULL);
        if (lock_owner) __btrc_arc_obj_lock(owner);
        __btrc_arc_validate_unlocked(object);
        if (owner) {
            if (lock_owner) __btrc_arc_validate(owner);
            else __btrc_arc_validate_unlocked(owner);
        }
        int obj_state = __BTRC_AL(&header->state, memory_order_acquire);
        int owner_state = owner
            ? __BTRC_AL(&__btrc_arc_header_of(owner)->state, memory_order_acquire)
            : __BTRC_ARC_LIVE;
        if (obj_state != __BTRC_ARC_LIVE
                || (owner && owner_state != __BTRC_ARC_LIVE
                    && owner_state != __BTRC_ARC_DESTROYING)) {
            const __btrc_arc_type* type = header->type;
            if (owner && owner_state != __BTRC_ARC_LIVE
                    && owner_state != __BTRC_ARC_DESTROYING)
                type = __btrc_arc_header_of(owner)->type;
            if (lock_owner) __btrc_arc_obj_unlock(owner);
            __btrc_arc_mutator_leave(stripe);
            __btrc_arc_raise_unlocked(
                type, "cannot retain destroying managed object");
        }
        if (lock_owner) __btrc_arc_obj_unlock(owner);
        __btrc_arc_mutator_leave(stripe);
        return 0;
    }
    void* locks[3];
    int lock_count = 0;
    __btrc_arc_lock_objs(object, owner, NULL, locks, lock_count);
    __btrc_arc_validate(object);
    if (owner) __btrc_arc_validate(owner);
    int obj_state = __BTRC_AL(&header->state, memory_order_acquire);
    int owner_state = owner
        ? __BTRC_AL(&__btrc_arc_header_of(owner)->state, memory_order_acquire)
        : __BTRC_ARC_LIVE;
    if (obj_state != __BTRC_ARC_LIVE
            || (owner && owner_state != __BTRC_ARC_LIVE
                && owner_state != __BTRC_ARC_DESTROYING)) {
        const __btrc_arc_type* type = header->type;
        if (owner && owner_state != __BTRC_ARC_LIVE
                && owner_state != __BTRC_ARC_DESTROYING)
            type = __btrc_arc_header_of(owner)->type;
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_mutator_leave(stripe);
        __btrc_arc_raise_unlocked(
            type, "cannot retain destroying managed object");
    }
    __btrc_arc_unregister_incoming(object, owner);
    __btrc_arc_unlock_objs(locks, lock_count);
    __btrc_arc_mutator_leave(stripe);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_unlink_edge */
/* btrc-runtime-helper:begin __btrc_forget_suspect */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_COLD void __btrc_forget_suspect(void* obj) {
    if (!obj || __btrc_suspect_key_cap == 0) return;
    size_t mask = (size_t)__btrc_suspect_key_cap - 1;
    size_t hole = __btrc_ptr_hash(obj) & mask;
    while (__btrc_suspect_keys[hole]
            && __btrc_suspect_keys[hole] != obj)
        hole = (hole + 1) & mask;
    if (!__btrc_suspect_keys[hole]) return;
    int index = __btrc_suspect_slots[hole];
    __btrc_suspect_keys[hole] = NULL;
    size_t scan = (hole + 1) & mask;
    while (__btrc_suspect_keys[scan]) {
        void* displaced = __btrc_suspect_keys[scan];
        int displaced_index = __btrc_suspect_slots[scan];
        __btrc_suspect_keys[scan] = NULL;
        size_t target = __btrc_ptr_hash(displaced) & mask;
        while (__btrc_suspect_keys[target])
            target = (target + 1) & mask;
        __btrc_suspect_keys[target] = displaced;
        __btrc_suspect_slots[target] = displaced_index;
        scan = (scan + 1) & mask;
    }
    if (index < 0 || index >= __btrc_suspect_count
            || __btrc_suspects[index] != obj) {
        fprintf(stderr, "btrc: cycle suspect buffer out of sync\n");
        exit(1);
    }
    int last = --__btrc_suspect_count;
    __BTRC_AS(
        &__btrc_arc_header_of(obj)->in_suspects, 0, memory_order_release);
    __BTRC_AS(
        &__btrc_suspect_count_atomic, __btrc_suspect_count, memory_order_release);
    if (index == last) return;
    void* moved = __btrc_suspects[last];
    __btrc_suspects[index] = moved;
    __btrc_visit_table[index] = __btrc_visit_table[last];
    __btrc_destroy_table[index] = __btrc_destroy_table[last];
#ifndef BTRC_SINGLE_THREADED
    __btrc_suspect_owners[index] = __btrc_suspect_owners[last];
#endif
    size_t moved_slot = __btrc_ptr_hash(moved) & mask;
    while (__btrc_suspect_keys[moved_slot] != moved) {
        if (!__btrc_suspect_keys[moved_slot]) {
            fprintf(stderr, "btrc: cycle suspect hash lost a suspect\n");
            exit(1);
        }
        moved_slot = (moved_slot + 1) & mask;
    }
    __btrc_suspect_slots[moved_slot] = index;
}
#endif
/* btrc-runtime-helper:end __btrc_forget_suspect */
/* btrc-runtime-helper:begin __btrc_arc_release_impl */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
#ifdef BTRC_SINGLE_THREADED
#define __btrc_arc_lock_raw_trylock() (1)
#define __btrc_arc_obj_trylock(object) ((void)(object), 1)
#else
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_lock_raw_trylock(void) {
    if (__BTRC_AL(&__btrc_arc_lock_word, memory_order_relaxed))
        return 0;
    return !__BTRC_AX(
        &__btrc_arc_lock_word, 1, memory_order_acquire);
}

static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_obj_trylock(void* object) {
    _Atomic unsigned short* pl = &__btrc_arc_header_of(object)->pin_lock;
    if (__BTRC_AL(pl, memory_order_relaxed) & __BTRC_ARC_OBJ_LOCK_BIT)
        return 0;
    return !(__BTRC_AFO(pl, __BTRC_ARC_OBJ_LOCK_BIT, memory_order_acquire)
        & __BTRC_ARC_OBJ_LOCK_BIT);
}
#endif

/* The last reverse search found a root outside the managed graph.
 * Point each object on the path from the start of the search to it at the
 * next owner along the path, so later witness walks from any of them reach
 * the root without another search. Runs inside an exclusive snapshot, or
 * single-threaded, so no edge lock is needed. */
static __BTRC_ARC_BIAS_COLD void __btrc_reverse_repair_witnesses(void) {
    int live = __btrc_reverse_live;
    if (live < 0) return;
    for (int owner = live; __btrc_reverse_from[owner] >= 0;
            owner = __btrc_reverse_from[owner]) {
        __btrc_arc_header* owned = __btrc_arc_header_of(
            __btrc_reverse_queue[__btrc_reverse_from[owner]]);
        void* next = __btrc_reverse_queue[owner];
        if (__BTRC_AL(&owned->live_witness, memory_order_relaxed) != next)
            __btrc_arc_witness_repoint(owned, next);
    }
}
/* Liveness walks remember the first objects they pass, so a witness that
 * leads back onto the walk is replaced instead of ending it. */
#define __BTRC_ARC_WALK_SEEN 32
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_walk_seen(
        void* object, void* const* seen, int seen_count) {
    for (int i = 0; i < seen_count; i++)
        if (seen[i] == object) return 1;
    return 0;
}

/* The next hop of a liveness walk standing on `cur`. That is `cur`'s
 * witness unless the witness is missing, is `cur`, is already on the walk,
 * or witnesses `cur` back (a view and its node). Then the walk takes another
 * current owner, preferring one that does not witness `cur` back, and makes
 * it the witness, so the next walk through `cur` goes straight on. NULL when
 * no owner leads off the walk. The caller holds `cur`'s edge lock, which
 * keeps every current owner alive. */
static __BTRC_ARC_BIAS_COLD void* __btrc_arc_walk_next(
        void* cur, void* const* seen, int seen_count) {
    __btrc_arc_header* header = __btrc_arc_header_of(cur);
    void* witness = __BTRC_AL(&header->live_witness, memory_order_acquire);
    int usable = witness && witness != cur
        && !__btrc_arc_walk_seen(witness, seen, seen_count);
    if (usable && __BTRC_AL(&__btrc_arc_header_of(witness)->live_witness,
            memory_order_relaxed) != cur)
        return witness;
    void* fallback = usable ? witness : NULL;
    void* choice = NULL;
    for (__btrc_arc_incoming* edge = header->incoming;
            edge; edge = edge->next) {
        void* owner = edge->owner;
        if (!owner || owner == cur || owner == witness
                || __btrc_arc_walk_seen(owner, seen, seen_count))
            continue;
        if (__BTRC_AL(&__btrc_arc_header_of(owner)->live_witness,
                memory_order_relaxed) != cur) {
            choice = owner;
            break;
        }
        if (!fallback) fallback = owner;
    }
    if (!choice) choice = fallback;
    if (choice && choice != witness)
        __btrc_arc_witness_repoint(header, choice);
    return choice;
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_maybe_suspect_pinned(
        void* object, const __btrc_arc_type* type, size_t stripe) {
    /* A temporary root can hide a path during an earlier slice. If the
     * root disappears, coalescing its suspicion with a suspended seed
     * would otherwise discard the only request to scan that path again. */
    if (__btrc_arc_shared.candidate_changed) __btrc_arc_shared.candidate_changed(object);
#ifdef BTRC_SINGLE_THREADED
    (void)stripe;
    __btrc_arc_header* root_hdr = __btrc_arc_header_of(object);
    unsigned long long epoch = __btrc_arc_cur_epoch();
    if (root_hdr->live_epoch == epoch) {
        __btrc_reverse_count = 2;
        return;
    }
    if (root_hdr->state != __BTRC_ARC_LIVE || root_hdr->rc == 0
            || root_hdr->rc > root_hdr->edge_rc
            || __btrc_arc_incoming_teardown_pending(object))
        return;
    int proved_live = 0;
    int hops = 1;
    void* first_hop = NULL;
    void* path[64];
    int path_len = 0;
    void* seen[__BTRC_ARC_WALK_SEEN];
    int seen_count = 0;
    seen[seen_count++] = object;
    void* tortoise = object;
    int power = 1;
    int lam = 0;
    void* cur = object;
    while (hops < 2048) {
        __btrc_arc_header* cur_hdr = __btrc_arc_header_of(cur);
        void* next = __btrc_arc_walk_next(cur, seen, seen_count);
        if (!next || next == tortoise) break;
        if (seen_count < __BTRC_ARC_WALK_SEEN) seen[seen_count++] = next;
        if (hops == 1) {
            first_hop = next;
        } else {
            cur_hdr->witness_root |= (unsigned char)2u;
            if (path_len < 64) path[path_len++] = cur;
        }
        cur = next;
        hops++;
        __btrc_arc_header* next_hdr = __btrc_arc_header_of(next);
        if (next_hdr->rc > next_hdr->edge_rc && next_hdr->state == __BTRC_ARC_LIVE) {
            if (hops >= 3) next_hdr->witness_root |= (unsigned char)1u;
            proved_live = 1;
            break;
        }
        if (next_hdr->live_epoch == epoch) {
            next_hdr->witness_root |= (unsigned char)2u;
            proved_live = 1;
            break;
        }
        lam++;
        if (lam == power) {
            tortoise = next;
            power <<= 1;
            lam = 0;
        }
    }
    if (proved_live) {
        if (hops >= 3 && first_hop != NULL) {
            for (int pi = 0; pi < path_len; pi++)
                __btrc_arc_header_of(path[pi])->live_epoch = epoch;
            root_hdr->witness_root |= (unsigned char)2u;
            root_hdr->live_epoch = epoch;
        }
        __btrc_reverse_count = hops;
        return;
    }
    if (__btrc_tls.arc_topology_depth == 0) {
        if (!__btrc_arc_reverse_proves_live(object)) {
            __BTRC_AS(&__btrc_arc_shared.cycle_step, __btrc_arc_cycle_step, memory_order_release);
            __btrc_suspect_locked(object, type->visit, type->destroy);
            if (__btrc_tls.arc_draining == 1)
                __btrc_tls.arc_draining = 2;
        } else {
            __btrc_reverse_repair_witnesses();
        }
        return;
    }
    __BTRC_AS(&__btrc_arc_shared.cycle_step, __btrc_arc_cycle_step, memory_order_release);
    __btrc_suspect_locked(object, type->visit, type->destroy);
    __btrc_arc_topology_flush_pending = 1;
#else
    __btrc_arc_header* root_hdr = __btrc_arc_header_of(object);
    unsigned long long epoch = __btrc_arc_cur_epoch();
    if (__BTRC_AL(&root_hdr->live_epoch, memory_order_relaxed) == epoch) {
        if (__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_relaxed) <= 1u)
            __BTRC_AS(&__btrc_reverse_count, 2, memory_order_relaxed);
        __BTRC_AFS(&root_hdr->pin_lock, 1u, memory_order_release);
        return;
    }
    int proved_live = 0;
    int contended = 0;
    int hops = 1;
    void* first_hop = NULL;
    void* path[64];
    int path_len = 0;
    void* tortoise = object;
    int power = 1;
    int lam = 0;
    __btrc_arc_obj_lock(object);
    int root_state = __BTRC_AL(&root_hdr->state, memory_order_acquire);
    int root_rc = __BTRC_AL(&root_hdr->rc, memory_order_acquire);
    int root_erc = __BTRC_AL(&root_hdr->edge_rc, memory_order_acquire);
    if (root_state != __BTRC_ARC_LIVE || root_rc == 0 || root_rc > root_erc
            || __btrc_arc_incoming_teardown_pending(object)) {
        __btrc_arc_obj_unlock(object);
        __BTRC_AFS(&root_hdr->pin_lock, 1u, memory_order_release);
        return;
    }
    void* seen[__BTRC_ARC_WALK_SEEN];
    int seen_count = 0;
    seen[seen_count++] = object;
    void* cur = object;
    while (hops < 2048) {
        __btrc_arc_header* cur_hdr = __btrc_arc_header_of(cur);
        void* next = __btrc_arc_walk_next(cur, seen, seen_count);
        if (!next || next == tortoise) break;
        if (seen_count < __BTRC_ARC_WALK_SEEN) seen[seen_count++] = next;
        if (hops == 1) {
            first_hop = next;
        } else {
            if (!(__BTRC_AL(&cur_hdr->witness_root, memory_order_relaxed) & 2u)) {
                __BTRC_AFO(&cur_hdr->witness_root, (unsigned char)2u, memory_order_release);
            }
            if (path_len < 64
                    && __BTRC_AL(&cur_hdr->state, memory_order_acquire) == __BTRC_ARC_LIVE
                    && (__BTRC_AL(&cur_hdr->pin_lock, memory_order_relaxed) & __BTRC_ARC_PIN_MASK)
                        < (__BTRC_ARC_PIN_MASK - 1u)) {
                __BTRC_AFA(&cur_hdr->pin_lock, 1u, memory_order_relaxed);
                path[path_len++] = cur;
            }
        }
        int locked = __btrc_arc_obj_trylock(next);
        if (!locked) {
            for (int retry = 0; retry < 8 && !locked; retry++) {
                __btrc_arc_lock_relax();
                locked = __btrc_arc_obj_trylock(next);
            }
        }
        if (!locked) {
            contended = 1;
            break;
        }
        __btrc_arc_obj_unlock(cur);
        cur = next;
        hops++;
        __btrc_arc_header* next_hdr = __btrc_arc_header_of(next);
        if (__BTRC_AL(&next_hdr->rc, memory_order_seq_cst)
                > __BTRC_AL(&next_hdr->edge_rc, memory_order_seq_cst)
                && __BTRC_AL(&next_hdr->state, memory_order_acquire) == __BTRC_ARC_LIVE) {
            if (hops >= 3) {
                if (!(__BTRC_AL(&next_hdr->witness_root, memory_order_relaxed) & 1u)) {
                    __BTRC_AFO(&next_hdr->witness_root, (unsigned char)1u, memory_order_seq_cst);
                    if (__BTRC_AL(&next_hdr->state, memory_order_seq_cst) != __BTRC_ARC_LIVE
                            || __BTRC_AL(&next_hdr->rc, memory_order_seq_cst)
                                <= __BTRC_AL(&next_hdr->edge_rc, memory_order_seq_cst)) {
                        contended = 1;
                        break;
                    }
                }
            }
            proved_live = 1;
            break;
        }
        if (__BTRC_AL(&next_hdr->live_epoch, memory_order_relaxed) == epoch) {
            if (!(__BTRC_AL(&next_hdr->witness_root, memory_order_relaxed) & 2u)) {
                __BTRC_AFO(&next_hdr->witness_root, (unsigned char)2u, memory_order_release);
            }
            if (__BTRC_AL(&next_hdr->live_epoch, memory_order_acquire) == epoch
                    && __btrc_arc_cur_epoch() == epoch) {
                proved_live = 1;
                break;
            }
        }
        lam++;
        if (lam == power) {
            tortoise = next;
            power <<= 1;
            lam = 0;
        }
    }
    __btrc_arc_obj_unlock(cur);
    if (proved_live) {
        if (hops >= 3 && first_hop != NULL && __btrc_arc_cur_epoch() == epoch) {
            for (int pi = 0; pi < path_len; pi++) {
                void* hop = path[pi];
                __btrc_arc_header* hh = __btrc_arc_header_of(hop);
                __btrc_arc_obj_lock(hop);
                if (__btrc_arc_cur_epoch() == epoch
                        && __BTRC_AL(&hh->state, memory_order_acquire) == __BTRC_ARC_LIVE
                        && (__BTRC_AL(&hh->witness_root, memory_order_relaxed) & 2u)) {
                    __BTRC_AS(&hh->live_epoch, epoch, memory_order_release);
                }
                __btrc_arc_obj_unlock(hop);
            }
            __btrc_arc_obj_lock(object);
            if (!(__BTRC_AL(&root_hdr->witness_root, memory_order_relaxed) & 2u)) {
                __BTRC_AFO(&root_hdr->witness_root, (unsigned char)2u, memory_order_release);
            }
            if (__BTRC_AL(&root_hdr->live_witness, memory_order_acquire) == first_hop
                    && __btrc_arc_cur_epoch() == epoch) {
                __BTRC_AS(&root_hdr->live_epoch, epoch, memory_order_release);
            }
            __btrc_arc_obj_unlock(object);
        }
        for (int pi = 0; pi < path_len; pi++) {
            __BTRC_AFS(
                &__btrc_arc_header_of(path[pi])->pin_lock, 1u, memory_order_release);
        }
        if (__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_relaxed) <= 1u)
            __BTRC_AS(&__btrc_reverse_count, hops, memory_order_relaxed);
        __BTRC_AFS(&root_hdr->pin_lock, 1u, memory_order_release);
        return;
    }
    for (int pi = 0; pi < path_len; pi++) {
        __BTRC_AFS(
            &__btrc_arc_header_of(path[pi])->pin_lock, 1u, memory_order_release);
    }
    if (!contended && __btrc_tls.arc_topology_depth == 0) {
        __btrc_arc_mutator_leave(stripe);
        int froze = 0;
        if (__btrc_arc_lock_raw_trylock()) {
            if (!__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)
                    && !__BTRC_AL(&__btrc_arc_snapshotting, memory_order_acquire)
                    && !__BTRC_AL(&__btrc_arc_snapshot_pending, memory_order_acquire)) {
                __BTRC_AS(&__btrc_arc_snapshotting, 1, memory_order_seq_cst);
                if (!__btrc_arc_any_topology_active()) {
                    __btrc_arc_unlock_raw();
                    __btrc_arc_drain_all_mutators();
                    froze = 1;
                } else {
                    __BTRC_AS(&__btrc_arc_snapshotting, 0, memory_order_release);
                    __btrc_arc_unlock_raw();
                }
            } else {
                __btrc_arc_unlock_raw();
            }
        }
        if (froze) {
            int st = __BTRC_AL(&root_hdr->state, memory_order_acquire);
            int r = __BTRC_AL(&root_hdr->rc, memory_order_acquire);
            int e = __BTRC_AL(&root_hdr->edge_rc, memory_order_acquire);
            if (st == __BTRC_ARC_LIVE && r > 0 && r == e
                    && !__btrc_arc_incoming_teardown_pending(object)) {
                if (!__btrc_arc_reverse_proves_live(object)) {
                    __BTRC_AS(&__btrc_arc_shared.cycle_step, __btrc_arc_cycle_step, memory_order_release);
#ifdef __BTRC_ARC_BIASED
                    __btrc_suspect_locked_owned(
                        object, type->visit, type->destroy, __btrc_arc_suspect_owner_self());
#else
                    __btrc_suspect_locked(object, type->visit, type->destroy);
#endif
                    if (__btrc_tls.arc_draining == 1)
                        __btrc_tls.arc_draining = 2;
                } else {
                    __btrc_reverse_repair_witnesses();
                }
            }
            __BTRC_AFS(&root_hdr->pin_lock, 1u, memory_order_release);
            __btrc_arc_lock_raw();
            __BTRC_AS(&__btrc_arc_snapshotting, 0, memory_order_release);
            __btrc_arc_unlock_raw();
            __btrc_arc_mutator_enter(stripe);
            return;
        }
        __btrc_arc_mutator_enter(stripe);
    }
#ifdef __BTRC_ARC_BIASED
    void* suspect_owner = __btrc_arc_suspect_owner_self();
#endif
    __btrc_arc_obj_lock(object);
    int st = __BTRC_AL(&root_hdr->state, memory_order_acquire);
    int r = __BTRC_AL(&root_hdr->rc, memory_order_acquire);
    int e = __BTRC_AL(&root_hdr->edge_rc, memory_order_acquire);
    if (st == __BTRC_ARC_LIVE && r > 0 && r == e
            && !__btrc_arc_incoming_teardown_pending(object)) {
        __BTRC_AS(&__btrc_arc_shared.cycle_step, __btrc_arc_cycle_step, memory_order_release);
        __btrc_arc_suspect_lock();
#ifdef __BTRC_ARC_BIASED
        __btrc_suspect_locked_owned(object, type->visit, type->destroy, suspect_owner);
#else
        __btrc_suspect_locked(object, type->visit, type->destroy);
#endif
        __btrc_arc_suspect_unlock();
        if (__btrc_tls.arc_topology_depth > 0) {
            __BTRC_AS(
                &__btrc_arc_topology_flush_pending, 1, memory_order_release);
        }
    }
    __btrc_arc_obj_unlock(object);
    __BTRC_AFS(&root_hdr->pin_lock, 1u, memory_order_release);
#endif
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_release_leaf_obj(void* object, int edge) {
    if (!object) return;
    __btrc_arc_validate_unlocked(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef BTRC_SINGLE_THREADED
    if (header->state != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    if (edge) {
        if (header->edge_rc <= 0) {
            fprintf(stderr, "btrc: reference count underflow\n");
            exit(1);
        }
        header->edge_rc--;
    }
    if (header->rc <= 0) {
        fprintf(stderr, "btrc: reference count underflow\n");
        exit(1);
    }
    int new_rc = --header->rc;
    if (new_rc == 0) {
        if (header->witness_root) {
            header->witness_root = 0;
            __btrc_arc_bump_epoch();
        }
        if (header->edge_rc != 0 || header->incoming != NULL) {
            fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
            exit(1);
        }
        if (header->in_suspects) __btrc_forget_suspect(object);
        __btrc_arc_enqueue_locked(object);
    } else if ((header->witness_root & 1u) && new_rc <= header->edge_rc) {
        header->witness_root &= (unsigned char)~1u;
        __btrc_arc_bump_epoch();
    }
#else
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    if (edge) {
        int prev_erc = __BTRC_AFS(
            &header->edge_rc, 1, memory_order_acq_rel);
        if (prev_erc <= 0) {
            fprintf(stderr, "btrc: reference count underflow\n");
            exit(1);
        }
    }
    /* Pinned across the decrement: once it lands another thread may drop the
     * last reference, and the destroyer waits for pins to clear before it frees,
     * so the witness check after the decrement reads live memory. */
    __BTRC_AFA(&header->pin_lock, 1u, memory_order_acq_rel);
    int prev_rc = __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
    if (prev_rc <= 0) {
        fprintf(stderr, "btrc: reference count underflow\n");
        exit(1);
    }
    if (prev_rc == 1) {
        if (__BTRC_AL(&header->witness_root, memory_order_seq_cst)) {
            __BTRC_AS(&header->witness_root, 0, memory_order_relaxed);
            __btrc_arc_bump_epoch();
        }
        if (__BTRC_AL(&header->edge_rc, memory_order_acquire) != 0
                || header->incoming != NULL) {
            fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
            exit(1);
        }
        if (__BTRC_AL(&header->in_suspects, memory_order_acquire)) {
            __btrc_arc_suspect_lock();
            __btrc_forget_suspect(object);
            __btrc_arc_suspect_unlock();
        }
        __btrc_arc_enqueue_locked(object);
    } else if ((__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)
            && prev_rc - 1 <= __BTRC_AL(&header->edge_rc, memory_order_acquire)) {
        __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
        __btrc_arc_bump_epoch();
    }
    __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
#endif
}

#ifndef BTRC_SINGLE_THREADED
#ifdef __BTRC_ARC_BIASED
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_bias_drop_general(void* object);
#endif

static __BTRC_ARC_BIAS_COLD int __btrc_arc_release_locked_obj_ex(
        void* object, const __btrc_arc_type* fallback,
        int edge, const __btrc_arc_type** out_suspect_type
#ifdef __BTRC_ARC_BIASED
        , __btrc_arc_bias_ctx** out_exited
#endif
        ) {
    *out_suspect_type = NULL;
#ifdef __BTRC_ARC_BIASED
    if (out_exited) *out_exited = NULL;
#endif
    if (!object) return 0;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* type = __btrc_arc_type_of(object, fallback);
    if (!type || !type->destroy) { fprintf(stderr, "btrc: untyped managed release\n"); exit(1); }
    int cur_erc = 0;
    int new_rc = 0;
    int leaf_pinned = 0;
#ifdef __BTRC_ARC_BIASED
    {
        unsigned int tag = __btrc_tls.arc_bias_tag;
        unsigned int bo0 = __BTRC_AL(&header->bias_owner, memory_order_acquire);
        int keep_bias = (bo0 == __BTRC_BIAS_UNCLAIMED)
            || (bo0 == tag && (tag & 1u) != 0u
                && __BTRC_AL(&header->biased_rc, memory_order_relaxed) == 0u);
        if (keep_bias && !edge) {
            int cur_rc0 = __BTRC_AL(&header->rc, memory_order_acquire);
            int cur_erc0 = __BTRC_AL(&header->edge_rc, memory_order_relaxed);
            if (cur_rc0 > 1 && cur_rc0 - 1 >= cur_erc0
                    && (!type->visit || cur_rc0 - 1 > cur_erc0)
                    && (type->visit || !(__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u))
                    && __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
                    && __BTRC_ACASS(
                        &header->rc, &cur_rc0, cur_rc0 - 1,
                        memory_order_seq_cst, memory_order_relaxed)) {
                if (!type->visit) return 0;
                new_rc = cur_rc0 - 1;
                cur_erc = cur_erc0;
                goto check_suspect;
            }
        }
    }
    unsigned int bo = __btrc_arc_bias_unbias_locked(object);
#endif
    if (type->visit) __btrc_arc_validate(object);
    else __btrc_arc_validate_unlocked(object);
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    if (edge) {
        int prev_erc = __BTRC_AFS(
            &header->edge_rc, 1, memory_order_acq_rel);
        if (prev_erc <= 0) { fprintf(stderr, "btrc: reference count underflow\n"); exit(1); }
    }
    leaf_pinned = !type->visit;
    if (leaf_pinned)
        __BTRC_AFA(&header->pin_lock, 1u, memory_order_acq_rel);
    /* Once bias is shared, leaf edges can drop without the object lock.
     * Each drops edge_rc before rc, so sample edge_rc after taking our
     * reference off rc to observe all edges that went away before it. */
    int prev_rc = __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
    cur_erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
#ifdef __BTRC_ARC_BIASED
    if (bo != __BTRC_BIAS_SHARED) {
        new_rc = prev_rc - 1;
        if (new_rc <= cur_erc
                && (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)) {
            __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
            __btrc_arc_bump_epoch();
        }
        if ((new_rc <= 0 || (type->visit && new_rc <= cur_erc)) && !header->bias_queued) {
            __btrc_arc_bias_ctx* exited = __btrc_arc_bias_queue_merge_locked(
                object, bo >> 2, __btrc_arc_bias_drop_general);
            if (exited && out_exited) *out_exited = exited;
        }
        if (leaf_pinned)
            __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
        return 0;
    }
#endif
    if (prev_rc <= 0) { fprintf(stderr, "btrc: reference count underflow\n"); exit(1); }
    new_rc = prev_rc - 1;
    if (new_rc == 0) {
        if (__BTRC_AL(&header->witness_root, memory_order_seq_cst)) {
            __BTRC_AS(&header->witness_root, 0, memory_order_relaxed);
            __btrc_arc_bump_epoch();
        }
        if (cur_erc != 0 || header->incoming != NULL) {
            fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
            exit(1);
        }
        if (__BTRC_AL(&header->in_suspects, memory_order_acquire)) {
            __btrc_arc_suspect_lock();
            __btrc_forget_suspect(object);
            __btrc_arc_suspect_unlock();
        }
        __btrc_arc_enqueue_locked(object);
        if (leaf_pinned)
            __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
        return 0;
    }
#ifdef __BTRC_ARC_BIASED
check_suspect:
#endif
    if (type->visit) __btrc_arc_validate(object);
    if (new_rc == cur_erc) {
        if (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u) {
            __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
            __btrc_arc_bump_epoch();
        }
        if (type->visit) {
            void* w = __BTRC_AL(&header->live_witness, memory_order_relaxed);
            if (w && w != object) {
                __btrc_arc_header* wh = __btrc_arc_header_of(w);
                int w_rc = __BTRC_AL(&wh->rc, memory_order_seq_cst);
                int w_erc = __BTRC_AL(&wh->edge_rc, memory_order_seq_cst);
                if (w_rc > w_erc
                        && (w_erc == 0 || (wh->type && wh->type->visit != NULL))
                        && __BTRC_AL(&wh->state, memory_order_acquire) == __BTRC_ARC_LIVE) {
                    if (__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_relaxed) <= 1u)
                        __BTRC_AS(&__btrc_reverse_count, 2, memory_order_relaxed);
                    return 0;
                }
            }
            unsigned long long epoch = __btrc_arc_cur_epoch();
            if (__BTRC_AL(&header->live_epoch, memory_order_relaxed) == epoch) {
                if (__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_relaxed) <= 1u)
                    __BTRC_AS(&__btrc_reverse_count, 2, memory_order_relaxed);
                return 0;
            }
            if (w && w != object) {
                __btrc_arc_header* wh = __btrc_arc_header_of(w);
                if (__BTRC_AL(&wh->live_epoch, memory_order_acquire) == epoch
                        && __btrc_arc_cur_epoch() == epoch) {
                    if (__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_relaxed) <= 1u)
                        __BTRC_AS(&__btrc_reverse_count, 2, memory_order_relaxed);
                    return 0;
                }
            }
            if (!__btrc_arc_incoming_teardown_pending(object)) {
                __BTRC_AFA(&header->pin_lock, 1u, memory_order_acq_rel);
                *out_suspect_type = type;
            }
        }
    }
    if (leaf_pinned)
        __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
    return 0;
}

#ifdef __BTRC_ARC_BIASED
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_bias_drop_general(void* object) {
    __btrc_tls_record* tls = &__btrc_tls;
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_obj_lock(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    (void)__btrc_arc_bias_unbias_locked(object);
    header->bias_queued = 0u;
    const __btrc_arc_type* suspect_type = NULL;
    __btrc_arc_release_locked_obj_ex(object, NULL, 0, &suspect_type, NULL);
    __btrc_arc_obj_unlock(object);
    if (suspect_type)
        __btrc_arc_maybe_suspect_pinned(object, suspect_type, stripe);
    __btrc_arc_mutator_leave(stripe);
    if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
}
#endif
#endif

static __BTRC_ARC_NOINLINE int __btrc_arc_release_locked_obj(
        void* object, const __btrc_arc_type* fallback,
        int edge, const __btrc_arc_type** out_suspect_type) {
#ifdef BTRC_SINGLE_THREADED
    *out_suspect_type = NULL;
    if (!object) return 0;
    __btrc_arc_validate(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* type = __btrc_arc_type_of(object, fallback);
    if (!type || !type->destroy) { fprintf(stderr, "btrc: untyped managed release\n"); exit(1); }
    if (header->state != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    if (edge) {
        if (header->edge_rc <= 0) { fprintf(stderr, "btrc: reference count underflow\n"); exit(1); }
        header->edge_rc--;
    }
    if (header->rc <= 0) { fprintf(stderr, "btrc: reference count underflow\n"); exit(1); }
    int new_rc = --header->rc;
    int cur_erc = header->edge_rc;
    if (new_rc == 0) {
        if (header->witness_root) {
            header->witness_root = 0;
            __btrc_arc_bump_epoch();
        }
        if (cur_erc != 0 || header->incoming != NULL) {
            fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
            exit(1);
        }
        if (header->in_suspects) __btrc_forget_suspect(object);
        __btrc_arc_enqueue_locked(object);
        return 0;
    }
    __btrc_arc_validate(object);
    if (new_rc == cur_erc) {
        if (header->witness_root & 1u) {
            header->witness_root &= (unsigned char)~1u;
            __btrc_arc_bump_epoch();
        }
        if (type->visit) {
            void* w = header->live_witness;
            if (w && w != object) {
                __btrc_arc_header* wh = __btrc_arc_header_of(w);
                if (wh->rc > wh->edge_rc && wh->state == __BTRC_ARC_LIVE) {
                    __btrc_reverse_count = 2;
                    return 0;
                }
            }
            unsigned long long epoch = __btrc_arc_cur_epoch();
            if (header->live_epoch == epoch) {
                __btrc_reverse_count = 2;
                return 0;
            }
            if (w && w != object && __btrc_arc_header_of(w)->live_epoch == epoch) {
                __btrc_reverse_count = 2;
                return 0;
            }
            if (!__btrc_arc_incoming_teardown_pending(object))
                *out_suspect_type = type;
        }
    }
    return 0;
#elif defined(__BTRC_ARC_BIASED)
    return __btrc_arc_release_locked_obj_ex(object, fallback, edge, out_suspect_type, NULL);
#else
    return __btrc_arc_release_locked_obj_ex(object, fallback, edge, out_suspect_type);
#endif
}
#endif
/* btrc-runtime-helper:end __btrc_arc_release_impl */
/* btrc-runtime-helper:begin __btrc_arc_replace_edge_checked */
/* The edge replacement behind both forms. Publishing a replacement is a
 * retain, so the try form may refuse it: `recoverable` unlocks and returns -1
 * with the slot unchanged, and __btrc_arc_try_replace_edge raises. Clearing
 * the slot (a NULL replacement) is a release and is never recoverable. */
static __BTRC_ARC_NOINLINE int __btrc_arc_replace_edge_checked(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt, int recoverable) {
    if (!slot_storage || !access || !owner) {
        fprintf(stderr, "btrc: managed edge replacement requires a slot and owner\n");
        exit(1);
    }
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)fallback;
    void* object = access(slot_storage, NULL, NULL, 0);
    if (recoverable && replacement) {
        if (__btrc_arc_header_of(owner)->state != __BTRC_ARC_LIVE
                || __btrc_arc_header_of(replacement)->state != __BTRC_ARC_LIVE)
            return -1;
    }
    if (object == replacement) {
        if (replacement && adopt) {
            __btrc_arc_header* h = __btrc_arc_header_of(replacement);
            if (--h->rc == 0) {
                __btrc_arc_enqueue_locked(replacement);
                __btrc_arc_drain_deferred(0);
            }
        }
        return 0;
    }
    (void)access(slot_storage, object, replacement, 1);
    if (replacement && !adopt) {
        __btrc_arc_header_of(replacement)->rc++;
    }
    if (object) {
        __btrc_arc_header* h = __btrc_arc_header_of(object);
        if (--h->rc == 0) {
            __btrc_arc_enqueue_locked(object);
            __btrc_arc_drain_deferred(0);
        }
    }
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    void* object = access(slot_storage, NULL, NULL, 0);
    __btrc_arc_header* owner_header = __btrc_arc_header_of(owner);
    __btrc_arc_validate(owner);
    const __btrc_arc_type* error_type = owner_header->type;
    int owner_state = owner_header->state;
    int invalid_publication = replacement && owner_state != __BTRC_ARC_LIVE;
    if (replacement) {
        __btrc_arc_validate(replacement);
        if (__btrc_arc_header_of(replacement)->state != __BTRC_ARC_LIVE) {
            invalid_publication = 1;
            error_type = __btrc_arc_header_of(replacement)->type;
        }
    }
    if (invalid_publication) {
        if (recoverable) return -1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    if (!replacement && owner_state != __BTRC_ARC_LIVE
            && owner_state != __BTRC_ARC_DESTROYING) {
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    const __btrc_arc_type* suspect_type = NULL;
    void* suspect_obj = NULL;
    if (object == replacement) {
        if (replacement && adopt) {
            if (!__btrc_arc_header_of(replacement)->type
                    || __btrc_arc_header_of(replacement)->type->visit != NULL) {
                __btrc_arc_release_locked_obj(replacement, fallback, 0, &suspect_type);
                if (suspect_type) suspect_obj = replacement;
            } else {
                __btrc_arc_release_leaf_obj(replacement, 0);
            }
        }
        if (suspect_obj)
            __btrc_arc_maybe_suspect_pinned(suspect_obj, suspect_type, 0);
        if (__btrc_tls.arc_deferred_head) __btrc_arc_drain_deferred(0);
        return 0;
    }
    if (access(slot_storage, object, replacement, 1) != object) {
        fprintf(stderr, "btrc: managed edge changed during transaction\n");
        exit(1);
    }
    if (object) {
        __btrc_arc_validate(object);
        __btrc_arc_unregister_incoming(object, owner);
    }
    if (replacement) {
        __btrc_arc_header* next = __btrc_arc_header_of(replacement);
        int replacement_cyclic = !next->type || next->type->visit != NULL;
        if (adopt) {
            if (next->edge_rc < 0 || next->edge_rc == INT_MAX || next->edge_rc >= next->rc) {
                fprintf(stderr, "btrc: invalid owned-edge adoption\n");
                exit(1);
            }
            if (replacement_cyclic) __btrc_arc_register_incoming(replacement, owner);
            next->edge_rc++;
            if (next->edge_rc == next->rc && (next->witness_root & 1u)) {
                next->witness_root &= (unsigned char)~1u;
                __btrc_arc_bump_epoch();
            }
        } else {
            if (next->rc == INT_MAX || next->edge_rc == INT_MAX) {
                fprintf(stderr, "btrc: reference count overflow\n");
                exit(1);
            }
            next->rc++;
            next->edge_rc++;
            if (replacement_cyclic) __btrc_arc_register_incoming(replacement, owner);
        }
        __btrc_arc_validate(replacement);
    }
    if (object) {
        if (!__btrc_arc_header_of(object)->type
                || __btrc_arc_header_of(object)->type->visit != NULL) {
            __btrc_arc_release_locked_obj(object, fallback, 1, &suspect_type);
            if (suspect_type) suspect_obj = object;
        } else {
            __btrc_arc_release_leaf_obj(object, 1);
        }
    }
    if (suspect_obj)
        __btrc_arc_maybe_suspect_pinned(suspect_obj, suspect_type, 0);
    if (__btrc_tls.arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
#else
    __btrc_tls_record* tls = &__btrc_tls;
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    size_t slot_s = __btrc_arc_slot_stripe((const void*)slot_storage);
    __btrc_arc_slot_lock(slot_s);
    void* object = access(slot_storage, NULL, NULL, 0);
    void* locks[3];
    int lock_count = 0;
    int owner_locked = !__btrc_arc_header_of(owner)->type
        || __btrc_arc_header_of(owner)->type->visit != NULL;
    int object_locked = object
        && (!__btrc_arc_header_of(object)->type
            || __btrc_arc_header_of(object)->type->visit != NULL
#ifdef __BTRC_ARC_BIASED
            || __BTRC_AL(&__btrc_arc_header_of(object)->bias_owner, memory_order_acquire) != __BTRC_BIAS_SHARED
#endif
        );
    int replacement_locked = replacement
        && (!__btrc_arc_header_of(replacement)->type
            || __btrc_arc_header_of(replacement)->type->visit != NULL
#ifdef __BTRC_ARC_BIASED
            || (adopt
                && __BTRC_AL(&__btrc_arc_header_of(replacement)->bias_owner, memory_order_acquire) != __BTRC_BIAS_SHARED)
#endif
        );
    __btrc_arc_lock_objs(
        owner_locked ? owner : NULL,
        object_locked ? object : NULL,
        replacement_locked ? replacement : NULL,
        locks, lock_count);
    if (owner_locked) __btrc_arc_validate(owner);
    else __btrc_arc_validate_unlocked(owner);
    __btrc_arc_header* owner_header = __btrc_arc_header_of(owner);
    const __btrc_arc_type* error_type = owner_header->type;
    int owner_state = __BTRC_AL(&owner_header->state, memory_order_acquire);
    int invalid_publication = replacement && owner_state != __BTRC_ARC_LIVE;
    if (replacement) {
        if (replacement_locked) __btrc_arc_validate(replacement);
        else __btrc_arc_validate_unlocked(replacement);
        if (__BTRC_AL(
                &__btrc_arc_header_of(replacement)->state, memory_order_acquire)
                != __BTRC_ARC_LIVE) {
            invalid_publication = 1;
            error_type = __btrc_arc_header_of(replacement)->type;
        }
    }
    if (invalid_publication) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        if (recoverable) return -1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    if (!replacement && owner_state != __BTRC_ARC_LIVE
            && owner_state != __BTRC_ARC_DESTROYING) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    const __btrc_arc_type* suspect_type = NULL;
    void* suspect_obj = NULL;
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx* exited_repl = NULL;
    __btrc_arc_bias_ctx* exited_obj = NULL;
    int need_drain = 0;
#endif
    if (object == replacement) {
        if (replacement && adopt) {
            if (replacement_locked) {
#ifdef __BTRC_ARC_BIASED
                need_drain = (__btrc_arc_header_of(replacement)->bias_queued != 0u && (tls->arc_bias_tag & 1u) != 0u);
                __btrc_arc_release_locked_obj_ex(replacement, fallback, 0, &suspect_type, &exited_obj);
#else
                __btrc_arc_release_locked_obj(replacement, fallback, 0, &suspect_type);
#endif
                if (suspect_type) suspect_obj = replacement;
            } else {
                __btrc_arc_release_leaf_obj(replacement, 0);
            }
        }
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_slot_unlock(slot_s);
        if (suspect_obj)
            __btrc_arc_maybe_suspect_pinned(suspect_obj, suspect_type, stripe);
        __btrc_arc_mutator_leave(stripe);
#ifdef __BTRC_ARC_BIASED
        if (exited_obj) __btrc_arc_bias_drain_ctx(exited_obj);
        if (need_drain) __btrc_arc_bias_poll_drain(tls);
#endif
        if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
        return 0;
    }
    if (access(slot_storage, object, replacement, 1) != object) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        fprintf(stderr, "btrc: managed edge changed during transaction\n");
        exit(1);
    }
    if (object) {
        if (object_locked) __btrc_arc_validate(object);
        else __btrc_arc_validate_unlocked(object);
        __btrc_arc_unregister_incoming(object, owner);
    }
    if (replacement) {
        __btrc_arc_header* next = __btrc_arc_header_of(replacement);
        if (adopt) {
            if (replacement_locked) {
                int cur_erc = __BTRC_AL(&next->edge_rc, memory_order_relaxed);
                int cur_rc = __BTRC_AL(&next->rc, memory_order_acquire);
#ifdef __BTRC_ARC_BIASED
                unsigned int rbo = __BTRC_BIAS_SHARED;
                if (cur_erc >= cur_rc || (!next->type || next->type->visit != NULL ? (cur_erc + 1 >= cur_rc) : 0)) {
                    rbo = __btrc_arc_bias_unbias_locked(replacement);
                    cur_rc = __BTRC_AL(&next->rc, memory_order_acquire);
                }
                int invalid_adopt = (cur_erc == INT_MAX || (rbo == __BTRC_BIAS_SHARED && cur_erc >= cur_rc));
#else
                int invalid_adopt = (cur_erc == INT_MAX || cur_erc >= cur_rc);
#endif
                if (invalid_adopt) {
                    fprintf(stderr, "btrc: invalid owned-edge adoption\n");
                    exit(1);
                }
                __btrc_arc_register_incoming(replacement, owner);
                __BTRC_AFA(&next->edge_rc, 1, memory_order_seq_cst);
                if (cur_erc + 1 >= cur_rc
                        && (__BTRC_AL(&next->witness_root, memory_order_seq_cst) & 1u)) {
                    __BTRC_AFN(&next->witness_root, (unsigned char)~1u, memory_order_relaxed);
                    __btrc_arc_bump_epoch();
                }
#ifdef __BTRC_ARC_BIASED
                if (rbo != __BTRC_BIAS_SHARED && cur_erc + 1 >= cur_rc && !next->bias_queued) {
                    exited_repl = __btrc_arc_bias_queue_merge_locked(
                        replacement, rbo >> 2, __btrc_arc_bias_drop_general);
                }
#endif
            } else {
                int prev_erc = __BTRC_AFA(
                    &next->edge_rc, 1, memory_order_seq_cst);
                if (prev_erc < 0 || prev_erc == INT_MAX) {
                    fprintf(stderr, "btrc: invalid owned-edge adoption\n");
                    exit(1);
                }
                if ((__BTRC_AL(&next->witness_root, memory_order_seq_cst) & 1u)
                        && prev_erc + 1 >= __BTRC_AL(&next->rc, memory_order_acquire)) {
                    __BTRC_AFN(&next->witness_root, (unsigned char)~1u, memory_order_relaxed);
                    __btrc_arc_bump_epoch();
                }
            }
        } else {
            int prev_rc = __BTRC_AFA(&next->rc, 1, memory_order_relaxed);
            if (prev_rc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
            int prev_erc = __BTRC_AFA(&next->edge_rc, 1, memory_order_release);
            if (prev_erc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
            __btrc_arc_register_incoming(replacement, owner);
        }
        if (replacement_locked) __btrc_arc_validate(replacement);
        else __btrc_arc_validate_unlocked(replacement);
    }
    if (object) {
        if (object_locked) {
#ifdef __BTRC_ARC_BIASED
            need_drain = (__btrc_arc_header_of(object)->bias_queued != 0u && (tls->arc_bias_tag & 1u) != 0u);
            __btrc_arc_release_locked_obj_ex(object, fallback, 1, &suspect_type, &exited_obj);
#else
            __btrc_arc_release_locked_obj(object, fallback, 1, &suspect_type);
#endif
            if (suspect_type) suspect_obj = object;
        } else {
            __btrc_arc_release_leaf_obj(object, 1);
        }
    }
    __btrc_arc_unlock_objs(locks, lock_count);
    __btrc_arc_slot_unlock(slot_s);
    if (suspect_obj)
        __btrc_arc_maybe_suspect_pinned(suspect_obj, suspect_type, stripe);
    __btrc_arc_mutator_leave(stripe);
#ifdef __BTRC_ARC_BIASED
    if (exited_repl) __btrc_arc_bias_drain_ctx(exited_repl);
    if (exited_obj && exited_obj != exited_repl) __btrc_arc_bias_drain_ctx(exited_obj);
    if (need_drain) __btrc_arc_bias_poll_drain(tls);
#endif
    if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_replace_edge_checked */
/* btrc-runtime-helper:begin __btrc_arc_replace_edge */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_replace_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt) {
    return __btrc_arc_replace_edge_checked(
        slot_storage, access, replacement, owner, fallback, adopt, 0);
}
/* btrc-runtime-helper:end __btrc_arc_replace_edge */
/* btrc-runtime-helper:begin __btrc_arc_try_retain */
/* The try forms raise where the plain forms are fatal. Lowering calls one only
 * in the body of a destructor hook or a generated destroy function, and always
 * places a guard after it. Each returns non-zero when it raised. */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_try_retain(void* object) {
    if (!__btrc_arc_retain_checked(object, 1)) return 0;
    __btrc_error_raise("cannot retain destroying managed object");
    return 1;
}
/* btrc-runtime-helper:end __btrc_arc_try_retain */
/* btrc-runtime-helper:begin __btrc_arc_try_retain_edge */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_try_retain_edge(
        void* object, void* owner) {
    if (!__btrc_arc_retain_edge_checked(object, owner, 1)) return 0;
    __btrc_error_raise("cannot retain destroying managed object");
    return 1;
}
/* btrc-runtime-helper:end __btrc_arc_try_retain_edge */
/* btrc-runtime-helper:begin __btrc_arc_try_adopt_edge */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_try_adopt_edge(
        void* object, void* owner) {
    if (!__btrc_arc_adopt_edge_checked(object, owner, 1)) return 0;
    __btrc_error_raise("cannot retain destroying managed object");
    return 1;
}
/* btrc-runtime-helper:end __btrc_arc_try_adopt_edge */
/* btrc-runtime-helper:begin __btrc_arc_try_replace_edge */
/* For a replacement that is not NULL. With NULL the call is a release and
 * lowering uses __btrc_arc_replace_edge. */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_try_replace_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt) {
    int status = __btrc_arc_replace_edge_checked(
        slot_storage, access, replacement, owner, fallback, adopt,
        replacement != NULL);
    if (status == 0) return 0;
    __btrc_error_raise("cannot retain destroying managed object");
    return status;
}
/* btrc-runtime-helper:end __btrc_arc_try_replace_edge */
/* btrc-runtime-helper:begin __btrc_arc_release */
#ifndef BTRC_SINGLE_THREADED
static __BTRC_ARC_BIAS_COLD int __btrc_arc_release_slow(
        void* object, const __btrc_arc_type* type) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    __btrc_tls_record* tls = &__btrc_tls;
#ifdef __BTRC_ARC_BIASED
    unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_relaxed);
#endif
    if (!runtime_type->visit
            || !__BTRC_AL(&__btrc_arc_snapshotting, memory_order_acquire)) {
#ifdef __BTRC_ARC_BIASED
        unsigned int tag = tls->arc_bias_tag;
        if (bo == __BTRC_BIAS_SHARED
                || bo == __BTRC_BIAS_UNCLAIMED
                || (bo == tag && (tag & 1u) != 0u
                    && __BTRC_AL(&header->biased_rc, memory_order_relaxed) == 0u))
#endif
        {
            int cur = __BTRC_AL(&header->rc, memory_order_relaxed);
            int erc = __BTRC_AL(&header->edge_rc, memory_order_relaxed);
            int pinned = cur > erc + 1
                    && __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE;
            if (pinned)
                __BTRC_AFA(&header->pin_lock, 1u, memory_order_acq_rel);
            if (pinned
                    && __BTRC_ACASS(
                        &header->rc, &cur, cur - 1,
                        memory_order_seq_cst, memory_order_relaxed)) {
                int erc2 = __BTRC_AL(&header->edge_rc, memory_order_seq_cst);
                if (cur - 1 > erc2) {
                    __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
                    return 0;
                }
                if (!runtime_type->visit) {
                    if (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u) {
                        __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
                        __btrc_arc_bump_epoch();
                    }
                    __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
                    return 0;
                }
                size_t stripe_r = __btrc_arc_stripe_for(tls);
                __btrc_arc_mutator_enter(stripe_r);
                __btrc_arc_obj_lock(object);
                int do_suspect = 0;
                if (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u) {
                    __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
                    __btrc_arc_bump_epoch();
                }
                if (__BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
                        && __BTRC_AL(&header->rc, memory_order_acquire)
                            == __BTRC_AL(&header->edge_rc, memory_order_acquire)
                        && !__btrc_arc_incoming_teardown_pending(object)) {
                    __BTRC_AFA(&header->pin_lock, 1u, memory_order_acq_rel);
                    do_suspect = 1;
                }
                __btrc_arc_obj_unlock(object);
                __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
                if (do_suspect)
                    __btrc_arc_maybe_suspect_pinned(object, runtime_type, stripe_r);
                __btrc_arc_mutator_leave(stripe_r);
                if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
                return 0;
            }
            if (pinned)
                __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
        }
    }
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    if (!runtime_type->visit
#ifdef __BTRC_ARC_BIASED
            && bo == __BTRC_BIAS_SHARED
#endif
    ) {
        __btrc_arc_release_leaf_obj(object, 0);
        __btrc_arc_mutator_leave(stripe);
        if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
        return 0;
    }
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx* exited_owner = NULL;
    __btrc_arc_obj_lock(object);
    int need_drain = (header->bias_queued != 0u && (tls->arc_bias_tag & 1u) != 0u);
    const __btrc_arc_type* suspect_type = NULL;
    __btrc_arc_release_locked_obj_ex(object, type, 0, &suspect_type, &exited_owner);
#else
    __btrc_arc_obj_lock(object);
    const __btrc_arc_type* suspect_type = NULL;
    __btrc_arc_release_locked_obj(object, type, 0, &suspect_type);
#endif
    __btrc_arc_obj_unlock(object);
    if (suspect_type)
        __btrc_arc_maybe_suspect_pinned(object, suspect_type, stripe);
    __btrc_arc_mutator_leave(stripe);
#ifdef __BTRC_ARC_BIASED
    if (exited_owner) __btrc_arc_bias_drain_ctx(exited_owner);
    if (need_drain) __btrc_arc_bias_poll_drain(tls);
#endif
    if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
}
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_release(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    (void)type;
    if (--header->rc == 0) {
        __btrc_arc_enqueue_locked(object);
        __btrc_arc_drain_deferred(0);
    }
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    if (header->rc > header->edge_rc + 1 && header->state == __BTRC_ARC_LIVE) {
        header->rc--;
        return 0;
    }
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    if (!runtime_type->visit) {
        __btrc_arc_release_leaf_obj(object, 0);
        if (__btrc_tls.arc_deferred_head) __btrc_arc_drain_deferred(0);
        return 0;
    }
    const __btrc_arc_type* suspect_type = NULL;
    __btrc_arc_release_locked_obj(object, type, 0, &suspect_type);
    if (suspect_type)
        __btrc_arc_maybe_suspect_pinned(object, suspect_type, 0);
    if (__btrc_tls.arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
#else
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_tls_record* tls = &__btrc_tls;
    unsigned int tag = tls->arc_bias_tag;
    unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_relaxed);
    if (__BTRC_ARC_LIKELY(bo == tag && (tag & 1u) != 0u)) {
        unsigned short b = __BTRC_AL(&header->biased_rc, memory_order_relaxed);
        if (__BTRC_ARC_LIKELY(b > 0u)) {
            __BTRC_AS(&header->biased_rc, (unsigned short)(b - 1u), memory_order_relaxed);
            if (__BTRC_ARC_UNLIKELY(((++tls->arc_bias_tick) & 4095u) == 0u))
                __btrc_arc_bias_poll_drain(tls);
            return 0;
        }
    }
#endif
    return __btrc_arc_release_slow(object, type);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release */
/* btrc-runtime-helper:begin __btrc_arc_release_edge */
static __BTRC_ARC_NOINLINE int __btrc_arc_release_edge(
        void* object, const __btrc_arc_type* type, void* replacement) {
    (void)replacement;
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)type;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (--header->rc == 0) {
        __btrc_arc_enqueue_locked(object);
        __btrc_arc_drain_deferred(0);
    }
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    if (!runtime_type->visit) {
        __btrc_arc_release_leaf_obj(object, 1);
        if (__btrc_tls.arc_deferred_head) __btrc_arc_drain_deferred(0);
        return 0;
    }
    const __btrc_arc_type* suspect_type = NULL;
    __btrc_arc_release_locked_obj(object, type, 1, &suspect_type);
    if (suspect_type)
        __btrc_arc_maybe_suspect_pinned(object, suspect_type, 0);
    if (__btrc_tls.arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
#else
    __btrc_tls_record* tls = &__btrc_tls;
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    if (!runtime_type->visit
#ifdef __BTRC_ARC_BIASED
            && __BTRC_AL(&__btrc_arc_header_of(object)->bias_owner, memory_order_acquire) == __BTRC_BIAS_SHARED
#endif
            ) {
        __btrc_arc_release_leaf_obj(object, 1);
        __btrc_arc_mutator_leave(stripe);
        if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
        return 0;
    }
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx* exited_owner = NULL;
    int need_drain = 0;
#endif
    __btrc_arc_obj_lock(object);
    const __btrc_arc_type* suspect_type = NULL;
#ifdef __BTRC_ARC_BIASED
    need_drain = (__btrc_arc_header_of(object)->bias_queued != 0u && (tls->arc_bias_tag & 1u) != 0u);
    __btrc_arc_release_locked_obj_ex(object, type, 1, &suspect_type, &exited_owner);
#else
    __btrc_arc_release_locked_obj(object, type, 1, &suspect_type);
#endif
    __btrc_arc_obj_unlock(object);
    if (suspect_type)
        __btrc_arc_maybe_suspect_pinned(object, suspect_type, stripe);
    __btrc_arc_mutator_leave(stripe);
#ifdef __BTRC_ARC_BIASED
    if (exited_owner) __btrc_arc_bias_drain_ctx(exited_owner);
    if (need_drain) __btrc_arc_bias_poll_drain(tls);
#endif
    if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release_edge */
/* btrc-runtime-helper:begin __btrc_arc_release_acyclic */
#ifndef BTRC_SINGLE_THREADED
static __BTRC_ARC_BIAS_COLD void __btrc_arc_finish_acyclic_terminal(
        void* object, int cur_erc) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (__BTRC_AL(&header->witness_root, memory_order_seq_cst)) {
        __BTRC_AS(&header->witness_root, 0, memory_order_relaxed);
        __btrc_arc_bump_epoch();
    }
    if (cur_erc != 0 || header->incoming != NULL) {
        fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
        exit(1);
    }
    if (__BTRC_AL(&header->in_suspects, memory_order_acquire)) {
        __btrc_arc_suspect_lock();
        __btrc_forget_suspect(object);
        __btrc_arc_suspect_unlock();
    }
    __btrc_arc_enqueue_locked(object);
}
#ifdef __BTRC_ARC_BIASED
static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_drop_acyclic(void* object) {
    __btrc_tls_record* tls = &__btrc_tls;
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_obj_lock(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    (void)__btrc_arc_bias_unbias_locked(object);
    header->bias_queued = 0u;
    __btrc_arc_validate(object);
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    int prev_rc = __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
    int cur_erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
    if (prev_rc <= 0) {
        fprintf(stderr, "btrc: reference count underflow\n");
        exit(1);
    }
    if (prev_rc == 1) {
        __btrc_arc_finish_acyclic_terminal(object, cur_erc);
    } else if (prev_rc - 1 <= cur_erc
            && (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)) {
        __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
        __btrc_arc_bump_epoch();
    }
    __btrc_arc_obj_unlock(object);
    __btrc_arc_mutator_leave(stripe);
    if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
}
#endif
static __BTRC_ARC_BIAS_COLD int __btrc_arc_release_acyclic_slow(
        void* object, const __btrc_arc_type* type) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    __btrc_tls_record* tls = &__btrc_tls;
#ifdef __BTRC_ARC_BIASED
    unsigned int tag = tls->arc_bias_tag;
    unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_relaxed);
    if (!runtime_type->visit
            && (bo == __BTRC_BIAS_SHARED
                || bo == __BTRC_BIAS_UNCLAIMED
                || (bo == tag && (tag & 1u) != 0u
                    && __BTRC_AL(&header->biased_rc, memory_order_relaxed) == 0u)))
#else
    if (!runtime_type->visit)
#endif
    {
        int cur = __BTRC_AL(&header->rc, memory_order_relaxed);
        if (cur > 1
                && __BTRC_AL(&header->edge_rc, memory_order_relaxed) == 0
                && !(__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)
                && __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
                && __BTRC_ACASS(
                    &header->rc, &cur, cur - 1,
                    memory_order_seq_cst, memory_order_relaxed)) {
            return 0;
        }
    }
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    if (!runtime_type->visit
#ifdef __BTRC_ARC_BIASED
            && bo == __BTRC_BIAS_SHARED
#endif
    ) {
        __btrc_arc_validate_unlocked(object);
        if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
            fprintf(stderr, "btrc: release of non-live managed object\n");
            exit(1);
        }
        __BTRC_AFA(&header->pin_lock, 1u, memory_order_acq_rel);
        int prev_rc = __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
        if (prev_rc <= 0) {
            fprintf(stderr, "btrc: reference count underflow\n");
            exit(1);
        }
        if (prev_rc == 1) {
            __btrc_arc_finish_acyclic_terminal(
                object, __BTRC_AL(&header->edge_rc, memory_order_acquire));
        } else if ((__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)
                && prev_rc - 1 <= __BTRC_AL(&header->edge_rc, memory_order_acquire)) {
            __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
            __btrc_arc_bump_epoch();
        }
        __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
        __btrc_arc_mutator_leave(stripe);
        if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
        return 0;
    }
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx* exited_owner = NULL;
#endif
    __btrc_arc_obj_lock(object);
#ifdef __BTRC_ARC_BIASED
    int need_drain = (header->bias_queued != 0u && (tls->arc_bias_tag & 1u) != 0u);
    if (!runtime_type->visit) {
        unsigned int bo0 = __BTRC_AL(&header->bias_owner, memory_order_acquire);
        int keep_bias = (bo0 == __BTRC_BIAS_UNCLAIMED)
            || (bo0 == tag && (tag & 1u) != 0u
                && __BTRC_AL(&header->biased_rc, memory_order_relaxed) == 0u);
        if (keep_bias) {
            int cur_rc0 = __BTRC_AL(&header->rc, memory_order_acquire);
            int cur_erc0 = __BTRC_AL(&header->edge_rc, memory_order_relaxed);
            if (cur_rc0 > 1 && cur_rc0 - 1 >= cur_erc0
                    && !(__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)
                    && __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
                    && __BTRC_ACASS(
                        &header->rc, &cur_rc0, cur_rc0 - 1,
                        memory_order_seq_cst, memory_order_relaxed)) {
                __btrc_arc_obj_unlock(object);
                __btrc_arc_mutator_leave(stripe);
                if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
                return 0;
            }
        }
    }
    bo = __btrc_arc_bias_unbias_locked(object);
#endif
    if (runtime_type->visit) __btrc_arc_validate(object);
    else __btrc_arc_validate_unlocked(object);
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    int leaf_pinned = !runtime_type->visit;
    if (leaf_pinned)
        __BTRC_AFA(&header->pin_lock, 1u, memory_order_acq_rel);
    int prev_rc = __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
    int cur_erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
#ifdef __BTRC_ARC_BIASED
    if (bo != __BTRC_BIAS_SHARED) {
        int new_rc = prev_rc - 1;
        if (new_rc <= cur_erc
                && (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)) {
            __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
            __btrc_arc_bump_epoch();
        }
        if (new_rc <= 0 && !header->bias_queued) {
            exited_owner = __btrc_arc_bias_queue_merge_locked(
                object, bo >> 2, __btrc_arc_bias_drop_acyclic);
        }
    } else
#endif
    {
        if (prev_rc <= 0) {
            fprintf(stderr, "btrc: reference count underflow\n");
            exit(1);
        }
        if (prev_rc == 1) {
            __btrc_arc_finish_acyclic_terminal(object, cur_erc);
        } else {
            if (prev_rc - 1 == cur_erc
                    && (__BTRC_AL(&header->witness_root, memory_order_seq_cst) & 1u)) {
                __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
                __btrc_arc_bump_epoch();
            }
            if (runtime_type->visit) __btrc_arc_validate(object);
        }
    }
    if (leaf_pinned)
        __BTRC_AFS(&header->pin_lock, 1u, memory_order_release);
    __btrc_arc_obj_unlock(object);
    __btrc_arc_mutator_leave(stripe);
#ifdef __BTRC_ARC_BIASED
    if (exited_owner) __btrc_arc_bias_drain_ctx(exited_owner);
    if (need_drain) __btrc_arc_bias_poll_drain(tls);
#endif
    if (tls->arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
}
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_release_acyclic(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    (void)type;
    (void)__btrc_arc_type_of;
    if (--header->rc == 0) {
        __btrc_arc_enqueue_locked(object);
        __btrc_arc_drain_deferred(0);
    }
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    if (header->rc > 1 && header->edge_rc == 0 && header->state == __BTRC_ARC_LIVE) {
        header->rc--;
        return 0;
    }
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    __btrc_arc_validate(object);
    if (header->state != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    if (header->rc <= 0) {
        fprintf(stderr, "btrc: reference count underflow\n");
        exit(1);
    }
    int new_rc = --header->rc;
    if (new_rc == 0) {
        if (header->witness_root) {
            header->witness_root = 0;
            __btrc_arc_bump_epoch();
        }
        if (header->edge_rc != 0 || header->incoming != NULL) {
            fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
            exit(1);
        }
        if (header->in_suspects) __btrc_forget_suspect(object);
        __btrc_arc_enqueue_locked(object);
    } else if ((header->witness_root & 1u) && new_rc <= header->edge_rc) {
        header->witness_root &= (unsigned char)~1u;
        __btrc_arc_bump_epoch();
    }
    if (__btrc_tls.arc_deferred_head) __btrc_arc_drain_deferred(0);
    return 0;
#else
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_tls_record* tls = &__btrc_tls;
    unsigned int tag = tls->arc_bias_tag;
    unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_relaxed);
    if (__BTRC_ARC_LIKELY(bo == tag && (tag & 1u) != 0u)) {
        unsigned short b = __BTRC_AL(&header->biased_rc, memory_order_relaxed);
        if (__BTRC_ARC_LIKELY(b > 0u)) {
            __BTRC_AS(&header->biased_rc, (unsigned short)(b - 1u), memory_order_relaxed);
            if (__BTRC_ARC_UNLIKELY(((++tls->arc_bias_tick) & 4095u) == 0u))
                __btrc_arc_bias_poll_drain(tls);
            return 0;
        }
    }
#endif
    return __btrc_arc_release_acyclic_slow(object, type);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release_acyclic */
/* btrc-runtime-helper:begin __btrc_arc_invalidate */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_invalidate(void* object) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return 0;
#else
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_obj_lock(object);
    __btrc_arc_validate(object);
    __btrc_arc_obj_unlock(object);
    __btrc_arc_mutator_leave(stripe);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_invalidate */
/* btrc-runtime-helper:begin __btrc_arc_destroy_slot */
static __BTRC_ARC_NOINLINE int __btrc_arc_destroy_slot(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* fallback) {
    if (!slot_storage || !access) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)fallback;
    (void)__btrc_arc_type_of;
    void* object = access(slot_storage, NULL, NULL, 0);
    if (!object) return 0;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (header->state != __BTRC_ARC_LIVE || header->rc != 1) {
        __btrc_error_raise("cannot delete shared managed object");
        return 0;
    }
    header->rc = 0;
    (void)access(slot_storage, object, NULL, 1);
    __btrc_arc_enqueue_locked(object);
    __btrc_arc_drain_deferred(0);
    return 0;
#else
    __btrc_tls_record* tls = &__btrc_tls;
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_poll_drain(tls);
#endif
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    size_t slot_s = __btrc_arc_slot_stripe((const void*)slot_storage);
    __btrc_arc_slot_lock(slot_s);
    void* object = access(slot_storage, NULL, NULL, 0);
    if (!object) {
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        return 0;
    }
    __btrc_arc_obj_lock(object);
#ifdef __BTRC_ARC_BIASED
    unsigned int bo = __btrc_arc_bias_unbias_locked(object);
#endif
    __btrc_arc_validate(object);
    const __btrc_arc_type* type = __btrc_arc_type_of(object, fallback);
    if (!type || !type->destroy) { fprintf(stderr, "btrc: untyped managed destroy\n"); exit(1); }
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (
#ifdef __BTRC_ARC_BIASED
            bo != __BTRC_BIAS_SHARED || header->bias_queued != 0u ||
#endif
            __BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE
            || __BTRC_AL(&header->rc, memory_order_acquire) != 1
            || __BTRC_AL(&header->edge_rc, memory_order_acquire) != 0
            || header->incoming != NULL) {
        __btrc_arc_obj_unlock(object);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        __btrc_error_raise("cannot delete shared managed object");
        return 0;
    }
#ifdef BTRC_SINGLE_THREADED
    header->rc = 0;
#else
    int expected_rc = 1;
    if (!__BTRC_ACASS(
            &header->rc, &expected_rc, 0,
            memory_order_seq_cst, memory_order_acquire)) {
        __btrc_arc_obj_unlock(object);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        __btrc_error_raise("cannot delete shared managed object");
        return 0;
    }
#endif
    if (access(slot_storage, object, NULL, 1) != object) {
        __BTRC_AS(&header->rc, 1, memory_order_release);
        __btrc_arc_obj_unlock(object);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        fprintf(stderr, "btrc: managed delete slot changed during transaction\n");
        exit(1);
    }
    if (__BTRC_AL(&header->witness_root, memory_order_seq_cst)) {
        __BTRC_AS(&header->witness_root, 0, memory_order_relaxed);
        __btrc_arc_bump_epoch();
    }
    __BTRC_AS(&header->live_witness, NULL, memory_order_relaxed);
    if (__BTRC_AL(&header->in_suspects, memory_order_acquire)) {
        __btrc_arc_suspect_lock();
        __btrc_forget_suspect(object);
        __btrc_arc_suspect_unlock();
    }
    __btrc_arc_enqueue_locked(object);
    __btrc_arc_obj_unlock(object);
    __btrc_arc_slot_unlock(slot_s);
    __btrc_arc_mutator_leave(stripe);
    __btrc_arc_drain_deferred(0);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_destroy_slot */
/* btrc-runtime-helper:begin __btrc_arc_destroy_edge */
static __BTRC_ARC_NOINLINE int __btrc_arc_destroy_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access, void* owner,
        const __btrc_arc_type* fallback) {
    if (!slot_storage || !access || !owner) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)fallback;
    (void)__btrc_arc_type_of;
    void* object = access(slot_storage, NULL, NULL, 0);
    if (!object) return 0;
    int owner_state = __btrc_arc_header_of(owner)->state;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if ((owner_state != __BTRC_ARC_LIVE && owner_state != __BTRC_ARC_DESTROYING)
            || header->state != __BTRC_ARC_LIVE || header->rc != 1) {
        __btrc_error_raise("cannot delete shared managed object");
        return 0;
    }
    (void)access(slot_storage, object, NULL, 1);
    header->rc = 0;
    __btrc_arc_enqueue_locked(object);
    __btrc_arc_drain_deferred(0);
    return 0;
#else
    __btrc_tls_record* tls = &__btrc_tls;
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_poll_drain(tls);
#endif
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    size_t slot_s = __btrc_arc_slot_stripe((const void*)slot_storage);
    __btrc_arc_slot_lock(slot_s);
    void* object = access(slot_storage, NULL, NULL, 0);
    if (!object) {
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        return 0;
    }
    void* locks[3];
    int lock_count = 0;
    __btrc_arc_lock_objs(owner, object, NULL, locks, lock_count);
#ifdef __BTRC_ARC_BIASED
    unsigned int bo = __btrc_arc_bias_unbias_locked(object);
#endif
    __btrc_arc_validate(owner);
    __btrc_arc_validate(object);
    const __btrc_arc_type* type = __btrc_arc_type_of(object, fallback);
    if (!type || !type->destroy) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        fprintf(stderr, "btrc: untyped managed destroy\n");
        exit(1);
    }
    __btrc_arc_header* owner_header = __btrc_arc_header_of(owner);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int owner_state = __BTRC_AL(&owner_header->state, memory_order_acquire);
    int owner_valid = owner_state == __BTRC_ARC_LIVE
        || owner_state == __BTRC_ARC_DESTROYING;
    int incoming_unique = (header->type && header->type->visit)
        ? (header->incoming && header->incoming->owner == owner
            && header->incoming->next == NULL)
        : (header->incoming == NULL);
    int unique =
#ifdef __BTRC_ARC_BIASED
        bo == __BTRC_BIAS_SHARED && header->bias_queued == 0u &&
#endif
        __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
        && __BTRC_AL(&header->rc, memory_order_acquire) == 1
        && __BTRC_AL(&header->edge_rc, memory_order_acquire) == 1
        && incoming_unique;
    if (!owner_valid || !unique) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        __btrc_error_raise("cannot delete shared managed object");
        return 0;
    }
    if (access(slot_storage, object, NULL, 1) != object) {
        __btrc_arc_unlock_objs(locks, lock_count);
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        fprintf(stderr, "btrc: managed delete slot changed during transaction\n");
        exit(1);
    }
    __btrc_arc_unregister_incoming(object, owner);
    if (__BTRC_AL(&header->witness_root, memory_order_seq_cst)) {
        __BTRC_AS(&header->witness_root, 0, memory_order_relaxed);
        __btrc_arc_bump_epoch();
    }
    __BTRC_AS(&header->edge_rc, 0, memory_order_release);
    __BTRC_AS(&header->rc, 0, memory_order_release);
    __BTRC_AS(&header->live_witness, NULL, memory_order_relaxed);
    if (__BTRC_AL(&header->in_suspects, memory_order_acquire)) {
        __btrc_arc_suspect_lock();
        __btrc_forget_suspect(object);
        __btrc_arc_suspect_unlock();
    }
    __btrc_arc_enqueue_locked(object);
    __btrc_arc_unlock_objs(locks, lock_count);
    __btrc_arc_slot_unlock(slot_s);
    __btrc_arc_mutator_leave(stripe);
    __btrc_arc_drain_deferred(0);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_destroy_edge */
/* btrc-runtime-helper:begin __btrc_cycle_collector_state */

/* ARC cycle collector: typed graph snapshot, O(vertices + edges). */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
typedef struct {
    void* object;
    __btrc_visit_fn visit;
    __btrc_destroy_fn destroy;
    int internal;
    int first_edge;
    unsigned char live;
    unsigned char state;
    unsigned char root;
} __btrc_cycle_vertex;
typedef struct {
    volatile void* slot_storage;
    __btrc_arc_slot_access_fn access;
    int source;
    int target;
    int next;
} __btrc_cycle_edge;
typedef struct {
    __btrc_cycle_vertex* vertices;
    __btrc_cycle_edge* edges;
    int* queue;
    int vertex_count;
    int vertex_cap;
    int edge_count;
    int edge_cap;
    int queue_cap;
    int queue_count;
    int source;
    int scan;
    int seed_count;
    int slot_start;
    uintptr_t* object_keys;
    int* object_values;
    unsigned int* object_marks;
    int object_cap;
    unsigned int object_epoch;
    volatile void** slot_keys;
    int* slot_values;
    unsigned int* slot_marks;
    int slot_cap;
    unsigned int slot_epoch;
#ifndef BTRC_SINGLE_THREADED
    void* owner;
#endif
} __btrc_cycle_context;
static __BTRC_ARC_BIAS_UNUSED __btrc_cycle_context __btrc_cycle_scratch;
static __BTRC_ARC_BIAS_UNUSED int __btrc_collecting = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_cycle_dirty = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_frame_depth = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_frame_collect_due = 0;
#endif

/* btrc-runtime-helper:end __btrc_cycle_collector_state */
/* btrc-runtime-helper:begin __btrc_arc_graph_primitives */

#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_fail(const char* message) {
    fprintf(stderr, "btrc: %s\n", message);
    exit(1);
}
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_next_capacity(
        int capacity, const char* message) {
    if (capacity < 0 || capacity > INT_MAX / 2)
        __btrc_cycle_fail(message);
    return capacity ? capacity * 2 : 256;
}
static __BTRC_ARC_BIAS_UNUSED size_t __btrc_cycle_capacity_bytes(
        int capacity, size_t element_size, const char* message) {
    if (capacity < 0 || (element_size != 0
            && (size_t)capacity > SIZE_MAX / element_size))
        __btrc_cycle_fail(message);
    return (size_t)capacity * element_size;
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_next_epoch(
        unsigned int* epoch, unsigned int* marks, int cap) {
    (*epoch)++;
    if (*epoch == 0) {
        if (marks) {
            size_t bytes = __btrc_cycle_capacity_bytes(
                cap, sizeof(unsigned int), "cycle epoch size overflow");
            memset(marks, 0, bytes);
        }
        *epoch = 1;
    }
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_reserve_vertices(
        __btrc_cycle_context* context, int needed) {
    if (needed < 0 || context->vertex_cap < 0)
        __btrc_cycle_fail("cycle vertex overflow");
    if (needed <= context->vertex_cap) return;
    int cap = context->vertex_cap;
    while (cap < needed)
        cap = __btrc_cycle_next_capacity(cap, "cycle vertex overflow");
    size_t bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(__btrc_cycle_vertex), "cycle vertex size overflow");
    context->vertices = (__btrc_cycle_vertex*)__btrc_safe_realloc(
        context->vertices, bytes);
    context->vertex_cap = cap;
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_reserve_edges(
        __btrc_cycle_context* context, int needed) {
    if (needed < 0 || context->edge_cap < 0)
        __btrc_cycle_fail("cycle edge overflow");
    if (needed <= context->edge_cap) return;
    int cap = context->edge_cap;
    while (cap < needed)
        cap = __btrc_cycle_next_capacity(cap, "cycle edge overflow");
    size_t bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(__btrc_cycle_edge), "cycle edge size overflow");
    context->edges = (__btrc_cycle_edge*)__btrc_safe_realloc(
        context->edges, bytes);
    context->edge_cap = cap;
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_reserve_queue(
        __btrc_cycle_context* context, int needed) {
    if (needed < 0 || context->queue_cap < 0)
        __btrc_cycle_fail("cycle queue overflow");
    if (needed <= context->queue_cap) return;
    int cap = context->queue_cap;
    while (cap < needed)
        cap = __btrc_cycle_next_capacity(cap, "cycle queue overflow");
    size_t bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(int), "cycle queue size overflow");
    context->queue = (int*)__btrc_safe_realloc(
        context->queue, bytes);
    context->queue_cap = cap;
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_push_queue(
        __btrc_cycle_context* context, int value) {
    if (context->queue_count < 0 || context->queue_count == INT_MAX)
        __btrc_cycle_fail("cycle queue overflow");
    __btrc_cycle_reserve_queue(context, context->queue_count + 1);
    context->queue[context->queue_count++] = value;
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_grow_objects(__btrc_cycle_context* context) {
    int cap = __btrc_cycle_next_capacity(
        context->object_cap, "cycle object hash overflow");
    size_t key_bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(uintptr_t), "cycle object hash size overflow");
    size_t value_bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(int), "cycle object hash size overflow");
    size_t mark_bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(unsigned int), "cycle object hash size overflow");
    uintptr_t* keys = (uintptr_t*)__btrc_safe_calloc(1, key_bytes);
    int* values = (int*)__btrc_safe_realloc(NULL, value_bytes);
    unsigned int* marks = (unsigned int*)__btrc_safe_calloc(1, mark_bytes);
    for (int i = 0; i < context->vertex_count; i++) {
        void* object = context->vertices[i].object;
        size_t slot = __btrc_ptr_hash(object) & ((size_t)cap - 1);
        while (marks[slot] == context->object_epoch)
            slot = (slot + 1) & ((size_t)cap - 1);
        marks[slot] = context->object_epoch;
        keys[slot] = (uintptr_t)object;
        values[slot] = i;
    }
    free(context->object_keys);
    free(context->object_values);
    free(context->object_marks);
    context->object_keys = keys;
    context->object_values = values;
    context->object_marks = marks;
    context->object_cap = cap;
}
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_find_object(
        __btrc_cycle_context* context, void* object) {
    if (context->object_cap == 0) return -1;
    size_t slot = __btrc_ptr_hash(object)
        & ((size_t)context->object_cap - 1);
    while (context->object_marks[slot] == context->object_epoch) {
        if (context->object_keys[slot] == (uintptr_t)object)
            return context->object_values[slot];
        slot = (slot + 1) & ((size_t)context->object_cap - 1);
    }
    return -1;
}
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_add_object(__btrc_cycle_context* context,
        void* object, const __btrc_arc_type* fallback) {
    if (!object) __btrc_cycle_fail("null managed cycle edge");
    __btrc_arc_validate(object);
    const __btrc_arc_type* type = __btrc_arc_type_of(object, fallback);
    if (!type || !type->destroy)
        __btrc_cycle_fail("untyped managed cycle edge");
    int found = __btrc_cycle_find_object(context, object);
    if (found >= 0) {
        __btrc_cycle_vertex* vertex = &context->vertices[found];
        if (vertex->visit != type->visit || vertex->destroy != type->destroy)
            __btrc_cycle_fail("conflicting runtime types for cycle object");
        return found;
    }
    if (context->vertex_count < 0 || context->vertex_count == INT_MAX)
        __btrc_cycle_fail("cycle vertex overflow");
    if (context->object_cap == 0
            || context->vertex_count >= context->object_cap / 2)
        __btrc_cycle_grow_objects(context);
    __btrc_cycle_reserve_vertices(context, context->vertex_count + 1);
    int index = context->vertex_count++;
    context->vertices[index] = (__btrc_cycle_vertex){
        object, type->visit, type->destroy, 0, -1, 0, 0, 0};
    size_t slot = __btrc_ptr_hash(object)
        & ((size_t)context->object_cap - 1);
    while (context->object_marks[slot] == context->object_epoch)
        slot = (slot + 1) & ((size_t)context->object_cap - 1);
    context->object_marks[slot] = context->object_epoch;
    context->object_keys[slot] = (uintptr_t)object;
    context->object_values[slot] = index;
    return index;
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_grow_slots(__btrc_cycle_context* context) {
    int cap = __btrc_cycle_next_capacity(
        context->slot_cap, "cycle slot hash overflow");
    size_t key_bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(volatile void*), "cycle slot hash size overflow");
    size_t value_bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(int), "cycle slot hash size overflow");
    size_t mark_bytes = __btrc_cycle_capacity_bytes(
        cap, sizeof(unsigned int), "cycle slot hash size overflow");
    volatile void** keys = (volatile void**)__btrc_safe_calloc(
        1, key_bytes);
    int* values = (int*)__btrc_safe_realloc(NULL, value_bytes);
    unsigned int* marks = (unsigned int*)__btrc_safe_calloc(1, mark_bytes);
    for (int i = context->slot_start; i < context->edge_count; i++) {
        volatile void* storage = context->edges[i].slot_storage;
        size_t slot = __btrc_ptr_hash((const void*)storage)
            & ((size_t)cap - 1);
        while (marks[slot] == context->slot_epoch)
            slot = (slot + 1) & ((size_t)cap - 1);
        marks[slot] = context->slot_epoch;
        keys[slot] = storage;
        values[slot] = i;
    }
    free(context->slot_keys);
    free(context->slot_values);
    free(context->slot_marks);
    context->slot_keys = keys;
    context->slot_values = values;
    context->slot_marks = marks;
    context->slot_cap = cap;
}
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_find_slot(
        __btrc_cycle_context* context, volatile void* storage) {
    if (context->slot_cap == 0) return -1;
    size_t slot = __btrc_ptr_hash((const void*)storage)
        & ((size_t)context->slot_cap - 1);
    while (context->slot_marks[slot] == context->slot_epoch) {
        if (context->slot_keys[slot] == storage)
            return context->slot_values[slot];
        slot = (slot + 1) & ((size_t)context->slot_cap - 1);
    }
    return -1;
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_reset_context(__btrc_cycle_context* context) {
    context->vertex_count = 0;
    context->edge_count = 0;
    context->source = -1;
    context->queue_count = 0;
    context->scan = 0;
    context->seed_count = 0;
    context->slot_start = 0;
    __btrc_cycle_next_epoch(&context->object_epoch,
        context->object_marks, context->object_cap);
    __btrc_cycle_next_epoch(&context->slot_epoch,
        context->slot_marks, context->slot_cap);
}
#endif

/* btrc-runtime-helper:end __btrc_arc_graph_primitives */
/* btrc-runtime-helper:begin __btrc_arc_abandon_graph */
/* A failed construction runs while the constructor's exception propagates.
 * If releasing the partial object fails, the report names that exception
 * too, so its message is not lost. */
static __BTRC_ARC_BIAS_UNUSED void __btrc_abandon_fail(const char* message) {
    if (__btrc_tls.error_pending && __btrc_tls.error_msg[0] != '\0')
        fprintf(stderr, "btrc: %s while releasing an object whose constructor threw: %s\n",
            message, __btrc_tls.error_msg);
    else
        fprintf(stderr, "btrc: %s\n", message);
    exit(1);
}
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_abandon_many(
        void** roots, int root_count, int free_roots) {
    if (!roots || root_count <= 0) return;
    for (int i = 0; i < root_count; i++) {
        void* obj = roots[i];
        if (!obj) continue;
        __btrc_arc_header* h = __btrc_arc_header_of(obj);
        h->suppress_hook = 1;
        if (--h->rc == 0) __btrc_arc_enqueue_locked(obj);
    }
    if (free_roots) free(roots);
    __btrc_arc_drain_deferred(0);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_abandon_now(void* object) {
    if (!object) return;
    __btrc_arc_header* h = __btrc_arc_header_of(object);
    h->suppress_hook = 1;
    if (--h->rc == 0) {
        __btrc_arc_enqueue_locked(object);
        __btrc_arc_drain_deferred(0);
    }
}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_abandon_snapshot_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* type, void* opaque) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    if (!slot_storage || !access) return;
    void* object = access(slot_storage, NULL, NULL, 0);
    if (!object) return;
    if (__btrc_cycle_find_slot(context, slot_storage) >= 0) return;
    if (context->slot_cap == 0
            || context->edge_count >= context->slot_cap / 2)
        __btrc_cycle_grow_slots(context);
    int target = __btrc_cycle_add_object(context, object, type);
    if (context->vertices[target].internal == INT_MAX)
        __btrc_abandon_fail("partial-construction edge overflow");
    context->vertices[target].internal++;
    if (context->edge_count < 0 || context->edge_count == INT_MAX)
        __btrc_cycle_fail("cycle edge overflow");
    __btrc_cycle_reserve_edges(context, context->edge_count + 1);
    int edge = context->edge_count++;
    context->edges[edge] = (__btrc_cycle_edge){
        slot_storage, access, context->source, target,
        context->vertices[context->source].first_edge};
    context->vertices[context->source].first_edge = edge;
    size_t slot = __btrc_ptr_hash((const void*)slot_storage)
        & ((size_t)context->slot_cap - 1);
    while (context->slot_marks[slot] == context->slot_epoch)
        slot = (slot + 1) & ((size_t)context->slot_cap - 1);
    context->slot_marks[slot] = context->slot_epoch;
    context->slot_keys[slot] = slot_storage;
    context->slot_values[slot] = edge;
    if (context->vertices[target].state == 0) {
        context->vertices[target].state = 3;
        __btrc_cycle_push_queue(context, target);
    }
}

static __BTRC_ARC_BIAS_UNUSED void __btrc_abandon_snapshot(
        __btrc_cycle_context* context,
        void** roots, int root_count) {
    if (!roots || root_count <= 0)
        __btrc_cycle_fail("invalid construction roots");
    __btrc_cycle_reserve_queue(context, root_count);
    for (int i = 0; i < root_count; i++) {
        void* root = roots[i];
        int root_index = __btrc_cycle_add_object(
            context, root, __btrc_arc_header_of(root)->type);
        __btrc_cycle_vertex* vertex = &context->vertices[root_index];
        if (vertex->root)
            __btrc_cycle_fail("duplicate construction root");
        vertex->root = 1;
        if (vertex->state == 0) {
            vertex->state = 3;
            __btrc_cycle_push_queue(context, root_index);
        }
    }
    int head = 0;
    while (head < context->queue_count) {
        int current = context->queue[head++];
        __btrc_cycle_vertex* vertex = &context->vertices[current];
        vertex->state = 1;
        if (!vertex->visit) continue;
        context->source = current;
        vertex->visit(
            vertex->object, __btrc_abandon_snapshot_edge, context);
    }
}

static __BTRC_ARC_BIAS_UNUSED void __btrc_abandon_mark_live(
        __btrc_cycle_context* context) {
    __btrc_cycle_reserve_queue(context, context->vertex_count);
    int head = 0;
    int tail = 0;
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        __btrc_arc_header* header =
            __btrc_arc_header_of(vertex->object);
#ifdef __BTRC_ARC_BIASED
        int ext_biased = __btrc_arc_bias_snapshot_shared(vertex->object);
#else
        int ext_biased = 0;
#endif
        int incoming = 0;
        for (__btrc_arc_incoming* edge = header->incoming;
                edge; edge = edge->next) {
            if (incoming == INT_MAX)
                __btrc_abandon_fail("partial-construction incoming overflow");
            incoming++;
        }
        int root_hold = vertex->root ? 1 : 0;
        if (root_hold && vertex->internal == INT_MAX)
            __btrc_abandon_fail("partial-construction root count overflow");
        int owned = vertex->internal + root_hold;
        int hdr_state = __BTRC_AL(&header->state, memory_order_acquire);
        int hdr_rc = __BTRC_AL(&header->rc, memory_order_acquire);
        int hdr_erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
        int incoming_ok = (header->type && header->type->visit)
            ? (incoming == hdr_erc)
            : (incoming == 0);
        if (hdr_state != __BTRC_ARC_LIVE
                || !incoming_ok
                || (!ext_biased && hdr_rc < owned)
                || hdr_erc < vertex->internal)
            __btrc_abandon_fail("invalid partial construction graph");
        /* References from outside the snapshot keep a vertex alive. On a
         * root that means the constructor published `self` before it
         * failed, for example to an action a live view now holds. */
        if (ext_biased || hdr_rc > owned) {
            vertex->live = 1;
            context->queue[tail++] = i;
        }
    }
    while (head < tail) {
        int source = context->queue[head++];
        for (int edge = context->vertices[source].first_edge;
                edge >= 0; edge = context->edges[edge].next) {
            int target = context->edges[edge].target;
            if (context->vertices[target].live) continue;
            context->vertices[target].live = 1;
            context->queue[tail++] = target;
        }
    }
}

/* Mirror __btrc_cycle_preserve_dependents for failed construction graphs.
 * Dead roots have suppress_hook = 1 and detach all of their own fields,
 * including edges into live or peeled objects. Dead non-root objects that
 * cannot reach any dead root or dead cycle stay attached to their own fields
 * (live = 2) so their __del__() hooks observe live non-null resources before
 * normal ARC teardown releases those dependents. */
static __BTRC_ARC_BIAS_UNUSED void __btrc_abandon_preserve_dependents(
        __btrc_cycle_context* context) {
    for (int i = 0; i < context->vertex_count; i++) {
        context->vertices[i].internal = 0;
        context->vertices[i].first_edge = -1;
    }
    for (int i = 0; i < context->edge_count; i++) {
        __btrc_cycle_edge* edge = &context->edges[i];
        __btrc_cycle_vertex* source = &context->vertices[edge->source];
        __btrc_cycle_vertex* target = &context->vertices[edge->target];
        if (source->live || target->live) continue;
        source->internal++;
        edge->next = target->first_edge;
        target->first_edge = i;
    }
    int tail = 0;
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        if (!vertex->live && !vertex->root && !vertex->internal)
            context->queue[tail++] = i;
    }
    for (int head = 0; head < tail; head++) {
        __btrc_cycle_vertex* vertex =
            &context->vertices[context->queue[head]];
        vertex->live = 2;
        for (int i = vertex->first_edge; i >= 0; i = context->edges[i].next) {
            int source = context->edges[i].source;
            if (--context->vertices[source].internal == 0
                    && !context->vertices[source].root)
                context->queue[tail++] = source;
        }
    }
}

static __BTRC_ARC_BIAS_UNUSED void __btrc_abandon_reclaim(
        __btrc_cycle_context* context
#ifdef __BTRC_ARC_BIASED
        , __btrc_arc_bias_ctx** exited_buf, int* exited_count, int exited_cap
#endif
        ) {
    int invalidated = 0;
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        if (vertex->live == 1) continue;
        __btrc_arc_header* header =
            __btrc_arc_header_of(vertex->object);
        if (__BTRC_AL(&header->live_witness, memory_order_acquire) != NULL) {
            __BTRC_AS(&header->live_witness, NULL, memory_order_release);
            invalidated = 1;
        }
        if (__BTRC_AL(&header->witness_root, memory_order_acquire) != 0) {
            __BTRC_AS(&header->witness_root, 0, memory_order_release);
            invalidated = 1;
        }
    }
    if (invalidated) __btrc_arc_bump_epoch();
    for (int i = 0; i < context->edge_count; i++) {
        __btrc_cycle_edge* edge = &context->edges[i];
        __btrc_cycle_vertex* src_vertex = &context->vertices[edge->source];
        __btrc_cycle_vertex* tgt_vertex = &context->vertices[edge->target];
        if (src_vertex->live || (!src_vertex->root && tgt_vertex->live))
            continue;
        void* source = src_vertex->object;
        void* target = tgt_vertex->object;
        if (edge->access(edge->slot_storage,
                target, NULL, 1) != target)
            __btrc_cycle_fail("managed graph changed during construction abandon");
        __btrc_arc_unregister_incoming(target, source);
        __btrc_arc_header* header = __btrc_arc_header_of(target);
        int cur_erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
#ifdef __BTRC_ARC_BIASED
        unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_acquire);
        if (bo != __BTRC_BIAS_SHARED) {
            if (cur_erc <= 0)
                __btrc_abandon_fail("partial-construction edge underflow");
            __BTRC_AS(&header->edge_rc, cur_erc - 1, memory_order_release);
            int prev_rc = __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
            int new_rc = prev_rc - 1;
            if ((new_rc <= 0 || (header->type && header->type->visit && new_rc <= cur_erc - 1))
                    && !header->bias_queued) {
                __btrc_arc_bias_ctx* exited = __btrc_arc_bias_queue_merge_locked(
                    target, bo >> 2, __btrc_arc_bias_drop_general);
                if (exited && exited_buf && *exited_count < exited_cap)
                    exited_buf[(*exited_count)++] = exited;
            }
            continue;
        }
#endif
        int cur_rc = __BTRC_AL(&header->rc, memory_order_acquire);
        if (cur_rc <= 0 || cur_erc <= 0)
            __btrc_abandon_fail("partial-construction edge underflow");
        __BTRC_AS(&header->edge_rc, cur_erc - 1, memory_order_release);
        __BTRC_AS(&header->rc, cur_rc - 1, memory_order_release);
    }
    /* A root that outside references keep alive loses only the
     * constructor's reference, and it never runs its destructor hook: it
     * was never constructed. Every reference left on it comes from a live
     * vertex or from outside, so its count stays above zero, and whatever
     * releases those references later destroys it. */
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        if (!vertex->root) continue;
        __btrc_arc_header* root =
            __btrc_arc_header_of(vertex->object);
#ifdef __BTRC_ARC_BIASED
        unsigned int bo = __BTRC_AL(&root->bias_owner, memory_order_acquire);
        if (bo != __BTRC_BIAS_SHARED) {
            int prev_rc = __BTRC_AFS(&root->rc, 1, memory_order_seq_cst);
            int new_rc = prev_rc - 1;
            if (vertex->live) root->suppress_hook = 1;
            if ((new_rc <= 0 || (root->type && root->type->visit
                    && new_rc <= __BTRC_AL(&root->edge_rc, memory_order_relaxed)))
                    && !root->bias_queued) {
                __btrc_arc_bias_ctx* exited = __btrc_arc_bias_queue_merge_locked(
                    vertex->object, bo >> 2, __btrc_arc_bias_drop_general);
                if (exited && exited_buf && *exited_count < exited_cap)
                    exited_buf[(*exited_count)++] = exited;
            }
            continue;
        }
#endif
        int cur_rc = __BTRC_AL(&root->rc, memory_order_acquire);
        if (cur_rc <= 0 || (vertex->live && cur_rc == 1))
            __btrc_abandon_fail("partial-construction root underflow");
        __BTRC_AS(&root->rc, cur_rc - 1, memory_order_release);
        if (vertex->live) root->suppress_hook = 1;
    }
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        __btrc_arc_header* header =
            __btrc_arc_header_of(vertex->object);
        if (vertex->live == 1) {
            __btrc_arc_validate(vertex->object);
            continue;
        }
        int rem_rc = __BTRC_AL(&header->rc, memory_order_acquire);
        int rem_erc = __BTRC_AL(&header->edge_rc, memory_order_acquire);
        if (vertex->live == 2 && rem_rc > 0) {
            __btrc_arc_validate(vertex->object);
            continue;
        }
        if (rem_rc != 0 || rem_erc != 0 || header->incoming != NULL)
            __btrc_abandon_fail("partial construction retained a reference");
        __btrc_forget_suspect(vertex->object);
    }
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        if (vertex->live == 1) continue;
        if (vertex->live == 2
                && __BTRC_AL(
                    &__btrc_arc_header_of(vertex->object)->rc,
                    memory_order_acquire) != 0)
            continue;
        if (vertex->root)
            __btrc_arc_header_of(vertex->object)->suppress_hook = 1;
        __btrc_arc_enqueue_locked(vertex->object);
    }
}

static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_abandon_many(
        void** roots, int root_count, int free_roots) {
    if (!roots || root_count <= 0) return;
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx* exited_buf[64];
    int exited_count = 0;
#endif
    __btrc_arc_exclusive_snapshot_begin();
    /* The scratch graph can be borrowed. Unfinished seeds are still queued. */
    __btrc_arc_shared.candidate_changed = NULL;
    __btrc_cycle_context* context = &__btrc_cycle_scratch;
    __btrc_cycle_reset_context(context);
    __btrc_abandon_snapshot(context, roots, root_count);
    __btrc_abandon_mark_live(context);
    __btrc_abandon_preserve_dependents(context);
    __btrc_arc_lock_raw();
#ifdef __BTRC_ARC_BIASED
    __btrc_abandon_reclaim(context, exited_buf, &exited_count, 64);
#else
    __btrc_abandon_reclaim(context);
#endif
    __btrc_arc_unlock_raw();
    __btrc_arc_exclusive_snapshot_end();
#ifdef __BTRC_ARC_BIASED
    for (int i = 0; i < exited_count; i++)
        __btrc_arc_bias_drain_ctx(exited_buf[i]);
#endif
    if (free_roots) free(roots);
    __btrc_arc_drain_deferred(0);
}

static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_abandon_now(void* object) {
    if (!object) return;
    void* roots[1] = {object};
    __btrc_arc_abandon_many(roots, 1, 0);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_abandon_graph */
/* btrc-runtime-helper:begin __btrc_arc_abandon_callback_state */
typedef void (*__btrc_abandon_drain_fn)(void);
/* __btrc_tls.abandon_drain_callback lives in the thread-local record __btrc_tls. */
/* btrc-runtime-helper:end __btrc_arc_abandon_callback_state */
/* btrc-runtime-helper:begin __btrc_arc_abandon_queue_state */
/* __btrc_tls.abandon_queue, __btrc_tls.abandon_count and __btrc_tls.abandon_cap live in the thread-local record __btrc_tls. */
/* btrc-runtime-helper:end __btrc_arc_abandon_queue_state */
/* btrc-runtime-helper:begin __btrc_arc_abandon_queue_drain */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drain_pending_abandons(void) {
    __btrc_abandon_drain_fn callback =
        __btrc_tls.abandon_drain_callback;
    if (callback) callback();
}
/* btrc-runtime-helper:end __btrc_arc_abandon_queue_drain */
/* btrc-runtime-helper:begin __btrc_arc_abandon */
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drain_abandon_queue(void) {
    if (__btrc_tls.arc_topology_depth != 0) return;
    for (;;) {
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
        if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
            fprintf(stderr, "btrc: ARC operation after shutdown\n");
            exit(1);
        }
#endif
        void** batch = __btrc_tls.abandon_queue;
        int count = __btrc_tls.abandon_count;
        __btrc_tls.abandon_queue = NULL;
        __btrc_tls.abandon_count = 0;
        __btrc_tls.abandon_cap = 0;
        __btrc_tls.abandon_drain_callback = NULL;
        if (count == 0) {
            free(batch);
            break;
        }
        __btrc_arc_abandon_many(batch, count, 1);
    }
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_abandon(void* object) {
    if (!object) return;
    if (__btrc_tls.arc_topology_depth == 0) {
        __btrc_arc_abandon_now(object);
        return;
    }
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_validate_unlocked(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
        __btrc_arc_mutator_leave(stripe);
        __btrc_abandon_fail("invalid deferred construction abandon");
    }
    if (__btrc_tls.abandon_count < 0 || __btrc_tls.abandon_cap < 0
            || __btrc_tls.abandon_count > __btrc_tls.abandon_cap) {
        __btrc_arc_mutator_leave(stripe);
        __btrc_abandon_fail("invalid construction abandon capacity");
    }
    for (int i = 0; i < __btrc_tls.abandon_count; i++) {
        if (__btrc_tls.abandon_queue[i] == object) {
            __btrc_arc_mutator_leave(stripe);
            __btrc_abandon_fail("duplicate deferred construction abandon");
        }
    }
    if (__btrc_tls.abandon_count == INT_MAX) {
        __btrc_arc_mutator_leave(stripe);
        __btrc_abandon_fail("construction abandon queue overflow");
    }
    if (__btrc_tls.abandon_count >= __btrc_tls.abandon_cap) {
        if (__btrc_tls.abandon_cap > INT_MAX / 2) {
            __btrc_arc_mutator_leave(stripe);
            __btrc_abandon_fail("construction abandon capacity overflow");
        }
        int cap = __btrc_tls.abandon_cap
            ? __btrc_tls.abandon_cap * 2 : 16;
        if ((size_t)cap > SIZE_MAX / sizeof(void*)) {
            __btrc_arc_mutator_leave(stripe);
            __btrc_abandon_fail("construction abandon size overflow");
        }
        size_t bytes = sizeof(void*) * (size_t)cap;
        __btrc_tls.abandon_queue = (void**)__btrc_safe_realloc(
            __btrc_tls.abandon_queue, bytes);
        __btrc_tls.abandon_cap = cap;
    }
    __btrc_tls.abandon_queue[__btrc_tls.abandon_count++] = object;
    __btrc_tls.abandon_drain_callback =
        __btrc_arc_drain_abandon_queue;
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
    __BTRC_AS(&__btrc_arc_topology_flush_pending, 1, memory_order_release);
#endif
    __btrc_arc_mutator_leave(stripe);
}
/* btrc-runtime-helper:end __btrc_arc_abandon */
/* btrc-runtime-helper:begin __btrc_collect_cycles_once */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_collect_cycles_once() \
    ((void)__btrc_safe_realloc, (void)__btrc_arc_type_of, 0)
#else
/* Whether `object`'s witness chain reaches an object something outside the
 * managed graph holds. Each witness is a current owner of the object before
 * it, so such a chain proves every object on it live, and the snapshot need
 * not look past `object`: without this a garbage row that points at a large
 * live model makes every collection walk the whole model. The world is
 * stopped, so the chain is stable. A failed proof costs a few hops, and the
 * snapshot then traverses as before. */
static __BTRC_ARC_BIAS_COLD int __btrc_cycle_witness_live(void* object) {
    void* seen[16];
    int seen_count = 0;
    void* cur = object;
    for (int hops = 0; hops < 64; hops++) {
        if (seen_count < 16) seen[seen_count++] = cur;
        void* next = __BTRC_AL(
            &__btrc_arc_header_of(cur)->live_witness, memory_order_acquire);
        if (!next || next == cur) return 0;
        for (int i = 0; i < seen_count; i++)
            if (seen[i] == next) return 0;
        __btrc_arc_header* header = __btrc_arc_header_of(next);
        if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE)
            return 0;
#ifdef __BTRC_ARC_BIASED
        {
            unsigned int bo = __BTRC_AL(&header->bias_owner, memory_order_acquire);
            if (bo != __BTRC_BIAS_SHARED && bo != __BTRC_BIAS_UNCLAIMED)
                return 1;
        }
#endif
        if (__BTRC_AL(&header->rc, memory_order_acquire)
                > __BTRC_AL(&header->edge_rc, memory_order_acquire))
            return 1;
        cur = next;
    }
    return 0;
}
/* Cycle snapshots run on the slow path of a drain. Keep the graph walk
 * and its visitor separate from ordinary stack and heap releases. */
#if defined(__GNUC__) || defined(__clang__)
#define __BTRC_CYCLE_COLD __attribute__((cold))
#else
#define __BTRC_CYCLE_COLD
#endif
static __BTRC_CYCLE_COLD void __btrc_cycle_snapshot_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* type, void* opaque) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    if (!slot_storage || !access) return;
    void* object = access(slot_storage, NULL, NULL, 0);
    if (!object) return;
    /* A leaf cannot lead back to a cycle. Its owning slot survives
     * detachment and ordinary ARC releases it after the owner's hook. */
    const __btrc_arc_type* concrete = __btrc_arc_type_of(object, type);
    if (concrete && !concrete->visit) return;
    if (__btrc_cycle_find_slot(context, slot_storage) >= 0) return;
    if (context->slot_cap == 0
            || context->edge_count - context->slot_start >= context->slot_cap / 2)
        __btrc_cycle_grow_slots(context);
    int target = __btrc_cycle_add_object(context, object, type);
    if (context->vertices[target].internal == INT_MAX)
        __btrc_cycle_fail("cycle incoming-edge overflow");
    context->vertices[target].internal++;
    __btrc_cycle_vertex* target_vertex = &context->vertices[target];
    if (target_vertex->state == 0) {
        __btrc_arc_header* header =
            __btrc_arc_header_of(target_vertex->object);
#ifdef __BTRC_ARC_BIASED
        int ext_biased = __btrc_arc_bias_snapshot_shared(target_vertex->object);
#else
        int ext_biased = 0;
#endif
        if (ext_biased
                || __BTRC_AL(&header->rc, memory_order_acquire)
                    > __BTRC_AL(&header->edge_rc, memory_order_acquire)
                || __btrc_cycle_witness_live(target_vertex->object)) {
            target_vertex->state = 2;
            target_vertex->live = 1;
        } else {
            target_vertex->state = 3;
            __btrc_cycle_push_queue(context, target);
        }
    }
    if (context->edge_count < 0 || context->edge_count == INT_MAX)
        __btrc_cycle_fail("cycle edge overflow");
    __btrc_cycle_reserve_edges(context, context->edge_count + 1);
    int edge = context->edge_count++;
    context->edges[edge] = (__btrc_cycle_edge){
        slot_storage, access, context->source, target,
        context->vertices[context->source].first_edge};
    context->vertices[context->source].first_edge = edge;
    size_t slot = __btrc_ptr_hash((const void*)slot_storage)
        & ((size_t)context->slot_cap - 1);
    while (context->slot_marks[slot] == context->slot_epoch)
        slot = (slot + 1) & ((size_t)context->slot_cap - 1);
    context->slot_marks[slot] = context->slot_epoch;
    context->slot_keys[slot] = slot_storage;
    context->slot_values[slot] = edge;
}
/* The test clock advances by work units. Strict C11 hosts without a
 * monotonic clock use UTC. If neither clock is available, do one quantum. */
static __BTRC_ARC_BIAS_UNUSED long long __btrc_arc_now_ns(void) {
#if defined(BTRC_ARC_CLOCK_NS)
    return BTRC_ARC_CLOCK_NS();
#elif defined(CLOCK_MONOTONIC) || defined(TIME_UTC)
    struct timespec now;
#if defined(CLOCK_MONOTONIC)
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0;
#else
    if (timespec_get(&now, TIME_UTC) != TIME_UTC) return 0;
#endif
    return (long long)now.tv_sec * 1000000000LL + (long long)now.tv_nsec;
#else
    return 0;
#endif
}
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_expired(long long start, long long budget_ns) {
    if (!budget_ns) return 0;
    long long now = __btrc_arc_now_ns();
    return !start || now < start || now - start >= budget_ns;
}
/* Only the snapshot gate publishes or withdraws this observer. Mutators
 * read the frozen address index, never the objects. Losing an incoming
 * edge invalidates the scan before its target can be freed. Adding one
 * also restarts trial deletion. Unrelated mutations cost one lookup. */
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_candidate_changed(void* object) {
    if (__btrc_cycle_find_object(&__btrc_cycle_scratch, object) >= 0)
        __BTRC_AS(&__btrc_cycle_dirty, 1, memory_order_release);
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_seed(
        __btrc_cycle_context* context, void* object,
        __btrc_visit_fn visit, __btrc_destroy_fn destroy) {
    if (!object) return;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_arc_validate(object);
#ifdef __BTRC_ARC_BIASED
    if (__btrc_arc_bias_snapshot_shared(object))
        return;
#endif
    if (__BTRC_AL(&header->rc, memory_order_acquire)
            > __BTRC_AL(&header->edge_rc, memory_order_acquire))
        return;
    __btrc_arc_type fallback = {
        .visit = visit, .destroy = destroy,
        .hook = NULL, .guard = NULL, .raise = NULL};
    int root = __btrc_cycle_add_object(context, object, &fallback);
    if (context->vertices[root].state == 0) {
        context->vertices[root].state = 3;
        __btrc_cycle_push_queue(context, root);
    }
}
#ifdef __BTRC_ARC_BIASED
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_suspect_owned_by_other_live(
        void* owner, void* self_ctx) {
    if (!owner || owner == self_ctx) return 0;
    return !__BTRC_AL(&((__btrc_arc_bias_ctx*)owner)->exited, memory_order_acquire);
}
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_has_collectible_suspect_locked(
        void* self_ctx) {
    for (int i = 0; i < __btrc_suspect_count; i++) {
        if (!__btrc_suspect_owned_by_other_live(__btrc_suspect_owners[i], self_ctx))
            return 1;
    }
    return 0;
}
#endif
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_begin(__btrc_cycle_context* context, int budgeted) {
    __btrc_cycle_reset_context(context);
#ifdef __BTRC_ARC_BIASED
    void* self_ctx = __btrc_tls.arc_bias_ctx;
    context->owner = self_ctx;
    int skipped_other = 0;
#endif
    int seeds = __btrc_suspect_count;
    if (budgeted) {
        /* Keep the roots in the suspect table while suspended. A terminal
         * release can still remove them and a restart loses no candidates. */
#ifdef __BTRC_ARC_BIASED
        int taken = 0;
        int i = 0;
        while (i < __btrc_suspect_count && taken < 32) {
            void* object = __btrc_suspects[i];
            if (__btrc_suspect_owned_by_other_live(__btrc_suspect_owners[i], self_ctx)) {
                skipped_other = 1;
                i++;
                continue;
            }
            int before = context->vertex_count;
            __btrc_cycle_seed(context, object,
                __btrc_visit_table[i], __btrc_destroy_table[i]);
            taken++;
            if (context->vertex_count == before)
                __btrc_forget_suspect(object);
            else {
                context->seed_count++;
                i++;
            }
        }
#else
        int limit = seeds < 32 ? seeds : 32;
        for (int taken = 0; taken < limit; taken++) {
            int i = __btrc_suspect_count - 1 - context->seed_count;
            void* object = __btrc_suspects[i];
            __btrc_cycle_seed(context, object,
                __btrc_visit_table[i], __btrc_destroy_table[i]);
            if (context->vertex_count == context->seed_count)
                __btrc_forget_suspect(object);
            else context->seed_count++;
        }
#endif
    } else {
#ifdef __BTRC_ARC_BIASED
        for (int i = 0; i < seeds; i++) {
            if (__btrc_suspect_owned_by_other_live(__btrc_suspect_owners[i], self_ctx)) {
                skipped_other = 1;
                break;
            }
        }
        if (skipped_other) {
            int i = 0;
            while (i < __btrc_suspect_count) {
                void* object = __btrc_suspects[i];
                if (__btrc_suspect_owned_by_other_live(__btrc_suspect_owners[i], self_ctx)) {
                    i++;
                    continue;
                }
                __btrc_visit_fn visit = __btrc_visit_table[i];
                __btrc_destroy_fn destroy = __btrc_destroy_table[i];
                __btrc_forget_suspect(object);
                __btrc_cycle_seed(context, object, visit, destroy);
            }
        } else
#endif
        {
            for (int i = 0; i < seeds; i++) {
                void* object = __btrc_suspects[i];
                __BTRC_AS(&__btrc_arc_header_of(object)->in_suspects, 0, memory_order_release);
                __btrc_cycle_seed(context, object, __btrc_visit_table[i], __btrc_destroy_table[i]);
            }
            __btrc_suspect_count = 0;
            __BTRC_AS(&__btrc_suspect_count_atomic, 0, memory_order_release);
            if (__btrc_suspect_keys) {
                size_t bytes = __btrc_cycle_capacity_bytes(
                    __btrc_suspect_key_cap, sizeof(void*),
                    "cycle suspect hash size overflow");
                memset(__btrc_suspect_keys, 0, bytes);
            }
        }
    }
#ifdef __BTRC_ARC_BIASED
    if (!skipped_other)
#endif
        __BTRC_AS(&__btrc_s_last, __BTRC_AL(&__btrc_s_adds, memory_order_acquire), memory_order_release);
#ifdef BTRC_SINGLE_THREADED
    __btrc_cycle_collections_atomic++;
#else
    __BTRC_AFA(&__btrc_cycle_collections_atomic, 1ULL, memory_order_relaxed);
#endif
}
static __BTRC_ARC_BIAS_COLD int __btrc_cycle_snapshot(
        __btrc_cycle_context* context, long long start, long long budget_ns) {
    int first = context->scan;
    while (context->scan < context->queue_count) {
        if (context->scan != first && (context->scan & 31) == 0
                && __btrc_cycle_expired(start, budget_ns)) {
            /* Slot storage can move between slices, e.g. a vector grows.
             * A slot belongs to exactly one owner. Resume with a fresh
             * slot index and re-visit old owners when detaching. */
            context->slot_start = context->edge_count;
            __btrc_cycle_next_epoch(&context->slot_epoch,
                context->slot_marks, context->slot_cap);
            __BTRC_AS(&__btrc_cycle_dirty, 0, memory_order_release);
            __btrc_arc_shared.candidate_changed = __btrc_cycle_candidate_changed;
            return 0;
        }
        int scanned = context->queue[context->scan++];
        __btrc_cycle_vertex* vertex = &context->vertices[scanned];
        if (vertex->state != 3) continue;
        __btrc_arc_validate(vertex->object);
        __btrc_arc_header* header = __btrc_arc_header_of(vertex->object);
#ifdef __BTRC_ARC_BIASED
        int snap_live = __btrc_arc_bias_snapshot_shared(vertex->object)
                || __BTRC_AL(&header->rc, memory_order_acquire)
                    > __BTRC_AL(&header->edge_rc, memory_order_acquire);
#else
        int snap_live = __BTRC_AL(&header->rc, memory_order_acquire)
                > __BTRC_AL(&header->edge_rc, memory_order_acquire);
#endif
        if (snap_live) {
            vertex->state = 2;
            vertex->live = 1;
            continue;
        }
        vertex->state = 1;
        vertex->live = 0;
        if (!vertex->visit) continue;
        context->source = scanned;
        vertex->visit(vertex->object, __btrc_cycle_snapshot_edge, context);
    }
    for (int i = 0; i < context->seed_count; i++)
        __btrc_forget_suspect(context->vertices[i].object);
    return 1;
}
static __BTRC_ARC_BIAS_COLD int __btrc_cycle_mark_live(__btrc_cycle_context* context) {
    __btrc_cycle_reserve_queue(context, context->vertex_count);
    int head = 0;
    int tail = 0;
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        __btrc_arc_validate(vertex->object);
#ifdef __BTRC_ARC_BIASED
        int ext_biased = __btrc_arc_bias_snapshot_shared(vertex->object);
#else
        int ext_biased = 0;
#endif
        int rc = __BTRC_AL(
            &__btrc_arc_header_of(vertex->object)->rc, memory_order_acquire);
        if (!ext_biased && rc < vertex->internal)
            __btrc_cycle_fail("reference count below internal edge count");
        if (ext_biased || vertex->live || rc > vertex->internal) {
            vertex->live = 1;
            context->queue[tail++] = i;
        }
    }
    while (head < tail) {
        int source = context->queue[head++];
        for (int edge = context->vertices[source].first_edge;
                edge >= 0; edge = context->edges[edge].next) {
            int target = context->edges[edge].target;
            if (!context->vertices[target].live) {
                context->vertices[target].live = 1;
                context->queue[tail++] = target;
            }
        }
    }
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        __btrc_arc_header* header =
            __btrc_arc_header_of(vertex->object);
        if (!vertex->live) {
            __BTRC_AS(&header->live_witness, NULL, memory_order_release);
            __btrc_arc_bump_epoch();
        } else if (__BTRC_AL(&header->rc, memory_order_acquire)
                == __BTRC_AL(&header->edge_rc, memory_order_acquire)
                && !__BTRC_AL(&header->live_witness, memory_order_acquire)) {
            __BTRC_AS(&header->live_witness, vertex->object, memory_order_release);
        }
    }
    return tail;
}
/* A dead cycle can own a tree or DAG of ordinary resources. Clearing that
 * whole graph before running hooks leaves their destructors without even
 * their non-null fields. Peel sinks in reverse edge order so those objects
 * stay attached and normal ARC releases them after their owners' hooks.
 * Only a vertex that can still reach a dead cycle needs detachment.
 *
 * Liveness is final. Reuse the snapshot's adjacency lists in reverse, its
 * incoming counts for outdegrees, and the already reserved marking queue.
 * Here live means to keep the vertex intact for ordinary release. */
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_preserve_dependents(__btrc_cycle_context* context) {
    for (int i = 0; i < context->vertex_count; i++) {
        context->vertices[i].internal = 0;
        context->vertices[i].first_edge = -1;
    }
    for (int i = 0; i < context->edge_count; i++) {
        __btrc_cycle_edge* edge = &context->edges[i];
        __btrc_cycle_vertex* source = &context->vertices[edge->source];
        __btrc_cycle_vertex* target = &context->vertices[edge->target];
        if (source->live || target->live) continue;
        source->internal++;
        edge->next = target->first_edge;
        target->first_edge = i;
    }
    int tail = 0;
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        if (!vertex->live && !vertex->internal) context->queue[tail++] = i;
    }
    for (int head = 0; head < tail; head++) {
        __btrc_cycle_vertex* vertex = &context->vertices[context->queue[head]];
        vertex->live = 1;
        for (int i = vertex->first_edge; i >= 0; i = context->edges[i].next) {
            int source = context->edges[i].source;
            if (--context->vertices[source].internal == 0)
                context->queue[tail++] = source;
        }
    }
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_detach(void* owner, void* object,
        volatile void* slot, __btrc_arc_slot_access_fn access) {
    if (access(slot, object, NULL, 1) != object)
        __btrc_cycle_fail("managed graph changed during cycle collection");
    __btrc_arc_unregister_incoming(object, owner);
    __btrc_arc_header* target = __btrc_arc_header_of(object);
    int rc = __BTRC_AL(&target->rc, memory_order_acquire);
    int erc = __BTRC_AL(&target->edge_rc, memory_order_acquire);
    if (rc <= 0 || erc <= 0)
        __btrc_cycle_fail("managed edge count underflow");
    __BTRC_AS(&target->edge_rc, erc - 1, memory_order_release);
    __BTRC_AS(&target->rc, rc - 1, memory_order_release);
    if (rc > 1) __btrc_arc_validate(object);
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_detach_current(
        volatile void* slot, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* type, void* opaque) {
    (void)type;
    if (!slot || !access) return;
    void* object = access(slot, NULL, NULL, 0);
    if (!object) return;
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    int target = __btrc_cycle_find_object(context, object);
    if (target < 0 || context->vertices[target].live) return;
    __btrc_cycle_detach(context->vertices[context->source].object, object, slot, access);
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_reclaim(__btrc_cycle_context* context) {
    if (context->slot_start) {
        for (int i = 0; i < context->vertex_count; i++) {
            __btrc_cycle_vertex* vertex = &context->vertices[i];
            if (vertex->live || !vertex->visit) continue;
            context->source = i;
            vertex->visit(vertex->object, __btrc_cycle_detach_current, context);
        }
    } else {
        for (int i = 0; i < context->edge_count; i++) {
            __btrc_cycle_edge* edge = &context->edges[i];
            if (context->vertices[edge->source].live
                    || context->vertices[edge->target].live) continue;
            __btrc_cycle_detach(context->vertices[edge->source].object,
                context->vertices[edge->target].object, edge->slot_storage, edge->access);
        }
    }
    for (int i = 0; i < context->vertex_count; i++) {
        __btrc_cycle_vertex* vertex = &context->vertices[i];
        if (vertex->live) continue;
        __btrc_arc_header* header = __btrc_arc_header_of(vertex->object);
        if (__BTRC_AL(&header->rc, memory_order_acquire) != 0
                || __BTRC_AL(&header->edge_rc, memory_order_acquire) != 0)
            __btrc_cycle_fail("dead cycle retained an owned reference");
        if (header->incoming != NULL)
            __btrc_cycle_fail("dead cycle retained an incoming owner");
        __btrc_forget_suspect(vertex->object);
        __btrc_arc_enqueue_locked(vertex->object);
    }
}
static __BTRC_CYCLE_COLD int __btrc_collect_cycles_once(long long start, long long budget_ns) {
    for (unsigned int spins = 0u;;) {
        __btrc_arc_lock_raw();
        if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
            __btrc_arc_unlock_raw();
            fprintf(stderr, "btrc: ARC operation after shutdown\n");
            exit(1);
        }
        if (__btrc_collecting
                || __BTRC_AL(
                    &__btrc_arc_snapshot_pending, memory_order_acquire)
                || __BTRC_AL(
                    &__btrc_arc_snapshotting, memory_order_acquire)) {
            __btrc_arc_unlock_raw();
            if (__btrc_cycle_expired(start, budget_ns)) return 2;
            __btrc_arc_lock_backoff(&spins);
            continue;
        }
        int can_collect = __BTRC_AL(&__btrc_suspect_count_atomic, memory_order_acquire) != 0;
#ifdef __BTRC_ARC_BIASED
        if (can_collect) {
            __btrc_arc_suspect_lock();
            can_collect = __btrc_has_collectible_suspect_locked(__btrc_tls.arc_bias_ctx);
            __btrc_arc_suspect_unlock();
        }
#endif
        if (!can_collect) {
            /* The last thread out of a topology scope must let new scopes start
             * even when another live thread owns every remaining cycle. */
            if (__BTRC_AL(
                    &__btrc_arc_topology_flush_pending, memory_order_relaxed) != 0) {
                __BTRC_AS(
                    &__btrc_arc_snapshotting, 1, memory_order_seq_cst);
                if (!__btrc_arc_any_topology_active()) {
                    __BTRC_AS(
                        &__btrc_arc_topology_flush_pending, 0, memory_order_release);
                }
                __BTRC_AS(
                    &__btrc_arc_snapshotting, 0, memory_order_release);
            }
            __btrc_arc_unlock_raw();
            return 0;
        }
        __BTRC_AS(
            &__btrc_arc_snapshotting, 1, memory_order_seq_cst);
        if (__BTRC_AL(&__btrc_arc_frame_depth, memory_order_seq_cst) > 0) {
            __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
            __BTRC_AS(&__btrc_arc_frame_collect_due, 1, memory_order_release);
            __BTRC_AS(&__btrc_arc_snapshotting, 0, memory_order_release);
            __btrc_arc_unlock_raw();
            return 2;
        }
        if (__btrc_arc_any_topology_active()) {
            __BTRC_AS(
                &__btrc_arc_topology_flush_pending, 1, memory_order_seq_cst);
            if (__btrc_arc_any_topology_active()) {
                __BTRC_AS(
                    &__btrc_arc_snapshotting, 0, memory_order_release);
                __btrc_arc_unlock_raw();
                return 2;
            }
        }
        __btrc_collecting = 1;
        __BTRC_AS(
            &__btrc_arc_topology_flush_pending, 0, memory_order_release);
        __btrc_arc_unlock_raw();
        break;
    }
    __btrc_arc_drain_all_mutators();

    __btrc_cycle_context* context = &__btrc_cycle_scratch;
    int resume = __btrc_arc_shared.candidate_changed
        && !__BTRC_AL(&__btrc_cycle_dirty, memory_order_acquire)
#ifdef __BTRC_ARC_BIASED
        && !__btrc_suspect_owned_by_other_live(context->owner, __btrc_tls.arc_bias_ctx)
#endif
        ;
    __btrc_arc_shared.candidate_changed = NULL;
    int finished = 0;
    int reclaim = 0;
    if (__btrc_suspect_count) {
        if (!resume) __btrc_cycle_begin(context, budget_ns != 0);
        finished = __btrc_cycle_snapshot(context, start, budget_ns);
        if (finished && __btrc_cycle_mark_live(context) < context->vertex_count) {
            __btrc_cycle_preserve_dependents(context);
            reclaim = 1;
        }
    }

    __btrc_arc_lock_raw();
    if (reclaim) __btrc_cycle_reclaim(context);
#ifdef __BTRC_ARC_BIASED
    if (finished && !reclaim && !__btrc_has_collectible_suspect_locked(__btrc_tls.arc_bias_ctx))
        finished = 0;
#endif
    __btrc_collecting = 0;
    __BTRC_AS(
        &__btrc_arc_snapshotting, 0, memory_order_release);
    __btrc_arc_unlock_raw();
    return finished;
}
static __BTRC_ARC_BIAS_COLD int __btrc_arc_cycle_step(
        int force_cycles, int budget_us, int cascade, int* started,
        long long* start, unsigned long long* sa, unsigned long long* sc) {
    __btrc_tls_record* tls = &__btrc_tls;
    long long budget_ns = budget_us > 0 ? budget_us * 1000LL : 0;
    if (budget_ns && !*started && *start == 0) *start = __btrc_arc_now_ns();
    int pending = __BTRC_AL(&__btrc_suspect_count_atomic, memory_order_relaxed) > 0;
    int flush_req = __BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_acquire) != 0;
    if (!pending && flush_req
            && !__btrc_arc_any_topology_active()
            && __BTRC_AL(&__btrc_arc_topology_active, memory_order_relaxed) == 0)
        __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
    int exposed = (tls->arc_draining == 2), due = 0;
    tls->arc_draining = 1;
    if (pending && !force_cycles && !flush_req && cascade) {
        if (__btrc_arc_auto_cycles_due() || exposed) due = 1;
        else if (__BTRC_AL(&__btrc_s_adds, memory_order_acquire) > *sa) {
            /* Let collect_cycles_once request the flush. It rechecks whether
             * the last scope ended while the request was being published. */
            if (__BTRC_AL(&__btrc_cycle_collections_atomic, memory_order_acquire) > *sc
                    || __btrc_arc_any_topology_active()) due = 1;
        }
    }
    if (!(pending && (force_cycles || flush_req || due))) return 0;
    if (__BTRC_AL(&__btrc_arc_frame_depth, memory_order_acquire) > 0
            || (*started && __btrc_cycle_expired(*start, budget_ns))) {
        if (flush_req)
            __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
        __BTRC_AS(&__btrc_arc_frame_collect_due, 1, memory_order_release);
        return 0;
    }
    if (__btrc_collect_cycles_once(*start, budget_ns) == 1) {
        *sa = __BTRC_AL(&__btrc_s_adds, memory_order_acquire);
        *sc = __BTRC_AL(&__btrc_cycle_collections_atomic, memory_order_acquire);
        *started = 1;
        return 1;
    }
    if (__BTRC_AL(&__btrc_suspect_count_atomic, memory_order_acquire) > 0)
        __BTRC_AS(&__btrc_arc_frame_collect_due, 1, memory_order_release);
    return 0;
}
#undef __BTRC_CYCLE_COLD
#endif

/* btrc-runtime-helper:end __btrc_collect_cycles_once */
/* btrc-runtime-helper:begin __btrc_arc_drain */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_COLD void __btrc_arc_drain_deferred(int force_cycles) {
    (void)force_cycles;
    __btrc_tls_record* tls = &__btrc_tls;
    if (tls->arc_draining || tls->arc_topology_depth > 0
            || tls->arc_deferred_head == NULL)
        return;
    tls->arc_draining = 1;
    static char parked_error[sizeof tls->error_msg];
    int has_parked = tls->error_pending;
    if (has_parked) {
        memcpy(parked_error, tls->error_msg, sizeof parked_error);
        tls->error_pending = 0;
    }
    void* object;
    while ((object = tls->arc_deferred_head) != NULL) {
        __btrc_arc_header* header = __btrc_arc_header_of(object);
        tls->arc_deferred_head = header->deferred_next;
        if (!tls->arc_deferred_head)
            tls->arc_deferred_tail = NULL;
        header->deferred_next = NULL;
        header->state = __BTRC_ARC_DESTROYING;
        const __btrc_arc_type* type = header->type;
        if (type->hook) {
            int suppress_hook = header->suppress_hook;
            header->suppress_hook = 0;
            if (!suppress_hook)
                (void)type->guard(type->hook, object, NULL, 0);
            type->destroy(object);
            if (tls->error_pending)
                __btrc_arc_raise_unlocked(type, tls->error_msg);
        } else {
            type->destroy(object);
        }
    }
    tls->arc_draining = 0;
    if (has_parked) {
        memcpy(tls->error_msg, parked_error, sizeof parked_error);
        tls->error_pending = 1;
    }
}
#else
static __BTRC_ARC_BIAS_COLD void __btrc_arc_drain_internal(int force_cycles, int budget_us) {
    __btrc_tls_record* tls = &__btrc_tls;
    if (tls->arc_draining) return;
#ifdef __BTRC_ARC_BIASED
    if (tls->arc_topology_depth == 0) {
        __btrc_arc_bias_ctx* bctx = (__btrc_arc_bias_ctx*)tls->arc_bias_ctx;
        if (bctx && __BTRC_AL(&bctx->merge_head, memory_order_relaxed) != NULL)
            __btrc_arc_bias_drain_ctx(bctx);
    }
#endif
    if (!force_cycles && tls->arc_topology_depth == 0
            && tls->arc_deferred_head == NULL)
        return;
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    if (tls->arc_topology_depth > 0) {
        if (force_cycles || __btrc_arc_auto_cycles_due())
            __BTRC_AS(&__btrc_arc_topology_flush_pending, 1, memory_order_release);
        return;
    }
    int has_terminal = tls->arc_deferred_head != NULL;
    if (!has_terminal && !force_cycles) return;
    /* A cycle boundary with nothing queued, no suspect and no flush request
     * has nothing to do; the loop below would find that and leave. */
    if (!has_terminal
            && __BTRC_AL(&__btrc_suspect_count_atomic, memory_order_acquire) == 0
            && __BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_acquire) == 0)
        return;
#ifndef BTRC_SINGLE_THREADED
    size_t stripe = __btrc_arc_stripe_for(tls);
    __BTRC_AFA(
        &__btrc_arc_shared.stripes[stripe].drains, 1, memory_order_relaxed);
#endif

    tls->arc_draining = 1;
    long long start = 0;
    int started = 0;
    int cascade = 0;
    unsigned long long sa = __BTRC_AL(&__btrc_s_adds, memory_order_acquire), sc = __BTRC_AL(&__btrc_cycle_collections_atomic, memory_order_acquire);
    /* Park any propagating error across the drain. */
    char parked_error[sizeof tls->error_msg];
    int has_parked = tls->error_pending;
    parked_error[0] = '\0';
    if (has_parked) {
        memcpy(parked_error, tls->error_msg, sizeof parked_error);
        tls->error_pending = 0;
    }
    for (;;) {
        void* object = tls->arc_deferred_head;
        if (object) {
            __btrc_arc_header* header = __btrc_arc_header_of(object);
            if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_QUEUED) {
                fprintf(stderr, "btrc: invalid deferred ARC state\n");
                exit(1);
            }
            tls->arc_deferred_head = header->deferred_next;
            if (!tls->arc_deferred_head)
                tls->arc_deferred_tail = NULL;
            header->deferred_next = NULL;
            int suppress_hook = header->suppress_hook;
            header->suppress_hook = 0;
            __BTRC_AS(&header->state, __BTRC_ARC_DESTROYING, memory_order_release);
            const __btrc_arc_type* type = header->type;
#ifndef BTRC_SINGLE_THREADED
            for (unsigned int spins = 0u; __BTRC_AL(&header->pin_lock, memory_order_acquire) != 0u;)
                __btrc_arc_lock_backoff(&spins);
#endif

            if (type->visit || type->hook) cascade = 1;
            if (type->hook && !suppress_hook)
                (void)type->guard(type->hook, object, NULL, 0);
            type->destroy(object);
            if (tls->error_pending)
                __btrc_arc_raise_unlocked(type, tls->error_msg);
            continue;
        }
        __btrc_arc_cycle_step_fn step = __BTRC_AL(&__btrc_arc_shared.cycle_step, memory_order_acquire);
        if (!step) {
            if (__BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_acquire) != 0
                    && !__btrc_arc_any_topology_active()
                    && __BTRC_AL(&__btrc_arc_topology_active, memory_order_relaxed) == 0)
                __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
            break;
        }
        if (!step(force_cycles, budget_us, cascade, &started, &start, &sa, &sc)) break;
    }
    tls->arc_draining = 0;
#ifndef BTRC_SINGLE_THREADED
    if (__BTRC_AFS(
            &__btrc_arc_shared.stripes[stripe].drains, 1, memory_order_release) <= 0) {
        fprintf(stderr, "btrc: invalid ARC drain count\n");
        exit(1);
    }
#endif
    if (has_parked) {
        memcpy(tls->error_msg, parked_error, sizeof parked_error);
        tls->error_pending = 1;
    }

}
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drain_deferred(int force_cycles) {
    __btrc_arc_drain_internal(force_cycles, 0);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_drain */
/* btrc-runtime-helper:begin __btrc_collect_cycles */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_collect_cycles(void) {
    __btrc_arc_drain_deferred(0);
}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_collect_cycles(void) {
    __btrc_arc_drain_deferred(1);
}
#endif
/* btrc-runtime-helper:end __btrc_collect_cycles */
/* btrc-runtime-helper:begin __btrc_poll_cycles */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_poll_cycles(void) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return 0;
#else
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_relaxed)) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    if (__btrc_arc_auto_cycles_due())
        __btrc_arc_drain_deferred(1);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_poll_cycles */
/* btrc-runtime-helper:begin __btrc_flush_cycles */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_flush_cycles(void) {
    __btrc_arc_drain_deferred(0);
    return 0;
}
#else
static __BTRC_ARC_BIAS_UNUSED int __btrc_flush_cycles(void) {
    __btrc_arc_drain_deferred(1);
    return 0;
}
#endif
/* btrc-runtime-helper:end __btrc_flush_cycles */
/* btrc-runtime-helper:begin __btrc_arc_thread_state_cleanup */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_thread_state_cleanup(void) {
    __btrc_arc_drain_pending_abandons();
    __btrc_arc_drain_deferred(0);
    free(__btrc_tls.abandon_queue);
    __btrc_tls.abandon_queue = NULL;
    __btrc_tls.abandon_count = 0;
    __btrc_tls.abandon_cap = 0;
    __btrc_tls.abandon_drain_callback = NULL;
}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_thread_state_finalize(void) {
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    if (__btrc_tls.arc_topology_depth != 0
            || __btrc_tls.arc_draining
            || __btrc_tls.arc_deferred_head
            || __btrc_tls.arc_deferred_tail
            || __btrc_tls.abandon_queue
            || __btrc_tls.abandon_count != 0
            || __btrc_tls.abandon_drain_callback) {
        fprintf(stderr, "btrc: ARC thread cleanup during active work\n");
        exit(1);
    }
    free(__btrc_tls.abandon_queue);
    __btrc_tls.abandon_queue = NULL;
    __btrc_tls.abandon_count = 0;
    __btrc_tls.abandon_cap = 0;
    __btrc_tls.abandon_drain_callback = NULL;
    while (__btrc_tls.arc_incoming_free) {
        __btrc_arc_incoming* node = (__btrc_arc_incoming*)__btrc_tls.arc_incoming_free;
        __btrc_tls.arc_incoming_free = node->next;
        free(node);
    }
    __btrc_tls.arc_incoming_free_count = 0;
}
#ifdef __BTRC_ARC_BIASED
static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_thread_exit(void) {
    __btrc_tls_record* tls = &__btrc_tls;
    __btrc_arc_bias_ctx* ctx = (__btrc_arc_bias_ctx*)tls->arc_bias_ctx;
    if (!ctx) return;
    tls->arc_bias_ctx = NULL;
    tls->arc_bias_tag = __BTRC_BIAS_SHARED;
#if defined(PTHREAD_ONCE_INIT)
    if (__BTRC_AL(&__btrc_arc_shared.bias_key_state, memory_order_acquire) == 2)
        (void)pthread_setspecific(__btrc_arc_shared.bias_exit_key, NULL);
#endif
    __BTRC_AS(&ctx->exited, 1, memory_order_seq_cst);
    __btrc_arc_bias_drain_ctx(ctx);
    tls->arc_bias_tag = 0u;
}
#endif
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_thread_state_cleanup(void) {
#ifdef __BTRC_ARC_BIASED
    do {
        __btrc_arc_drain_pending_abandons();
        __btrc_arc_drain_deferred(1);
        __btrc_arc_bias_thread_exit();
    } while (__btrc_tls.arc_deferred_head
            || __btrc_tls.abandon_queue
            || __btrc_tls.arc_bias_ctx);
#else
    __btrc_arc_drain_pending_abandons();
    __btrc_arc_drain_deferred(1);
#endif
    __btrc_arc_thread_state_finalize();
}
#endif
/* btrc-runtime-helper:end __btrc_arc_thread_state_cleanup */
/* btrc-runtime-helper:begin __btrc_cycle_state_cleanup */
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_state_cleanup(void) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_arc_thread_state_cleanup();
#else
    __btrc_arc_thread_state_cleanup();
    __btrc_flush_cycles();
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_thread_exit();
    __btrc_flush_cycles();
    __btrc_arc_bias_thread_exit();
#endif
    __btrc_arc_lock_raw();
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
        __btrc_arc_unlock_raw();
        fprintf(stderr, "btrc: repeated ARC shutdown\n");
        exit(1);
    }
    __BTRC_AS(&__btrc_arc_shutdown, 1, memory_order_seq_cst);
    __btrc_arc_drain_all_mutators();
    int active_work = 0;
#ifndef BTRC_SINGLE_THREADED
    for (size_t i = 0; i < __BTRC_ARC_STRIPE_COUNT; i++) {
        if (__BTRC_AL(
                    &__btrc_arc_shared.stripes[i].drains, memory_order_acquire) != 0) {
            active_work = 1;
            break;
        }
    }
#endif
    if (active_work
            || __BTRC_AL(
                &__btrc_arc_snapshotting, memory_order_acquire) != 0
            || __BTRC_AL(
                &__btrc_arc_snapshot_pending, memory_order_acquire) != 0
            || __btrc_collecting != 0) {
        fprintf(stderr, "btrc: ARC cleanup during active work\n");
        exit(1);
    }
    if (__btrc_arc_any_topology_active()
            || __BTRC_AL(&__btrc_arc_topology_active, memory_order_acquire) != 0) {
        fprintf(stderr, "btrc: ARC cleanup during topology mutation\n");
        exit(1);
    }
    free(__btrc_suspects);
    free(__btrc_visit_table);
    free(__btrc_destroy_table);
#ifndef BTRC_SINGLE_THREADED
    free(__btrc_suspect_owners);
#endif
    free(__btrc_suspect_keys);
    free(__btrc_suspect_slots);
    free(__btrc_reverse_queue);
    free(__btrc_reverse_from);
    free(__btrc_reverse_keys);
    free(__btrc_reverse_marks);
    __btrc_arc_shared.candidate_changed = NULL;
    __BTRC_AS(&__btrc_arc_shared.cycle_step, NULL, memory_order_release);
    free(__btrc_cycle_scratch.vertices);
    free(__btrc_cycle_scratch.edges);
    free(__btrc_cycle_scratch.queue);
    free(__btrc_cycle_scratch.object_keys);
    free(__btrc_cycle_scratch.object_values);
    free(__btrc_cycle_scratch.object_marks);
    free(__btrc_cycle_scratch.slot_keys);
    free(__btrc_cycle_scratch.slot_values);
    free(__btrc_cycle_scratch.slot_marks);
    memset(&__btrc_cycle_scratch, 0, sizeof(__btrc_cycle_scratch));
    __btrc_suspects = NULL;
    __btrc_visit_table = NULL;
    __btrc_destroy_table = NULL;
#ifndef BTRC_SINGLE_THREADED
    __btrc_suspect_owners = NULL;
#endif
    __btrc_suspect_keys = NULL;
    __btrc_suspect_slots = NULL;
    __btrc_reverse_queue = NULL;
    __btrc_reverse_from = NULL;
    __btrc_reverse_keys = NULL;
    __btrc_reverse_marks = NULL;
    __btrc_suspect_count = __btrc_suspect_cap = 0;
    __BTRC_AS(&__btrc_suspect_count_atomic, 0, memory_order_release);
    __BTRC_AS(&__btrc_s_adds, 0, memory_order_release); __BTRC_AS(&__btrc_s_last, 0, memory_order_release); __BTRC_AS(&__btrc_cycle_collections_atomic, 0, memory_order_release);
    __btrc_suspect_key_cap = 0;
    __btrc_reverse_queue_cap = __btrc_reverse_key_cap = 0;
    __BTRC_AS(&__btrc_reverse_count, 0, memory_order_release);
    __btrc_reverse_epoch = 0;
    __btrc_reverse_live = -1;
    if (__btrc_tls.arc_deferred_head || __btrc_tls.arc_deferred_tail
            || __btrc_tls.arc_draining) {
        fprintf(stderr, "btrc: ARC cleanup during active drain\n");
        exit(1);
    }
    __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
    __btrc_collecting = 0;
#ifdef __BTRC_ARC_BIASED
    for (unsigned int blk = 0u; blk < __BTRC_ARC_BIAS_BLOCKS; blk++) {
        __btrc_arc_bias_ctx_slot* table = __BTRC_AX(
            &__btrc_arc_shared.bias_tid_blocks[blk], NULL, memory_order_acq_rel);
        if (!table) continue;
        for (unsigned int idx = 0u; idx < __BTRC_ARC_BIAS_BLOCK_SIZE; idx++) {
            __btrc_arc_bias_ctx* ctx = __BTRC_AX(
                &table[idx], NULL, memory_order_acq_rel);
            if (!ctx) continue;
            __btrc_arc_bias_node* node = __BTRC_AX(
                &ctx->merge_head, NULL, memory_order_acq_rel);
            while (node) {
                __btrc_arc_bias_node* next = node->next;
                free(node);
                node = next;
            }
            if (blk == 0u && idx < __BTRC_ARC_BIAS_INLINE_SLOTS) {
                __BTRC_AS(&ctx->exited, 0, memory_order_release);
                ctx->tid = 0u;
            } else {
                free(ctx);
            }
        }
        if (blk != 0u) free(table);
    }
    __btrc_tls.arc_bias_ctx = NULL;
    __btrc_tls.arc_bias_tag = 0u;
    __BTRC_AS(&__btrc_arc_shared.bias_next_tid, 0u, memory_order_release);
#if defined(PTHREAD_ONCE_INIT)
    if (__BTRC_AX(&__btrc_arc_shared.bias_key_state, 0, memory_order_acq_rel) == 2)
        (void)pthread_key_delete(__btrc_arc_shared.bias_exit_key);
#endif
#endif
    __btrc_arc_unlock_raw();
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_state_cleanup */
/* btrc-runtime-helper:begin __btrc_program_cycle_boundary */
/* The drain at each exit of a program entry. It has its own name so the
 * optimizer can delete it when the program releases no cyclable value. */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_program_cycle_boundary(void) {
    __btrc_arc_drain_deferred(0);
}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_program_cycle_boundary(void) {
    (void)__btrc_flush_cycles();
}
#endif
/* btrc-runtime-helper:end __btrc_program_cycle_boundary */
/* btrc-runtime-helper:begin __btrc_arc_retain_local */
/* Non-atomic fast-path retain for acyclic objects proven thread-local by
 * Stage 5 escape analysis. Uses relaxed load/store (compiles to plain load,
 * add, store with no lock or atomic RMW) while keeping C11 _Atomic soundness. */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_retain_local(void* object) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_arc_header_of(object)->rc++;
    return 0;
#else
    __btrc_arc_validate_unlocked(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (__BTRC_AL(&header->state, memory_order_relaxed) != __BTRC_ARC_LIVE) {
        fprintf(stderr, "Unhandled exception: cannot retain destroying managed object\n");
        exit(1);
    }
    int prev = __BTRC_AL(&header->rc, memory_order_relaxed);
    if (prev == INT_MAX) {
        fprintf(stderr, "btrc: reference count overflow\n");
        exit(1);
    }
    __BTRC_AS(&header->rc, prev + 1, memory_order_relaxed);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_retain_local */
/* btrc-runtime-helper:begin __btrc_arc_release_acyclic_local */
/* Non-atomic fast-path release for acyclic objects proven thread-local by
 * Stage 5 escape analysis. Avoids mutator stripe fences and atomic RMWs. */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_release_acyclic_local(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)type;
    (void)__btrc_arc_type_of;
    if (--header->rc == 0) {
        __btrc_arc_enqueue_locked(object);
        __btrc_arc_drain_deferred(0);
    }
    return 0;
#else
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    __btrc_arc_validate_unlocked(object);
#ifdef __BTRC_ARC_BIASED
    if (__BTRC_AL(&header->bias_owner, memory_order_relaxed) != __BTRC_BIAS_UNCLAIMED) {
        __btrc_arc_bias_unbias_obj(object);
    }
#endif
    if (__BTRC_AL(&header->state, memory_order_relaxed) != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
    int prev_rc = __BTRC_AL(&header->rc, memory_order_relaxed);
    if (prev_rc <= 0) {
        fprintf(stderr, "btrc: reference count underflow\n");
        exit(1);
    }
#ifdef __BTRC_ARC_BIASED
    if (prev_rc == 1)
        __BTRC_AS(&header->bias_owner, __BTRC_BIAS_SHARED, memory_order_release);
#endif
    __BTRC_AS(&header->rc, prev_rc - 1, memory_order_relaxed);
    if (prev_rc == 1) {
        if (__BTRC_AL(&header->edge_rc, memory_order_relaxed) != 0
                || header->incoming != NULL) {
            fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
            exit(1);
        }
        if (__BTRC_AL(&header->in_suspects, memory_order_relaxed)) {
            __btrc_arc_suspect_lock();
            __btrc_forget_suspect(object);
            __btrc_arc_suspect_unlock();
        }
        __btrc_arc_enqueue_locked(object);
        __btrc_arc_drain_deferred(0);
    }
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release_acyclic_local */
/* btrc-runtime-helper:begin __btrc_arc_release_stack */
/* Synchronous release for stack-promoted non-escaping acyclic objects.
 * Never enqueues a stack address onto __btrc_tls.arc_deferred_head so the
 * object is always destroyed before its stack frame unwinds, even when called
 * dynamically during an outer ARC drain or topology guard. */
static __BTRC_ARC_NOINLINE int __btrc_arc_release_stack(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    header->rc--;
    int suppress_hook = header->suppress_hook;
    header->suppress_hook = 0;
    header->state = __BTRC_ARC_DESTROYING;
    char parked_error[sizeof __btrc_tls.error_msg];
    int has_parked = __btrc_tls.error_pending;
    if (has_parked) {
        memcpy(parked_error, __btrc_tls.error_msg, sizeof parked_error);
        __btrc_tls.error_pending = 0;
    }
    int prev_draining = __btrc_tls.arc_draining;
    if (!prev_draining) __btrc_tls.arc_draining = 1;
    if (runtime_type->hook && !suppress_hook)
        (void)runtime_type->guard(runtime_type->hook, object, NULL, 0);
    runtime_type->destroy(object);
    if (__btrc_tls.error_pending)
        __btrc_arc_raise_unlocked(runtime_type, __btrc_tls.error_msg);
    if (!prev_draining) __btrc_tls.arc_draining = 0;
    if (has_parked) {
        memcpy(__btrc_tls.error_msg, parked_error, sizeof parked_error);
        __btrc_tls.error_pending = 1;
    }
    if (!prev_draining && __btrc_tls.arc_topology_depth == 0)
        __btrc_arc_drain_deferred(0);
    return 0;
#else
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const __btrc_arc_type* runtime_type = __btrc_arc_type_of(object, type);
    if (!runtime_type || !runtime_type->destroy) {
        fprintf(stderr, "btrc: untyped managed release\n");
        exit(1);
    }
    __btrc_arc_validate_unlocked(object);
#ifdef __BTRC_ARC_BIASED
    if (__BTRC_AL(&header->bias_owner, memory_order_relaxed) != __BTRC_BIAS_UNCLAIMED) {
        __btrc_arc_bias_unbias_obj(object);
    }
    __BTRC_AS(&header->bias_owner, __BTRC_BIAS_SHARED, memory_order_release);
#endif
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) {
        fprintf(stderr, "btrc: release of non-live managed object\n");
        exit(1);
    }
#ifdef BTRC_SINGLE_THREADED
    int prev_rc = header->rc--;
#else
    int prev_rc = __BTRC_AFS(&header->rc, 1, memory_order_acq_rel);
#endif
    if (prev_rc != 1) {
        fprintf(stderr, prev_rc <= 0
                ? "btrc: reference count underflow\n"
                : "btrc: stack-promoted object retained past frame exit\n");
        exit(1);
    }
    if (__BTRC_AL(&header->edge_rc, memory_order_acquire) != 0
            || header->incoming != NULL) {
        fprintf(stderr, "btrc: terminal object retained an incoming edge\n");
        exit(1);
    }
    if (__BTRC_AL(&header->in_suspects, memory_order_acquire)) {
        __btrc_arc_suspect_lock();
        __btrc_forget_suspect(object);
        __btrc_arc_suspect_unlock();
    }
    int suppress_hook = header->suppress_hook;
    header->suppress_hook = 0;
    __BTRC_AS(&header->live_witness, NULL, memory_order_relaxed);
    __BTRC_AS(&header->state, __BTRC_ARC_DESTROYING, memory_order_release);
#ifndef BTRC_SINGLE_THREADED
    for (unsigned int spins = 0u; __BTRC_AL(&header->pin_lock, memory_order_acquire) != 0u;)
        __btrc_arc_lock_backoff(&spins);
#endif
    char parked_error[sizeof __btrc_tls.error_msg];
    int has_parked = __btrc_tls.error_pending;
    parked_error[0] = '\0';
    if (has_parked) {
        memcpy(parked_error, __btrc_tls.error_msg, sizeof parked_error);
        __btrc_tls.error_pending = 0;
    }
    int prev_draining = __btrc_tls.arc_draining;
#ifndef BTRC_SINGLE_THREADED
    size_t stripe = 0;
#endif
    if (!prev_draining) {
#ifndef BTRC_SINGLE_THREADED
        stripe = __btrc_arc_my_stripe();
        __BTRC_AFA(
            &__btrc_arc_shared.stripes[stripe].drains, 1, memory_order_relaxed);
#endif
        __btrc_tls.arc_draining = 1;
    }
    if (runtime_type->hook && !suppress_hook)
        (void)runtime_type->guard(runtime_type->hook, object, NULL, 0);
    runtime_type->destroy(object);
    if (__btrc_tls.error_pending)
        __btrc_arc_raise_unlocked(runtime_type, __btrc_tls.error_msg);
    if (!prev_draining) {
        __btrc_tls.arc_draining = 0;
#ifndef BTRC_SINGLE_THREADED
        if (__BTRC_AFS(
                &__btrc_arc_shared.stripes[stripe].drains, 1, memory_order_release) <= 0) {
            fprintf(stderr, "btrc: invalid ARC drain count\n");
            exit(1);
        }
#endif
    }
    if (has_parked) {
        memcpy(__btrc_tls.error_msg, parked_error, sizeof parked_error);
        __btrc_tls.error_pending = 1;
    }
    if (!prev_draining && __btrc_tls.arc_topology_depth == 0)
        __btrc_arc_drain_deferred(0);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release_stack */
/* Display frames tell the collector when it must not pause the process. A
 * collection that falls due inside a frame runs when the outermost frame
 * ends, after the frame is presented, or at __btrc_arc_collect_idle. */
/* btrc-runtime-helper:begin __btrc_arc_frame_begin */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_frame_begin(void) {}
#elif defined(BTRC_SINGLE_THREADED)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_frame_begin(void) { __btrc_arc_frame_depth++; }
#else
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_frame_begin(void) {
    __BTRC_AFA(&__btrc_arc_frame_depth, 1, memory_order_seq_cst);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_frame_begin */
/* btrc-runtime-helper:begin __btrc_arc_frame_end */
/* Target time for collection after a frame, in microseconds. */
#define __BTRC_ARC_FRAME_SLICE_US 200
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_frame_end(void) {}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_frame_end(void) {
#ifdef BTRC_SINGLE_THREADED
    int depth = __btrc_arc_frame_depth--;
#else
    int depth = __BTRC_AFS(&__btrc_arc_frame_depth, 1, memory_order_acq_rel);
#endif
    if (depth <= 0) {
        fprintf(stderr, "btrc: display frame ended without a begin\n");
        exit(1);
    }
    if (depth == 1) {
#ifdef __BTRC_ARC_BIASED
        __btrc_arc_bias_ctx* bctx = (__btrc_arc_bias_ctx*)__btrc_tls.arc_bias_ctx;
        if (bctx && __BTRC_AL(&bctx->merge_head, memory_order_relaxed) != NULL)
            __btrc_arc_bias_drain_ctx(bctx);
#endif
        if (__BTRC_AL(&__btrc_arc_frame_collect_due, memory_order_acquire)
                || __btrc_arc_auto_cycles_due()) {
            __BTRC_AS(&__btrc_arc_frame_collect_due, 0, memory_order_release);
            __btrc_arc_drain_internal(1, __BTRC_ARC_FRAME_SLICE_US);
        }
    }
}
#endif
/* btrc-runtime-helper:end __btrc_arc_frame_end */
/* btrc-runtime-helper:begin __btrc_arc_collect_idle */
/* Collects cycles outside display frames and returns the number of queued
 * candidates. The target is `budget_us` microseconds (0 for no limit). */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_collect_idle(int budget_us) {
    (void)budget_us;
    __btrc_arc_drain_deferred(0);
    return 0;
}
#else
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_collect_idle(int budget_us) {
#ifdef __BTRC_ARC_BIASED
    {
        __btrc_arc_bias_ctx* bctx = (__btrc_arc_bias_ctx*)__btrc_tls.arc_bias_ctx;
        if (bctx && __BTRC_AL(&bctx->merge_head, memory_order_relaxed) != NULL)
            __btrc_arc_bias_drain_ctx(bctx);
    }
#endif
    if (__BTRC_AL(&__btrc_arc_frame_depth, memory_order_acquire) == 0) {
        __BTRC_AS(&__btrc_arc_frame_collect_due, 0, memory_order_release);
        __btrc_arc_drain_internal(1, budget_us);
    } else if (__BTRC_AL(&__btrc_suspect_count_atomic, memory_order_acquire) > 0) {
        __BTRC_AS(&__btrc_arc_frame_collect_due, 1, memory_order_release);
    }
    return __BTRC_AL(&__btrc_suspect_count_atomic, memory_order_acquire);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_collect_idle */
/* btrc-runtime-helper:begin __btrc_arc_replace_edge_acyclic_checked */
static __BTRC_ARC_NOINLINE int __btrc_arc_replace_edge_acyclic_checked(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt, int recoverable) {
    if (!slot_storage || !access || !owner) {
        fprintf(stderr, "btrc: managed edge replacement requires a slot and owner\n");
        exit(1);
    }
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)fallback;
    void* object = access(slot_storage, NULL, NULL, 0);
    if (recoverable && replacement) {
        if (__btrc_arc_header_of(owner)->state != __BTRC_ARC_LIVE
                || __btrc_arc_header_of(replacement)->state != __BTRC_ARC_LIVE)
            return -1;
    }
    if (object == replacement) {
        if (replacement && adopt) __btrc_arc_release_acyclic(replacement, fallback);
        return 0;
    }
    (void)access(slot_storage, object, replacement, 1);
    if (replacement && !adopt) __btrc_arc_header_of(replacement)->rc++;
    if (object) __btrc_arc_release_acyclic(object, fallback);
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    if (__btrc_arc_shutdown) {
        fprintf(stderr, "btrc: ARC operation after shutdown\n");
        exit(1);
    }
    void* object = access(slot_storage, NULL, NULL, 0);
    __btrc_arc_header* owner_header = __btrc_arc_header_of(owner);
    __btrc_arc_validate(owner);
    const __btrc_arc_type* error_type = owner_header->type;
    int owner_state = owner_header->state;
    int invalid_publication = replacement && owner_state != __BTRC_ARC_LIVE;
    if (replacement) {
        __btrc_arc_validate(replacement);
        if (__btrc_arc_header_of(replacement)->state != __BTRC_ARC_LIVE) {
            invalid_publication = 1;
            error_type = __btrc_arc_header_of(replacement)->type;
        }
    }
    if (invalid_publication) {
        if (recoverable) return -1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    if (!replacement && owner_state != __BTRC_ARC_LIVE
            && owner_state != __BTRC_ARC_DESTROYING) {
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    if (object == replacement) {
        if (replacement && adopt) __btrc_arc_release_acyclic(replacement, fallback);
        return 0;
    }
    if (access(slot_storage, object, replacement, 1) != object) {
        fprintf(stderr, "btrc: managed edge changed during transaction\n");
        exit(1);
    }
    if (replacement) {
        __btrc_arc_header* next = __btrc_arc_header_of(replacement);
        if (adopt) {
            if (next->edge_rc < 0 || next->edge_rc == INT_MAX || next->edge_rc >= next->rc) {
                fprintf(stderr, "btrc: invalid owned-edge adoption\n");
                exit(1);
            }
            next->edge_rc++;
            if (next->edge_rc == next->rc && (next->witness_root & 1u)) {
                next->witness_root &= (unsigned char)~1u;
                __btrc_arc_bump_epoch();
            }
        } else {
            if (next->rc == INT_MAX || next->edge_rc == INT_MAX) {
                fprintf(stderr, "btrc: reference count overflow\n");
                exit(1);
            }
            next->rc++;
            next->edge_rc++;
        }
        __btrc_arc_validate(replacement);
    }
    if (object) {
        __btrc_arc_header* old_hdr = __btrc_arc_header_of(object);
        if (old_hdr->edge_rc <= 0) {
            fprintf(stderr, "btrc: owned edge count underflow\n");
            exit(1);
        }
        old_hdr->edge_rc--;
        __btrc_arc_release_acyclic(object, fallback);
    }
    return 0;
#else
    __btrc_tls_record* tls = &__btrc_tls;
    size_t stripe = __btrc_arc_stripe_for(tls);
    __btrc_arc_mutator_enter(stripe);
    size_t slot_s = __btrc_arc_slot_stripe((const void*)slot_storage);
    __btrc_arc_slot_lock(slot_s);
    void* object = access(slot_storage, NULL, NULL, 0);
    __btrc_arc_header* owner_header = __btrc_arc_header_of(owner);
    __btrc_arc_validate_unlocked(owner);
    const __btrc_arc_type* error_type = owner_header->type;
    int owner_state = __BTRC_AL(&owner_header->state, memory_order_acquire);
    int invalid_publication = replacement && owner_state != __BTRC_ARC_LIVE;
    if (replacement) {
        __btrc_arc_validate_unlocked(replacement);
        if (__BTRC_AL(&__btrc_arc_header_of(replacement)->state, memory_order_acquire)
                != __BTRC_ARC_LIVE) {
            invalid_publication = 1;
            error_type = __btrc_arc_header_of(replacement)->type;
        }
    }
    if (invalid_publication) {
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        if (recoverable) return -1;
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    if (!replacement && owner_state != __BTRC_ARC_LIVE
            && owner_state != __BTRC_ARC_DESTROYING) {
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        __btrc_arc_raise_unlocked(
            error_type, "cannot retain destroying managed object");
        return -1;
    }
    if (object == replacement) {
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        if (replacement && adopt) __btrc_arc_release_acyclic(replacement, fallback);
        return 0;
    }
    if (access(slot_storage, object, replacement, 1) != object) {
        __btrc_arc_slot_unlock(slot_s);
        __btrc_arc_mutator_leave(stripe);
        fprintf(stderr, "btrc: managed edge changed during transaction\n");
        exit(1);
    }
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx* exited_repl = NULL;
#endif
    if (replacement) {
        __btrc_arc_header* next = __btrc_arc_header_of(replacement);
        if (adopt) {
#ifdef __BTRC_ARC_BIASED
            int cur_erc = __BTRC_AL(&next->edge_rc, memory_order_relaxed);
            int cur_rc = __BTRC_AL(&next->rc, memory_order_acquire);
            if (cur_erc >= cur_rc) {
                __btrc_arc_obj_lock(replacement);
                unsigned int rbo = __btrc_arc_bias_unbias_locked(replacement);
                cur_rc = __BTRC_AL(&next->rc, memory_order_acquire);
                if (rbo != __BTRC_BIAS_SHARED && cur_erc + 1 >= cur_rc && !next->bias_queued) {
                    exited_repl = __btrc_arc_bias_queue_merge_locked(
                        replacement, rbo >> 2, __btrc_arc_bias_drop_acyclic);
                }
                __btrc_arc_obj_unlock(replacement);
            }
#endif
            int prev_erc = __BTRC_AFA(&next->edge_rc, 1, memory_order_seq_cst);
            if (prev_erc < 0 || prev_erc == INT_MAX) {
                fprintf(stderr, "btrc: invalid owned-edge adoption\n");
                exit(1);
            }
            if ((__BTRC_AL(&next->witness_root, memory_order_seq_cst) & 1u)
                    && prev_erc + 1 >= __BTRC_AL(&next->rc, memory_order_acquire)) {
                __BTRC_AFN(&next->witness_root, (unsigned char)~1u, memory_order_relaxed);
                __btrc_arc_bump_epoch();
            }
        } else {
            int prev_rc = __BTRC_AFA(&next->rc, 1, memory_order_relaxed);
            if (prev_rc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
            int prev_erc = __BTRC_AFA(&next->edge_rc, 1, memory_order_release);
            if (prev_erc == INT_MAX) { fprintf(stderr, "btrc: reference count overflow\n"); exit(1); }
        }
        __btrc_arc_validate_unlocked(replacement);
    }
    if (object) {
        __btrc_arc_header* old_hdr = __btrc_arc_header_of(object);
        int prev_erc = __BTRC_AFS(&old_hdr->edge_rc, 1, memory_order_seq_cst);
        if (prev_erc <= 0) {
            fprintf(stderr, "btrc: owned edge count underflow\n");
            exit(1);
        }
    }
    __btrc_arc_slot_unlock(slot_s);
    __btrc_arc_mutator_leave(stripe);
#ifdef __BTRC_ARC_BIASED
    if (exited_repl) __btrc_arc_bias_drain_ctx(exited_repl);
#endif
    if (object) __btrc_arc_release_acyclic(object, fallback);
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_arc_replace_edge_acyclic_checked */
/* btrc-runtime-helper:begin __btrc_arc_replace_edge_acyclic */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_replace_edge_acyclic(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt) {
    return __btrc_arc_replace_edge_acyclic_checked(
        slot_storage, access, replacement, owner, fallback, adopt, 0);
}
/* btrc-runtime-helper:end __btrc_arc_replace_edge_acyclic */
/* btrc-runtime-helper:begin __btrc_arc_try_replace_edge_acyclic */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_try_replace_edge_acyclic(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt) {
    if (__btrc_arc_replace_edge_acyclic_checked(
            slot_storage, access, replacement, owner, fallback, adopt, 1) < 0) {
        __btrc_error_raise("cannot retain destroying managed object");
        return -1;
    }
    return 0;
}
/* btrc-runtime-helper:end __btrc_arc_try_replace_edge_acyclic */
/* btrc-runtime-helper:begin __btrc_arc_abandon_acyclic */
static __BTRC_ARC_BIAS_COLD void __btrc_arc_abandon_acyclic(void* object) {
    if (!object) return;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#if defined(BTRC_SINGLE_THREADED)
    header->suppress_hook = 1;
#else
    __btrc_arc_obj_lock(object);
    header->suppress_hook = 1;
    __btrc_arc_obj_unlock(object);
#endif
    __btrc_arc_release_acyclic(object, NULL);
}
/* btrc-runtime-helper:end __btrc_arc_abandon_acyclic */
