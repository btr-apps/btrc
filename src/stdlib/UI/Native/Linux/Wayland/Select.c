/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "Select.h"
#include "Client.h"
#include "ControlText.h"

#include <limits.h>
#include <linux/input-event-codes.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static bool openSelectMenu(BtrcWaylandWindow *window, int x, int y, int w, int h,
                           int width, int height, uint32_t *pixels, size_t count, BtrcWaylandSelect *state);

#include "SelectPolicy.generated.h"

static bool popupDismissed(void *owner) {
    return btrcWaylandSelectClose(owner, true, false);
}

static bool openSelectMenu(BtrcWaylandWindow *window, int x, int y, int w, int h,
                           int width, int height, uint32_t *pixels, size_t count, BtrcWaylandSelect *state) {
    static const BtrcWaylandMenuEvents events = {popupInput, popupDismissed};
    return btrcWaylandWindowMenu(window, x, y, w, h, width, height, pixels, count, &events, state);
}
