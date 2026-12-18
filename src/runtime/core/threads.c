/* btrc-native-justification: abi — pthread_create needs a C start routine and pthread_t storage, and the result adapters reinterpret the compiler's erased thread values as boxes, strings or managed objects. */
/* ThreadPolicy.btrc owns validation, the worker body, ownership transfer,
 * joins and foreign entries. This file keeps the pthread calls and the
 * three adapters the compiler names as result disposers. */
/* btrc-runtime-helper:begin __btrc_thread_types */
typedef void (*__btrc_thread_result_dispose)(void*, void*);
typedef void (*__btrc_thread_arg_dispose)(void*);
typedef struct {
    /* ThreadPolicy owns this leading record. The copied disposal
     * descriptor follows the handle. Keep both maximally aligned. */
    _Alignas(max_align_t) BtrcThreadState state;
    pthread_t handle;
} __btrc_thread_t;
/* btrc-runtime-helper:end __btrc_thread_types */

/* btrc-runtime-helper:begin __btrc_thread_spawn */
static void* __btrc_thread_wrapper(void* raw) {
    __btrc_thread_run(raw);
    return NULL;
}

/* The descriptor may be a caller's temporary, so the handle keeps a copy
 * that lives exactly as long as the handle. */
static __btrc_thread_t* __btrc_thread_spawn(
        void* (*fn)(void*), void* arg,
        __btrc_thread_arg_dispose dispose_arg,
        const void* result_context, size_t context_size,
        __btrc_thread_result_dispose dispose_result,
        __btrc_raise_fn raise_result) {
    __btrc_thread_t* t = __btrc_thread_prepare(sizeof(__btrc_thread_t), fn, arg,
        dispose_arg, result_context != NULL, context_size, dispose_result, raise_result != NULL);
    if (context_size != 0) {
        unsigned char* tail = (unsigned char*)t + sizeof(__btrc_thread_t);
        t->state.valueType = memcpy(tail, result_context, context_size);
    }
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
static void __btrc_thread_finish(void* raw) {
    __btrc_thread_t* t = raw;
    int err = pthread_join(t->handle, NULL);
    if (err != 0) { fprintf(stderr, "btrc: pthread_join failed (%d)\n", err); exit(1); }
#ifdef __BTRC_ARC_BIASED
    __btrc_arc_bias_poll_drain(&__btrc_tls);
#endif
}
/* btrc-runtime-helper:end __btrc_thread_finish */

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
