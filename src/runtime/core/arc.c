/* btrc-runtime-helper:begin __btrc_weak_state */
/* The platform owns cache-line alignment and the representation of C11
 * atomic words. ArcWeak owns the first member and all list operations. */
typedef struct __btrc_weak_box {
    BtrcWeakLink link;
    __BTRC_ARC_AT(unsigned int) load_state;
    __BTRC_ARC_AT(unsigned int) weak_rc;
} __btrc_weak_box;

typedef struct __btrc_weak_shard {
#ifndef BTRC_SINGLE_THREADED
    _Alignas(128)
#endif
    __BTRC_ARC_AT(int) lock;
    BtrcWeakLink* buckets[BTRC_WEAK_BUCKETS];
} __btrc_weak_shard;

typedef struct __btrc_weak_slot_lock {
#ifndef BTRC_SINGLE_THREADED
    _Alignas(128)
#endif
    __BTRC_ARC_AT(int) word;
} __btrc_weak_slot_lock;

typedef struct __btrc_weak_registry {
    __btrc_weak_shard shards[(1u << BTRC_WEAK_SHARD_BITS)];
    __btrc_weak_slot_lock slot_locks[BTRC_WEAK_SLOT_LOCKS];
#ifndef BTRC_SINGLE_THREADED
    _Alignas(128)
#endif
    __BTRC_ARC_AT(int) active_boxes;
} __btrc_weak_registry;

static __btrc_weak_registry __btrc_weak_table;
/* btrc-runtime-helper:end __btrc_weak_state */
/* btrc-runtime-helper:begin __btrc_weak_lock_bucket */
static inline BtrcWeakLink** __btrc_weak_lock_bucket(size_t shard, size_t bucket) {
    __btrc_weak_shard* row = &__btrc_weak_table.shards[shard];
    __btrc_arc_spin_lock(&row->lock);
    return &row->buckets[bucket];
}
/* btrc-runtime-helper:end __btrc_weak_lock_bucket */
/* btrc-runtime-helper:begin __btrc_weak_unlock_bucket */
static inline void __btrc_weak_unlock_bucket(size_t shard) {
    __btrc_arc_spin_unlock(&__btrc_weak_table.shards[shard].lock);
}
/* btrc-runtime-helper:end __btrc_weak_unlock_bucket */
/* btrc-runtime-helper:begin __btrc_weak_lock_slot */
static inline void __btrc_weak_lock_slot(size_t index) {
    __btrc_arc_spin_lock(&__btrc_weak_table.slot_locks[index].word);
}
/* btrc-runtime-helper:end __btrc_weak_lock_slot */
/* btrc-runtime-helper:begin __btrc_weak_unlock_slot */
static inline void __btrc_weak_unlock_slot(size_t index) {
    __btrc_arc_spin_unlock(&__btrc_weak_table.slot_locks[index].word);
}
/* btrc-runtime-helper:end __btrc_weak_unlock_slot */
/* btrc-runtime-helper:begin __btrc_weak_active_boxes */
static inline int __btrc_weak_active_boxes(void) {
    return __BTRC_AL(&__btrc_weak_table.active_boxes, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_weak_active_boxes */
/* btrc-runtime-helper:begin __btrc_weak_adjust_boxes */
static inline void __btrc_weak_adjust_boxes(int change) {
#ifdef BTRC_SINGLE_THREADED
    __btrc_weak_table.active_boxes += change;
#else
    (void)__BTRC_AFA(&__btrc_weak_table.active_boxes, change, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_adjust_boxes */
/* btrc-runtime-helper:begin __btrc_weak_box_bytes */
#define __btrc_weak_box_bytes() sizeof(__btrc_weak_box)
/* btrc-runtime-helper:end __btrc_weak_box_bytes */
/* btrc-runtime-helper:begin __btrc_weak_init_box */
static inline void __btrc_weak_init_box(BtrcWeakLink* link, unsigned int references) {
    __btrc_weak_box* box = (__btrc_weak_box*)link;
    __BTRC_AS(&box->load_state, 0u, memory_order_relaxed);
    __BTRC_AS(&box->weak_rc, references, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_weak_init_box */
/* btrc-runtime-helper:begin __btrc_weak_keep_box */
static inline unsigned int __btrc_weak_keep_box(BtrcWeakLink* link) {
#ifdef BTRC_SINGLE_THREADED
    return ((__btrc_weak_box*)link)->weak_rc++;
#else
    return __BTRC_AFA(&((__btrc_weak_box*)link)->weak_rc, 1u, memory_order_relaxed);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_keep_box */
/* btrc-runtime-helper:begin __btrc_weak_drop_box */
static inline unsigned int __btrc_weak_drop_box(BtrcWeakLink* link) {
#ifdef BTRC_SINGLE_THREADED
    return ((__btrc_weak_box*)link)->weak_rc--;
#else
    return __BTRC_AFS(&((__btrc_weak_box*)link)->weak_rc, 1u, memory_order_acq_rel);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_drop_box */
/* btrc-runtime-helper:begin __btrc_weak_readers */
static inline unsigned int __btrc_weak_readers(BtrcWeakLink* link) {
    return __BTRC_AL(&((__btrc_weak_box*)link)->load_state, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_weak_readers */
/* btrc-runtime-helper:begin __btrc_weak_admit */
static inline bool __btrc_weak_admit(BtrcWeakLink* link, unsigned int* observed, unsigned int desired) {
#ifdef BTRC_SINGLE_THREADED
    (void)link; (void)observed; (void)desired;
    return true;
#else
    return __BTRC_ACASW(&((__btrc_weak_box*)link)->load_state, observed, desired,
                        memory_order_acquire, memory_order_acquire);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_admit */
/* btrc-runtime-helper:begin __btrc_weak_depart */
static inline void __btrc_weak_depart(BtrcWeakLink* link) {
#ifdef BTRC_SINGLE_THREADED
    (void)link;
#else
    (void)__BTRC_AFS(&((__btrc_weak_box*)link)->load_state, 1u, memory_order_release);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_depart */
/* btrc-runtime-helper:begin __btrc_weak_mark */
static inline void __btrc_weak_mark(BtrcWeakLink* link, unsigned int mask) {
#ifdef BTRC_SINGLE_THREADED
    ((__btrc_weak_box*)link)->load_state |= mask;
#else
    (void)__BTRC_AFO(&((__btrc_weak_box*)link)->load_state, mask, memory_order_acq_rel);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_mark */
/* btrc-runtime-helper:begin __btrc_weak_relax */
#define __btrc_weak_relax __btrc_arc_lock_relax
/* btrc-runtime-helper:end __btrc_weak_relax */
/* btrc-runtime-helper:begin __btrc_weak_biased */
#ifdef __BTRC_ARC_BIASED
#define __btrc_weak_biased() true
#else
#define __btrc_weak_biased() false
#endif
/* btrc-runtime-helper:end __btrc_weak_biased */
/* btrc-runtime-helper:begin __btrc_weak_traced */
static inline bool __btrc_weak_traced(void* object) {
#ifdef BTRC_SINGLE_THREADED
    (void)object;
    return true;
#else
    const __btrc_arc_type* type = __btrc_arc_header_of(object)->type;
    return !type || type->visit != NULL;
#endif
}
/* btrc-runtime-helper:end __btrc_weak_traced */
/* btrc-runtime-helper:begin __btrc_weak_enter */
static inline size_t __btrc_weak_enter(void) {
#ifdef BTRC_SINGLE_THREADED
    return 0;
#else
    size_t stripe = __btrc_arc_my_stripe();
    __btrc_arc_mutator_enter(stripe);
    return stripe;
#endif
}
/* btrc-runtime-helper:end __btrc_weak_enter */
/* btrc-runtime-helper:begin __btrc_weak_leave */
#ifdef BTRC_SINGLE_THREADED
#define __btrc_weak_leave(stripe) ((void)(stripe))
#else
#define __btrc_weak_leave(stripe) __btrc_arc_mutator_leave(stripe)
#endif
/* btrc-runtime-helper:end __btrc_weak_leave */
/* btrc-runtime-helper:begin __btrc_weak_lock_object */
static inline void __btrc_weak_lock_object(void* object) {
    __btrc_arc_obj_lock(object);
}
/* btrc-runtime-helper:end __btrc_weak_lock_object */
/* btrc-runtime-helper:begin __btrc_weak_unlock_object */
static inline void __btrc_weak_unlock_object(void* object) {
    __btrc_arc_obj_unlock(object);
}
/* btrc-runtime-helper:end __btrc_weak_unlock_object */
/* btrc-runtime-helper:begin __btrc_weak_live */
static inline bool __btrc_weak_live(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->state, memory_order_acquire) == __BTRC_ARC_LIVE;
}
/* btrc-runtime-helper:end __btrc_weak_live */
/* btrc-runtime-helper:begin __btrc_weak_local_owner */
#ifdef __BTRC_ARC_BIASED
#define __btrc_weak_local_owner(object) \
    (__BTRC_AL(&__btrc_arc_header_of(object)->bias_owner, memory_order_acquire) != __BTRC_BIAS_SHARED)
#else
#define __btrc_weak_local_owner(object) ((void)(object), false)
#endif
/* btrc-runtime-helper:end __btrc_weak_local_owner */
/* btrc-runtime-helper:begin __btrc_weak_resolve_owner */
#ifdef __BTRC_ARC_BIASED
#define __btrc_weak_resolve_owner(object) (__btrc_arc_bias_unbias_locked(object) != __BTRC_BIAS_SHARED)
#else
#define __btrc_weak_resolve_owner(object) ((void)(object), false)
#endif
/* btrc-runtime-helper:end __btrc_weak_resolve_owner */
/* btrc-runtime-helper:begin __btrc_weak_count */
static inline int __btrc_weak_count(void* object) {
    return __BTRC_AL(&__btrc_arc_header_of(object)->rc, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_weak_count */
/* btrc-runtime-helper:begin __btrc_weak_bias */
static inline int __btrc_weak_bias(void* object) {
#ifdef __BTRC_ARC_BIASED
    return (int)__BTRC_AL(&__btrc_arc_header_of(object)->biased_rc, memory_order_acquire);
#else
    (void)object;
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_weak_bias */
/* btrc-runtime-helper:begin __btrc_weak_pin */
static inline int __btrc_weak_pin(void* object) {
#ifdef __BTRC_ARC_BIASED
    return __btrc_arc_header_of(object)->bias_queued != 0;
#else
    (void)object;
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_weak_pin */
/* btrc-runtime-helper:begin __btrc_weak_add_reference */
static inline bool __btrc_weak_add_reference(void* object, int* observed, int desired) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef BTRC_SINGLE_THREADED
    (void)observed;
    header->rc = desired;
    return true;
#else
    return __BTRC_ACASW(&header->rc, observed, desired, memory_order_acq_rel, memory_order_acquire);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_add_reference */
/* btrc-runtime-helper:begin __btrc_weak_increment */
#ifdef BTRC_SINGLE_THREADED
#define __btrc_weak_increment(object) ((void)(++__btrc_arc_header_of(object)->rc))
#else
#define __btrc_weak_increment(object) ((void)__BTRC_AFA(&__btrc_arc_header_of(object)->rc, 1, memory_order_acq_rel))
#endif
/* btrc-runtime-helper:end __btrc_weak_increment */
/* btrc-runtime-helper:begin __btrc_weak_witness */
#define __btrc_weak_witness(object) __BTRC_AL(&__btrc_arc_header_of(object)->live_witness, memory_order_relaxed)
/* btrc-runtime-helper:end __btrc_weak_witness */
/* btrc-runtime-helper:begin __btrc_weak_clear_witness */
static inline void __btrc_weak_clear_witness(void* object) {
    __btrc_arc_header* header = __btrc_arc_header_of(object);
#ifdef BTRC_SINGLE_THREADED
    header->live_witness = NULL;
#else
    void* expected = object;
    (void)__BTRC_ACASS(&header->live_witness, &expected, NULL, memory_order_relaxed, memory_order_relaxed);
#endif
}
/* btrc-runtime-helper:end __btrc_weak_clear_witness */
/* btrc-runtime-helper:begin btrc_weak_retain */
static inline void* btrc_weak_retain(void* object) {
    return __btrc_weak_retain(object);
}
/* btrc-runtime-helper:end btrc_weak_retain */
/* btrc-runtime-helper:begin btrc_weak_release */
static inline void btrc_weak_release(void* weak_handle) {
    __btrc_weak_release(weak_handle);
}
/* btrc-runtime-helper:end btrc_weak_release */
/* btrc-runtime-helper:begin btrc_weak_load */
static inline void* btrc_weak_load(void* weak_handle) {
    return __btrc_weak_load(weak_handle);
}
/* btrc-runtime-helper:end btrc_weak_load */
/* btrc-runtime-helper:begin btrc_weak_store */
static inline void btrc_weak_store(void** slot, void* new_strong_obj) {
    __btrc_weak_store(slot, new_strong_obj);
}
/* btrc-runtime-helper:end btrc_weak_store */
/* btrc-runtime-helper:begin __btrc_ui_destroy_state */
typedef void (*BtrcUiDestroyDispatcher)(void (*destroy_fn)(void*), void* obj);
static _Atomic(BtrcUiDestroyDispatcher) __btrc_ui_destroy_dispatcher;
static _Atomic uint64_t __btrc_ui_destroy_thread_token;
/* btrc-runtime-helper:end __btrc_ui_destroy_state */
/* btrc-runtime-helper:begin __btrc_ui_raw_thread */
static inline unsigned long long __btrc_ui_raw_thread(void) {
#if defined(__EMSCRIPTEN__)
    return 1ULL;
#else
    pthread_t current = pthread_self();
    uint64_t token = 0ULL;
    size_t bytes = sizeof(current) < sizeof(token) ? sizeof(current) : sizeof(token);
    memcpy(&token, &current, bytes);
    return (unsigned long long)token;
#endif
}
/* btrc-runtime-helper:end __btrc_ui_raw_thread */
/* btrc-runtime-helper:begin __btrc_ui_registered_thread */
static inline unsigned long long __btrc_ui_registered_thread(void) {
    return (unsigned long long)atomic_load_explicit(&__btrc_ui_destroy_thread_token, memory_order_acquire);
}
/* btrc-runtime-helper:end __btrc_ui_registered_thread */
/* btrc-runtime-helper:begin btrc_current_thread_token */
static inline uint64_t btrc_current_thread_token(void) {
    return (uint64_t)__btrc_ui_thread_token(0ULL);
}
/* btrc-runtime-helper:end btrc_current_thread_token */
/* btrc-runtime-helper:begin btrc_register_ui_destructor_dispatcher */
static inline void btrc_register_ui_destructor_dispatcher(
        BtrcUiDestroyDispatcher fn, uint64_t ui_thread_token) {
    uint64_t token = (uint64_t)__btrc_ui_thread_token(ui_thread_token);
    atomic_store_explicit(&__btrc_ui_destroy_thread_token, token, memory_order_release);
    atomic_store_explicit(&__btrc_ui_destroy_dispatcher, fn, memory_order_release);
}
/* btrc-runtime-helper:end btrc_register_ui_destructor_dispatcher */
/* btrc-runtime-helper:begin btrc_clear_ui_destructor_dispatcher */
static inline void btrc_clear_ui_destructor_dispatcher(void) {
    atomic_store_explicit(
        &__btrc_ui_destroy_dispatcher, (BtrcUiDestroyDispatcher)0, memory_order_release);
    atomic_store_explicit(&__btrc_ui_destroy_thread_token, 0ULL, memory_order_release);
}
/* btrc-runtime-helper:end btrc_clear_ui_destructor_dispatcher */
/* btrc-runtime-helper:begin btrc_destroy_on_ui_thread */
static inline void btrc_destroy_on_ui_thread(
        void (*destroy_fn)(void*), void* obj) {
    if (!destroy_fn) return;
    BtrcUiDestroyDispatcher fn = atomic_load_explicit(
        &__btrc_ui_destroy_dispatcher, memory_order_acquire);
    if (__btrc_ui_should_dispatch(fn != NULL)) fn(destroy_fn, obj);
    else destroy_fn(obj);
}
/* btrc-runtime-helper:end btrc_destroy_on_ui_thread */
