#include "Grapheme.h"
#include "GraphemeData.h"
#include <stdlib.h>

#define unicodeRangeStart(index) (graphemeClasses[(index)].first)
#define unicodeRangeValue(index) (graphemeClasses[(index)].properties)
#include "UnicodePolicy.generated.h"
#undef unicodeRangeStart
#undef unicodeRangeValue

BtrcGraphemeResult btrcGraphemeBoundaries(const char *text, size_t bytes, BtrcGraphemes *out) {
    if (!out) return BTRC_GRAPHEME_INVALID;
    *out = (BtrcGraphemes){0};
    return (BtrcGraphemeResult)unicodeGraphemes(text, bytes,
        sizeof graphemeClasses / sizeof graphemeClasses[0], &out->byteOffsets, &out->count);
}

uint32_t btrcGraphemeFloor(const BtrcGraphemes *clusters, size_t byteOffset) {
    return clusters ? unicodeSnap(clusters->byteOffsets, clusters->count, byteOffset, true) : 0;
}

uint32_t btrcGraphemeCeil(const BtrcGraphemes *clusters, size_t byteOffset) {
    return clusters ? unicodeSnap(clusters->byteOffsets, clusters->count, byteOffset, false) : 0;
}

void btrcGraphemeDestroy(BtrcGraphemes *clusters) {
    if (!clusters) return;
    free(clusters->byteOffsets);
    *clusters = (BtrcGraphemes){0};
}
