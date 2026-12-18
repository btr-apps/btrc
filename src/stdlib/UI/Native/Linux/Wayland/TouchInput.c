/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "TouchInput.h"
#include <stdlib.h>

static uint32_t bindTouch(BtrcWaylandTouchInput *input);
static uint32_t bindGesture(BtrcWaylandTouchInput *input, unsigned index, uint32_t pointer);
static void releaseTouch(BtrcWaylandWire *wire, uint32_t id);

#include "TouchInputPolicy.generated.h"

static uint32_t bindTouch(BtrcWaylandTouchInput *input) {
    BtrcWaylandWire *wire = input->display->wire;
    uint32_t id = btrcWaylandObject(wire, "wl_touch", input, touchEvent, 0);
    if (id && !btrcWaylandSend(wire, input->seat, 2, "u", id)) {
        btrcWaylandRetire(wire, id);
        return 0;
    }
    return id;
}

static uint32_t bindGesture(BtrcWaylandTouchInput *input, unsigned index, uint32_t pointer) {
    static const char *const names[] = {
        "zwp_pointer_gesture_swipe_v1", "zwp_pointer_gesture_pinch_v1", "zwp_pointer_gesture_hold_v1"
    };
    BtrcWaylandDisplay *d = input->display;
    uint32_t id = btrcWaylandObject(d->wire, names[index], input, gestureEvent, 0);
    if (id && !btrcWaylandSend(d->wire, d->gestures, index == 2 ? 3 : index, "uu", id, pointer)) {
        btrcWaylandRetire(d->wire, id);
        return 0;
    }
    return id;
}

static void releaseTouch(BtrcWaylandWire *wire, uint32_t id) {
    btrcWaylandSend(wire, id, 0, "");
}
