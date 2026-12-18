/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "TextLines.h"
#include "TextLayoutBridge.h"
#include "../../../../Core/Text/Unicode/LineBreak.h"

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static BtrcWaylandSeparatorSizeFn separatorSizeProvider;
static BtrcWaylandTabAdvanceFn tabAdvanceProvider;

void btrcWaylandTextLayoutPublish(BtrcWaylandSeparatorSizeFn separatorFn, BtrcWaylandTabAdvanceFn tabAdvanceFn) {
    separatorSizeProvider = separatorFn;
    tabAdvanceProvider = tabAdvanceFn;
}

static bool hasSeparatorSize(void) { return separatorSizeProvider != NULL; }
static size_t providedSeparatorSize(const char *text, size_t end) { return separatorSizeProvider(text, end); }
static bool hasTabAdvance(void) { return tabAdvanceProvider != NULL; }
static double tabAdvance(double advance, double tabWidth, double availableWidth) {
    return tabAdvanceProvider(advance, tabWidth, availableWidth);
}

#include "TextLinesPolicy.generated.h"

void btrcWaylandPaintLinesAligned(const BtrcWaylandControlCanvas *canvas, const BtrcWaylandTextLines *lines,
                                  double left, double top, double availableWidth, int alignment,
                                  const unsigned char foreground[4]) {
    paintLinesAligned(canvas, lines, left, top, availableWidth, alignment, foreground);
}

void btrcWaylandPaintLines(const BtrcWaylandControlCanvas *canvas, const BtrcWaylandTextLines *lines,
                           double left, double top, double availableWidth, bool centered,
                           const unsigned char foreground[4]) {
    paintLines(canvas, lines, left, top, availableWidth, centered, foreground);
}
