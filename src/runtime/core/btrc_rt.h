/* btrc-native-justification: abi — the one header freestanding btrc output includes, mapping the runtime onto the target C environment. */
/* btrc_rt.h — the single retargeting seam for --freestanding btrc output.
 *
 * Generated btrc code in --freestanding mode includes ONLY this header. It is
 * the one place an embedder maps the btrc runtime onto the target environment.
 *
 *   Hosted (default):      builds against the C standard library, unchanged.
 *   Freestanding target:   compile with -ffreestanding -fno-builtin and
 *                          -DBTRC_FREESTANDING, optionally name
 *                          BTRC_RT_PLATFORM_HEADER, and provide reached APIs.
 *
 * The pure btrc subset (integer/float/struct code, no strings/collections/
 * try-catch) references NONE of these symbols, so its translation unit is fully
 * self-contained and needs nothing from this header beyond the base types.
 */
#ifndef BTRC_RT_H
#define BTRC_RT_H

#ifndef __BTRC_COLD_NOINLINE
#if defined(__GNUC__) || defined(__clang__)
#define __BTRC_COLD_NOINLINE __attribute__((cold, noinline))
#else
#define __BTRC_COLD_NOINLINE
#endif
#endif

/* Feature-test macros must precede every hosted system header: even stdint.h
 * may include the platform feature dispatcher. */
#ifndef BTRC_FREESTANDING
#ifndef _DEFAULT_SOURCE
#define _DEFAULT_SOURCE
#endif
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE
#endif
#endif

/* --- Foundational types (needed by even the pure subset) ------------------ */
#include <stddef.h>   /* size_t, NULL — freestanding-conforming per C11 7.19 */
#include <stdint.h>   /* intN_t        — freestanding-conforming per C11 7.20 */
#include <stdbool.h>  /* bool/true/false — a macro header, no libc symbols    */
#include <stdatomic.h> /* process-wide managed-value registries                */
#include <limits.h>   /* implementation-width integer bounds used by helpers   */
#include <float.h>    /* floating-point bounds; also freestanding-conforming    */

#ifndef BTRC_FREESTANDING
/* ========================================================================= *
 *  HOSTED DEFAULT — map the runtime onto the C standard library.            *
 * ========================================================================= */
#include <stdio.h>    /* printf, fprintf, snprintf, stderr            */
#include <stdlib.h>   /* malloc, calloc, realloc, free, abort, exit   */
#include <string.h>   /* mem*, str*                                   */
#include <ctype.h>    /* isspace, isdigit, isalpha, tolower, toupper  */
#include <math.h>     /* sqrt, sin, cos, pow, floor, ceil, round, ... */
#ifdef BTRC_RT_NEEDS_PTHREAD
#include <pthread.h>  /* Thread<T>, Mutex<T>, spawn                    */
#endif

#else
/* ========================================================================= *
 *  FREESTANDING TARGET — you provide every symbol below.                    *
 *                                                                           *
 *  This is the core external surface of the btrc runtime. Optional stdlib    *
 *  modules (filesystem, sockets, native UI, etc.) come through the platform *
 *  header hook below. Anything unreachable can remain unimplemented.        *
 * ========================================================================= */

/* One target-owned umbrella header may provide POSIX/native types, constants,
 * macros, and declarations used by the selected stdlib modules. */
#ifdef BTRC_RT_PLATFORM_HEADER
#include BTRC_RT_PLATFORM_HEADER
#endif

/* -- Memory -------------------------------------------------------------- *
 *  malloc / calloc / realloc / free
 *  kernel:  kmalloc(n, GFP_KERNEL) / kcalloc / krealloc / kfree
 *  Note: malloc must provide max-align storage; calloc must zero it.         */
void *malloc(size_t);
void *calloc(size_t, size_t);
void *realloc(void *, size_t);
void  free(void *);

/* -- Formatted output ---------------------------------------------------- *
 *  print/println -> printf; f-strings & number->string -> snprintf;
 *  uncaught-error & assert messages -> fprintf(stderr, ...).
 *  kernel:  printf->printk; fprintf(stderr,...)->pr_err(...);
 *           snprintf is provided by the kernel as-is.                       */
int printf(const char *, ...);
int snprintf(char *, size_t, const char *, ...);
int fprintf(void *, const char *, ...);   /* stream arg is opaque here */
extern void *stderr;                       /* unused if you remap fprintf */

/* Bootstrap.btrc declares the ABI. With BTRC_FREESTANDING_IMPL the
 * generated provider supplies each group unless the target links its own
 * BTRC_RT_EXTERNAL_MEMORY, _STRINGS, _CTYPE, _ALLOCATOR or _NUMBERS implementation. */
#include "Bootstrap.h"

float  strtof(const char *, char **);
double strtod(const char *, char **);

/* -- Abnormal termination ------------------------------------------------ *
 *  Uncaught btrc errors call exit()/abort().
 *  kernel:  route to BUG()/panic() or a controlled module-unload path.      */
_Noreturn void abort(void);
_Noreturn void exit(int);

/* -- Floating-point math (only if the program uses the Math module) ------ *
 *  kernel: no libm — supply your own or avoid floating point in-kernel.     */
double sqrt(double);
double pow(double, double);
double sin(double);
double cos(double);
double floor(double);
double ceil(double);
double round(double);
double fmod(double, double);
double fabs(double);

/* -- Threads (Thread<T>/Mutex<T>) ---------------------------------------- *
 *  Backed by pthreads. A freestanding program using threads must name a
 *  compatible shim header, for example:
 *    -DBTRC_RT_PTHREAD_HEADER='"my_pthread_shim.h"'
 *  The shim owns pthread_t/pthread_mutex_t and every pthread_* declaration.  */
#ifdef BTRC_RT_NEEDS_PTHREAD
#ifndef BTRC_RT_PTHREAD_HEADER
#error "threaded freestanding builds require BTRC_RT_PTHREAD_HEADER"
#endif
#include BTRC_RT_PTHREAD_HEADER
#endif

#ifdef BTRC_FREESTANDING_IMPL
/* ======================================================== *
 * REFERENCE RUNTIME — a self-contained core implementation with no libc.   *
 * Define BTRC_FREESTANDING_IMPL in exactly one translation unit.            *
 * Replace BTRC_RT_PUTS/BTRC_RT_TRAP and the bump allocator for real targets. *
 * Floating formatted-output precision is intentionally bounded to 18 digits. *
 * Try/catch and threads intentionally require target-provided shims.         *
 * ========================================================================= */
#include <stdarg.h>   /* freestanding-conforming per C11 7.16 */

#ifndef BTRC_RT_EXTERNAL_ALLOCATOR
#ifndef BTRC_RT_ARENA_BYTES
#define BTRC_RT_ARENA_BYTES (1u << 22)
#endif
#define BTRC_RT_ALIGNMENT ((size_t)_Alignof(max_align_t))
#define BTRC_RT_HEADER_BYTES \
    ((sizeof(size_t) + BTRC_RT_ALIGNMENT - 1U) / BTRC_RT_ALIGNMENT * BTRC_RT_ALIGNMENT)
static union {
    max_align_t alignment;
    unsigned char bytes[BTRC_RT_ARENA_BYTES];
} __btrc_arena;
static size_t __btrc_arena_offset = 0U;

/* Bind the platform's aligned storage to the bootstrap allocator. */
#define BTRC_RT_ARENA_ARGS __btrc_arena.bytes, sizeof __btrc_arena.bytes, \
    &__btrc_arena_offset, BTRC_RT_ALIGNMENT, BTRC_RT_HEADER_BYTES

void *malloc(size_t size) {
    return btrcArenaReserve(BTRC_RT_ARENA_ARGS, 1U, size, 0);
}

void free(void *pointer) { (void)pointer; }

void *calloc(size_t count, size_t size) {
    return btrcArenaReserve(BTRC_RT_ARENA_ARGS, count, size, 1);
}

void *realloc(void *pointer, size_t size) {
    return btrcArenaResize(BTRC_RT_ARENA_ARGS, pointer, size);
}
#undef BTRC_RT_ARENA_ARGS
#endif /* BTRC_RT_EXTERNAL_ALLOCATOR */

/* LDBL_MAX belongs to the target ABI. The provider owns parsing. */
float strtof(const char *text, char **end_pointer) {
    return (float)btrcParseReal(text, end_pointer, LDBL_MAX);
}
double strtod(const char *text, char **end_pointer) {
    return (double)btrcParseReal(text, end_pointer, LDBL_MAX);
}

#ifndef BTRC_RT_PUTS
void __btrc_rt_puts(const char *text, size_t length) { (void)text; (void)length; }
#define BTRC_RT_PUTS __btrc_rt_puts
#endif
#ifndef BTRC_RT_TRAP
_Noreturn void __btrc_rt_trap(void) { for (;;) {} }
#define BTRC_RT_TRAP __btrc_rt_trap
#endif
_Noreturn void abort(void) { BTRC_RT_TRAP(); for (;;) {} }
_Noreturn void exit(int code) { (void)code; BTRC_RT_TRAP(); for (;;) {} }
void *stderr = (void *)0;

/* The C variadic ABI supplies each typed argument to the provider. */
static size_t __btrc_fmt(char *out, size_t cap, const char *fmt, va_list ap) {
    BtrcFormatSink sink = {out, cap, 0U};
    BtrcFormatField field;
    while ((fmt = btrcNextField(&sink, fmt, &field, INT_MAX)) != NULL) {
        if (field.readWidth) btrcResolveWidth(&field, va_arg(ap, int), INT_MAX);
        if (field.readPrecision) field.precision = va_arg(ap, int);
        int length = field.length;
        char spec = field.spec;
        if (spec == 'd' || spec == 'i') {
            intmax_t signed_value = length == 1 ? (intmax_t)va_arg(ap, long)
                : length == 2 ? (intmax_t)va_arg(ap, long long)
                : length == 3 ? va_arg(ap, intmax_t)
                : length == 4 || length == 5 ? (intmax_t)va_arg(ap, ptrdiff_t)
                : (intmax_t)va_arg(ap, int);
            if (length == -1) signed_value = (short)signed_value;
            if (length == -2) signed_value = (signed char)signed_value;
            bool negative = signed_value < 0;
            uintmax_t magnitude = negative
                ? (uintmax_t)(-(signed_value + 1)) + 1U : (uintmax_t)signed_value;
            btrcEmitInteger(&sink, &field, magnitude, negative);
        } else if (spec == 'u' || spec == 'o' || spec == 'x' || spec == 'X') {
            uintmax_t value = length == 1 ? (uintmax_t)va_arg(ap, unsigned long)
                : length == 2 ? (uintmax_t)va_arg(ap, unsigned long long)
                : length == 3 ? va_arg(ap, uintmax_t)
                : length == 4 ? (uintmax_t)va_arg(ap, size_t)
                : length == 5 ? (uintmax_t)va_arg(ap, uintptr_t)
                : (uintmax_t)va_arg(ap, unsigned int);
            if (length == -1) value = (unsigned short)value;
            if (length == -2) value = (unsigned char)value;
            btrcEmitInteger(&sink, &field, value, false);
        } else if (spec == 'f' || spec == 'F' || spec == 'e' || spec == 'E'
                || spec == 'g' || spec == 'G') {
            long double value = length == 6 ? va_arg(ap, long double)
                                            : (long double)va_arg(ap, double);
            btrcEmitReal(&sink, &field, value);
        } else if (spec == 'c') {
            char ch = (char)va_arg(ap, int);
            btrcEmitText(&sink, &field, &ch);
        } else if (spec == 's') {
            const char *value = va_arg(ap, const char *);
            btrcEmitText(&sink, &field, value ? value : "(null)");
        } else if (spec == 'p') {
            btrcEmitInteger(&sink, &field, (uintptr_t)va_arg(ap, void *), false);
        } else if (spec == '%') {
            btrcPut(&sink, '%');
        } else {
            btrcPut(&sink, '%');
            btrcPut(&sink, spec);
        }
    }
    return btrcFinishFormat(&sink);
}

int snprintf(char *out, size_t cap, const char *format, ...) {
    va_list args;
    va_start(args, format);
    size_t length = __btrc_fmt(out, cap, format, args);
    va_end(args);
    return length > (size_t)INT_MAX ? -1 : (int)length;
}
static int __btrc_rt_vprint(const char *format, va_list args) {
    va_list count_args;
    va_copy(count_args, args);
    size_t length = __btrc_fmt((char *)0, 0U, format, count_args);
    va_end(count_args);
    if (length > (size_t)INT_MAX || length == SIZE_MAX) return -1;
    char *buffer = malloc(length + 1U);
    if (!buffer) return -1;
    (void)__btrc_fmt(buffer, length + 1U, format, args);
    BTRC_RT_PUTS(buffer, length);
    free(buffer);
    return (int)length;
}
int printf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int result = __btrc_rt_vprint(format, args);
    va_end(args);
    return result;
}
int fprintf(void *stream, const char *format, ...) {
    (void)stream;
    va_list args;
    va_start(args, format);
    int result = __btrc_rt_vprint(format, args);
    va_end(args);
    return result;
}

#endif /* BTRC_FREESTANDING_IMPL */

#endif /* BTRC_FREESTANDING */

#endif /* BTRC_RT_H */
