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
typedef BtrcCycleIncoming __btrc_arc_incoming;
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
typedef void (*__btrc_destroy_fn)(void*);
typedef void* (*__btrc_arc_slot_access_fn)(
    volatile void*, void*, void*, int);
typedef void (*__btrc_field_visit_fn)(
    volatile void*, __btrc_arc_slot_access_fn,
    const __btrc_arc_type*, void*);
typedef void (*__btrc_visit_fn)(
    void*, __btrc_field_visit_fn, void*);
typedef struct {
    __btrc_visit_fn visit;
    __btrc_destroy_fn destroy;
} __btrc_cycle_callbacks;
typedef void (*__btrc_hook_fn)(void*);
typedef int (*__btrc_hook_guard_fn)(
    __btrc_hook_fn, void*, char*, size_t);
typedef void (*__btrc_raise_fn)(const char*);
typedef BtrcInterfaceEntry __btrc_interface_entry;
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
    return type ? __btrc_interface_lookup(type->interfaces, type->interface_count, name) : NULL;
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
/* btrc-runtime-helper:begin __btrc_cycle_ref_bias_state */
#ifdef __BTRC_ARC_BIASED
static inline unsigned int __btrc_cycle_ref_bias_state(void* object) {
    unsigned int owner = __btrc_cycle_bias_load(object);
    return owner == __BTRC_BIAS_SHARED ? 0u : owner & __BTRC_BIAS_STATE_MASK;
}
#else
#define __btrc_cycle_ref_bias_state(object) ((void)(object), 0u)
#endif
/* btrc-runtime-helper:end __btrc_cycle_ref_bias_state */
/* btrc-runtime-helper:begin __btrc_arc_validate */
/* Header checks run only under sanitizers or explicit ARC diagnostics. */
#if defined(BTRC_ARC_CHECKS) || defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_THREAD__)
#define __BTRC_ARC_CHECKS 1
#elif defined(__has_feature)
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#define __BTRC_ARC_CHECKS 1
#endif
#endif
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_arc_check_header(object, locked) ((void)(object))
#elif !defined(__BTRC_ARC_CHECKS)
#define __btrc_arc_check_header(object, locked) ((void)__btrc_cycle_ref_validate, (void)(object))
#else
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_check_header(void* object, int locked) {
    if (!object) return;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int state = __BTRC_AL(&header->state, memory_order_acquire);
    const __btrc_arc_type* type = header->type;
    __btrc_cycle_ref_validate(object, locked, state == __BTRC_ARC_LIVE,
        state == __BTRC_ARC_QUEUED, state == __BTRC_ARC_DESTROYING,
        &header->deferred_next, &header->suppress_hook,
        type && type->destroy, type && type->hook, type && type->guard, type && type->raise);
}
#endif
#define __btrc_arc_validate(object) __btrc_arc_check_header((object), 1)
/* btrc-runtime-helper:end __btrc_arc_validate */
/* btrc-runtime-helper:begin __btrc_arc_validate_unlocked */
#define __btrc_arc_validate_unlocked(object) __btrc_arc_check_header((object), 0)
/* btrc-runtime-helper:end __btrc_arc_validate_unlocked */
/* btrc-runtime-helper:begin __btrc_suspect_state */
/* ARC cycle detection: suspect buffer */
static __BTRC_ARC_BIAS_UNUSED BtrcCycleSuspects __btrc_suspects;
static __BTRC_ARC_BIAS_UNUSED BtrcCycleIndex __btrc_suspect_index;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_suspect_count_atomic = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(unsigned long long) __btrc_s_adds = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(unsigned long long) __btrc_s_last = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(unsigned long long) __btrc_cycle_collections_atomic = 0;
#ifdef __BTRC_ARC_BIASED
static __BTRC_ARC_BIAS_UNUSED BtrcCycleOwners __btrc_suspect_owners;
static __BTRC_ARC_BIAS_UNUSED BtrcCycleOwner __btrc_unbound_suspects;
#endif
/* btrc-runtime-helper:end __btrc_suspect_state */
/* btrc-runtime-helper:begin __btrc_cycle_additions */
#define __btrc_cycle_additions() __BTRC_AL(&__btrc_s_adds, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_additions */
/* btrc-runtime-helper:begin __btrc_cycle_collections */
#define __btrc_cycle_collections() __BTRC_AL(&__btrc_cycle_collections_atomic, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_collections */
/* btrc-runtime-helper:begin __btrc_cycle_candidates */
static inline int __btrc_cycle_candidates(int acquire) {
    return acquire ? __BTRC_AL(&__btrc_suspect_count_atomic, memory_order_acquire)
                   : __BTRC_AL(&__btrc_suspect_count_atomic, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_candidates */
/* btrc-runtime-helper:begin __btrc_arc_auto_cycles_due */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_arc_auto_cycles_due() (0)
#else
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_auto_cycles_due(void) {
    int n = __btrc_cycle_candidates(0);
    if (n <= 0) return 0;
    unsigned long long added = __btrc_cycle_additions();
    return __btrc_cycle_due(n, added, __BTRC_AL(&__btrc_s_last, memory_order_acquire));
}
#endif
/* btrc-runtime-helper:end __btrc_arc_auto_cycles_due */
/* btrc-runtime-helper:begin __btrc_cycle_suspect_external */
static inline int __btrc_cycle_suspect_external(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef __BTRC_ARC_BIASED
    unsigned int bias = __BTRC_AL(&header->bias_owner, memory_order_acquire);
    if (bias != __BTRC_BIAS_SHARED && bias != __BTRC_BIAS_UNCLAIMED) return 1;
#endif
    return __BTRC_AL(&header->rc, memory_order_acquire)
        > __BTRC_AL(&header->edge_rc, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_cycle_suspect_external */
/* btrc-runtime-helper:begin __btrc_cycle_trace_descriptor */
static inline const void* __btrc_cycle_trace_descriptor(void* object, const void* fallback, int require_visit) {
    const __btrc_arc_type* type = __btrc_arc_type_of(object, fallback);
    return type && type->destroy && (!require_visit || type->visit) ? type : NULL;
}
/* btrc-runtime-helper:end __btrc_cycle_trace_descriptor */
/* btrc-runtime-helper:begin __btrc_cycle_suspect_store */
static inline void __btrc_cycle_suspect_store(int row, const void* descriptor, void* owner) {
    const __btrc_arc_type* type = descriptor;
    __btrc_cycle_callbacks* callbacks = (__btrc_cycle_callbacks*)__btrc_suspects.callbacks;
    callbacks[row] = (__btrc_cycle_callbacks){type->visit, type->destroy};
#ifdef __BTRC_ARC_BIASED
    __btrc_suspect_owners.links = (BtrcCycleLink*)__btrc_suspects.links;
    __btrc_cycle_owner_push(&__btrc_suspect_owners,
        owner ? owner : &__btrc_unbound_suspects, row);
#else
    (void)owner;
    (void)__btrc_cycle_owner_push;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_suspect_store */
/* btrc-runtime-helper:begin __btrc_cycle_publish_membership */
static inline void __btrc_cycle_publish_membership(void* object, int member, int count) {
    __BTRC_AS(&__btrc_arc_header_of(object)->in_suspects, (unsigned char)member, memory_order_release);
    if (member) {
#ifdef BTRC_SINGLE_THREADED
        __btrc_s_adds++;
#else
        __BTRC_AFA(&__btrc_s_adds, 1ULL, memory_order_release);
#endif
    }
    __BTRC_AS(&__btrc_suspect_count_atomic, count, memory_order_release);
}
/* btrc-runtime-helper:end __btrc_cycle_publish_membership */
/* btrc-runtime-helper:begin __btrc_suspect_locked */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_suspect_locked(obj, visit, destroy) \
    ((void)(obj), (void)(visit), (void)(destroy), \
        (void)__btrc_safe_realloc, (void)__btrc_arc_type_of)
#else
static __BTRC_ARC_BIAS_COLD void __btrc_suspect_locked_owned(void* obj, __btrc_visit_fn visit,
                           __btrc_destroy_fn destroy, BtrcCycleOwner* owner) {
    const __btrc_arc_type fallback = {.visit = visit, .destroy = destroy};
    size_t link_width = 0;
#ifdef __BTRC_ARC_BIASED
    link_width = sizeof(BtrcCycleLink);
#endif
    __btrc_cycle_nominate(&__btrc_suspects, &__btrc_suspect_index, obj, &fallback, owner,
        sizeof(__btrc_cycle_callbacks), link_width);
}
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_suspect_locked(
        void* obj, __btrc_visit_fn visit, __btrc_destroy_fn destroy) {
    __btrc_suspect_locked_owned(obj, visit, destroy, NULL);
}
#endif
/* btrc-runtime-helper:end __btrc_suspect_locked */
/* btrc-runtime-helper:begin __btrc_cycle_suspect_owner */
static inline void* __btrc_cycle_suspect_owner(void) {
    __BTRC_AS(&__btrc_arc_shared.cycle_step, __btrc_arc_cycle_step, memory_order_release);
#ifdef __BTRC_ARC_BIASED
    return __btrc_arc_suspect_owner_self();
#else
    return NULL;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_suspect_owner */
/* btrc-runtime-helper:begin __btrc_cycle_suspect_shared */
static inline int __btrc_cycle_suspect_shared(void* object) {
#ifdef __BTRC_ARC_BIASED
    return __btrc_arc_bias_unbias_locked(object) == __BTRC_BIAS_SHARED;
#else
    (void)object;
    return 1;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_suspect_shared */
/* btrc-runtime-helper:begin __btrc_cycle_submit_locked */
static inline void __btrc_cycle_submit_locked(void* object, const void* fallback, void* owner) {
    const __btrc_cycle_callbacks* callbacks = fallback;
    __btrc_arc_suspect_lock();
    __btrc_suspect_locked_owned(object, callbacks->visit, callbacks->destroy, owner);
    __btrc_arc_suspect_unlock();
}
/* btrc-runtime-helper:end __btrc_cycle_submit_locked */
/* btrc-runtime-helper:begin __btrc_suspect */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_suspect(
        void* obj, __btrc_visit_fn visit, __btrc_destroy_fn destroy) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)obj; (void)visit; (void)destroy;
#else
    const __btrc_cycle_callbacks callbacks = {visit, destroy};
    __btrc_cycle_submit(obj, &callbacks, &__btrc_tls.arc_topology_depth);
#endif
}
/* btrc-runtime-helper:end __btrc_suspect */
/* btrc-runtime-helper:begin __btrc_cycle_pause */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_pause(void) {
#ifndef BTRC_SINGLE_THREADED
#if defined(__aarch64__) || defined(__arm__)
    __asm__ __volatile__("yield" ::: "memory");
#elif (defined(__x86_64__) || defined(__i386__)) && (defined(__GNUC__) || defined(__clang__))
    __asm__ __volatile__("pause" ::: "memory");
#endif
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_pause */
/* btrc-runtime-helper:begin __btrc_cycle_wait_host */
#ifndef BTRC_SINGLE_THREADED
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
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_wait_host(int ns) {
#if defined(BTRC_SINGLE_THREADED) || defined(BTRC_FREESTANDING)
    (void)ns;
    __btrc_cycle_pause();
    return 0;
#elif defined(_WIN32)
    if (!ns) { (void)SwitchToThread(); return 1; }
    Sleep(1u);
    return 0;
#else
    if (!ns) { (void)sched_yield(); return 1; }
#if defined(CLOCK_REALTIME)
    struct timespec req = { .tv_sec = 0, .tv_nsec = ns };
    (void)nanosleep(&req, NULL);
    return 1;
#else
    (void)sched_yield();
    return 0;
#endif
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_wait_host */
/* btrc-runtime-helper:begin __btrc_cycle_bias_load */
_Static_assert(__BTRC_BIAS_UNCLAIMED == 0u && __BTRC_BIAS_OWNED == 1u
    && __BTRC_BIAS_MERGING == 2u && __BTRC_BIAS_CLAIMING == 3u
    && __BTRC_BIAS_STATE_MASK == 3u, "ARC bias tag layout");
static inline unsigned int __btrc_cycle_bias_load(void* header) {
    return __BTRC_AL(&((__btrc_arc_header*)header)->bias_owner, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_cycle_bias_load */
/* btrc-runtime-helper:begin __btrc_cycle_bias_exchange */
static inline int __btrc_cycle_bias_exchange(void* header, unsigned int expected, unsigned int desired) {
    return __BTRC_ACASS(&((__btrc_arc_header*)header)->bias_owner, &expected, desired,
        memory_order_acq_rel, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_cycle_bias_exchange */
/* btrc-runtime-helper:begin __btrc_cycle_host_state */
/* Striped snapshot gate + per-object locks (order: gate < slot < obj < suspect). */
#if defined(UINTPTR_MAX) && UINTPTR_MAX == 0xFFFFFFFFFFFFFFFFULL
_Static_assert(sizeof(__btrc_arc_header) == 64, "btrc ARC header must remain 64 bytes");
#endif
#define __BTRC_ARC_STRIPE_COUNT 64
#define __BTRC_ARC_SLOT_LOCK_STRIPES 512
#define __BTRC_ARC_OBJ_LOCK_BIT ((unsigned short)0x8000u)
#define __BTRC_ARC_PIN_MASK ((unsigned short)0x7FFFu)

typedef int (*__btrc_arc_cycle_step_fn)(BtrcCycleDrain*);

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
#define __btrc_arc_drain_all_mutators() ((void)0)
#define __btrc_arc_any_topology_active() (__btrc_tls.arc_topology_depth > 0)

#define __btrc_arc_suspect_lock() ((void)0)
#define __btrc_arc_suspect_unlock() ((void)0)
#define __btrc_arc_slot_stripe(ptr) ((void)(ptr), (size_t)0)
#define __btrc_arc_slot_lock(stripe) ((void)(stripe))
#define __btrc_arc_slot_unlock(stripe) ((void)(stripe))
#define __btrc_arc_obj_lock(object) ((void)(object))
#define __btrc_arc_obj_unlock(object) ((void)(object))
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
_Static_assert(__BTRC_ARC_BIAS_BLOCK_SIZE == 256u, "CyclePolicy bias page layout");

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
    BtrcCycleOwner suspects;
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
#endif
/* btrc-runtime-helper:end __btrc_cycle_host_state */
/* btrc-runtime-helper:begin __btrc_cycle_host_try */
static inline int __btrc_cycle_host_try(void* word, int pinned) {
#ifdef BTRC_SINGLE_THREADED
    (void)word; (void)pinned; return 1;
#else
    if (pinned)
        return !(__BTRC_AFO((_Atomic unsigned short*)word,
            __BTRC_ARC_OBJ_LOCK_BIT, memory_order_acquire) & __BTRC_ARC_OBJ_LOCK_BIT);
    return !__BTRC_AX((_Atomic int*)word, 1, memory_order_acquire);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_host_try */
/* btrc-runtime-helper:begin __btrc_cycle_host_held */
static inline int __btrc_cycle_host_held(void* word, int pinned) {
#ifdef BTRC_SINGLE_THREADED
    (void)word; (void)pinned; return 0;
#else
    if (pinned)
        return __BTRC_AL((_Atomic unsigned short*)word, memory_order_relaxed) & __BTRC_ARC_OBJ_LOCK_BIT;
    return __BTRC_AL((_Atomic int*)word, memory_order_relaxed);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_host_held */
/* btrc-runtime-helper:begin __btrc_cycle_host_next_stripe */
#ifdef BTRC_SINGLE_THREADED
#define __btrc_cycle_host_next_stripe() 0u
#else
#define __btrc_cycle_host_next_stripe() \
    __BTRC_AFA(&__btrc_arc_shared.next_stripe, 1u, memory_order_seq_cst)
#endif
/* btrc-runtime-helper:end __btrc_cycle_host_next_stripe */
/* btrc-runtime-helper:begin __btrc_cycle_host_waiting */
static inline int __btrc_cycle_host_waiting(size_t index, int topology) {
#ifdef BTRC_SINGLE_THREADED
    (void)index; (void)topology; return 0;
#else
    __btrc_arc_stripe* stripe = &__btrc_arc_shared.stripes[index];
    return __BTRC_AL(topology ? &stripe->topo_entering : &stripe->active, memory_order_seq_cst);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_host_waiting */
/* btrc-runtime-helper:begin __btrc_cycle_host_topology */
#ifdef BTRC_SINGLE_THREADED
#define __btrc_cycle_host_topology(i) ((void)(i), 0)
#else
#define __btrc_cycle_host_topology(i) \
    __BTRC_AL(&__btrc_arc_shared.stripes[(i)].topology, memory_order_seq_cst)
#endif
/* btrc-runtime-helper:end __btrc_cycle_host_topology */
/* btrc-runtime-helper:begin __btrc_cycle_host_read_page */
#define __btrc_cycle_host_read_page(block) \
    __BTRC_AL(&__btrc_arc_shared.bias_tid_blocks[(block)], memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_host_read_page */
/* btrc-runtime-helper:begin __btrc_cycle_host_install_page */
static inline void* __btrc_cycle_host_install_page(unsigned int block, void* fresh) {
    __btrc_arc_bias_ctx_slot* expected = NULL;
    if (__BTRC_ACASS(&__btrc_arc_shared.bias_tid_blocks[block], &expected,
            (__btrc_arc_bias_ctx_slot*)fresh, memory_order_release, memory_order_acquire))
        return fresh;
    return expected;
}
/* btrc-runtime-helper:end __btrc_cycle_host_install_page */
/* btrc-runtime-helper:begin __btrc_cycle_host_read_context */
#define __btrc_cycle_host_read_context(table, i) \
    __BTRC_AL(&((__btrc_arc_bias_ctx_slot*)(table))[(i)], memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_host_read_context */
/* btrc-runtime-helper:begin __btrc_cycle_host_embedded */
#define __btrc_cycle_host_embedded(tid) ((void*)&__btrc_arc_shared.bias_inline_ctxs[(tid)])
/* btrc-runtime-helper:end __btrc_cycle_host_embedded */
/* btrc-runtime-helper:begin __btrc_cycle_host_prepare */
static inline void __btrc_cycle_host_prepare(void* context, unsigned int tid) {
    __btrc_arc_bias_ctx* ctx = context;
    ctx->tid = tid;
    ctx->suspects.context = ctx;
}
/* btrc-runtime-helper:end __btrc_cycle_host_prepare */
/* btrc-runtime-helper:begin __btrc_cycle_host_publish */
#define __btrc_cycle_host_publish(table, i, ctx) \
    __BTRC_AS(&((__btrc_arc_bias_ctx_slot*)(table))[(i)], (__btrc_arc_bias_ctx*)(ctx), memory_order_release)
/* btrc-runtime-helper:end __btrc_cycle_host_publish */
/* btrc-runtime-helper:begin __btrc_cycle_host_head */
#define __btrc_cycle_host_head(ctx) \
    __BTRC_AL(&((__btrc_arc_bias_ctx*)(ctx))->merge_head, memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_cycle_host_head */
/* btrc-runtime-helper:begin __btrc_cycle_host_detach */
#define __btrc_cycle_host_detach(ctx) \
    __BTRC_AX(&((__btrc_arc_bias_ctx*)(ctx))->merge_head, NULL, memory_order_seq_cst)
/* btrc-runtime-helper:end __btrc_cycle_host_detach */
/* btrc-runtime-helper:begin __btrc_cycle_host_drop */
static inline void* __btrc_cycle_host_drop(void* raw) {
    __btrc_arc_bias_node* node = raw;
    __btrc_arc_bias_node* next = node->next;
    void* object = node->obj;
    void (*drop)(void*) = node->drop;
    __btrc_storage_free(node);
    drop(object);
    return next;
}
/* btrc-runtime-helper:end __btrc_cycle_host_drop */
/* btrc-runtime-helper:begin __btrc_cycle_host_exited */
#define __btrc_cycle_host_exited(ctx) \
    __BTRC_AL(&((__btrc_arc_bias_ctx*)(ctx))->exited, memory_order_seq_cst)
/* btrc-runtime-helper:end __btrc_cycle_host_exited */
/* btrc-runtime-helper:begin __btrc_cycle_host_balance */
#define __btrc_cycle_host_balance(header, local) \
    __BTRC_AL(&((__btrc_arc_header*)(header))->biased_rc, (local) ? memory_order_relaxed : memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_host_balance */
/* btrc-runtime-helper:begin __btrc_cycle_host_transfer */
static inline void __btrc_cycle_host_transfer(void* raw, unsigned int count) {
    __btrc_arc_header* header = raw;
    __BTRC_AS(&header->biased_rc, 0u, memory_order_relaxed);
    __BTRC_AFA(&header->rc, (int)count, memory_order_acq_rel);
}
/* btrc-runtime-helper:end __btrc_cycle_host_transfer */
/* btrc-runtime-helper:begin __btrc_cycle_host_share */
#define __btrc_cycle_host_share(header, tag) \
    __BTRC_AS(&((__btrc_arc_header*)(header))->bias_owner, (tag), memory_order_release)
/* btrc-runtime-helper:end __btrc_cycle_host_share */
/* btrc-runtime-helper:begin __btrc_cycle_host_missing_owner */
#define __btrc_cycle_host_missing_owner() abort()
/* btrc-runtime-helper:end __btrc_cycle_host_missing_owner */
/* btrc-runtime-helper:begin __btrc_cycle_host_reserve */
static inline void __btrc_cycle_host_reserve(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    header->bias_queued = 1u;
    __BTRC_AFA(&header->rc, 1, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_host_reserve */
/* btrc-runtime-helper:begin __btrc_cycle_host_payload */
static inline void __btrc_cycle_host_payload(void* raw, void* object, const void* callback) {
    __btrc_arc_bias_node* node = raw;
    void (*const *drop)(void*) = callback;
    node->obj = object;
    node->drop = *drop;
}
/* btrc-runtime-helper:end __btrc_cycle_host_payload */
/* btrc-runtime-helper:begin __btrc_cycle_host_push */
static inline int __btrc_cycle_host_push(void* raw, void* entry, void** expected) {
    __btrc_arc_bias_ctx* ctx = raw;
    __btrc_arc_bias_node* node = entry;
    __btrc_arc_bias_node* head = *expected;
    node->next = head;
    if (__BTRC_ACASW(&ctx->merge_head, &head, node, memory_order_seq_cst, memory_order_relaxed))
        return 1;
    *expected = head;
    return 0;
}
/* btrc-runtime-helper:end __btrc_cycle_host_push */
/* btrc-runtime-helper:begin __btrc_arc_lock_state */
#ifndef BTRC_SINGLE_THREADED
#define __btrc_arc_lock_relax() __btrc_cycle_pause()
#define __btrc_arc_lock_backoff(spins) __btrc_cycle_lock_wait(spins)
#define __btrc_arc_spin_lock(word) __btrc_cycle_host_acquire((word), 0)

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_spin_unlock(_Atomic int* word) {
    __BTRC_AS(word, 0, memory_order_release);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_lock_raw(void) {
    __btrc_arc_spin_lock(&__btrc_arc_lock_word);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_unlock_raw(void) {
    __btrc_arc_spin_unlock(&__btrc_arc_lock_word);
}

#define __btrc_arc_my_stripe() \
    __btrc_cycle_host_stripe(&__btrc_tls.arc_stripe, __BTRC_ARC_STRIPE_COUNT - 1u)
#define __btrc_arc_cur_epoch() \
    (__BTRC_AL(&__btrc_arc_shared.live_epoch, memory_order_seq_cst) + 1ULL)
#define __btrc_arc_bump_epoch() \
    ((void)__BTRC_AFA(&__btrc_arc_shared.live_epoch, 1ULL, memory_order_seq_cst))
#define __btrc_arc_stripe_for(tls_ptr) \
    ((tls_ptr)->arc_stripe > 0 ? (size_t)((tls_ptr)->arc_stripe - 1) : __btrc_arc_my_stripe())
#define __btrc_arc_drain_all_mutators() \
    ((void)__btrc_cycle_host_sweep(__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_seq_cst), \
        __BTRC_ARC_STRIPE_COUNT, 0))
#define __btrc_arc_any_topology_active() \
    __btrc_cycle_host_sweep(__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_seq_cst), \
        __BTRC_ARC_STRIPE_COUNT, 1)

#define __btrc_arc_suspect_lock() \
    __btrc_arc_spin_lock(&__btrc_arc_shared.suspect_lock)
#define __btrc_arc_suspect_unlock() \
    __btrc_arc_spin_unlock(&__btrc_arc_shared.suspect_lock)
#define __btrc_arc_slot_stripe(ptr) \
    __btrc_cycle_slot_hash((uintptr_t)(ptr), __BTRC_ARC_SLOT_LOCK_STRIPES - 1)
#define __btrc_arc_slot_lock(stripe) \
    __btrc_arc_spin_lock(&__btrc_arc_shared.slot_locks[(stripe)].word)
#define __btrc_arc_slot_unlock(stripe) \
    __btrc_arc_spin_unlock(&__btrc_arc_shared.slot_locks[(stripe)].word)
#define __btrc_arc_obj_lock(object) \
    __btrc_cycle_host_acquire(&__btrc_arc_header_of(object)->pin_lock, 1)
#define __btrc_arc_obj_unlock(object) \
    ((void)__BTRC_AFN( \
        &__btrc_arc_header_of(object)->pin_lock, \
        __BTRC_ARC_PIN_MASK, memory_order_release))
#ifdef __BTRC_ARC_BIASED

static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_drain_ctx(__btrc_arc_bias_ctx* ctx) {
    __btrc_cycle_host_drain(ctx, 0);
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_poll_drain(__btrc_tls_record* tls) {
    __btrc_cycle_host_drain(tls->arc_bias_ctx, 1);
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
    if (tls->arc_retire_cleanup) tls->arc_retire_cleanup(1, 0, 1);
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
    unsigned int tag = __btrc_cycle_host_register(tid, __BTRC_ARC_BIAS_MAX_TIDS,
        __BTRC_ARC_BIAS_INLINE_SLOTS, __btrc_arc_shared.bias_block0,
        sizeof(__btrc_arc_bias_ctx_slot), sizeof(__btrc_arc_bias_ctx), &tls->arc_bias_ctx,
        __BTRC_BIAS_SHARED);
    tls->arc_bias_tag = tag;
#if defined(PTHREAD_ONCE_INIT)
    if (tag != __BTRC_BIAS_SHARED) {
        __btrc_arc_bias_ensure_pthread_key();
        if (__BTRC_AL(&__btrc_arc_shared.bias_key_state, memory_order_acquire) == 2)
            (void)pthread_setspecific(__btrc_arc_shared.bias_exit_key, tls->arc_bias_ctx);
    }
#endif
    return tag;
}

static inline __BTRC_ARC_BIAS_UNUSED BtrcCycleOwner* __btrc_arc_suspect_owner_self(void) {
    __btrc_tls_record* tls = &__btrc_tls;
    if (!tls->arc_bias_ctx && tls->arc_bias_tag != __BTRC_BIAS_SHARED)
        (void)__btrc_arc_bias_init_thread(tls);
    __btrc_arc_bias_ctx* ctx = (__btrc_arc_bias_ctx*)tls->arc_bias_ctx;
    return ctx ? &ctx->suspects : NULL;
}

static __BTRC_ARC_BIAS_COLD unsigned int __btrc_arc_bias_unbias_locked(void* object) {
    return __btrc_cycle_host_merge(__btrc_arc_header_of(object), __btrc_tls.arc_bias_tag,
        __BTRC_BIAS_SHARED, __BTRC_ARC_BIAS_MAX_TIDS);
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
    return __btrc_cycle_host_queue(object, owner_tid, __BTRC_ARC_BIAS_MAX_TIDS, &drop,
        sizeof(__btrc_arc_bias_node));
}
#endif
#endif
/* btrc-runtime-helper:end __btrc_arc_lock_state */
/* btrc-runtime-helper:begin __btrc_cycle_object_lock */
static inline void __btrc_cycle_object_lock(void* object) {
    __btrc_arc_obj_lock(object);
}
/* btrc-runtime-helper:end __btrc_cycle_object_lock */
/* btrc-runtime-helper:begin __btrc_arc_lock_objs */
static inline int __btrc_arc_lock_objs(void* a, void* b, void* c, void** locks) {
#ifdef BTRC_SINGLE_THREADED
    (void)a; (void)b; (void)c; (void)locks;
    return 0;
#else
    return __btrc_cycle_take_objects(a, b, c, locks);
#endif
}
static inline void __btrc_arc_unlock_objs(void** locks, int count) {
    __btrc_cycle_drop_objects(locks, count);
}
/* btrc-runtime-helper:end __btrc_arc_lock_objs */
/* btrc-runtime-helper:begin __btrc_arc_shutdown_state */
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_shutdown = 0;
/* btrc-runtime-helper:end __btrc_arc_shutdown_state */
/* btrc-runtime-helper:begin __btrc_arc_active_drains_state */
/* Per-stripe drain counts live in __btrc_arc_shared.stripes[i].drains. */
/* btrc-runtime-helper:end __btrc_arc_active_drains_state */
/* btrc-runtime-helper:begin __btrc_arc_snapshot_state */
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_snapshotting = 0;
/* btrc-runtime-helper:end __btrc_arc_snapshot_state */
/* btrc-runtime-helper:begin __btrc_cycle_mutator_claim */
static inline int __btrc_cycle_mutator_claim(size_t stripe) {
#ifdef BTRC_SINGLE_THREADED
    (void)stripe;
    return 1;
#else
    __BTRC_AFA(&__btrc_arc_shared.stripes[stripe].active, 1, memory_order_seq_cst);
    return !__BTRC_AL(&__btrc_arc_snapshotting, memory_order_seq_cst);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_mutator_claim */
/* btrc-runtime-helper:begin __btrc_cycle_mutator_release */
static inline void __btrc_cycle_mutator_release(size_t stripe) {
#ifdef BTRC_SINGLE_THREADED
    (void)stripe;
#else
    __BTRC_AFS(&__btrc_arc_shared.stripes[stripe].active, 1, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_mutator_release */
/* btrc-runtime-helper:begin __btrc_cycle_gate_active */
#define __btrc_cycle_gate_active() __BTRC_AL(&__btrc_arc_snapshotting, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_gate_active */
/* btrc-runtime-helper:begin __btrc_arc_mutation_lock */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_arc_mutator_enter(stripe) ((void)(stripe))
#define __btrc_arc_mutator_leave(stripe) ((void)(stripe))
#else
#define __btrc_arc_mutator_enter(stripe) __btrc_cycle_mutator_enter((stripe), __btrc_tls.arc_topology_depth)
#define __btrc_arc_mutator_leave(stripe) __btrc_cycle_mutator_leave((stripe), __btrc_tls.arc_topology_depth)
#endif
/* btrc-runtime-helper:end __btrc_arc_mutation_lock */
/* btrc-runtime-helper:begin __btrc_arc_topology_state */
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_topology_active = 0;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_topology_flush_pending = 0;
/* btrc-runtime-helper:end __btrc_arc_topology_state */
/* btrc-runtime-helper:begin __btrc_arc_topology_depth_state */
/* __btrc_tls.arc_topology_depth and __btrc_tls.arc_draining live in the thread-local record __btrc_tls. */
/* btrc-runtime-helper:end __btrc_arc_topology_depth_state */
/* btrc-runtime-helper:begin __btrc_cycle_gate_stopped */
#define __btrc_cycle_gate_stopped() __BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_gate_stopped */
/* btrc-runtime-helper:begin __btrc_cycle_gate_busy */
#define __btrc_cycle_gate_busy() __btrc_arc_snapshot_busy()
/* btrc-runtime-helper:end __btrc_cycle_gate_busy */
/* btrc-runtime-helper:begin __btrc_cycle_thread_stripe */
#define __btrc_cycle_thread_stripe() __btrc_arc_my_stripe()
/* btrc-runtime-helper:end __btrc_cycle_thread_stripe */
/* btrc-runtime-helper:begin __btrc_cycle_topology_waiting */
#define __btrc_cycle_topology_waiting() \
    (__BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_acquire) && !__btrc_tls.arc_draining)
/* btrc-runtime-helper:end __btrc_cycle_topology_waiting */
/* btrc-runtime-helper:begin __btrc_cycle_topology_claim */
static inline int __btrc_cycle_topology_claim(size_t stripe) {
#ifdef BTRC_SINGLE_THREADED
    (void)stripe;
    return 1;
#else
    /* A snapshot must see either this in-flight announcement or the
     * published topology count before the stripe can be observed idle. */
    __btrc_arc_stripe* participant = &__btrc_arc_shared.stripes[stripe];
    __BTRC_AFA(&participant->topo_entering, 1, memory_order_seq_cst);
    int entered = !__BTRC_AL(&__btrc_arc_snapshotting, memory_order_seq_cst)
        && !__BTRC_AL(&__btrc_arc_snapshot_pending, memory_order_seq_cst)
        && (!__BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_seq_cst) || __btrc_tls.arc_draining);
    if (entered) __BTRC_AFA(&participant->topology, 1, memory_order_seq_cst);
    __BTRC_AFS(&participant->topo_entering, 1, memory_order_release);
    return entered;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_topology_claim */
/* btrc-runtime-helper:begin __btrc_arc_topology_begin */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void* __btrc_arc_topology_begin(void) {
    __btrc_tls.arc_topology_depth++;
    return (void*)&__btrc_tls;
}
#else
static __BTRC_ARC_BIAS_UNUSED void* __btrc_arc_topology_begin(void) {
    __btrc_tls_record* tls = &__btrc_tls;
    void* token = (void*)&__btrc_arc_topology_active;
#ifdef BTRC_SINGLE_THREADED
    return __btrc_cycle_enter_topology(&tls->arc_topology_depth, token, 0);
#else
    return __btrc_cycle_enter_topology(&tls->arc_topology_depth, token, 1);
#endif
}
#endif
/* btrc-runtime-helper:end __btrc_arc_topology_begin */
/* btrc-runtime-helper:begin __btrc_cycle_topology_drop */
static inline int __btrc_cycle_topology_drop(void) {
#ifdef BTRC_SINGLE_THREADED
    return 1;
#else
    size_t stripe = __btrc_arc_my_stripe();
    return __BTRC_AFS(&__btrc_arc_shared.stripes[stripe].topology, 1, memory_order_seq_cst);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_topology_drop */
/* btrc-runtime-helper:begin __btrc_cycle_topology_flush */
#define __btrc_cycle_topology_flush() __BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_seq_cst)
/* btrc-runtime-helper:end __btrc_cycle_topology_flush */
/* btrc-runtime-helper:begin __btrc_arc_topology_leave */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_topology_leave(void* token) {
    return __btrc_cycle_leave_batch(&__btrc_tls.arc_topology_depth, token, &__btrc_tls.arc_deferred);
}
#else
static __BTRC_ARC_BIAS_UNUSED int __btrc_arc_topology_leave(void* token) {
    return __btrc_cycle_leave_topology(&__btrc_tls.arc_topology_depth, token,
        (void*)&__btrc_arc_topology_active, &__btrc_tls.arc_deferred);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_topology_leave */
/* btrc-runtime-helper:begin __btrc_arc_topology_cleanup */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_topology_cleanup(void* token) {
    int should_flush = __btrc_arc_topology_leave(token);
    __btrc_arc_drain_pending_abandons();
    if (should_flush == 1) (void)__btrc_flush_cycles();
    __btrc_arc_drain_deferred(0);
}
/* btrc-runtime-helper:end __btrc_arc_topology_cleanup */
/* btrc-runtime-helper:begin __btrc_arc_topology_complete */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_topology_complete(
        void* volatile* token_ref) {
    if (!token_ref || !*token_ref) return;
    void* token = *token_ref;
    *token_ref = NULL;
    __btrc_arc_topology_cleanup(token);
}
/* btrc-runtime-helper:end __btrc_arc_topology_complete */
/* btrc-runtime-helper:begin __btrc_arc_deferred_state */
/* Terminal work stays on the owning thread. An ordinary release drains
 * only the synchronous FIFO, never the remainder of a frame's garbage. */
static inline __BTRC_ARC_BIAS_UNUSED _Noreturn void __btrc_arc_raise_unlocked(
        const __btrc_arc_type* type, const char* message) {
    (void)type;
    fprintf(stderr, "Unhandled exception: %s\n", message);
    exit(1);
}

static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_enqueue_locked(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    header->state = __BTRC_ARC_QUEUED;
#else
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE
            || __BTRC_AL(&header->rc, memory_order_acquire) != 0
            || __BTRC_AL(&header->edge_rc, memory_order_acquire) != 0
            || header->incoming != NULL || header->deferred_next != NULL) {
        fprintf(stderr, "btrc: invalid ARC enqueue\n");
        exit(1);
    }
    __BTRC_AS(&header->live_witness, NULL, memory_order_relaxed);
    __BTRC_AS(&header->state, __BTRC_ARC_QUEUED, memory_order_release);
#endif
    void* previous = __btrc_cycle_enqueue(&__btrc_tls.arc_deferred, object);
    if (previous) __btrc_arc_header_of(previous)->deferred_next = object;
}
/* btrc-runtime-helper:end __btrc_arc_deferred_state */
/* btrc-runtime-helper:begin __btrc_arc_snapshot_gate_state */
/* Publish snapshot intent before waiting for topology owners. */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_arc_snapshot_pending = 0;
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_snapshot_busy(void) {
    return __BTRC_AL(&__btrc_arc_snapshot_pending, memory_order_acquire)
        || __BTRC_AL(&__btrc_arc_snapshotting, memory_order_acquire);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_snapshot_gate_state */
/* btrc-runtime-helper:begin __btrc_cycle_gate_lock */
#define __btrc_cycle_gate_lock() __btrc_arc_lock_raw()
/* btrc-runtime-helper:end __btrc_cycle_gate_lock */
/* btrc-runtime-helper:begin __btrc_cycle_snapshot_intent */
#define __btrc_cycle_snapshot_intent() __BTRC_AS(&__btrc_arc_snapshot_pending, 1, memory_order_seq_cst)
/* btrc-runtime-helper:end __btrc_cycle_snapshot_intent */
/* btrc-runtime-helper:begin __btrc_cycle_snapshot_publish */
static inline void __btrc_cycle_snapshot_publish(void) {
    __BTRC_AS(&__btrc_arc_snapshotting, 1, memory_order_seq_cst);
#ifndef BTRC_SINGLE_THREADED
    __BTRC_AS(&__btrc_arc_snapshot_pending, 0, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_snapshot_publish */
/* btrc-runtime-helper:begin __btrc_cycle_wait_mutators */
#define __btrc_cycle_wait_mutators() __btrc_arc_drain_all_mutators()
/* btrc-runtime-helper:end __btrc_cycle_wait_mutators */
/* btrc-runtime-helper:begin __btrc_arc_reverse_state */
/* Scratch state for exact reverse-root classification. */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED BtrcCyclePath __btrc_reverse_path;
static __BTRC_ARC_BIAS_UNUSED BtrcCycleIndex __btrc_reverse_seen;
static __BTRC_ARC_BIAS_UNUSED __BTRC_ARC_AT(int) __btrc_reverse_count = 0;
/* Queue index of the root the last search found, or -1. */
static __BTRC_ARC_BIAS_UNUSED int __btrc_reverse_live = -1;
#endif
/* btrc-runtime-helper:end __btrc_arc_reverse_state */
/* btrc-runtime-helper:begin __btrc_cycle_edge_witness */
static inline void* __btrc_cycle_edge_witness(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->live_witness, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_edge_witness */
/* btrc-runtime-helper:begin __btrc_cycle_store_witness */
static inline void __btrc_cycle_store_witness(void* object, void* owner) {
    __BTRC_AS(&__btrc_arc_header_of(object)->live_witness, owner, memory_order_release);
}
/* btrc-runtime-helper:end __btrc_cycle_store_witness */
/* btrc-runtime-helper:begin __btrc_cycle_expire_witness */
static inline void __btrc_cycle_expire_witness(void* object, int clear_epoch, int lost_edge) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (clear_epoch) __BTRC_AS(&header->live_epoch, 0ULL, memory_order_relaxed);
    if (lost_edge && (__BTRC_AL(&header->witness_root, memory_order_acquire) & 2u)) {
#ifdef BTRC_SINGLE_THREADED
        header->witness_root &= (unsigned char)~2u;
#else
        __BTRC_AFN(&header->witness_root, (unsigned char)~2u, memory_order_relaxed);
#endif
        __btrc_arc_bump_epoch();
    }
}
/* btrc-runtime-helper:end __btrc_cycle_expire_witness */
/* btrc-runtime-helper:begin __btrc_arc_register_incoming */
static __BTRC_ARC_BIAS_COLD void __btrc_arc_register_incoming(
        void* object, void* owner) {
    if (!__btrc_cycle_track_incoming(object, owner, 1)) return;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_tls_record* tls = &__btrc_tls;
    __btrc_cycle_register_incoming(object, owner, &header->incoming,
        &tls->arc_incoming_free, &tls->arc_incoming_free_count);
}
/* btrc-runtime-helper:end __btrc_arc_register_incoming */
/* btrc-runtime-helper:begin __btrc_arc_unregister_incoming */
static __BTRC_ARC_BIAS_COLD void __btrc_arc_unregister_incoming(
        void* object, void* owner) {
    if (!__btrc_cycle_track_incoming(object, owner, 0)) return;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_tls_record* tls = &__btrc_tls;
    __btrc_cycle_unregister_incoming(object, owner, &header->incoming,
        &tls->arc_incoming_free, &tls->arc_incoming_free_count);
}
/* btrc-runtime-helper:end __btrc_arc_unregister_incoming */
/* btrc-runtime-helper:begin __btrc_cycle_witness */
static inline void* __btrc_cycle_witness(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->live_witness, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_cycle_witness */
/* btrc-runtime-helper:begin __btrc_cycle_witness_state */
static inline int __btrc_cycle_witness_state(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_LIVE) return -1;
#ifdef __BTRC_ARC_BIASED
    unsigned int owner = __BTRC_AL(&header->bias_owner, memory_order_acquire);
    if (owner != __BTRC_BIAS_SHARED && owner != __BTRC_BIAS_UNCLAIMED) return 1;
#endif
    return __BTRC_AL(&header->rc, memory_order_acquire)
        > __BTRC_AL(&header->edge_rc, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_cycle_witness_state */
/* btrc-runtime-helper:begin __btrc_cycle_incoming */
static inline BtrcCycleIncoming* __btrc_cycle_incoming(void* object) {
    return __btrc_arc_header_of(object)->incoming;
}
/* btrc-runtime-helper:end __btrc_cycle_incoming */
/* btrc-runtime-helper:begin __btrc_cycle_tearing_down */
static inline int __btrc_cycle_tearing_down(void* owner) {
    __btrc_arc_validate_unlocked(owner);
    int state = __BTRC_AL(&__btrc_arc_header_of(owner)->state, memory_order_acquire);
    return state == __BTRC_ARC_DESTROYING || state == __BTRC_ARC_QUEUED;
}
/* btrc-runtime-helper:end __btrc_cycle_tearing_down */
/* btrc-runtime-helper:begin __btrc_arc_reverse_proves_live */
static __BTRC_ARC_BIAS_COLD int __btrc_arc_reverse_proves_live(void* object) {
    int live = __btrc_cycle_reverse_search(&__btrc_reverse_path, &__btrc_reverse_seen,
        object, &__btrc_reverse_live);
    __BTRC_AS(&__btrc_reverse_count, __btrc_reverse_seen.count, memory_order_relaxed);
    return live;
}
/* btrc-runtime-helper:end __btrc_arc_reverse_proves_live */
/* btrc-runtime-helper:begin __btrc_cycle_retain_type */
#define __btrc_cycle_retain_type(object) (__btrc_arc_header_of(object)->type)
/* btrc-runtime-helper:end __btrc_cycle_retain_type */
/* btrc-runtime-helper:begin __btrc_cycle_retain_raise */
#define __btrc_cycle_retain_raise __btrc_arc_raise_unlocked
/* btrc-runtime-helper:end __btrc_cycle_retain_raise */
/* btrc-runtime-helper:begin __btrc_cycle_retain_state */
static inline int __btrc_cycle_retain_state(void* object) {
    int state = __BTRC_AL(&__btrc_arc_header_of(object)->state, memory_order_acquire);
    return state == __BTRC_ARC_LIVE ? 1 : state == __BTRC_ARC_DESTROYING ? -1 : 0;
}
/* btrc-runtime-helper:end __btrc_cycle_retain_state */
/* btrc-runtime-helper:begin __btrc_cycle_enter_stripe */
#define __btrc_cycle_enter_stripe __btrc_arc_mutator_enter
/* btrc-runtime-helper:end __btrc_cycle_enter_stripe */
/* btrc-runtime-helper:begin __btrc_cycle_leave_stripe */
#define __btrc_cycle_leave_stripe __btrc_arc_mutator_leave
/* btrc-runtime-helper:end __btrc_cycle_leave_stripe */
/* btrc-runtime-helper:begin __btrc_cycle_unbias_locked */
static inline unsigned int __btrc_cycle_unbias_locked(void* object) {
#ifdef __BTRC_ARC_BIASED
    unsigned int owner = __btrc_arc_bias_unbias_locked(object);
    return owner == __BTRC_BIAS_SHARED ? 0u : owner;
#else
    (void)object;
    return 0u;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_unbias_locked */
/* btrc-runtime-helper:begin __btrc_cycle_retain_publish */
static inline void __btrc_cycle_retain_publish(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef BTRC_SINGLE_THREADED
    header->rc = __btrc_cycle_increment(header->rc);
    if (header->live_witness == object) header->live_witness = NULL;
#else
    (void)__btrc_cycle_increment(__BTRC_AFA(&header->rc, 1, memory_order_relaxed));
    void* witness = __BTRC_AL(&header->live_witness, memory_order_relaxed);
    if (witness == object)
        __BTRC_ACASS(&header->live_witness, &witness, NULL,
            memory_order_relaxed, memory_order_relaxed);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_retain_publish */
/* btrc-runtime-helper:begin __btrc_cycle_edge_begin */
enum { __BTRC_EDGE_RETAIN, __BTRC_EDGE_ADOPT, __BTRC_EDGE_UNLINK };
#ifdef BTRC_SINGLE_THREADED
#define __btrc_cycle_edge_begin(stripe) __btrc_cycle_mutator_enter((stripe), 0)
#else
#define __btrc_cycle_edge_begin __btrc_cycle_enter_stripe
#endif
/* btrc-runtime-helper:end __btrc_cycle_edge_begin */
/* btrc-runtime-helper:begin __btrc_cycle_edge_root */
#define __btrc_cycle_edge_root(object) \
    (__BTRC_AL(&__btrc_arc_header_of(object)->witness_root, memory_order_seq_cst) & 1u)
/* btrc-runtime-helper:end __btrc_cycle_edge_root */
/* btrc-runtime-helper:begin __btrc_cycle_edge_references */
#define __btrc_cycle_edge_references(object) \
    __BTRC_AL(&__btrc_arc_header_of(object)->rc, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_edge_references */
/* btrc-runtime-helper:begin __btrc_cycle_publish_edge */
static inline void __btrc_cycle_publish_edge(void* object) {
#ifdef BTRC_SINGLE_THREADED
    __btrc_arc_header_of(object)->edge_rc++;
#else
    __BTRC_AFA(&__btrc_arc_header_of(object)->edge_rc, 1, memory_order_seq_cst);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_publish_edge */
/* btrc-runtime-helper:begin __btrc_cycle_validate_retained */
static inline void __btrc_cycle_validate_retained(void* object, int tracked) {
#ifdef BTRC_SINGLE_THREADED
    (void)tracked;
#else
    if (!tracked) return;
#endif
    __btrc_arc_validate(object);
}
/* btrc-runtime-helper:end __btrc_cycle_validate_retained */
/* btrc-runtime-helper:begin __btrc_cycle_queue_adoption */
static inline void* __btrc_cycle_queue_adoption(void* object, unsigned int owner) {
#ifdef __BTRC_ARC_BIASED
    if (!__btrc_arc_header_of(object)->bias_queued)
        return __btrc_arc_bias_queue_merge_locked(object, owner, __btrc_arc_bias_drop_general);
#else
    (void)object; (void)owner;
#endif
    return NULL;
}
/* btrc-runtime-helper:end __btrc_cycle_queue_adoption */
/* btrc-runtime-helper:begin __btrc_cycle_adopt_target */
static inline void* __btrc_cycle_adopt_target(void* object, void* owner) {
    int edges = __BTRC_AL(&__btrc_arc_header_of(object)->edge_rc, memory_order_relaxed);
    int references = __btrc_cycle_edge_references(object);
#ifdef __BTRC_ARC_BIASED
    return __btrc_cycle_adopt_locked(object, owner, edges, references, 1);
#else
    return __btrc_cycle_adopt_locked(object, owner, edges, references, 0);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_adopt_target */
/* btrc-runtime-helper:begin __btrc_cycle_drain_adoption */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_drain_adoption __btrc_arc_bias_drain_ctx
#else
#define __btrc_cycle_drain_adoption(context) ((void)(context))
#endif
/* btrc-runtime-helper:end __btrc_cycle_drain_adoption */
/* btrc-runtime-helper:begin __btrc_cycle_ref_init */
#define __btrc_cycle_ref_init() __btrc_arc_bias_init_thread(&__btrc_tls)
/* btrc-runtime-helper:end __btrc_cycle_ref_init */
/* btrc-runtime-helper:begin __btrc_cycle_ref_claim */
static inline int __btrc_cycle_ref_claim(void* object, unsigned int claiming) {
    unsigned int expected = __BTRC_BIAS_UNCLAIMED;
    return __BTRC_ACASS(&__btrc_arc_header_of(object)->bias_owner, &expected, claiming,
        memory_order_acq_rel, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_ref_claim */
/* btrc-runtime-helper:begin __btrc_cycle_ref_bias */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_ref_bias __btrc_cycle_ref_private
#else
#define __btrc_cycle_ref_bias(object) ((void)(object), 0)
#endif
/* btrc-runtime-helper:end __btrc_cycle_ref_bias */
/* btrc-runtime-helper:begin __btrc_cycle_ref_exchange */
static inline int __btrc_cycle_ref_exchange(void* object, int expected) {
    return __BTRC_ACASS(&__btrc_arc_header_of(object)->rc, &expected, expected + 1,
        memory_order_acq_rel, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_ref_exchange */
/* btrc-runtime-helper:begin __btrc_arc_retain_checked */
#ifndef BTRC_SINGLE_THREADED
static __BTRC_ARC_BIAS_COLD int __btrc_arc_retain_slow(void* object, int recoverable) {
    return __btrc_cycle_ref_retain(object, recoverable);
}
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_retain_checked(void* object, int recoverable) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_cycle_retain_batch(object, NULL, 0, recoverable);
#elif defined(BTRC_SINGLE_THREADED)
    return __btrc_cycle_retain_root(object, recoverable, 0);
#else
#ifdef __BTRC_ARC_BIASED
    if (__BTRC_ARC_LIKELY(!recoverable)) {
        unsigned int tag = __btrc_tls.arc_bias_tag;
        unsigned int owner = __BTRC_AL(&__btrc_arc_header_of(object)->bias_owner, memory_order_relaxed);
        if (__BTRC_ARC_LIKELY(__btrc_cycle_ref_owned(object, owner, tag))) return 0;
    }
#endif
    return __btrc_arc_retain_slow(object, recoverable);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_retain_checked */
/* btrc-runtime-helper:begin __btrc_cycle_ref_add_root */
#define __btrc_cycle_ref_add_root(object) \
    __BTRC_AFA(&__btrc_arc_header_of(object)->rc, 1, memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_cycle_ref_add_root */
/* btrc-runtime-helper:begin __btrc_cycle_ref_add_edge */
#define __btrc_cycle_ref_add_edge(object, adopt) \
    __BTRC_AFA(&__btrc_arc_header_of(object)->edge_rc, 1, (adopt) ? memory_order_seq_cst : memory_order_release)
/* btrc-runtime-helper:end __btrc_cycle_ref_add_edge */
/* btrc-runtime-helper:begin __btrc_arc_edge_counts */
static inline void __btrc_arc_edge_counts(__btrc_arc_header* header, int adopt) {
#ifdef BTRC_SINGLE_THREADED
    __btrc_cycle_ref_local_edges(header, &header->rc, &header->edge_rc, adopt);
#else
    (void)__btrc_cycle_ref_local_edges;
    __btrc_cycle_ref_shared_edges(header, adopt);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_edge_counts */
/* btrc-runtime-helper:begin __btrc_arc_retain_edge_checked */
static __BTRC_ARC_NOINLINE int __btrc_arc_retain_edge_checked(
        void* object, void* owner, int recoverable) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_cycle_retain_batch(object, owner, 0, recoverable);
#else
    return __btrc_cycle_retain_edge(object, owner, recoverable);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_retain_edge_checked */
/* btrc-runtime-helper:begin __btrc_arc_adopt_locked */
static inline void __btrc_arc_adopt_locked(void* object, void* owner
#ifdef __BTRC_ARC_BIASED
        , __btrc_arc_bias_ctx** exited
#endif
        ) {
#ifdef __BTRC_ARC_BIASED
    void* context = __btrc_cycle_adopt_target(object, owner);
    if (context) *exited = context;
#else
    (void)__btrc_cycle_adopt_target(object, owner);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_adopt_locked */
/* btrc-runtime-helper:begin __btrc_arc_adopt_edge_checked */
static __BTRC_ARC_NOINLINE int __btrc_arc_adopt_edge_checked(
        void* object, void* owner, int recoverable) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_cycle_retain_batch(object, owner, 1, recoverable);
#else
    return __btrc_cycle_adopt_edge(object, owner, recoverable);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_adopt_edge_checked */
/* btrc-runtime-helper:begin __btrc_arc_unlink_edge */
static __BTRC_ARC_NOINLINE int __btrc_arc_unlink_edge(void* object, void* owner) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)object;
    (void)owner;
    return 0;
#else
    return __btrc_cycle_unlink_edge(object, owner);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_unlink_edge */
/* btrc-runtime-helper:begin __btrc_cycle_suspect_unlink */
static inline void __btrc_cycle_suspect_unlink(int index, int last) {
#ifdef __BTRC_ARC_BIASED
    __btrc_cycle_owner_remove(&__btrc_suspect_owners, index, last);
#else
    (void)index; (void)last; (void)__btrc_cycle_owner_remove;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_suspect_unlink */
/* btrc-runtime-helper:begin __btrc_cycle_suspect_move */
static inline void __btrc_cycle_suspect_move(int index, int last) {
    __btrc_cycle_callbacks* callbacks = (__btrc_cycle_callbacks*)__btrc_suspects.callbacks;
    callbacks[index] = callbacks[last];
}
/* btrc-runtime-helper:end __btrc_cycle_suspect_move */
/* btrc-runtime-helper:begin __btrc_forget_suspect */
static __BTRC_ARC_BIAS_COLD void __btrc_forget_suspect(void* obj) {
    __btrc_cycle_remove_suspect(&__btrc_suspect_index, __btrc_suspects.objects, obj);
}
/* btrc-runtime-helper:end __btrc_forget_suspect */
/* btrc-runtime-helper:begin __btrc_cycle_walk_mark */
static inline void __btrc_cycle_walk_mark(void* object) {
    __btrc_arc_header* h = __btrc_arc_header_of(object);
#ifdef BTRC_SINGLE_THREADED
    h->witness_root |= (unsigned char)2u;
#else
    if (!(__BTRC_AL(&h->witness_root, memory_order_relaxed) & 2u))
        __BTRC_AFO(&h->witness_root, (unsigned char)2u, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_walk_mark */
/* btrc-runtime-helper:begin __btrc_cycle_walk_pin */
static inline int __btrc_cycle_walk_pin(void* object) {
#ifdef BTRC_SINGLE_THREADED
    (void)object;
#else
    __btrc_arc_header* h = __btrc_arc_header_of(object);
    if (__BTRC_AL(&h->state, memory_order_acquire) != __BTRC_ARC_LIVE
            || (__BTRC_AL(&h->pin_lock, memory_order_relaxed) & __BTRC_ARC_PIN_MASK)
                >= (__BTRC_ARC_PIN_MASK - 1u)) return 0;
    __BTRC_AFA(&h->pin_lock, 1u, memory_order_relaxed);
#endif
    return 1;
}
/* btrc-runtime-helper:end __btrc_cycle_walk_pin */
/* btrc-runtime-helper:begin __btrc_cycle_walk_unpin */
static inline void __btrc_cycle_walk_unpin(void* object) {
#ifdef BTRC_SINGLE_THREADED
    (void)object;
#else
    __BTRC_AFS(&__btrc_arc_header_of(object)->pin_lock, 1u, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_walk_unpin */
/* btrc-runtime-helper:begin __btrc_cycle_walk_trylock */
static inline int __btrc_cycle_walk_trylock(void* object, int retry) {
#ifdef BTRC_SINGLE_THREADED
    (void)object;
    (void)retry;
    return 1;
#else
    if (retry) __btrc_arc_lock_relax();
    _Atomic unsigned short* pl = &__btrc_arc_header_of(object)->pin_lock;
    if (__BTRC_AL(pl, memory_order_relaxed) & __BTRC_ARC_OBJ_LOCK_BIT) return 0;
    return !(__BTRC_AFO(pl, __BTRC_ARC_OBJ_LOCK_BIT, memory_order_acquire)
        & __BTRC_ARC_OBJ_LOCK_BIT);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_walk_trylock */
/* btrc-runtime-helper:begin __btrc_cycle_walk_unlock */
static inline void __btrc_cycle_walk_unlock(void* object) {
    __btrc_arc_obj_unlock(object);
}
/* btrc-runtime-helper:end __btrc_cycle_walk_unlock */
/* btrc-runtime-helper:begin __btrc_cycle_walk_external */
static inline int __btrc_cycle_walk_external(void* object) {
    __btrc_arc_header* h = __btrc_arc_header_of(object);
    return __BTRC_AL(&h->rc, memory_order_seq_cst) > __BTRC_AL(&h->edge_rc, memory_order_seq_cst)
        && __BTRC_AL(&h->state, memory_order_acquire) == __BTRC_ARC_LIVE;
}
/* btrc-runtime-helper:end __btrc_cycle_walk_external */
/* btrc-runtime-helper:begin __btrc_cycle_walk_protect */
static inline int __btrc_cycle_walk_protect(void* object) {
    __btrc_arc_header* h = __btrc_arc_header_of(object);
    if (__BTRC_AL(&h->witness_root, memory_order_relaxed) & 1u) return 1;
#ifdef BTRC_SINGLE_THREADED
    h->witness_root |= (unsigned char)1u;
    return 1;
#else
    __BTRC_AFO(&h->witness_root, (unsigned char)1u, memory_order_seq_cst);
    return __BTRC_AL(&h->state, memory_order_seq_cst) == __BTRC_ARC_LIVE
        && __BTRC_AL(&h->rc, memory_order_seq_cst) > __BTRC_AL(&h->edge_rc, memory_order_seq_cst);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_walk_protect */
/* btrc-runtime-helper:begin __btrc_cycle_walk_epoch */
static inline unsigned long long __btrc_cycle_walk_epoch(void* object, int acquire) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    return acquire ? __BTRC_AL(&header->live_epoch, memory_order_acquire)
                   : __BTRC_AL(&header->live_epoch, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_walk_epoch */
/* btrc-runtime-helper:begin __btrc_cycle_walk_observe */
static inline int __btrc_cycle_walk_observe(
        void* object, unsigned long long epoch, int cacheable) {
#ifdef BTRC_SINGLE_THREADED
    return __btrc_cycle_observe_root(object, epoch, cacheable, 0);
#else
    return __btrc_cycle_observe_root(object, epoch, cacheable, 1);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_walk_observe */
/* btrc-runtime-helper:begin __btrc_cycle_walk_current */
static inline int __btrc_cycle_walk_current(unsigned long long epoch) {
#ifdef BTRC_SINGLE_THREADED
    (void)epoch;
    return 1;
#else
    return __btrc_arc_cur_epoch() == epoch;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_walk_current */
/* btrc-runtime-helper:begin __btrc_cycle_walk_publish */
/* The initial edge may have changed before we reacquire the root.
 * Earlier marks protect the pinned intermediate links. */
static inline void __btrc_cycle_walk_publish(
        void* object, void* first, unsigned long long epoch) {
    __btrc_arc_header* h = __btrc_arc_header_of(object);
    __btrc_arc_obj_lock(object);
    if (first) __btrc_cycle_walk_mark(object);
#ifndef BTRC_SINGLE_THREADED
    int valid = first
        ? __BTRC_AL(&h->live_witness, memory_order_acquire) == first && __btrc_arc_cur_epoch() == epoch
        : __btrc_arc_cur_epoch() == epoch && __BTRC_AL(&h->state, memory_order_acquire) == __BTRC_ARC_LIVE
            && (__BTRC_AL(&h->witness_root, memory_order_relaxed) & 2u);
    if (valid)
#endif
        __BTRC_AS(&h->live_epoch, epoch, memory_order_release);
    __btrc_arc_obj_unlock(object);
}
/* btrc-runtime-helper:end __btrc_cycle_walk_publish */
/* btrc-runtime-helper:begin __btrc_cycle_locked_threaded */
#ifdef BTRC_SINGLE_THREADED
#define __btrc_cycle_locked_threaded() 0
#else
#define __btrc_cycle_locked_threaded() 1
#endif
/* btrc-runtime-helper:end __btrc_cycle_locked_threaded */
/* btrc-runtime-helper:begin __btrc_cycle_locked_edge */
static inline int __btrc_cycle_locked_edge(void* object) {
#ifdef BTRC_SINGLE_THREADED
    return __btrc_arc_header_of(object)->edge_rc--;
#else
    return __BTRC_AFS(&__btrc_arc_header_of(object)->edge_rc, 1, memory_order_acq_rel);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_locked_edge */
/* btrc-runtime-helper:begin __btrc_cycle_locked_pin */
static inline void __btrc_cycle_locked_pin(void* object) {
#ifdef BTRC_SINGLE_THREADED
    (void)object;
#else
    __BTRC_AFA(&__btrc_arc_header_of(object)->pin_lock, 1u, memory_order_acq_rel);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_locked_pin */
/* btrc-runtime-helper:begin __btrc_cycle_locked_drop */
static inline int __btrc_cycle_locked_drop(void* object, int edge) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef BTRC_SINGLE_THREADED
    return __btrc_cycle_drop_local(&header->rc, &header->edge_rc, edge);
#else
    (void)edge;
    (void)__btrc_cycle_drop_local;
    return __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_locked_drop */
/* btrc-runtime-helper:begin __btrc_cycle_locked_validate */
#define __btrc_cycle_locked_validate __btrc_arc_validate_unlocked
/* btrc-runtime-helper:end __btrc_cycle_locked_validate */
/* btrc-runtime-helper:begin __btrc_cycle_locked_keep */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_locked_keep(
        void* object, unsigned int tag, int edge, int visiting) {
#ifdef __BTRC_ARC_BIASED
    return __btrc_cycle_keep_bias(object, tag, edge, visiting);
#else
    (void)object; (void)tag; (void)edge; (void)visiting;
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_locked_keep */
/* btrc-runtime-helper:begin __btrc_arc_drop_counts */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_expire_root(__btrc_arc_header* header) {
    __btrc_cycle_expire_root(header, 0);
}
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_clear_terminal(__btrc_arc_header* header) {
    __btrc_cycle_expire_root(header, 1);
}
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_finish_terminal(void* object, int edges) {
    __btrc_cycle_finish_terminal(object, edges, 0);
}
#ifdef __BTRC_ARC_BIASED
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_drop_bias(__btrc_arc_header* header) {
    __btrc_tls_record* tls = &__btrc_tls;
    unsigned int owner = __BTRC_AL(&header->bias_owner, memory_order_relaxed);
    return __BTRC_ARC_LIKELY(__btrc_cycle_drop_bias(header, owner, tls->arc_bias_tag, &tls->arc_bias_tick));
}
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_keep_bias_locked(
        __btrc_arc_header* header, unsigned int tag, int edge, int visiting) {
    return __btrc_cycle_locked_keep(header, tag, edge, visiting);
}
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_drop_counts(__btrc_arc_header* header, int edge, int pin) {
    return __btrc_cycle_locked_counts(header, edge, pin);
}
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drop_unpin(__btrc_arc_header* header) {
    __btrc_cycle_walk_unpin(header);
}
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drop_leaf(void* object, int edge, int acyclic) {
    __btrc_cycle_locked_leaf(object, edge, acyclic);
}
/* btrc-runtime-helper:end __btrc_arc_drop_counts */
/* btrc-runtime-helper:begin __btrc_cycle_locked_deferred */
#define __btrc_cycle_locked_deferred() (__btrc_tls.arc_deferred.head != NULL)
/* btrc-runtime-helper:end __btrc_cycle_locked_deferred */
/* btrc-runtime-helper:begin __btrc_cycle_locked_visiting */
static inline int __btrc_cycle_locked_visiting(const void* descriptor) {
    return ((const __btrc_arc_type*)descriptor)->visit != NULL;
}
/* btrc-runtime-helper:end __btrc_cycle_locked_visiting */
/* btrc-runtime-helper:begin __btrc_cycle_locked_tag */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_locked_tag() (__btrc_tls.arc_bias_tag)
#else
#define __btrc_cycle_locked_tag() 0u
#endif
/* btrc-runtime-helper:end __btrc_cycle_locked_tag */
/* btrc-runtime-helper:begin __btrc_cycle_locked_queued */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_locked_queued(object) (__btrc_arc_header_of(object)->bias_queued != 0)
#else
#define __btrc_cycle_locked_queued(object) ((void)(object), 0)
#endif
/* btrc-runtime-helper:end __btrc_cycle_locked_queued */
/* btrc-runtime-helper:begin __btrc_cycle_locked_forget */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_locked_forget(object) ((void)(__btrc_arc_header_of(object)->bias_queued = 0u))
#else
#define __btrc_cycle_locked_forget(object) ((void)(object))
#endif
/* btrc-runtime-helper:end __btrc_cycle_locked_forget */
/* btrc-runtime-helper:begin __btrc_cycle_locked_queue */
#ifdef __BTRC_ARC_BIASED
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_bias_drop_general(void* object);
#define __btrc_cycle_locked_queue(object, owner) \
    __btrc_arc_bias_queue_merge_locked((object), (owner), __btrc_arc_bias_drop_general)
#else
#define __btrc_cycle_locked_queue(object, owner) ((void)(object), (void)(owner), NULL)
#endif
/* btrc-runtime-helper:end __btrc_cycle_locked_queue */
/* btrc-runtime-helper:begin __btrc_cycle_locked_epoch */
#define __btrc_cycle_locked_epoch() __btrc_arc_cur_epoch()
/* btrc-runtime-helper:end __btrc_cycle_locked_epoch */
/* btrc-runtime-helper:begin __btrc_cycle_locked_search */
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_locked_search(
        void* object, const void* descriptor, size_t stripe, unsigned long long epoch, int cached) {
    __btrc_cycle_release_pinned(object, descriptor, stripe, epoch, cached,
        __btrc_tls.arc_topology_depth != 0, __btrc_cycle_locked_threaded(),
        &__btrc_reverse_path, &__btrc_reverse_live, &__btrc_tls.arc_draining);
}
/* btrc-runtime-helper:end __btrc_cycle_locked_search */
/* btrc-runtime-helper:begin __btrc_cycle_locked_apply */
#ifdef __BTRC_ARC_BIASED
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_bias_drop_general(void* object) {
    __btrc_cycle_locked_merge(object);
}
#endif

static __BTRC_ARC_BIAS_COLD const void* __btrc_cycle_locked_apply(
        void* object, const void* fallback, int edge, void** exited) {
    return __btrc_cycle_locked_release(object, fallback, edge, exited);
}
/* btrc-runtime-helper:end __btrc_cycle_locked_apply */
/* btrc-runtime-helper:begin __btrc_arc_release_impl */
static __BTRC_ARC_BIAS_COLD int __btrc_arc_release_locked_obj_ex(
        void* object, const __btrc_arc_type* fallback,
        int edge, const __btrc_arc_type** out_suspect_type
#ifdef __BTRC_ARC_BIASED
        , __btrc_arc_bias_ctx** out_exited
#endif
        ) {
    void* exited = NULL;
    *out_suspect_type = __btrc_cycle_locked_release(object, fallback, edge, &exited);
#ifdef __BTRC_ARC_BIASED
    if (out_exited) *out_exited = exited;
#endif
    return 0;
}

static __BTRC_ARC_NOINLINE int __btrc_arc_release_locked_obj(
        void* object, const __btrc_arc_type* fallback,
        int edge, const __btrc_arc_type** out_suspect_type) {
#ifdef __BTRC_ARC_BIASED
    return __btrc_arc_release_locked_obj_ex(object, fallback, edge, out_suspect_type, NULL);
#else
    return __btrc_arc_release_locked_obj_ex(object, fallback, edge, out_suspect_type);
#endif
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_maybe_suspect_pinned(
        void* object, const __btrc_arc_type* type, size_t stripe) {
    __btrc_cycle_locked_suspect(object, type, stripe);
}

static __BTRC_ARC_BIAS_COLD void __btrc_arc_release_leaf_obj(void* object, int edge) {
    __btrc_cycle_locked_leaf(object, edge, 0);
}

static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_release_in_stripe(
        void* object, const __btrc_arc_type* fallback, size_t stripe, int edge, int leaf) {
    return __btrc_cycle_locked_stripe(object, fallback, stripe, edge, leaf);
}
/* btrc-runtime-helper:end __btrc_arc_release_impl */
/* btrc-runtime-helper:begin __btrc_cycle_slot_types */
/* The typed accessor and any pending thread-local work live only for
 * the duration of this call. No function pointer crosses a void* cast. */
typedef struct {
    volatile void* storage;
    __btrc_arc_slot_access_fn access;
    const __btrc_arc_type *fallback, *error, *suspect;
    size_t slot;
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_ctx *adopted, *dropped;
    int poll;
#endif
} __btrc_edge_transaction;
/* btrc-runtime-helper:end __btrc_cycle_slot_types */
/* btrc-runtime-helper:begin __btrc_cycle_slot_access */
static inline void* __btrc_cycle_slot_access(void* raw, void* expected, void* replacement, int publish) {
    __btrc_edge_transaction* s = raw;
    return s->access(s->storage, expected, replacement, publish);
}
/* btrc-runtime-helper:end __btrc_cycle_slot_access */
/* btrc-runtime-helper:begin __btrc_cycle_slot_validate */
static inline void __btrc_cycle_slot_validate(void* object, int locked) {
#ifdef BTRC_SINGLE_THREADED
    (void)locked;
    __btrc_arc_validate(object);
#else
    if (locked) __btrc_arc_validate(object);
    else __btrc_arc_validate_unlocked(object);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_slot_validate */
/* btrc-runtime-helper:begin __btrc_cycle_slot_state */
/* Remember the most recent failing type before releasing its lock. */
static inline int __btrc_cycle_slot_state(void* raw, void* object, int locked) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    __btrc_cycle_slot_validate(object, locked);
    int state = __BTRC_AL(&header->state, memory_order_acquire);
    if (state == __BTRC_ARC_LIVE) return 1;
    ((__btrc_edge_transaction*)raw)->error = header->type;
    return state == __BTRC_ARC_DESTROYING ? -1 : 0;
}
/* btrc-runtime-helper:end __btrc_cycle_slot_state */
/* btrc-runtime-helper:begin __btrc_cycle_slot_increment */
static inline void __btrc_cycle_slot_increment(void* object) {
    __btrc_arc_header_of(object)->rc++;
}
/* btrc-runtime-helper:end __btrc_cycle_slot_increment */
/* btrc-runtime-helper:begin __btrc_cycle_swap_valid */
static inline int __btrc_cycle_swap_valid(void* raw) {
    const __btrc_edge_transaction* s = raw;
    return s->storage != NULL && s->access != NULL;
}
/* btrc-runtime-helper:end __btrc_cycle_swap_valid */
/* btrc-runtime-helper:begin __btrc_cycle_swap_lock */
static inline void __btrc_cycle_swap_lock(void* raw) {
    __btrc_edge_transaction* s = raw;
    s->slot = __btrc_arc_slot_stripe(s->storage);
    __btrc_arc_slot_lock(s->slot);
}
/* btrc-runtime-helper:end __btrc_cycle_swap_lock */
/* btrc-runtime-helper:begin __btrc_cycle_swap_unlock */
static inline BtrcCycleSwap __btrc_cycle_swap_unlock(void* raw) {
    const __btrc_edge_transaction* s = raw;
    __btrc_arc_slot_unlock(s->slot);
    return (BtrcCycleSwap){
        .error = s->error, .suspect = s->suspect,
#ifdef __BTRC_ARC_BIASED
        .adopted = s->adopted, .dropped = s->dropped, .poll = s->poll,
#endif
    };
}
/* btrc-runtime-helper:end __btrc_cycle_swap_unlock */
/* btrc-runtime-helper:begin __btrc_cycle_swap_drop */
#define __btrc_cycle_swap_drop __btrc_arc_drop_batch
/* btrc-runtime-helper:end __btrc_cycle_swap_drop */
/* btrc-runtime-helper:begin __btrc_cycle_slot_lock_target */
static inline void* __btrc_cycle_slot_lock_target(void* object, int include_bias) {
    if (!object) return NULL;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (!header->type || header->type->visit) return object;
#ifdef __BTRC_ARC_BIASED
    if (include_bias && __BTRC_AL(&header->bias_owner, memory_order_acquire) != __BTRC_BIAS_SHARED)
        return object;
#else
    (void)include_bias;
#endif
    return NULL;
}
/* btrc-runtime-helper:end __btrc_cycle_slot_lock_target */
/* btrc-runtime-helper:begin __btrc_cycle_slot_adopt */
static inline void __btrc_cycle_slot_adopt(void* raw, void* object, void* owner) {
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_adopt_locked(object, owner, &((__btrc_edge_transaction*)raw)->adopted);
#else
    (void)raw;
    __btrc_arc_adopt_locked(object, owner);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_slot_adopt */
/* btrc-runtime-helper:begin __btrc_cycle_slot_drop */
static inline void __btrc_cycle_slot_drop(void* raw, void* object, int edge, int locked) {
    __btrc_edge_transaction* s = raw;
    if (!locked) { __btrc_arc_release_leaf_obj(object, edge); return; }
#ifdef __BTRC_ARC_BIASED
    s->poll = __btrc_arc_header_of(object)->bias_queued && (__btrc_tls.arc_bias_tag & 1u);
    __btrc_arc_release_locked_obj_ex(object, s->fallback, edge, &s->suspect, &s->dropped);
#else
    __btrc_arc_release_locked_obj(object, s->fallback, edge, &s->suspect);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_slot_drop */
/* btrc-runtime-helper:begin __btrc_cycle_slot_merge_leaf */
static inline void __btrc_cycle_slot_merge_leaf(void* raw, void* object) {
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int edges = __BTRC_AL(&header->edge_rc, memory_order_relaxed);
    if (edges < __BTRC_AL(&header->rc, memory_order_acquire)) return;
    __btrc_arc_obj_lock(object);
    unsigned int bias = __btrc_arc_bias_unbias_locked(object);
    int refs = __BTRC_AL(&header->rc, memory_order_acquire);
    if (bias != __BTRC_BIAS_SHARED && (long long)edges + 1 >= refs && !header->bias_queued)
        ((__btrc_edge_transaction*)raw)->adopted = __btrc_arc_bias_queue_merge_locked(
            object, bias >> 2, __btrc_arc_bias_drop_acyclic);
    __btrc_arc_obj_unlock(object);
#else
    (void)raw; (void)object;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_slot_merge_leaf */
/* btrc-runtime-helper:begin __btrc_cycle_slot_unlink_leaf */
static inline int __btrc_cycle_slot_unlink_leaf(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef BTRC_SINGLE_THREADED
    return header->edge_rc > 0 ? header->edge_rc-- : header->edge_rc;
#else
    return __BTRC_AFS(&header->edge_rc, 1, memory_order_seq_cst);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_slot_unlink_leaf */
/* btrc-runtime-helper:begin __btrc_arc_replace_edge_checked */
static __BTRC_ARC_NOINLINE int __btrc_arc_replace_edge_checked(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt, int recoverable) {
    __btrc_edge_transaction slot = {.storage = slot_storage, .access = access, .fallback = fallback};
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_cycle_swap_batch(&slot, owner, replacement, adopt, recoverable);
#else
    return __btrc_cycle_swap_graph(&slot, owner, replacement, adopt, recoverable);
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
/* btrc-runtime-helper:begin __btrc_arc_try_replace_edge */
/* For a replacement that is not NULL. With NULL the call is a release and
 * lowering uses __btrc_arc_replace_edge. */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_try_replace_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt) {
    return __btrc_cycle_slot_result(__btrc_arc_replace_edge_checked(
        slot_storage, access, replacement, owner, fallback, adopt, replacement != NULL));
}
/* btrc-runtime-helper:end __btrc_arc_try_replace_edge */
/* btrc-runtime-helper:begin __btrc_cycle_fast_owner */
static inline unsigned int __btrc_cycle_fast_owner(void* object, int* shared) {
#ifdef __BTRC_ARC_BIASED
    unsigned int owner = __BTRC_AL(&__btrc_arc_header_of(object)->bias_owner, memory_order_relaxed);
    *shared = owner == __BTRC_BIAS_SHARED;
    return owner;
#else
    (void)object;
    *shared = 1;
    return 0u;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_fast_owner */
/* btrc-runtime-helper:begin __btrc_cycle_fast_ready */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_fast_ready __btrc_arc_release_bias_ready
#else
#define __btrc_cycle_fast_ready(object, owner, tag) ((void)(object), (void)(owner), (void)(tag), 1)
#endif
/* btrc-runtime-helper:end __btrc_cycle_fast_ready */
/* btrc-runtime-helper:begin __btrc_cycle_fast_refs */
#define __btrc_cycle_fast_refs(object) \
    __BTRC_AL(&__btrc_arc_header_of(object)->rc, memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_cycle_fast_refs */
/* btrc-runtime-helper:begin __btrc_cycle_fast_edges */
#define __btrc_cycle_fast_edges(object) \
    __BTRC_AL(&__btrc_arc_header_of(object)->edge_rc, memory_order_seq_cst)
/* btrc-runtime-helper:end __btrc_cycle_fast_edges */
/* btrc-runtime-helper:begin __btrc_cycle_fast_exchange */
static inline int __btrc_cycle_fast_exchange(void* object, int expected) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    return __BTRC_ACASS(&header->rc, &expected, expected - 1, memory_order_seq_cst, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_fast_exchange */
/* btrc-runtime-helper:begin __btrc_arc_release */
#ifndef BTRC_SINGLE_THREADED
static __BTRC_ARC_BIAS_COLD int __btrc_arc_release_slow(
        void* object, const __btrc_arc_type* type) {
    return __btrc_cycle_fast_release(object, type);
}
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_release(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)type;
    __btrc_arc_drop_batch(object);
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    return __btrc_cycle_fast_single(object, type, &header->rc,
        header->edge_rc, header->state == __BTRC_ARC_LIVE);
#else
    (void)__btrc_cycle_fast_single;
#ifdef __BTRC_ARC_BIASED
    if (__btrc_arc_drop_bias(__btrc_arc_header_of(object))) return 0;
#endif
    return __btrc_arc_release_slow(object, type);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release */
/* btrc-runtime-helper:begin __btrc_arc_release_edge */
static __BTRC_ARC_NOINLINE int __btrc_arc_release_edge(
        void* object, const __btrc_arc_type* type, void* replacement) {
    (void)replacement;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)type;
    if (object) __btrc_arc_drop_batch(object);
    return 0;
#else
    return __btrc_cycle_fast_edge(object, type);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release_edge */
/* btrc-runtime-helper:begin __btrc_cycle_fast_queue */
#ifdef __BTRC_ARC_BIASED
static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_drop_acyclic(void* object) {
    __btrc_cycle_fast_bias_drop(object);
}
#define __btrc_cycle_fast_queue(object, owner) \
    __btrc_arc_bias_queue_merge_locked((object), (owner), __btrc_arc_bias_drop_acyclic)
#else
#define __btrc_cycle_fast_queue(object, owner) ((void)(object), (void)(owner), NULL)
#endif
/* btrc-runtime-helper:end __btrc_cycle_fast_queue */
/* btrc-runtime-helper:begin __btrc_arc_release_acyclic */
#ifndef BTRC_SINGLE_THREADED
static __BTRC_ARC_BIAS_COLD int __btrc_arc_release_acyclic_slow(
        void* object, const __btrc_arc_type* type) {
    return __btrc_cycle_fast_acyclic(object, type);
}
#endif
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_release_acyclic(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)type;
    __btrc_arc_drop_batch(object);
    return 0;
#elif defined(BTRC_SINGLE_THREADED)
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    return __btrc_cycle_fast_single_leaf(object, type, &header->rc,
        header->edge_rc, header->state == __BTRC_ARC_LIVE);
#else
    (void)__btrc_cycle_fast_single_leaf;
#ifdef __BTRC_ARC_BIASED
    if (__btrc_arc_drop_bias(__btrc_arc_header_of(object))) return 0;
#endif
    return __btrc_arc_release_acyclic_slow(object, type);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release_acyclic */
/* btrc-runtime-helper:begin __btrc_arc_invalidate */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_invalidate(void* object) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)object;
    return 0;
#else
    return __btrc_cycle_invalidate(object);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_invalidate */
/* btrc-runtime-helper:begin __btrc_cycle_delete_root */
static inline int __btrc_cycle_delete_root(void* object, int reserve) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (!reserve) {
        __BTRC_AS(&header->rc, 1, memory_order_release);
        return 1;
    }
#ifdef BTRC_SINGLE_THREADED
    header->rc = 0;
    return 1;
#else
    int expected = 1;
    return __BTRC_ACASS(&header->rc, &expected, 0, memory_order_seq_cst, memory_order_acquire);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_delete_root */
/* btrc-runtime-helper:begin __btrc_cycle_delete_clear */
typedef struct {
    volatile void* storage;
    __btrc_arc_slot_access_fn access;
    void (*unlink)(void*, void*);
} __btrc_delete_access;

static inline int __btrc_cycle_delete_clear(void* opaque, void* object) {
    __btrc_delete_access* slot = (__btrc_delete_access*)opaque;
    return slot->access(slot->storage, object, NULL, 1) == object;
}
/* btrc-runtime-helper:end __btrc_cycle_delete_clear */
/* btrc-runtime-helper:begin __btrc_cycle_dispose_unlink */
#define __btrc_cycle_dispose_unlink(slot, object, owner) \
    (((__btrc_delete_access*)(slot))->unlink((object), (owner)))
/* btrc-runtime-helper:end __btrc_cycle_dispose_unlink */
/* btrc-runtime-helper:begin __btrc_cycle_dispose_clear_witness */
#define __btrc_cycle_dispose_clear_witness(object) \
    __BTRC_AS(&__btrc_arc_header_of(object)->live_witness, NULL, memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_cycle_dispose_clear_witness */
/* btrc-runtime-helper:begin __btrc_cycle_delete_retire */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline void __btrc_cycle_delete_retire(void* opaque, void* object, void* owner) {
    (void)opaque;
    if (owner) __btrc_arc_header_of(object)->rc = 0;
    __btrc_arc_enqueue_locked(object);
}
#else
#define __btrc_cycle_delete_retire __btrc_cycle_dispose_retire
#endif
/* btrc-runtime-helper:end __btrc_cycle_delete_retire */
/* btrc-runtime-helper:begin __btrc_cycle_dispose_open */
static inline void* __btrc_cycle_dispose_open(void* opaque, size_t* index) {
    __btrc_delete_access* slot = opaque;
    *index = __btrc_arc_slot_stripe((const void*)slot->storage);
    __btrc_arc_slot_lock(*index);
    return slot->access(slot->storage, NULL, NULL, 0);
}
/* btrc-runtime-helper:end __btrc_cycle_dispose_open */
/* btrc-runtime-helper:begin __btrc_cycle_dispose_close */
#define __btrc_cycle_dispose_close __btrc_arc_slot_unlock
/* btrc-runtime-helper:end __btrc_cycle_dispose_close */
/* btrc-runtime-helper:begin __btrc_arc_delete_checked */
/* Only the edge entry point needs to link the incoming-list maintenance code. */
static inline int __btrc_arc_delete_checked(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access, void* owner,
        const __btrc_arc_type* fallback, void (*unlink_edge)(void*, void*)) {
    if (!slot_storage || !access) return 1;
    __btrc_delete_access slot = {slot_storage, access, unlink_edge};
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)fallback;
    (void)__btrc_arc_type_of;
    void* object = access(slot_storage, NULL, NULL, 0);
    if (!object) return 1;
    return __btrc_cycle_dispose_batch(&slot, object, owner, &__btrc_arc_header_of(object)->rc);
#else
    return __btrc_cycle_dispose_delete(&slot, owner, fallback);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_delete_checked */
/* btrc-runtime-helper:begin __btrc_arc_destroy_slot */
static __BTRC_ARC_NOINLINE int __btrc_arc_destroy_slot(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* fallback) {
    if (!__btrc_arc_delete_checked(slot_storage, access, NULL, fallback, NULL))
        __btrc_error_raise("cannot delete shared managed object");
    return 0;
}
/* btrc-runtime-helper:end __btrc_arc_destroy_slot */
/* btrc-runtime-helper:begin __btrc_arc_destroy_edge */
static __BTRC_ARC_NOINLINE int __btrc_arc_destroy_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access, void* owner,
        const __btrc_arc_type* fallback) {
    void (*unlink_edge)(void*, void*) = NULL;
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
    unlink_edge = __btrc_arc_unregister_incoming;
#endif
    if (owner && !__btrc_arc_delete_checked(slot_storage, access, owner, fallback, unlink_edge))
        __btrc_error_raise("cannot delete shared managed object");
    return 0;
}
/* btrc-runtime-helper:end __btrc_arc_destroy_edge */
/* btrc-runtime-helper:begin __btrc_cycle_collector_state */

/* ARC cycle collector: typed graph snapshot, O(vertices + edges). */
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
/* Only the ABI callbacks and addressable slots need native storage. */
typedef struct {
    volatile void* slot_storage;
    __btrc_arc_slot_access_fn access;
} __btrc_cycle_slot;
typedef struct {
    BtrcCycleGraph graph;
    BtrcCycleCursor cursor;
    __btrc_cycle_callbacks* callbacks;
    __btrc_cycle_slot* slots;
    __btrc_field_visit_fn visitor;
    BtrcCycleIndex objects;
    BtrcCycleIndex locations;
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
/* btrc-runtime-helper:begin __btrc_cycle_same_callbacks */
static inline int __btrc_cycle_same_callbacks(void* opaque, int row, const void* descriptor) {
    const __btrc_cycle_context* context = opaque;
    const __btrc_arc_type* type = descriptor;
    const __btrc_cycle_callbacks* callbacks = &context->callbacks[row];
    return callbacks->visit == type->visit && callbacks->destroy == type->destroy;
}
/* btrc-runtime-helper:end __btrc_cycle_same_callbacks */
/* btrc-runtime-helper:begin __btrc_cycle_append_vertex */
static inline int __btrc_cycle_append_vertex(void* opaque, void* object, const void* descriptor) {
    __btrc_cycle_context* context = opaque;
    const __btrc_arc_type* type = descriptor;
    context->callbacks = (__btrc_cycle_callbacks*)__btrc_cycle_grow_vertices(
        &context->graph, 1, context->callbacks, sizeof(*context->callbacks));
    int index = __btrc_cycle_vertex(&context->graph, object);
    context->callbacks[index] = (__btrc_cycle_callbacks){type->visit, type->destroy};
    return index;
}
/* btrc-runtime-helper:end __btrc_cycle_append_vertex */
/* btrc-runtime-helper:begin __btrc_arc_graph_primitives */

#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_add_object(__btrc_cycle_context* context,
        void* object, const __btrc_arc_type* fallback) {
    return __btrc_cycle_index_object(context, &context->objects, context->graph.vertex_count, object, fallback);
}
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_record_edge(
        __btrc_cycle_context* context, int target, volatile void* slot_storage,
        __btrc_arc_slot_access_fn access, int live) {
    context->slots = (__btrc_cycle_slot*)__btrc_cycle_grow_edges(
        &context->graph, 1, context->slots, sizeof(*context->slots));
    int edge = __btrc_cycle_connect(&context->graph, target, live != 0);
    if (edge < 0) return 0;
    context->slots[edge] = (__btrc_cycle_slot){slot_storage, access};
    return 1;
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_reset_context(__btrc_cycle_context* context) {
    context->cursor = (BtrcCycleCursor){0};
    __btrc_cycle_graph_reset(&context->graph);
    __btrc_cycle_reset_index(&context->objects);
    __btrc_cycle_reset_index(&context->locations);
}
#endif

/* btrc-runtime-helper:end __btrc_arc_graph_primitives */
/* btrc-runtime-helper:begin __btrc_cycle_visit_fields */
static inline void __btrc_cycle_visit_fields(void* opaque, int index) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    __btrc_visit_fn visit = context->callbacks[index].visit;
    if (visit) visit(context->graph.vertices[index].object, context->visitor, context);
}
/* btrc-runtime-helper:end __btrc_cycle_visit_fields */
/* btrc-runtime-helper:begin __btrc_cycle_observe */
static inline void __btrc_cycle_observe(void* object, BtrcCycleCounts* counts, int check) {
    if (check) __btrc_arc_validate(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef __BTRC_ARC_BIASED
    counts->biased = __btrc_arc_bias_snapshot_shared(object);
#else
    counts->biased = 0;
#endif
    counts->references = __BTRC_AL(&header->rc, memory_order_acquire);
    counts->edges = __BTRC_AL(&header->edge_rc, memory_order_acquire);
    counts->traced = header->type && header->type->visit;
}
/* btrc-runtime-helper:end __btrc_cycle_observe */
/* btrc-runtime-helper:begin __btrc_arc_clock */
/* The test clock advances by work units. Strict C11 hosts without a
 * monotonic clock use UTC. If neither clock is available, do one quantum. */
static __BTRC_ARC_BIAS_UNUSED long long __btrc_arc_clock(void) {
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
/* btrc-runtime-helper:end __btrc_arc_clock */
/* btrc-runtime-helper:begin __btrc_cycle_expired */
static __BTRC_ARC_BIAS_UNUSED int __btrc_cycle_expired(long long start, long long budget_ns) {
    if (!budget_ns) return 0;
    return __btrc_cycle_budget_expired(start, __btrc_arc_clock(), budget_ns);
}
/* btrc-runtime-helper:end __btrc_cycle_expired */
/* btrc-runtime-helper:begin __btrc_cycle_construction_add */
static inline int __btrc_cycle_construction_add(void* opaque, void* root) {
    return __btrc_cycle_add_object((__btrc_cycle_context*)opaque, root, NULL);
}
/* btrc-runtime-helper:end __btrc_cycle_construction_add */
/* btrc-runtime-helper:begin __btrc_abandon_fail */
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
/* btrc-runtime-helper:end __btrc_abandon_fail */
/* btrc-runtime-helper:begin __btrc_cycle_invalidate_witness */
static inline int __btrc_cycle_invalidate_witness(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int changed = 0;
    if (__BTRC_AL(&header->live_witness, memory_order_acquire) != NULL) {
        __BTRC_AS(&header->live_witness, NULL, memory_order_release);
        changed = 1;
    }
    if (__BTRC_AL(&header->witness_root, memory_order_acquire) != 0) {
        __BTRC_AS(&header->witness_root, 0, memory_order_release);
        changed = 1;
    }
    return changed;
}
/* btrc-runtime-helper:end __btrc_cycle_invalidate_witness */
/* btrc-runtime-helper:begin __btrc_cycle_invalidate_epoch */
static inline void __btrc_cycle_invalidate_epoch(void) { __btrc_arc_bump_epoch(); }
/* btrc-runtime-helper:end __btrc_cycle_invalidate_epoch */
/* btrc-runtime-helper:begin __btrc_cycle_partial_clear */
static inline void* __btrc_cycle_partial_clear(void* opaque, int slot, void* object) {
    __btrc_cycle_context* context = opaque;
    __btrc_cycle_slot* entry = &context->slots[slot];
    return entry->access(entry->slot_storage, object, NULL, 1);
}
/* btrc-runtime-helper:end __btrc_cycle_partial_clear */
/* btrc-runtime-helper:begin __btrc_cycle_partial_edges */
static inline int __btrc_cycle_partial_edges(void* object, int acquire) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    return acquire ? __BTRC_AL(&header->edge_rc, memory_order_acquire)
                   : __BTRC_AL(&header->edge_rc, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_partial_edges */
/* btrc-runtime-helper:begin __btrc_cycle_partial_owner */
static inline int __btrc_cycle_partial_owner(void* object) {
#ifdef __BTRC_ARC_BIASED
    unsigned int bias = __BTRC_AL(&__btrc_arc_header_of(object)->bias_owner, memory_order_acquire);
    if (bias != __BTRC_BIAS_SHARED) return (int)(bias >> 2);
#else
    (void)object;
#endif
    return -1;
}
/* btrc-runtime-helper:end __btrc_cycle_partial_owner */
/* btrc-runtime-helper:begin __btrc_cycle_partial_refs */
#define __btrc_cycle_partial_refs(obj) __BTRC_AL(&__btrc_arc_header_of(obj)->rc, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_partial_refs */
/* btrc-runtime-helper:begin __btrc_cycle_partial_apply */
/* A negative remaining count requests the biased atomic decrement. */
static inline int __btrc_cycle_partial_apply(void* object, int edges, int remaining, int suppress) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (edges >= 0) __BTRC_AS(&header->edge_rc, edges, memory_order_release);
    int before = 0;
#ifdef __BTRC_ARC_BIASED
    if (remaining < 0) {
        before = __BTRC_AFS(&header->rc, 1, memory_order_seq_cst);
    } else
#endif
    {
        __BTRC_AS(&header->rc, remaining, memory_order_release);
    }
    if (suppress) header->suppress_hook = 1;
    return before;
}
/* btrc-runtime-helper:end __btrc_cycle_partial_apply */
/* btrc-runtime-helper:begin __btrc_cycle_partial_merge */
static inline void* __btrc_cycle_partial_merge(void* object, int owner, int cyclic_only) {
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (header->bias_queued || (cyclic_only && (!header->type || !header->type->visit))) return NULL;
    return __btrc_arc_bias_queue_merge_locked(object, (unsigned int)owner, __btrc_arc_bias_drop_general);
#else
    (void)object; (void)owner; (void)cyclic_only;
    return NULL;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_partial_merge */
/* btrc-runtime-helper:begin __btrc_cycle_construction_drop */
static inline void* __btrc_cycle_construction_drop(void* opaque, int slot, void* owner, void* object, int suppress) {
    return __btrc_cycle_drop_partial(opaque, slot, owner, object, suppress);
}
/* btrc-runtime-helper:end __btrc_cycle_construction_drop */
/* btrc-runtime-helper:begin __btrc_cycle_construction_dead */
static inline int __btrc_cycle_construction_dead(void* object, int live) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int references = __BTRC_AL(&header->rc, memory_order_acquire);
    if (live == 1 || (live == 2 && references > 0)) {
        __btrc_arc_validate(object);
        return 0;
    }
    if (references != 0 || __BTRC_AL(&header->edge_rc, memory_order_acquire) != 0 || header->incoming != NULL)
        __btrc_abandon_fail("partial construction retained a reference");
    return 1;
}
/* btrc-runtime-helper:end __btrc_cycle_construction_dead */
/* btrc-runtime-helper:begin __btrc_cycle_enqueue_partial */
static inline void __btrc_cycle_enqueue_partial(void* object, int root) {
    if (root) __btrc_arc_header_of(object)->suppress_hook = 1;
    __btrc_arc_enqueue_locked(object);
}
/* btrc-runtime-helper:end __btrc_cycle_enqueue_partial */
/* btrc-runtime-helper:begin __btrc_cycle_abandon_drop */
static inline int __btrc_cycle_abandon_drop(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    header->suppress_hook = 1;
    if (--header->rc != 0) return 0;
    __btrc_arc_enqueue_locked(object);
    return 1;
}
/* btrc-runtime-helper:end __btrc_cycle_abandon_drop */
/* btrc-runtime-helper:begin __btrc_cycle_abandon_exit */
static inline void __btrc_cycle_abandon_exit(void* context) {
    __btrc_arc_bias_drain_ctx((__btrc_arc_bias_ctx*)context);
}
/* btrc-runtime-helper:end __btrc_cycle_abandon_exit */
/* btrc-runtime-helper:begin __btrc_cycle_dispose_prepare */
static void __btrc_abandon_snapshot_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* type, void* opaque) {
    if (!slot_storage || !access) return;
    void* object = access(slot_storage, NULL, NULL, 0);
    __btrc_cycle_context* context = opaque;
    const __btrc_cycle_slot slot = {slot_storage, access};
    __btrc_cycle_dispose_capture(context, &context->locations, context->graph.edge_count,
        object, type, (const void*)slot_storage, &slot);
}

static inline void __btrc_cycle_dispose_prepare(void* opaque, int root_count) {
    __btrc_cycle_context* context = opaque;
    /* The scratch graph can be borrowed. Unfinished seeds are still queued. */
    __btrc_arc_shared.candidate_changed = NULL;
    __btrc_cycle_reset_context(context);
    context->callbacks = (__btrc_cycle_callbacks*)__btrc_cycle_grow_vertices(
        &context->graph, root_count, context->callbacks, sizeof(*context->callbacks));
    context->visitor = __btrc_abandon_snapshot_edge;
}
/* btrc-runtime-helper:end __btrc_cycle_dispose_prepare */
/* btrc-runtime-helper:begin __btrc_arc_abandon_graph */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_arc_abandon_graph(roots, count) __btrc_cycle_abandon_batch((roots), (count))
#else
static __BTRC_ARC_BIAS_UNUSED int __btrc_arc_abandon_graph(void** roots, int root_count) {
    BtrcCycleExits exits = {0};
    __btrc_cycle_context* context = &__btrc_cycle_scratch;
    __btrc_cycle_dispose_snapshot(&__btrc_tls.arc_topology_depth, context, &context->graph,
        &context->cursor, roots, root_count, &exits);
#ifdef __BTRC_ARC_BIASED
    __btrc_cycle_abandon_exits(exits.contexts, exits.count);
#endif
    return 1;
}
#endif
/* btrc-runtime-helper:end __btrc_arc_abandon_graph */
/* btrc-runtime-helper:begin __btrc_arc_abandon_callback_state */
typedef void (*__btrc_abandon_drain_fn)(void);
/* __btrc_tls.abandon_drain_callback lives in the thread-local record __btrc_tls. */
/* btrc-runtime-helper:end __btrc_arc_abandon_callback_state */
/* btrc-runtime-helper:begin __btrc_arc_abandon_queue_state */
static inline __BTRC_ARC_BIAS_UNUSED void** __btrc_arc_take_abandons(void) {
    __btrc_tls_record* tls = &__btrc_tls;
    tls->abandon_drain_callback = NULL;
    return __btrc_cycle_take_roots(&tls->abandon);
}
/* btrc-runtime-helper:end __btrc_arc_abandon_queue_state */
/* btrc-runtime-helper:begin __btrc_arc_abandon_queue_drain */
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drain_pending_abandons(void) {
    __btrc_abandon_drain_fn callback =
        __btrc_tls.abandon_drain_callback;
    if (callback) callback();
}
/* btrc-runtime-helper:end __btrc_arc_abandon_queue_drain */
/* btrc-runtime-helper:begin __btrc_cycle_abandon_take */
static inline void** __btrc_cycle_abandon_take(int* count) {
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
        *count = -1;
        return NULL;
    }
#endif
    *count = __btrc_tls.abandon.count;
    return __btrc_arc_take_abandons();
}
/* btrc-runtime-helper:end __btrc_cycle_abandon_take */
/* btrc-runtime-helper:begin __btrc_cycle_abandon_stage */
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drain_abandon_queue(void) {
    __btrc_cycle_abandon_queue(__btrc_tls.arc_topology_depth);
}

static inline const char* __btrc_cycle_abandon_stage(void* object) {
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    __btrc_arc_validate_unlocked(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    const char* failure = __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
        ? __btrc_cycle_defer_root(&__btrc_tls.abandon, object)
        : "invalid deferred construction abandon";
    if (!failure) {
        __btrc_tls.abandon_drain_callback = __btrc_arc_drain_abandon_queue;
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
        __BTRC_AS(&__btrc_arc_topology_flush_pending, 1, memory_order_release);
#endif
    }
    __btrc_arc_mutator_leave(stripe);
    return failure;
}
/* btrc-runtime-helper:end __btrc_cycle_abandon_stage */
/* btrc-runtime-helper:begin __btrc_arc_abandon */
static __BTRC_ARC_BIAS_COLD void __btrc_arc_abandon(void* object) {
    __btrc_cycle_abandon_object(object, __btrc_tls.arc_topology_depth);
}
/* btrc-runtime-helper:end __btrc_arc_abandon */
/* btrc-runtime-helper:begin __btrc_cycle_owner_exited */
static inline int __btrc_cycle_owner_exited(void* context) {
#ifdef __BTRC_ARC_BIASED
    return __BTRC_AL(&((__btrc_arc_bias_ctx*)context)->exited, memory_order_acquire);
#else
    (void)context;
    return 1;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_owner_exited */
/* btrc-runtime-helper:begin __btrc_cycle_seed_row */
static inline int __btrc_cycle_seed_row(void* opaque, int row, int full) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    void* object = __btrc_suspects.objects[row];
    if (full) __BTRC_AS(&__btrc_arc_header_of(object)->in_suspects, 0, memory_order_release);
    if (__btrc_cycle_externally_owned(object)) return 0;
    const __btrc_cycle_callbacks* callbacks = (const __btrc_cycle_callbacks*)__btrc_suspects.callbacks;
    __btrc_arc_type fallback = {.visit = callbacks[row].visit, .destroy = callbacks[row].destroy};
    int before = context->graph.vertex_count;
    int root = __btrc_cycle_add_object(context, object, &fallback);
    __btrc_cycle_discover(&context->graph, root, false);
    return context->graph.vertex_count != before;
}
/* btrc-runtime-helper:end __btrc_cycle_seed_row */
/* btrc-runtime-helper:begin __btrc_cycle_publish_witness */
static inline void __btrc_cycle_publish_witness(void* object, int live) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (live != 1) {
        __BTRC_AS(&header->live_witness, NULL, memory_order_release);
    } else if (__BTRC_AL(&header->rc, memory_order_acquire)
            == __BTRC_AL(&header->edge_rc, memory_order_acquire)
            && !__BTRC_AL(&header->live_witness, memory_order_acquire)) {
        __BTRC_AS(&header->live_witness, object, memory_order_release);
    }
}
/* btrc-runtime-helper:end __btrc_cycle_publish_witness */
/* btrc-runtime-helper:begin __btrc_cycle_queue_dead */
static inline void __btrc_cycle_queue_dead(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (__BTRC_AL(&header->rc, memory_order_acquire) != 0
            || __BTRC_AL(&header->edge_rc, memory_order_acquire) != 0)
        __btrc_runtime_fatal("btrc: dead cycle retained an owned reference");
    if (header->incoming != NULL)
        __btrc_runtime_fatal("btrc: dead cycle retained an incoming owner");
    __btrc_forget_suspect(object);
    __btrc_arc_enqueue_locked(object);
}
/* btrc-runtime-helper:end __btrc_cycle_queue_dead */
/* btrc-runtime-helper:begin __btrc_cycle_detach_slot */
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_detach(void* owner, void* object,
        volatile void* slot, __btrc_arc_slot_access_fn access) {
    if (access(slot, object, NULL, 1) != object)
        __btrc_runtime_fatal("btrc: managed graph changed during cycle collection");
    __btrc_arc_unregister_incoming(object, owner);
    __btrc_arc_header* target = __btrc_arc_header_of(object);
    int rc = __BTRC_AL(&target->rc, memory_order_acquire);
    int erc = __BTRC_AL(&target->edge_rc, memory_order_acquire);
    if (rc <= 0 || erc <= 0)
        __btrc_runtime_fatal("btrc: managed edge count underflow");
    __BTRC_AS(&target->edge_rc, erc - 1, memory_order_release);
    __BTRC_AS(&target->rc, rc - 1, memory_order_release);
    if (rc > 1) __btrc_arc_validate(object);
}
static inline void __btrc_cycle_detach_slot(void* opaque, int index, void* owner, void* target) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    __btrc_cycle_slot* slot = &context->slots[index];
    __btrc_cycle_detach(owner, target, slot->slot_storage, slot->access);
}
/* btrc-runtime-helper:end __btrc_cycle_detach_slot */
/* btrc-runtime-helper:begin __btrc_cycle_topology_open */
#define __btrc_cycle_topology_open() __btrc_arc_any_topology_active()
/* btrc-runtime-helper:end __btrc_cycle_topology_open */
/* btrc-runtime-helper:begin __btrc_cycle_flush_request */
static inline int __btrc_cycle_flush_request(int pending) {
    int flush = __BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_acquire) != 0;
    if (!pending && flush && !__btrc_cycle_topology_open()
            && __BTRC_AL(&__btrc_arc_topology_active, memory_order_relaxed) == 0)
        __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
    return flush;
}
/* btrc-runtime-helper:end __btrc_cycle_flush_request */
/* btrc-runtime-helper:begin __btrc_cycle_frame_open */
#define __btrc_cycle_frame_open() (__BTRC_AL(&__btrc_arc_frame_depth, memory_order_acquire) > 0)
/* btrc-runtime-helper:end __btrc_cycle_frame_open */
/* btrc-runtime-helper:begin __btrc_cycle_defer_frame */
static inline void __btrc_cycle_defer_frame(int clear_flush) {
    if (clear_flush)
        __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
    __BTRC_AS(&__btrc_arc_frame_collect_due, 1, memory_order_release);
}
/* btrc-runtime-helper:end __btrc_cycle_defer_frame */
/* btrc-runtime-helper:begin __btrc_cycle_backoff */
#define __btrc_cycle_backoff(spins) __btrc_arc_lock_backoff(spins)
/* btrc-runtime-helper:end __btrc_cycle_backoff */
/* btrc-runtime-helper:begin __btrc_cycle_capture_target */
static inline int __btrc_cycle_capture_target(void* opaque, void* object, const void* descriptor, int* unseen) {
    __btrc_cycle_context* context = opaque;
    int target = __btrc_cycle_add_object(context, object, descriptor);
    *unseen = context->graph.vertices[target].state == 0;
    return target;
}
/* btrc-runtime-helper:end __btrc_cycle_capture_target */
/* btrc-runtime-helper:begin __btrc_cycle_capture_link */
static inline int __btrc_cycle_capture_link(void* opaque, int target, const void* slot, int live) {
    const __btrc_cycle_slot* entry = slot;
    return __btrc_cycle_record_edge(opaque, target, entry->slot_storage, entry->access, live);
}
/* btrc-runtime-helper:end __btrc_cycle_capture_link */
/* btrc-runtime-helper:begin __btrc_cycle_clear_total */
#define __btrc_cycle_clear_total() __BTRC_AS(&__btrc_suspect_count_atomic, 0, memory_order_release)
/* btrc-runtime-helper:end __btrc_cycle_clear_total */
/* btrc-runtime-helper:begin __btrc_cycle_record_total */
#define __btrc_cycle_record_total(additions) __BTRC_AS(&__btrc_s_last, (additions), memory_order_release)
/* btrc-runtime-helper:end __btrc_cycle_record_total */
/* btrc-runtime-helper:begin __btrc_cycle_count_pass */
static inline void __btrc_cycle_count_pass(void) {
#ifdef BTRC_SINGLE_THREADED
    __btrc_cycle_collections_atomic++;
#else
    __BTRC_AFA(&__btrc_cycle_collections_atomic, 1ULL, memory_order_relaxed);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_count_pass */
/* btrc-runtime-helper:begin __btrc_cycle_begin */
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_snapshot_edge(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* type, void* opaque) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    if (!slot_storage || !access) return;
    void* object = access(slot_storage, NULL, NULL, 0);
    const __btrc_arc_type* concrete = object ? __btrc_arc_type_of(object, type) : NULL;
    const __btrc_cycle_slot slot = {slot_storage, access};
    __btrc_cycle_capture_edge(context, &context->locations, context->graph.edge_count,
        object, concrete, concrete && !concrete->visit, (const void*)slot_storage, &slot);
}
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_begin(void* opaque, int budgeted) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    __btrc_cycle_reset_context(context);
    BtrcCycleOwners* owners = NULL;
    void* current = NULL;
#ifdef __BTRC_ARC_BIASED
    owners = &__btrc_suspect_owners;
    current = __btrc_tls.arc_bias_ctx;
    context->owner = current;
#endif
    int selected = __btrc_cycle_select(owners, current, context, __btrc_suspects.objects,
        &__btrc_suspect_index.count, &context->graph.seed_count, budgeted != 0);
    __btrc_cycle_selection_complete(&__btrc_suspect_index, selected);
}
/* btrc-runtime-helper:end __btrc_cycle_begin */
/* btrc-runtime-helper:begin __btrc_cycle_watch_candidates */
/* The observer reads only the frozen address index between passes. */
static __BTRC_ARC_BIAS_UNUSED void __btrc_cycle_candidate_changed(void* object) {
    if (__btrc_cycle_lookup(&__btrc_cycle_scratch.objects, object) >= 0)
        __BTRC_AS(&__btrc_cycle_dirty, 1, memory_order_release);
}
static inline void __btrc_cycle_watch_candidates(void) {
    __BTRC_AS(&__btrc_cycle_dirty, 0, memory_order_release);
    __btrc_arc_shared.candidate_changed = __btrc_cycle_candidate_changed;
}
/* btrc-runtime-helper:end __btrc_cycle_watch_candidates */
/* btrc-runtime-helper:begin __btrc_cycle_detach_visitor */
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_detach_current(
        volatile void* slot, __btrc_arc_slot_access_fn access,
        const __btrc_arc_type* type, void* opaque) {
    (void)type;
    if (!slot || !access) return;
    void* object = access(slot, NULL, NULL, 0);
    if (!object) return;
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    int target = __btrc_cycle_lookup(&context->objects, object);
    if (target < 0 || context->graph.vertices[target].live) return;
    __btrc_cycle_detach(context->graph.vertices[context->graph.source].object, object, slot, access);
}
static inline void __btrc_cycle_detach_visitor(void* opaque) {
    ((__btrc_cycle_context*)opaque)->visitor = __btrc_cycle_detach_current;
}
/* btrc-runtime-helper:end __btrc_cycle_detach_visitor */
/* btrc-runtime-helper:begin __btrc_cycle_reclaim_lock */
static inline void __btrc_cycle_reclaim_lock(void* opaque, int suspend, int detach) {
    __btrc_cycle_context* context = (__btrc_cycle_context*)opaque;
    __btrc_cycle_prepare_reclaim(context, &context->locations, suspend, detach);
}
/* btrc-runtime-helper:end __btrc_cycle_reclaim_lock */
/* btrc-runtime-helper:begin __btrc_cycle_try_gate */
static inline int __btrc_cycle_try_gate(void) {
    __btrc_arc_lock_raw();
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)) {
        __btrc_arc_unlock_raw();
        __btrc_runtime_fatal("btrc: ARC operation after shutdown");
    }
    if (!__btrc_collecting && !__btrc_arc_snapshot_busy()) return 1;
    __btrc_arc_unlock_raw();
    return 0;
}
/* btrc-runtime-helper:end __btrc_cycle_try_gate */
/* btrc-runtime-helper:begin __btrc_cycle_owner_ready */
#ifdef __BTRC_ARC_BIASED
static inline int __btrc_cycle_owner_ready(int exclusive) {
    __btrc_arc_bias_ctx* self = __btrc_tls.arc_bias_ctx;
    if (!exclusive) __btrc_arc_suspect_lock();
    int available = __btrc_unbound_suspects.first || (self && self->suspects.first)
        || __btrc_cycle_has_owner(&__btrc_suspect_owners, self);
    if (!exclusive) __btrc_arc_suspect_unlock();
    return available;
}
#else
#define __btrc_cycle_owner_ready(exclusive) (1)
#endif
/* btrc-runtime-helper:end __btrc_cycle_owner_ready */
/* btrc-runtime-helper:begin __btrc_cycle_flush_pending */
#define __btrc_cycle_flush_pending() __BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_cycle_flush_pending */
/* btrc-runtime-helper:begin __btrc_cycle_set_flush */
static inline void __btrc_cycle_set_flush(int pending) {
    if (pending) __BTRC_AS(&__btrc_arc_topology_flush_pending, 1, memory_order_seq_cst);
    else __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
}
/* btrc-runtime-helper:end __btrc_cycle_set_flush */
/* btrc-runtime-helper:begin __btrc_cycle_close_gate */
static inline int __btrc_cycle_close_gate(void) {
    __BTRC_AS(&__btrc_arc_snapshotting, 1, memory_order_seq_cst);
    return __BTRC_AL(&__btrc_arc_frame_depth, memory_order_seq_cst);
}
/* btrc-runtime-helper:end __btrc_cycle_close_gate */
/* btrc-runtime-helper:begin __btrc_cycle_leave_gate */
static inline void __btrc_cycle_leave_gate(int closed) {
    if (closed) __BTRC_AS(&__btrc_arc_snapshotting, 0, memory_order_release);
    __btrc_arc_unlock_raw();
}
/* btrc-runtime-helper:end __btrc_cycle_leave_gate */
/* btrc-runtime-helper:begin __btrc_cycle_exclude_mutators */
static inline void __btrc_cycle_exclude_mutators(void) {
    __btrc_collecting = 1;
    __btrc_cycle_set_flush(0);
    __btrc_arc_unlock_raw();
    __btrc_arc_drain_all_mutators();
}
/* btrc-runtime-helper:end __btrc_cycle_exclude_mutators */
/* btrc-runtime-helper:begin __btrc_cycle_borrow_snapshot */
static inline void __btrc_cycle_borrow_snapshot(BtrcCycleSnapshot* snapshot) {
    __btrc_cycle_context* context = &__btrc_cycle_scratch;
    snapshot->graph = &context->graph;
    snapshot->cursor = &context->cursor;
    snapshot->context = context;
    snapshot->resume = __btrc_arc_shared.candidate_changed
        && !__BTRC_AL(&__btrc_cycle_dirty, memory_order_acquire)
#ifdef __BTRC_ARC_BIASED
        && __btrc_cycle_eligible(context->owner, __btrc_tls.arc_bias_ctx)
#endif
        ;
    __btrc_arc_shared.candidate_changed = NULL;
    snapshot->pending = __btrc_suspect_index.count;
    if (snapshot->pending) context->visitor = __btrc_cycle_snapshot_edge;
}
/* btrc-runtime-helper:end __btrc_cycle_borrow_snapshot */
/* btrc-runtime-helper:begin __btrc_cycle_finish_snapshot */
static inline void __btrc_cycle_finish_snapshot(void) {
    __btrc_collecting = 0;
    __btrc_cycle_leave_gate(1);
}
/* btrc-runtime-helper:end __btrc_cycle_finish_snapshot */
/* btrc-runtime-helper:begin __btrc_cycle_continue */
/* The callback is installed lazily. An acyclic program has no direct
 * call to the snapshot gate and does not link the graph collector. */
static inline int __btrc_cycle_continue(BtrcCycleDrain* run) {
    __btrc_arc_cycle_step_fn step = __BTRC_AL(&__btrc_arc_shared.cycle_step, memory_order_acquire);
    if (step) return step(run);
    (void)__btrc_cycle_flush_request(0);
    return 0;
}
/* btrc-runtime-helper:end __btrc_cycle_continue */
/* btrc-runtime-helper:begin __btrc_cycle_resume */
#define __btrc_cycle_resume() ((void)(__btrc_tls.arc_retire_cleanup = NULL))
/* btrc-runtime-helper:end __btrc_cycle_resume */
/* btrc-runtime-helper:begin __btrc_cycle_claim_destroy */
static inline void __btrc_cycle_claim_destroy(void* raw) {
    __btrc_arc_header* header = (__btrc_arc_header*)raw;
    __BTRC_AS(&header->state, __BTRC_ARC_DESTROYING, memory_order_release);
#ifndef BTRC_SINGLE_THREADED
    for (unsigned int spins = 0u; __BTRC_AL(&header->pin_lock, memory_order_acquire) != 0u;)
        __btrc_arc_lock_backoff(&spins);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_claim_destroy */
/* btrc-runtime-helper:begin __btrc_cycle_run_hook */
static inline void __btrc_cycle_run_hook(const void* raw, void* object) {
    const __btrc_arc_type* type = (const __btrc_arc_type*)raw;
    (void)type->guard(type->hook, object, NULL, 0);
}
/* btrc-runtime-helper:end __btrc_cycle_run_hook */
/* btrc-runtime-helper:begin __btrc_cycle_run_destroy */
static inline void __btrc_cycle_run_destroy(const void* raw, void* object) {
    ((const __btrc_arc_type*)raw)->destroy(object);
}
/* btrc-runtime-helper:end __btrc_cycle_run_destroy */
/* btrc-runtime-helper:begin __btrc_cycle_uncaught */
#define __btrc_cycle_uncaught(raw) __btrc_arc_raise_unlocked((const __btrc_arc_type*)(raw), __btrc_tls.error_msg)
/* btrc-runtime-helper:end __btrc_cycle_uncaught */
/* btrc-runtime-helper:begin __btrc_cycle_destroy */
static inline int __btrc_cycle_destroy(void* object, int* cascade) {
    __btrc_tls_record* tls = &__btrc_tls;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    const int batch = 1;
#else
    const int batch = 0;
    if (__BTRC_AL(&header->state, memory_order_acquire) != __BTRC_ARC_QUEUED)
        __btrc_runtime_fatal("btrc: invalid deferred ARC state");
#endif
    const __btrc_arc_type* type = header->type;
    return __btrc_cycle_dispose(&tls->arc_deferred, object, header, type,
        &header->deferred_next, &header->suppress_hook, type->hook != NULL,
        type->visit != NULL, batch, cascade, &tls->error_pending);
}
/* btrc-runtime-helper:end __btrc_cycle_destroy */
/* btrc-runtime-helper:begin __btrc_cycle_poll_merges */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_poll_merges() __btrc_arc_bias_poll_drain(&__btrc_tls)
#else
#define __btrc_cycle_poll_merges() ((void)0)
#endif
/* btrc-runtime-helper:end __btrc_cycle_poll_merges */
/* btrc-runtime-helper:begin __btrc_cycle_shutdown_started */
#define __btrc_cycle_shutdown_started() __BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_shutdown_started */
/* btrc-runtime-helper:begin __btrc_cycle_request_flush */
#define __btrc_cycle_request_flush() __BTRC_AS(&__btrc_arc_topology_flush_pending, 1, memory_order_release)
/* btrc-runtime-helper:end __btrc_cycle_request_flush */
/* btrc-runtime-helper:begin __btrc_cycle_flush_requested */
#define __btrc_cycle_flush_requested() __BTRC_AL(&__btrc_arc_topology_flush_pending, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_flush_requested */
/* btrc-runtime-helper:begin __btrc_cycle_final_track */
static inline int __btrc_cycle_final_track(size_t stripe, int delta) {
#ifdef BTRC_SINGLE_THREADED
    (void)stripe; (void)delta; return 1;
#else
    _Atomic int* active = &__btrc_arc_shared.stripes[stripe].drains;
    return delta > 0 ? __BTRC_AFA(active, 1, memory_order_relaxed) : __BTRC_AFS(active, 1, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_final_track */
/* btrc-runtime-helper:begin __btrc_cycle_final_park */
typedef void (*__btrc_cycle_final_callback)(int, int, int);
#define __btrc_cycle_final_park(fn) ((void)(__btrc_tls.arc_retire_cleanup = *(const __btrc_cycle_final_callback*)(fn)))
/* btrc-runtime-helper:end __btrc_cycle_final_park */
/* btrc-runtime-helper:begin __btrc_arc_drain */
static __BTRC_ARC_BIAS_COLD void __btrc_arc_drain(int force_cycles, int budget_us, int include_retired) {
    __btrc_tls_record* tls = &__btrc_tls;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)force_cycles; (void)budget_us; (void)include_retired;
    static char parked[sizeof tls->error_msg];
    __btrc_cycle_run_batch(&tls->arc_deferred, tls->arc_topology_depth, &tls->arc_draining,
        &tls->error_pending, tls->error_msg, parked, sizeof parked);
#else
    char parked[sizeof tls->error_msg];
    const __btrc_cycle_final_callback callback = __btrc_arc_drain;
    __btrc_cycle_final_run(&tls->arc_deferred, &tls->arc_retired, &tls->arc_topology_depth,
        &tls->arc_draining, force_cycles, budget_us, include_retired, &tls->error_pending,
        tls->error_msg, parked, sizeof parked, &callback);
#endif
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drain_deferred(int force_cycles) {
    /* Compiler-inserted flushes may run inside input or display callbacks. */
    __btrc_arc_drain(force_cycles, 0, 0);
}
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_drop_batch(void* object) {
    if (--__btrc_arc_header_of(object)->rc == 0) {
        __btrc_arc_enqueue_locked(object);
        __btrc_arc_drain_deferred(0);
    }
}
#endif
/* btrc-runtime-helper:end __btrc_arc_drain */
/* btrc-runtime-helper:begin __btrc_arc_stopped */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_arc_stopped() 0
#else
#define __btrc_arc_stopped() __BTRC_AL(&__btrc_arc_shutdown, memory_order_relaxed)
#endif
/* btrc-runtime-helper:end __btrc_arc_stopped */
/* btrc-runtime-helper:begin __btrc_cycle_abandons */
#define __btrc_cycle_abandons() __btrc_arc_drain_pending_abandons()
/* btrc-runtime-helper:end __btrc_cycle_abandons */
/* btrc-runtime-helper:begin __btrc_cycle_final_depart */
static inline void __btrc_cycle_final_depart(void* context) {
#if defined(PTHREAD_ONCE_INIT)
    if (__BTRC_AL(&__btrc_arc_shared.bias_key_state, memory_order_acquire) == 2)
        (void)pthread_setspecific(__btrc_arc_shared.bias_exit_key, NULL);
#endif
    __BTRC_AS(&((__btrc_arc_bias_ctx*)context)->exited, 1, memory_order_seq_cst);
}
/* btrc-runtime-helper:end __btrc_cycle_final_depart */
/* btrc-runtime-helper:begin __btrc_cycle_exit_owner */
#ifdef __BTRC_ARC_BIASED
static __BTRC_ARC_BIAS_COLD void __btrc_arc_bias_thread_exit(void) {
    __btrc_cycle_final_exit(&__btrc_tls.arc_bias_ctx, &__btrc_tls.arc_bias_tag, __BTRC_BIAS_SHARED);
}
#define __btrc_cycle_exit_owner() (__btrc_arc_bias_thread_exit(), 1)
#else
#define __btrc_cycle_exit_owner() 0
#endif
/* btrc-runtime-helper:end __btrc_cycle_exit_owner */
/* btrc-runtime-helper:begin __btrc_arc_thread_state_cleanup */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_thread_state_cleanup(void) {
    __btrc_arc_drain_pending_abandons();
    __btrc_cycle_final_batch();
}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_thread_state_finalize(void) {
    __btrc_tls_record* tls = &__btrc_tls;
    __btrc_cycle_final_thread(&tls->arc_deferred, &tls->arc_retired, &tls->abandon,
        tls->arc_draining, tls->arc_topology_depth,
        tls->arc_retire_cleanup || tls->abandon_drain_callback,
        &tls->arc_incoming_free, &tls->arc_incoming_free_count);
}
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_thread_state_cleanup(void) {
    __btrc_tls_record* tls = &__btrc_tls;
    __btrc_cycle_release_thread(&tls->arc_deferred, &tls->arc_retired,
        &tls->abandon, &tls->arc_bias_ctx);
    __btrc_arc_thread_state_finalize();
}
#endif
/* btrc-runtime-helper:end __btrc_arc_thread_state_cleanup */
/* btrc-runtime-helper:begin __btrc_cycle_close_runtime */
static inline int __btrc_cycle_close_runtime(void) {
    __btrc_arc_lock_raw();
    if (__btrc_cycle_shutdown_started()) {
        __btrc_arc_unlock_raw();
        return 0;
    }
    __BTRC_AS(&__btrc_arc_shutdown, 1, memory_order_seq_cst);
    __btrc_arc_drain_all_mutators();
    return 1;
}
/* btrc-runtime-helper:end __btrc_cycle_close_runtime */
/* btrc-runtime-helper:begin __btrc_cycle_stripe_busy */
#ifndef BTRC_SINGLE_THREADED
#define __btrc_cycle_stripe_busy(i) __BTRC_AL(&__btrc_arc_shared.stripes[i].drains, memory_order_acquire)
#else
#define __btrc_cycle_stripe_busy(i) ((void)(i), 0)
#endif
/* btrc-runtime-helper:end __btrc_cycle_stripe_busy */
/* btrc-runtime-helper:begin __btrc_cycle_snapshot_active */
static inline int __btrc_cycle_snapshot_active(void) {
    return __BTRC_AL(&__btrc_arc_snapshotting, memory_order_acquire) != 0
        || __BTRC_AL(&__btrc_arc_snapshot_pending, memory_order_acquire) != 0
        || __btrc_collecting != 0;
}
/* btrc-runtime-helper:end __btrc_cycle_snapshot_active */
/* btrc-runtime-helper:begin __btrc_cycle_mutation_active */
#define __btrc_cycle_mutation_active() __BTRC_AL(&__btrc_arc_topology_active, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_mutation_active */
/* btrc-runtime-helper:begin __btrc_cycle_take_block */
#define __btrc_cycle_take_block(blk) __BTRC_AX(&__btrc_arc_shared.bias_tid_blocks[blk], NULL, memory_order_acq_rel)
/* btrc-runtime-helper:end __btrc_cycle_take_block */
/* btrc-runtime-helper:begin __btrc_cycle_take_context */
#define __btrc_cycle_take_context(table, idx) __BTRC_AX(&((__btrc_arc_bias_ctx_slot*)(table))[idx], NULL, memory_order_acq_rel)
/* btrc-runtime-helper:end __btrc_cycle_take_context */
/* btrc-runtime-helper:begin __btrc_cycle_take_merges */
#define __btrc_cycle_take_merges(ctx) __BTRC_AX(&((__btrc_arc_bias_ctx*)(ctx))->merge_head, NULL, memory_order_acq_rel)
/* btrc-runtime-helper:end __btrc_cycle_take_merges */
/* btrc-runtime-helper:begin __btrc_cycle_next_merge */
#define __btrc_cycle_next_merge(node) (((__btrc_arc_bias_node*)(node))->next)
/* btrc-runtime-helper:end __btrc_cycle_next_merge */
/* btrc-runtime-helper:begin __btrc_cycle_reset_owner */
static inline void __btrc_cycle_reset_owner(void* raw) {
    __btrc_arc_bias_ctx* ctx = (__btrc_arc_bias_ctx*)raw;
    __BTRC_AS(&ctx->exited, 0, memory_order_release);
    ctx->tid = 0u;
}
/* btrc-runtime-helper:end __btrc_cycle_reset_owner */
/* btrc-runtime-helper:begin __btrc_cycle_final_graph */
static inline void __btrc_cycle_final_graph(void) {
    __btrc_arc_shared.candidate_changed = NULL;
    __BTRC_AS(&__btrc_arc_shared.cycle_step, NULL, memory_order_release);
    __btrc_cycle_release_graph(&__btrc_cycle_scratch.graph,
        __btrc_cycle_scratch.callbacks, __btrc_cycle_scratch.slots);
}
/* btrc-runtime-helper:end __btrc_cycle_final_graph */
/* btrc-runtime-helper:begin __btrc_cycle_state_cleanup */
static __BTRC_ARC_BIAS_COLD void __btrc_cycle_state_cleanup(void) {
    __btrc_arc_thread_state_cleanup();
#if !defined(BTRC_SINGLE_THREADED) || !defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_cycle_finish_runtime(__btrc_cycle_locked_threaded() ? __BTRC_ARC_STRIPE_COUNT : 0);
#ifdef __BTRC_ARC_BIASED
    __btrc_cycle_owner_reset(&__btrc_suspect_owners);
    __btrc_suspect_owners.links = NULL;
#endif
    __btrc_cycle_context* scratch = &__btrc_cycle_scratch;
    __btrc_cycle_final_storage(&__btrc_suspects, &__btrc_suspect_index, &__btrc_reverse_path,
        &__btrc_reverse_seen, &scratch->objects, &scratch->locations, scratch, sizeof *scratch);
    __BTRC_AS(&__btrc_s_adds, 0, memory_order_release);
    __BTRC_AS(&__btrc_s_last, 0, memory_order_release);
    __BTRC_AS(&__btrc_cycle_collections_atomic, 0, memory_order_release);
    __BTRC_AS(&__btrc_reverse_count, 0, memory_order_release);
    __btrc_cycle_final_idle(&__btrc_tls.arc_deferred, &__btrc_tls.arc_retired,
        __btrc_tls.arc_draining, &__btrc_reverse_live);
    __BTRC_AS(&__btrc_arc_topology_flush_pending, 0, memory_order_release);
    __btrc_collecting = 0;
#ifdef __BTRC_ARC_BIASED
    __btrc_cycle_final_owners(__BTRC_ARC_BIAS_BLOCKS, __BTRC_ARC_BIAS_BLOCK_SIZE,
        __BTRC_ARC_BIAS_INLINE_SLOTS, &__btrc_tls.arc_bias_ctx, &__btrc_tls.arc_bias_tag);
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
/* btrc-runtime-helper:begin __btrc_cycle_stack_live */
#define __btrc_cycle_stack_live(object) \
    (__BTRC_AL(&__btrc_arc_header_of(object)->state, memory_order_relaxed) == __BTRC_ARC_LIVE)
/* btrc-runtime-helper:end __btrc_cycle_stack_live */
/* btrc-runtime-helper:begin __btrc_cycle_stack_store */
#define __btrc_cycle_stack_store(object, count) \
    __BTRC_AS(&__btrc_arc_header_of(object)->rc, (count), memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_cycle_stack_store */
/* btrc-runtime-helper:begin __btrc_arc_retain_local */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_retain_local(void* object) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    __btrc_cycle_slot_increment(object);
    return 0;
#else
    return __btrc_cycle_stack_retain(object);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_retain_local */
/* btrc-runtime-helper:begin __btrc_cycle_stack_suspect */
#define __btrc_cycle_stack_suspect(object) \
    __BTRC_AL(&__btrc_arc_header_of(object)->in_suspects, memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_cycle_stack_suspect */
/* btrc-runtime-helper:begin __btrc_cycle_stack_share */
#ifdef __BTRC_ARC_BIASED
#define __btrc_cycle_stack_share(object) __btrc_cycle_host_share((object), __BTRC_BIAS_SHARED)
#else
#define __btrc_cycle_stack_share(object) ((void)(object))
#endif
/* btrc-runtime-helper:end __btrc_cycle_stack_share */
/* btrc-runtime-helper:begin __btrc_arc_release_acyclic_local */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_release_acyclic_local(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)type;
    __btrc_arc_drop_batch(object);
    return 0;
#else
    return __btrc_cycle_stack_local(object, type);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_release_acyclic_local */
/* btrc-runtime-helper:begin __btrc_cycle_stack_drop */
#ifdef BTRC_SINGLE_THREADED
#define __btrc_cycle_stack_drop(object) (__btrc_arc_header_of(object)->rc--)
#else
#define __btrc_cycle_stack_drop(object) \
    __BTRC_AFS(&__btrc_arc_header_of(object)->rc, 1, memory_order_acq_rel)
#endif
/* btrc-runtime-helper:end __btrc_cycle_stack_drop */
/* btrc-runtime-helper:begin __btrc_cycle_stack_clear */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
#define __btrc_cycle_stack_clear(object) ((void)(object))
#else
#define __btrc_cycle_stack_clear(object) \
    __BTRC_AS(&__btrc_arc_header_of(object)->live_witness, NULL, memory_order_relaxed)
#endif
/* btrc-runtime-helper:end __btrc_cycle_stack_clear */
/* btrc-runtime-helper:begin __btrc_arc_release_stack */
static __BTRC_ARC_NOINLINE int __btrc_arc_release_stack(
        void* object, const __btrc_arc_type* type) {
    if (!object) return 0;
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    const void* descriptor = __btrc_cycle_stack_batch(object, type, &header->rc);
#else
    const void* descriptor = __btrc_cycle_stack_detach(object, type);
#endif
    int suppress = __btrc_cycle_stack_claim(header, &header->suppress_hook);
    char parked_error[sizeof __btrc_tls.error_msg];
    __btrc_cycle_stack_release(object, descriptor, suppress,
        &__btrc_tls.arc_draining, &__btrc_tls.arc_topology_depth, &__btrc_tls.error_pending,
        __btrc_tls.error_msg, parked_error, sizeof parked_error);
    return 0;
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
/* btrc-runtime-helper:begin __btrc_cycle_frame_requested */
#define __btrc_cycle_frame_requested() __BTRC_AL(&__btrc_arc_frame_collect_due, memory_order_acquire)
/* btrc-runtime-helper:end __btrc_cycle_frame_requested */
/* btrc-runtime-helper:begin __btrc_cycle_frame_clear */
#define __btrc_cycle_frame_clear() __BTRC_AS(&__btrc_arc_frame_collect_due, 0, memory_order_release)
/* btrc-runtime-helper:end __btrc_cycle_frame_clear */
/* btrc-runtime-helper:begin __btrc_arc_frame_end */
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
static inline __BTRC_ARC_BIAS_UNUSED void __btrc_arc_frame_end(void) {}
#else
static __BTRC_ARC_BIAS_UNUSED void __btrc_arc_frame_end(void) {
#ifdef BTRC_SINGLE_THREADED
    int depth = __btrc_arc_frame_depth--;
#else
    int depth = __BTRC_AFS(&__btrc_arc_frame_depth, 1, memory_order_acq_rel);
#endif
    if (depth <= 0) __btrc_runtime_fatal("btrc: display frame ended without a begin");
    if (depth != 1) return;
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_poll_drain(&__btrc_tls);
#endif
    __btrc_cycle_present(&__btrc_tls.arc_retired);
}
#endif
/* btrc-runtime-helper:end __btrc_arc_frame_end */
/* btrc-runtime-helper:begin __btrc_arc_collect_idle */
static inline __BTRC_ARC_BIAS_UNUSED int __btrc_arc_collect_idle(int budget_us) {
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    (void)budget_us;
    __btrc_arc_drain_deferred(0);
    return 0;
#else
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_poll_drain(&__btrc_tls);
#endif
    return __btrc_cycle_idle(&__btrc_tls.arc_retired, budget_us);
#endif
}
/* btrc-runtime-helper:end __btrc_arc_collect_idle */
/* btrc-runtime-helper:begin __btrc_arc_replace_edge_acyclic_checked */
static __BTRC_ARC_NOINLINE int __btrc_arc_replace_edge_acyclic_checked(
        volatile void* slot_storage, __btrc_arc_slot_access_fn access,
        void* replacement, void* owner,
        const __btrc_arc_type* fallback, int adopt, int recoverable) {
    __btrc_edge_transaction slot = {.storage = slot_storage, .access = access, .fallback = fallback};
#if defined(BTRC_SINGLE_THREADED) && defined(BTRC_BATCH_FAST_RUNTIME)
    return __btrc_cycle_swap_batch(&slot, owner, replacement, adopt, recoverable);
#else
    return __btrc_cycle_swap_leaf(&slot, owner, replacement, adopt, recoverable, fallback);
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
    return __btrc_cycle_slot_result(__btrc_arc_replace_edge_acyclic_checked(
        slot_storage, access, replacement, owner, fallback, adopt, 1));
}
/* btrc-runtime-helper:end __btrc_arc_try_replace_edge_acyclic */
/* btrc-runtime-helper:begin __btrc_cycle_suppress_hook */
static inline void __btrc_cycle_suppress_hook(void* object) {
    __btrc_arc_obj_lock(object);
    __btrc_arc_header_of(object)->suppress_hook = 1;
    __btrc_arc_obj_unlock(object);
}
/* btrc-runtime-helper:end __btrc_cycle_suppress_hook */
/* btrc-runtime-helper:begin __btrc_arc_abandon_acyclic */
static __BTRC_ARC_BIAS_COLD void __btrc_arc_abandon_acyclic(void* object) {
    __btrc_cycle_abandon_leaf(object);
}
/* btrc-runtime-helper:end __btrc_arc_abandon_acyclic */
/* btrc-runtime-helper:begin __btrc_arc_record_walk */
static inline void __btrc_arc_record_walk(int hops) {
#ifndef BTRC_SINGLE_THREADED
    if (__BTRC_AL(&__btrc_arc_shared.next_stripe, memory_order_relaxed) > 1u) return;
#endif
    __BTRC_AS(&__btrc_reverse_count, hops, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_arc_record_walk */
/* btrc-runtime-helper:begin __btrc_arc_sample_candidate */
/* The initial walk consumes the lock. Rechecks already own a lock or the gate. */
static inline int __btrc_arc_sample_candidate(void* object, int recheck) {
    if (!recheck) __btrc_arc_obj_lock(object);
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int state = __BTRC_AL(&header->state, memory_order_acquire);
    int references = __BTRC_AL(&header->rc, memory_order_acquire);
    int edges = __BTRC_AL(&header->edge_rc, memory_order_acquire);
    return __btrc_cycle_release_candidate(object,
        state == __BTRC_ARC_LIVE, references, edges, recheck);
}
/* btrc-runtime-helper:end __btrc_arc_sample_candidate */
/* btrc-runtime-helper:begin __btrc_cycle_release_freeze */
/* Every attempt leaves its stripe until cycle_release_resume. Publish
 * the snapshot before checking topology so no entering editor can slip by. */
static inline int __btrc_cycle_release_freeze(size_t stripe) {
#ifdef BTRC_SINGLE_THREADED
    (void)stripe;
    return 1;
#else
    __btrc_arc_mutator_leave(stripe);
    if (__BTRC_AL(&__btrc_arc_lock_word, memory_order_relaxed)
            || __BTRC_AX(&__btrc_arc_lock_word, 1, memory_order_acquire)) return 0;
    if (__BTRC_AL(&__btrc_arc_shutdown, memory_order_acquire)
            || __BTRC_AL(&__btrc_arc_snapshotting, memory_order_acquire)
            || __BTRC_AL(&__btrc_arc_snapshot_pending, memory_order_acquire)) {
        __btrc_arc_unlock_raw();
        return 0;
    }
    __BTRC_AS(&__btrc_arc_snapshotting, 1, memory_order_seq_cst);
    int frozen = !__btrc_arc_any_topology_active();
    if (!frozen) __BTRC_AS(&__btrc_arc_snapshotting, 0, memory_order_release);
    __btrc_arc_unlock_raw();
    if (frozen) __btrc_arc_drain_all_mutators();
    return frozen;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_release_freeze */
/* btrc-runtime-helper:begin __btrc_cycle_release_resume */
static inline void __btrc_cycle_release_resume(size_t stripe, int frozen) {
#ifdef BTRC_SINGLE_THREADED
    (void)stripe;
    (void)frozen;
#else
    if (frozen) {
        __btrc_arc_lock_raw();
        __BTRC_AS(&__btrc_arc_snapshotting, 0, memory_order_release);
        __btrc_arc_unlock_raw();
    }
    __btrc_arc_mutator_enter(stripe);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_release_resume */
/* btrc-runtime-helper:begin __btrc_cycle_release_publish */
/* Acquire the owner before the object lock. An exact search already
 * holds the snapshot gate and must not reacquire the suspect lock. */
static inline void __btrc_cycle_release_publish(void* object, const void* descriptor, int exact) {
    const __btrc_arc_type* type = descriptor;
#ifndef BTRC_SINGLE_THREADED
#ifdef __BTRC_ARC_BIASED
    BtrcCycleOwner* owner = exact ? NULL : __btrc_arc_suspect_owner_self();
#endif
    if (!exact) {
        __btrc_arc_obj_lock(object);
        if (!__btrc_arc_sample_candidate(object, 1)) {
            __btrc_arc_obj_unlock(object);
            return;
        }
    }
#endif
    __BTRC_AS(&__btrc_arc_shared.cycle_step, __btrc_arc_cycle_step, memory_order_release);
#ifndef BTRC_SINGLE_THREADED
    if (!exact) { __btrc_arc_suspect_lock(); }
#endif
#ifdef __BTRC_ARC_BIASED
    __btrc_suspect_locked_owned(object, type->visit, type->destroy,
        exact ? __btrc_arc_suspect_owner_self() : owner);
#else
    __btrc_suspect_locked(object, type->visit, type->destroy);
#endif
    if (!exact) {
#ifndef BTRC_SINGLE_THREADED
        __btrc_arc_suspect_unlock();
#endif
        if (__btrc_tls.arc_topology_depth > 0)
            __BTRC_AS(&__btrc_arc_topology_flush_pending, 1, memory_order_release);
        __btrc_arc_obj_unlock(object);
    }
}
/* btrc-runtime-helper:end __btrc_cycle_release_publish */
/* btrc-runtime-helper:begin __btrc_cycle_release_root */
static inline int __btrc_cycle_release_root(void* object) {
    __btrc_arc_header* owner = __btrc_arc_header_of(object);
    int references = __BTRC_AL(&owner->rc, memory_order_seq_cst);
    int edges = __BTRC_AL(&owner->edge_rc, memory_order_seq_cst);
    if (references <= edges) return 0;
#ifndef BTRC_SINGLE_THREADED
    if (edges && (!owner->type || !owner->type->visit)) return 0;
#endif
    return __BTRC_AL(&owner->state, memory_order_acquire) == __BTRC_ARC_LIVE;
}
/* btrc-runtime-helper:end __btrc_cycle_release_root */
/* btrc-runtime-helper:begin __btrc_cycle_release_cached */
/* The dependent is locked. Recheck the epoch after reading a remote proof. */
static inline int __btrc_cycle_release_cached(void* object, void* owner) {
    unsigned long long epoch = __btrc_arc_cur_epoch();
    if (__BTRC_AL(&__btrc_arc_header_of(object)->live_epoch, memory_order_relaxed) == epoch) return 1;
    return owner && __BTRC_AL(&__btrc_arc_header_of(owner)->live_epoch, memory_order_acquire) == epoch
        && __btrc_arc_cur_epoch() == epoch;
}
/* btrc-runtime-helper:end __btrc_cycle_release_cached */
/* btrc-runtime-helper:begin __btrc_arc_release_bias_ready */
static inline int __btrc_arc_release_bias_ready(
        __btrc_arc_header* header, unsigned int owner, unsigned int tag) {
    int ready = __btrc_cycle_release_bias(owner, tag, __BTRC_BIAS_SHARED, __BTRC_BIAS_UNCLAIMED);
    return ready > 0 || (ready == 0 && __BTRC_AL(&header->biased_rc, memory_order_relaxed) == 0u);
}
/* btrc-runtime-helper:end __btrc_arc_release_bias_ready */
/* btrc-runtime-helper:begin __btrc_cycle_stack_enter */
static inline size_t __btrc_cycle_stack_enter(void) {
#ifdef BTRC_SINGLE_THREADED
    return 0;
#else
    size_t stripe = __btrc_arc_my_stripe();
    __BTRC_AFA(&__btrc_arc_shared.stripes[stripe].drains, 1, memory_order_relaxed);
    return stripe;
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_stack_enter */
/* btrc-runtime-helper:begin __btrc_cycle_stack_leave */
static inline int __btrc_cycle_stack_leave(size_t stripe) {
#ifdef BTRC_SINGLE_THREADED
    (void)stripe;
    return 1;
#else
    return __BTRC_AFS(&__btrc_arc_shared.stripes[stripe].drains, 1, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_cycle_stack_leave */
/* btrc-runtime-helper:begin __btrc_cycle_stack_destroy */
static inline void __btrc_cycle_stack_destroy(void* object, const void* descriptor, int suppress_hook) {
    const __btrc_arc_type* type = descriptor;
    if (type->hook && !suppress_hook)
        (void)type->guard(type->hook, object, NULL, 0);
    type->destroy(object);
    if (__btrc_tls.error_pending)
        __btrc_arc_raise_unlocked(type, __btrc_tls.error_msg);
}
/* btrc-runtime-helper:end __btrc_cycle_stack_destroy */
/* btrc-runtime-helper:begin __btrc_cycle_visits_edges */
static inline int __btrc_cycle_visits_edges(void* object) {
    const __btrc_arc_type* type = __btrc_arc_header_of(object)->type;
    return type && type->visit;
}
/* btrc-runtime-helper:end __btrc_cycle_visits_edges */
/* btrc-runtime-helper:begin __btrc_cycle_notify_change */
static inline void __btrc_cycle_notify_change(void* object) {
    if (__btrc_arc_shared.candidate_changed) __btrc_arc_shared.candidate_changed(object);
}
/* btrc-runtime-helper:end __btrc_cycle_notify_change */
/* btrc-runtime-helper:begin __btrc_cycle_in_suspects */
static inline int __btrc_cycle_in_suspects(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->in_suspects, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_cycle_in_suspects */
/* btrc-runtime-helper:begin __btrc_cycle_forget_locked */
static inline void __btrc_cycle_forget_locked(void* object) {
    __btrc_arc_suspect_lock();
    __btrc_forget_suspect(object);
    __btrc_arc_suspect_unlock();
}
/* btrc-runtime-helper:end __btrc_cycle_forget_locked */
/* btrc-runtime-helper:begin __btrc_cycle_drop_root */
static inline int __btrc_cycle_drop_root(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->witness_root, memory_order_seq_cst);
}
/* btrc-runtime-helper:end __btrc_cycle_drop_root */
/* btrc-runtime-helper:begin __btrc_cycle_reset_root */
static inline void __btrc_cycle_reset_root(void* object, int terminal) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    if (terminal) {
        __BTRC_AS(&header->witness_root, 0, memory_order_relaxed);
    } else {
#ifdef BTRC_SINGLE_THREADED
        header->witness_root &= (unsigned char)~1u;
#else
        __BTRC_AFN(&header->witness_root, (unsigned char)~1u, memory_order_relaxed);
#endif
    }
}
/* btrc-runtime-helper:end __btrc_cycle_reset_root */
/* btrc-runtime-helper:begin __btrc_cycle_drop_edges */
static inline int __btrc_cycle_drop_edges(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->edge_rc, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_cycle_drop_edges */
/* btrc-runtime-helper:begin __btrc_cycle_queue_terminal */
#define __btrc_cycle_queue_terminal(object) __btrc_arc_enqueue_locked(object)
/* btrc-runtime-helper:end __btrc_cycle_queue_terminal */
/* btrc-runtime-helper:begin __btrc_cycle_bias_balance */
static inline unsigned int __btrc_cycle_bias_balance(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->biased_rc, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_bias_balance */
/* btrc-runtime-helper:begin __btrc_cycle_bias_store */
static inline void __btrc_cycle_bias_store(void* object, unsigned int balance) {
    __BTRC_AS(&__btrc_arc_header_of(object)->biased_rc, (unsigned short)balance, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_bias_store */
/* btrc-runtime-helper:begin __btrc_cycle_bias_sample */
static inline int __btrc_cycle_bias_sample(void* object, int* edges) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    int refs = __BTRC_AL(&header->rc, memory_order_acquire);
    *edges = __BTRC_AL(&header->edge_rc, memory_order_relaxed);
    return refs;
}
/* btrc-runtime-helper:end __btrc_cycle_bias_sample */
/* btrc-runtime-helper:begin __btrc_cycle_bias_drop_live */
static inline int __btrc_cycle_bias_drop_live(void* object, int refs) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
    return __BTRC_AL(&header->state, memory_order_acquire) == __BTRC_ARC_LIVE
        && __BTRC_ACASS(&header->rc, &refs, refs - 1, memory_order_seq_cst, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_cycle_bias_drop_live */
