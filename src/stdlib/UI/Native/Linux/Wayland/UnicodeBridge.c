/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "UnicodeBridge.h"
#include "../../../../Core/Text/Unicode/Grapheme.h"
#include "../../../../Core/Text/Unicode/LineBreak.h"

#include <stdlib.h>

static BtrcWaylandGraphemeFn graphemeProvider;
static BtrcWaylandLineBreakFn lineBreakProvider;

/* Installed once by WaylandFeatures.initialize() on the GUI thread so native
 * Wayland EditBuffer and TextLines delegate UAX #29 and UAX #14 segmentation
 * to pure-BTRC Library.Core.Text.Grapheme and Library.Core.Text.LineBreak. */
void btrcWaylandUnicodePublish(BtrcWaylandGraphemeFn graphemeFn, BtrcWaylandLineBreakFn lineBreakFn) {
    graphemeProvider = graphemeFn;
    lineBreakProvider = lineBreakFn;
}

static int segmentGraphemes(const char *text, size_t bytes, uint32_t **offsets, size_t *count) {
    return graphemeProvider ? graphemeProvider(text, bytes, offsets, count) : BTRC_GRAPHEME_INVALID;
}

static int segmentLines(const char *text, size_t bytes, uint32_t **offsets, bool **mandatory, size_t *count) {
    return lineBreakProvider ? lineBreakProvider(text, bytes, offsets, mandatory, count) : BTRC_LINE_BREAK_INVALID;
}

#include "UnicodeBridgePolicy.generated.h"

BtrcGraphemeResult btrcGraphemeBoundaries(const char *text, size_t bytes, BtrcGraphemes *out) {
    return (BtrcGraphemeResult)graphemeBoundaries(text, bytes, out);
}

BtrcLineBreakResult btrcLineBreaks(const char *text, size_t bytes, BtrcLineBreaks *out) {
    return (BtrcLineBreakResult)lineBreaks(text, bytes, out);
}
