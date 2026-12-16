/* btrc-runtime-helper:begin __btrc_thread_types */
typedef void (*__btrc_thread_result_dispose)(void*, void*);
typedef void (*__btrc_thread_arg_dispose)(void*);
typedef struct {
    /* ThreadPolicy owns this leading record and the copied descriptor
     * immediately after the handle. Keep both maximally aligned. */
    _Alignas(max_align_t) BtrcThreadState state;
    void* (*fn)(void*);
    __btrc_thread_arg_dispose dispose_arg;
    __btrc_thread_result_dispose dispose_result;
    __btrc_raise_fn raise_result;
    __btrc_raise_fn raise_worker;
    pthread_t handle;
} __btrc_thread_t;
/* btrc-runtime-helper:end __btrc_thread_types */

/* btrc-runtime-helper:begin __btrc_thread_dispose_argument */
static inline void __btrc_thread_dispose_argument(void* raw) {
    __btrc_thread_t* t = raw;
    if (t->dispose_arg) t->dispose_arg(t->state.argument);
    t->dispose_arg = NULL;
}
/* btrc-runtime-helper:end __btrc_thread_dispose_argument */

/* btrc-runtime-helper:begin __btrc_thread_dispose_value */
static inline void __btrc_thread_dispose_value(void* raw) {
    __btrc_thread_t* t = raw;
    if (t->dispose_result) t->dispose_result(t->state.worker.value, t->state.context);
}
/* btrc-runtime-helper:end __btrc_thread_dispose_value */

/* btrc-runtime-helper:begin __btrc_thread_spawn */
static void __btrc_thread_entry_thunk(void* raw) {
    __btrc_thread_t* t = raw;
    t->state.worker.value = t->fn(t->state.argument);
}

static void* __btrc_thread_wrapper(void* raw) {
    __btrc_thread_t* t = raw;
    /* A worker owns the TLS record until exit. The argument disposer and
     * ARC cleanup are releases, so only the entry needs the error guard. */
    __btrc_tls.native_entry_depth = 1;
    int failed = __btrc_error_guard(__btrc_thread_entry_thunk, t,
        t->state.worker.message, sizeof t->state.worker.message);
    __btrc_thread_complete(t, failed);
    __btrc_arc_thread_state_cleanup();
    return NULL;
}

static __btrc_thread_t* __btrc_thread_spawn(
        void* (*fn)(void*), void* arg,
        __btrc_thread_arg_dispose dispose_arg,
        const void* result_context, size_t context_size,
        __btrc_thread_result_dispose dispose_result,
        __btrc_raise_fn raise_result) {
    __btrc_thread_t* t = __btrc_thread_prepare(sizeof(__btrc_thread_t), fn != NULL,
        arg, dispose_arg != NULL, result_context, context_size,
        dispose_result != NULL, raise_result != NULL);
    t->fn = fn;
    t->dispose_arg = dispose_arg;
    t->dispose_result = dispose_result;
    t->raise_result = raise_result;
    t->raise_worker = __btrc_error_raise;
    int err = pthread_create(&t->handle, NULL, __btrc_thread_wrapper, t);
    if (err != 0) {
        __btrc_thread_cancel_start(t);
        fprintf(stderr, "btrc: pthread_create failed (%d)\n", err);
        exit(1);
    }
    return t;
}
/* btrc-runtime-helper:end __btrc_thread_spawn */

/* btrc-runtime-helper:begin __btrc_thread_finish */
static void __btrc_thread_finish(__btrc_thread_t* t) {
    int err = pthread_join(t->handle, NULL);
    if (err != 0) { fprintf(stderr, "btrc: pthread_join failed (%d)\n", err); exit(1); }
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_poll_drain(&__btrc_tls);
#endif
}
/* btrc-runtime-helper:end __btrc_thread_finish */

/* btrc-runtime-helper:begin __btrc_thread_destroy_handle */
static inline __btrc_raise_fn __btrc_thread_destroy_handle(
        __btrc_thread_t* t, int discard, BtrcThreadOutcome* outcome) {
    __btrc_thread_finish(t);
    __btrc_raise_fn raise = t->raise_worker;
    __btrc_thread_take(t, discard, outcome);
    return raise;
}
/* btrc-runtime-helper:end __btrc_thread_destroy_handle */
/* btrc-runtime-helper:begin __btrc_thread_box_dispose */
static inline void __btrc_thread_box_dispose(
        void* result, void* context) {
    (void)context;
    free(result);
}
/* btrc-runtime-helper:end __btrc_thread_box_dispose */
/* btrc-runtime-helper:begin __btrc_thread_arc_dispose */
static inline void __btrc_thread_arc_dispose(
        void* result, void* context) {
    __btrc_arc_release(
        result, (const __btrc_arc_type*)context);
    __btrc_flush_cycles();
}
/* btrc-runtime-helper:end __btrc_thread_arc_dispose */
/* btrc-runtime-helper:begin __btrc_thread_string_dispose */
static inline void __btrc_thread_string_dispose(
        void* result, void* context) {
    (void)context;
    __btrc_string_release((const char*)result);
}
/* btrc-runtime-helper:end __btrc_thread_string_dispose */
/* btrc-runtime-helper:begin __btrc_thread_join */
static void* __btrc_thread_join(__btrc_thread_t* t) {
    if (!t) __btrc_runtime_fatal("btrc: cannot join a consumed thread handle");
    BtrcThreadOutcome outcome;
    __btrc_raise_fn raise = __btrc_thread_destroy_handle(t, 0, &outcome);
    if (outcome.failed) __btrc_error_reraise(raise, outcome.message);
    return outcome.value;
}
/* btrc-runtime-helper:end __btrc_thread_join */

/* btrc-runtime-helper:begin __btrc_thread_free */
static void __btrc_thread_free(void* raw) {
    if (!raw) return;
    BtrcThreadOutcome outcome;
    __btrc_raise_fn raise = __btrc_thread_destroy_handle(raw, 1, &outcome);
    if (outcome.failed) __btrc_error_reraise(raise, outcome.message);
}
/* btrc-runtime-helper:end __btrc_thread_free */

/* btrc-runtime-helper:begin __btrc_native_thread_invoke */
typedef struct {
    int (*action)(void*);
    void* context;
    int value;
} __btrc_native_thread_call;

static void __btrc_native_thread_call_thunk(void* raw) {
    __btrc_native_thread_call* call = raw;
    call->value = call->action(call->context);
}

static int __btrc_native_thread_invoke(
        int (*action)(void*), void* context, int* result) {
    int* depth = &__btrc_tls.native_entry_depth;
    if (!__btrc_thread_enter_foreign(action != NULL, result, depth, __btrc_tls.error_pending)) return 1;
    __btrc_native_thread_call entry = {action, context, 0};
    int failed = __btrc_error_guard(__btrc_native_thread_call_thunk, &entry, NULL, 0);
    return __btrc_thread_leave_foreign(depth, failed, entry.value, result);
}
/* btrc-runtime-helper:end __btrc_native_thread_invoke */
