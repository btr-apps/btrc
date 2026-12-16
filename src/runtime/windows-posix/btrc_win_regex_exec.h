/* Match offsets on the Windows overlay are signed 64-bit byte positions. */
#pragma once
#include "btrc_win_regex_compile.h"

_Static_assert(sizeof(regoff_t) == sizeof(int64_t), "Windows regex offset width");
