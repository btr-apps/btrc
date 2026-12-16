#include <stdint.h>
#include <stdlib.h>
#include "LineBreakData.h"

#define unicodeRangeStart(index) (lineClasses[(index)].first)
#define unicodeRangeValue(index) (lineClasses[(index)].properties)
#include "UnicodePolicy.generated.h"
#undef unicodeRangeStart
#undef unicodeRangeValue

#define BTRC_LINE_OPPORTUNITY_DEFINED
#include "LineBreak.h"
#undef BTRC_LINE_OPPORTUNITY_DEFINED

BtrcLineBreakResult btrcLineBreaks(const char *text, size_t bytes, BtrcLineBreaks *out) {
    if (!out) return BTRC_LINE_BREAK_INVALID;
    *out = (BtrcLineBreaks){0};
    return (BtrcLineBreakResult)unicodeLines(text, bytes,
        sizeof lineClasses / sizeof lineClasses[0], &out->items, &out->count);
}

void btrcLineBreakDestroy(BtrcLineBreaks *out) {
    if (!out) return;
    free(out->items);
    *out = (BtrcLineBreaks){0};
}
