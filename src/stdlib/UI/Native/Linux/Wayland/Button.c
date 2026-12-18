/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "ControlText.h"

#include <limits.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static BtrcShimControl *adoptButton(unsigned id, BtrcWaylandButton *button);

#include "ButtonPolicy.generated.h"

static int measure(BtrcWaylandButton *button, bool horizontal, int forWidth) {
    (void)forWidth;
    return measureButton(button, horizontal);
}

static BtrcShimControl *adoptButton(unsigned id, BtrcWaylandButton *button) {
    static const BtrcWaylandButtonMethods standard = {destroy, measure, paint, setFont, NULL, NULL, NULL};
    static const BtrcWaylandButtonMethods toggle = {destroy, measure, paint, setFont, switchActivate, NULL, NULL};
    static const BtrcWaylandButtonMethods segments = {destroy, measure, paint, setFont, NULL, segmentedActivateAt, segmentedStepKey};
    return btrcWaylandAdoptButton(id, button, button->isSwitch ? &toggle : button->isSegmented ? &segments : &standard);
}
