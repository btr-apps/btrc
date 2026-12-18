/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "ControlText.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "ControlTextPolicy.generated.h"

void btrcWaylandPaintTextRun(const BtrcWaylandControlCanvas *canvas, BtrcSystemTextRun *run,
                             double penX, double baselineY, const unsigned char foreground[4]) {
    paintTextRun(canvas, run, penX, baselineY, foreground);
}
