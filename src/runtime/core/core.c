/* btrc-native-justification: bootstrap — the heap, fatal exit and integer division leaves every other runtime helper calls, written against the C library before any btrc provider exists. */
/* btrc-runtime-helper:begin __btrc_allocation_state */
/* Heap blocks the allocator helpers below have handed out since the program
 * started: objects, closures, collection storage, string copies and the
 * string registry's own tables. One relaxed atomic add per allocation keeps
 * it cheap enough to stay on; it only ever grows. */
static _Atomic unsigned long long __btrc_allocations;
/* btrc-runtime-helper:end __btrc_allocation_state */
/* btrc-runtime-helper:begin __btrc_allocation_count */
static inline unsigned long long __btrc_allocation_count(void) {
    return atomic_load_explicit(&__btrc_allocations, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_allocation_count */
/* btrc-runtime-helper:begin __btrc_runtime_fatal */
/* Only the target's stderr and process-exit ABI live here. The provider
 * supplies a static message, even when allocation cannot proceed. */
static inline _Noreturn void __btrc_runtime_fatal(const char* message) {
    fprintf(stderr, "%s\n", message);
    exit(1);
}
/* btrc-runtime-helper:end __btrc_runtime_fatal */
/* btrc-runtime-helper:begin __btrc_runtime_fatal_detail */
/* A fixed prefix and a caller-owned detail, written as one line. */
static inline _Noreturn void __btrc_runtime_fatal_detail(const char* prefix, const char* detail) {
    fprintf(stderr, "%s%s\n", prefix, detail);
    exit(1);
}
/* btrc-runtime-helper:end __btrc_runtime_fatal_detail */
/* btrc-runtime-helper:begin __btrc_storage_free */
#define __btrc_storage_free free
/* btrc-runtime-helper:end __btrc_storage_free */
/* btrc-runtime-helper:begin __btrc_storage_realloc */
#define __btrc_storage_realloc realloc
/* btrc-runtime-helper:end __btrc_storage_realloc */
/* btrc-runtime-helper:begin __btrc_storage_copy */
#define __btrc_storage_copy __btrc_memcpy
/* btrc-runtime-helper:end __btrc_storage_copy */
/* btrc-runtime-helper:begin __btrc_storage_calloc */
#define __btrc_storage_calloc calloc
/* btrc-runtime-helper:end __btrc_storage_calloc */
/* btrc-runtime-helper:begin __btrc_allocation_record */
static inline void __btrc_allocation_record(void) {
    atomic_fetch_add_explicit(&__btrc_allocations, 1ULL, memory_order_relaxed);
}
/* btrc-runtime-helper:end __btrc_allocation_record */
/* btrc-runtime-helper:begin __btrc_allocation_failed */
static inline _Noreturn void __btrc_allocation_failed(const char* operation, size_t bytes) {
    fprintf(stderr, "btrc: out of memory (%s %zu bytes)\n", operation, bytes);
    exit(1);
}
/* btrc-runtime-helper:end __btrc_allocation_failed */
/* btrc-runtime-helper:begin __btrc_div */
static inline int __btrc_div_g_int(int a, int b) {
    if (b == 0) { fprintf(stderr, "Division by zero\n"); exit(1); }
    if (a == INT_MIN && b == -1) { fprintf(stderr, "Integer division overflow\n"); exit(1); }
    return a / b;
}
static inline unsigned int __btrc_div_g_uint(unsigned int a, unsigned int b) {
    if (b == 0U) { fprintf(stderr, "Division by zero\n"); exit(1); }
    return a / b;
}
static inline long __btrc_div_g_long(long a, long b) {
    if (b == 0L) { fprintf(stderr, "Division by zero\n"); exit(1); }
    if (a == LONG_MIN && b == -1L) { fprintf(stderr, "Integer division overflow\n"); exit(1); }
    return a / b;
}
static inline unsigned long __btrc_div_g_ulong(unsigned long a, unsigned long b) {
    if (b == 0UL) { fprintf(stderr, "Division by zero\n"); exit(1); }
    return a / b;
}
static inline long long __btrc_div_g_llong(long long a, long long b) {
    if (b == 0LL) { fprintf(stderr, "Division by zero\n"); exit(1); }
    if (a == LLONG_MIN && b == -1LL) { fprintf(stderr, "Integer division overflow\n"); exit(1); }
    return a / b;
}
static inline unsigned long long __btrc_div_g_ullong(unsigned long long a, unsigned long long b) {
    if (b == 0ULL) { fprintf(stderr, "Division by zero\n"); exit(1); }
    return a / b;
}
#define __btrc_div(a, b) (_Generic(((a) + (b)), \
    int: __btrc_div_g_int, unsigned int: __btrc_div_g_uint, \
    long: __btrc_div_g_long, unsigned long: __btrc_div_g_ulong, \
    long long: __btrc_div_g_llong, unsigned long long: __btrc_div_g_ullong)((a), (b)))
/* btrc-runtime-helper:end __btrc_div */
/* btrc-runtime-helper:begin __btrc_mod */
static inline int __btrc_mod_g_int(int a, int b) {
    if (b == 0) { fprintf(stderr, "Modulo by zero\n"); exit(1); }
    if (a == INT_MIN && b == -1) return 0;
    return a % b;
}
static inline unsigned int __btrc_mod_g_uint(unsigned int a, unsigned int b) {
    if (b == 0U) { fprintf(stderr, "Modulo by zero\n"); exit(1); }
    return a % b;
}
static inline long __btrc_mod_g_long(long a, long b) {
    if (b == 0L) { fprintf(stderr, "Modulo by zero\n"); exit(1); }
    if (a == LONG_MIN && b == -1L) return 0L;
    return a % b;
}
static inline unsigned long __btrc_mod_g_ulong(unsigned long a, unsigned long b) {
    if (b == 0UL) { fprintf(stderr, "Modulo by zero\n"); exit(1); }
    return a % b;
}
static inline long long __btrc_mod_g_llong(long long a, long long b) {
    if (b == 0LL) { fprintf(stderr, "Modulo by zero\n"); exit(1); }
    if (a == LLONG_MIN && b == -1LL) return 0LL;
    return a % b;
}
static inline unsigned long long __btrc_mod_g_ullong(unsigned long long a, unsigned long long b) {
    if (b == 0ULL) { fprintf(stderr, "Modulo by zero\n"); exit(1); }
    return a % b;
}
static inline int __btrc_mod_g_real(long double a, long double b) {
    /* Converting a real to int is defined exactly when its truncated value is
       representable.  Reject NaN/infinity and the two open boundary regions
       before casting, without requiring hosted libm helpers. */
    const long double lower = (long double)INT_MIN - 1.0L;
    const long double upper = (long double)INT_MAX + 1.0L;
    if (a != a || b != b || a <= lower || a >= upper
            || b <= lower || b >= upper) {
        fprintf(stderr, "Floating modulo conversion out of range\n"); exit(1);
    }
    return __btrc_mod_g_int((int)a, (int)b);
}
#define __btrc_mod(a, b) (_Generic(((a) + (b)), \
    int: __btrc_mod_g_int, unsigned int: __btrc_mod_g_uint, \
    long: __btrc_mod_g_long, unsigned long: __btrc_mod_g_ulong, \
    long long: __btrc_mod_g_llong, unsigned long long: __btrc_mod_g_ullong, \
    float: __btrc_mod_g_real, double: __btrc_mod_g_real, \
    long double: __btrc_mod_g_real)((a), (b)))
/* btrc-runtime-helper:end __btrc_mod */
/* btrc-runtime-helper:begin __btrc_target_platform */
static inline int __btrc_target_platform(void) {
#if defined(BTRC_TARGET_PLATFORM_OVERRIDE)
    return BTRC_TARGET_PLATFORM_OVERRIDE;
#elif defined(__APPLE__) && defined(__ENVIRONMENT_IPHONE_OS_VERSION_MIN_REQUIRED__)
    return 4;
#elif defined(__APPLE__)
    return 1;
#elif defined(__ANDROID__)
    return 5;
#elif defined(__linux__)
    return 2;
#elif defined(_WIN32)
    return 3;
#else
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_target_platform */
/* btrc-runtime-helper:begin __btrc_target_architecture */
static inline int __btrc_target_architecture(void) {
#if defined(BTRC_TARGET_ARCHITECTURE_OVERRIDE)
    return BTRC_TARGET_ARCHITECTURE_OVERRIDE;
#elif defined(__x86_64__) || defined(_M_X64) || defined(_M_AMD64)
    return 1;
#elif defined(__aarch64__) || defined(_M_ARM64)
    return 2;
#else
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_target_architecture */
