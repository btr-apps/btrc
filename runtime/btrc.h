// The runtime every generated C file includes. It holds only what the current core features and
// stdlib declarations call, and it moves into btrc once the language can express it.
#ifndef BTRC_H
#define BTRC_H

#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

static inline void btrc_print_i32(int32_t value) { printf("%" PRId32 "\n", value); }
static inline void btrc_print_i64(int64_t value) { printf("%" PRId64 "\n", value); }
static inline void btrc_print_bool(bool value) { puts(value ? "true" : "false"); }

#endif
