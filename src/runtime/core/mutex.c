/* btrc-native-justification: abi — Mutex<T> boxes an erased value behind pthread_mutex_t and C callbacks that the compiler emits by name. */
/* btrc-runtime-helper:begin __btrc_mutex_val_types */
typedef void* (*__btrc_mutex_value_access)(const void*);
typedef void (*__btrc_mutex_value_callback)(void*, void*, void*);
typedef void (*__btrc_mutex_finalize_callback)(void*);
typedef struct {
    __btrc_arc_header arc;
    pthread_mutex_t lock;
    BtrcMutexValue state;
} __btrc_mutex_val_t;
/* btrc-runtime-helper:end __btrc_mutex_val_types */
/* btrc-runtime-helper:begin __btrc_mutex_failed */
static inline _Noreturn void __btrc_mutex_failed(int error, const char* operation, void* pending) {
    fprintf(stderr, "btrc: mutex %s failed (%d)\n", operation, error);
    free(pending);
    exit(1);
}
/* btrc-runtime-helper:end __btrc_mutex_failed */
/* btrc-runtime-helper:begin __btrc_mutex_lock */
static inline void __btrc_mutex_lock(void* mutex, void* pending) {
    __btrc_mutex_val_t* m = mutex;
    int err = pthread_mutex_lock(&m->lock);
    if (err != 0) __btrc_mutex_failed(err, "lock", pending);
}
/* btrc-runtime-helper:end __btrc_mutex_lock */
/* btrc-runtime-helper:begin __btrc_mutex_unlock */
static inline void __btrc_mutex_unlock(void* mutex, void* pending) {
    __btrc_mutex_val_t* m = mutex;
    int err = pthread_mutex_unlock(&m->lock);
    if (err != 0) __btrc_mutex_failed(err, "unlock", pending);
}
/* btrc-runtime-helper:end __btrc_mutex_unlock */
/* btrc-runtime-helper:begin __btrc_mutex_dispose_lock */
static inline void __btrc_mutex_dispose_lock(void* mutex) {
    __btrc_mutex_val_t* m = mutex;
    int err = pthread_mutex_destroy(&m->lock);
    if (err != 0) __btrc_mutex_failed(err, "destroy", NULL);
}
/* btrc-runtime-helper:end __btrc_mutex_dispose_lock */
/* btrc-runtime-helper:begin __btrc_mutex_state */
static inline BtrcMutexValue* __btrc_mutex_state(void* mutex) {
    return &((__btrc_mutex_val_t*)mutex)->state;
}
/* btrc-runtime-helper:end __btrc_mutex_state */
/* btrc-runtime-helper:begin __btrc_mutex_val_create */
static __btrc_mutex_val_t* __btrc_mutex_val_create(
        void* initial, size_t size,
        __btrc_mutex_value_access access,
        __btrc_arc_slot_access_fn slot_access,
        const void* context, size_t context_size,
        __btrc_mutex_value_callback retain,
        __btrc_mutex_value_callback release,
        __btrc_mutex_finalize_callback finalize,
        __btrc_raise_fn raise) {
    __btrc_mutex_validate(initial, size, context, context_size, access != NULL,
        slot_access != NULL, retain != NULL, release != NULL, finalize != NULL, raise != NULL);
    __btrc_mutex_val_t* m = (__btrc_mutex_val_t*)__btrc_safe_realloc(
        NULL, sizeof(__btrc_mutex_val_t));
    memset(m, 0, sizeof(*m));
    int err = pthread_mutex_init(&m->lock, NULL);
    if (err != 0) {
        free(m);
        __btrc_mutex_failed(err, "init", initial);
    }
    m->arc.rc = 1;
    m->arc.edge_rc = 0;
    m->arc.type = &__btrc_mutex_arc_descriptor;
    m->arc.state = __BTRC_ARC_LIVE;
    __btrc_mutex_initialize(m, &m->state, initial, size, access, slot_access,
        context, context_size, retain, release, finalize);
    return m;
}
/* btrc-runtime-helper:end __btrc_mutex_val_create */
/* btrc-runtime-helper:begin __btrc_mutex_arc_type */
static void __btrc_mutex_arc_visit(
        void* object, __btrc_field_visit_fn fn, void* context) {
    __btrc_mutex_val_t* m = (__btrc_mutex_val_t*)object;
    if (!m || !fn) return;
    __btrc_mutex_lock(m, NULL);
    if (m->state.value && m->state.slotAccess)
        fn((volatile void*)m->state.value, m->state.slotAccess,
            (const __btrc_arc_type*)m->state.context, context);
    __btrc_mutex_unlock(m, NULL);
}
static void __btrc_mutex_arc_destroy(void* object) {
    __btrc_mutex_val_t* m = (__btrc_mutex_val_t*)object;
    if (!m) return;
    __btrc_mutex_exchange(m, &m->state, NULL);
}
static const __btrc_arc_type __btrc_mutex_arc_descriptor = {
    __btrc_mutex_arc_visit,
    __btrc_mutex_arc_destroy,
    NULL, NULL, NULL, NULL, 0
};
/* btrc-runtime-helper:end __btrc_mutex_arc_type */
