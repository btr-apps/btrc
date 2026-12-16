/* btrc-runtime-helper:begin __btrc_mutex_val_types */
typedef void* (*__btrc_mutex_value_access)(const void*);
typedef void (*__btrc_mutex_value_callback)(
    const void*, __btrc_mutex_value_access, void*, void*);
typedef void (*__btrc_mutex_finalize_callback)(void*);
typedef struct {
    __btrc_arc_header arc;
    pthread_mutex_t lock;
    void* value;
    size_t size;
    __btrc_mutex_value_access access;
    __btrc_arc_slot_access_fn slot_access;
    void* context;
    __btrc_mutex_value_callback retain;
    __btrc_mutex_value_callback release;
    __btrc_mutex_finalize_callback finalize;
    __btrc_raise_fn raise;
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
/* btrc-runtime-helper:begin __btrc_mutex_retain_value */
static inline void __btrc_mutex_retain_value(void* mutex, const void* storage, void* owner) {
    __btrc_mutex_val_t* m = mutex;
    if (m->retain) m->retain(storage, m->access, m->context, owner);
}
/* btrc-runtime-helper:end __btrc_mutex_retain_value */
/* btrc-runtime-helper:begin __btrc_mutex_release_value */
static inline void __btrc_mutex_release_value(void* mutex, const void* storage) {
    __btrc_mutex_val_t* m = mutex;
    if (m->release) m->release(storage, m->access, m->context, m);
}
/* btrc-runtime-helper:end __btrc_mutex_release_value */
/* btrc-runtime-helper:begin __btrc_mutex_finalize */
static inline void __btrc_mutex_finalize(void* mutex) {
    __btrc_mutex_val_t* m = mutex;
    if (m->finalize) m->finalize(m->context);
}
/* btrc-runtime-helper:end __btrc_mutex_finalize */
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
    m->value = initial;
    m->size = size;
    m->access = access;
    m->slot_access = slot_access;
    m->context = __btrc_mutex_copy_context(context, context_size);
    m->retain = retain;
    m->release = release;
    m->finalize = finalize;
    m->raise = raise;
    m->arc.rc = 1;
    m->arc.edge_rc = 0;
    m->arc.type = &__btrc_mutex_arc_descriptor;
    m->arc.state = __BTRC_ARC_LIVE;
    __btrc_mutex_retain_value(m, initial, m);
    return m;
}
/* btrc-runtime-helper:end __btrc_mutex_val_create */
/* btrc-runtime-helper:begin __btrc_mutex_arc_retain */
static void __btrc_mutex_arc_retain(
        const void* storage, __btrc_mutex_value_access access,
        void* context, void* owner) {
    (void)context;
    __btrc_mutex_retain_object(access(storage), owner);
}
/* btrc-runtime-helper:end __btrc_mutex_arc_retain */
/* btrc-runtime-helper:begin __btrc_mutex_arc_release */
static void __btrc_mutex_arc_release(
        const void* storage, __btrc_mutex_value_access access,
        void* context, void* owner) {
    __btrc_mutex_release_object(access(storage), context, owner);
}
/* btrc-runtime-helper:end __btrc_mutex_arc_release */
/* btrc-runtime-helper:begin __btrc_mutex_arc_finalize */
static void __btrc_mutex_arc_finalize(void* context) {
    (void)context;
    (void)__btrc_flush_cycles();
}
/* btrc-runtime-helper:end __btrc_mutex_arc_finalize */
/* btrc-runtime-helper:begin __btrc_mutex_string_retain */
static void __btrc_mutex_string_retain(
        const void* storage, __btrc_mutex_value_access access,
        void* context, void* owner) {
    (void)context;
    (void)owner;
    (void)__btrc_string_retain((const char*)access(storage));
}
/* btrc-runtime-helper:end __btrc_mutex_string_retain */
/* btrc-runtime-helper:begin __btrc_mutex_string_release */
static void __btrc_mutex_string_release(
        const void* storage, __btrc_mutex_value_access access,
        void* context, void* owner) {
    (void)context;
    (void)owner;
    __btrc_string_release((const char*)access(storage));
}
/* btrc-runtime-helper:end __btrc_mutex_string_release */
/* btrc-runtime-helper:begin __btrc_mutex_arc_type */
static void __btrc_mutex_arc_visit(
        void* object, __btrc_field_visit_fn fn, void* context) {
    __btrc_mutex_val_t* m = (__btrc_mutex_val_t*)object;
    if (!m || !fn) return;
    __btrc_mutex_lock(m, NULL);
    if (m->value && m->slot_access)
        fn((volatile void*)m->value, m->slot_access,
            (const __btrc_arc_type*)m->context, context);
    __btrc_mutex_unlock(m, NULL);
}
static void __btrc_mutex_arc_destroy(void* object) {
    __btrc_mutex_val_t* m = (__btrc_mutex_val_t*)object;
    if (!m) return;
    __btrc_mutex_exchange(m, &m->value, m->slot_access != NULL, NULL);
    free(m->context);
    free(m);
}
static const __btrc_arc_type __btrc_mutex_arc_descriptor = {
    __btrc_mutex_arc_visit,
    __btrc_mutex_arc_destroy,
    NULL, NULL, NULL, NULL, 0
};
/* btrc-runtime-helper:end __btrc_mutex_arc_type */
/* btrc-runtime-helper:begin __btrc_mutex_val_get */
static void* __btrc_mutex_val_get(__btrc_mutex_val_t* m) {
    if (!m) __btrc_runtime_fatal("btrc: cannot get a null Mutex");
    return __btrc_mutex_snapshot(m, &m->value, m->size, m->slot_access != NULL);
}
/* btrc-runtime-helper:end __btrc_mutex_val_get */
/* btrc-runtime-helper:begin __btrc_mutex_val_set */
static void __btrc_mutex_val_set(
        __btrc_mutex_val_t* m, void* val) {
    if (!m || !val) {
        free(val);
        __btrc_runtime_fatal("btrc: cannot set a null Mutex");
    }
    __btrc_mutex_exchange(m, &m->value, m->slot_access != NULL, val);
}
/* btrc-runtime-helper:end __btrc_mutex_val_set */
