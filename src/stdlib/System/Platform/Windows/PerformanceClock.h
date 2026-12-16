#ifndef BTRC_WINDOWS_PERFORMANCE_CLOCK_H
#define BTRC_WINDOWS_PERFORMANCE_CLOCK_H

#include <windows.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>

/* Keep the SDK union and the Win32 calling convention at the boundary. */
static inline long long winPerformanceSample(bool frequency) {
    LARGE_INTEGER value;
    BOOL ok = frequency ? QueryPerformanceFrequency(&value) : QueryPerformanceCounter(&value);
    return ok ? value.QuadPart : 0;
}

static inline _Atomic(uint64_t)* winPerformanceCache(void) {
    static _Atomic(uint64_t) rate;
    return &rate;
}

#include "PerformanceClockPolicy.generated.h"
#endif
