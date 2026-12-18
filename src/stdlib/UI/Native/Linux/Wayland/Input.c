/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "Client.h"
#include "Keymap.h"
#include "Cursor.h"
#include "Clipboard.h"
#include "TextInput.h"
#include "TouchInput.h"

#include <linux/input-event-codes.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static uint32_t doubleClickInterval(void);
static uint32_t seatButton(uint32_t code);
static uint32_t seatObject(BtrcWaylandWire *wire, BtrcWaylandSeat *seat, int kind);
static bool seatRelease(BtrcWaylandWire *wire, uint32_t object, unsigned opcode);
static bool seatSendId(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, uint32_t id);
static bool seatBindObject(BtrcWaylandDisplay *d, uint32_t name, uint32_t version, uint32_t id);
static bool seatLockPointer(BtrcWaylandDisplay *d, uint32_t id, uint32_t surface, uint32_t pointer);
static bool seatRelative(BtrcWaylandDisplay *d, uint32_t id, uint32_t pointer);
static bool seatInhibit(BtrcWaylandDisplay *d, uint32_t id, uint32_t surface, uint32_t seat);
static bool seatRouteInput(BtrcWaylandDisplay *d, const BtrcShimEvent *event);

#include "InputPolicy.generated.h"

/* Read process configuration once, before the seat receives any events. */
static uint32_t doubleClickInterval(void) {
    const char *value = getenv("BTRC_DOUBLE_CLICK_MS");
    if (value && *value) {
        char *end = NULL;
        unsigned long parsed = strtoul(value, &end, 10);
        if (end != value && !*end && parsed >= 100 && parsed <= 2000) { return (uint32_t)parsed; }
    }
    return 400;
}

static uint32_t seatButton(uint32_t code) {
    return code == BTN_LEFT ? 1 : code == BTN_MIDDLE ? 2 : code == BTN_RIGHT ? 3 :
        code == BTN_SIDE ? 4 : code == BTN_EXTRA ? 5 : 0;
}

static uint32_t seatObject(BtrcWaylandWire *wire, BtrcWaylandSeat *seat, int kind) {
    switch (kind) {
    case SEAT_WL_CALLBACK: return btrcWaylandObject(wire, "wl_callback", seat, modeEnded, 0);
    case SEAT_ZWP_LOCKED_POINTER_V1: return btrcWaylandObject(wire, "zwp_locked_pointer_v1", seat, modeEvent, 0);
    case SEAT_ZWP_RELATIVE_POINTER_V1: return btrcWaylandObject(wire, "zwp_relative_pointer_v1", seat, relativeEvent, 0);
    case SEAT_ZWP_KEYBOARD_SHORTCUTS_INHIBITOR_V1: return btrcWaylandObject(wire, "zwp_keyboard_shortcuts_inhibitor_v1", seat, modeEvent, 0);
    case SEAT_WL_POINTER: return btrcWaylandObject(wire, "wl_pointer", seat, pointerEvent, 0);
    case SEAT_WL_KEYBOARD: return btrcWaylandObject(wire, "wl_keyboard", seat, keyboardEvent, 1u);
    case SEAT_WL_SEAT: return btrcWaylandObject(wire, "wl_seat", seat, seatEvent, 0);
    default: return 0;
    }
}

static bool seatRelease(BtrcWaylandWire *wire, uint32_t object, unsigned opcode) {
    return btrcWaylandSend(wire, object, opcode, "");
}

static bool seatSendId(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, uint32_t id) {
    return btrcWaylandSend(wire, object, opcode, "u", id);
}

static bool seatBindObject(BtrcWaylandDisplay *d, uint32_t name, uint32_t version, uint32_t id) {
    return btrcWaylandSend(d->wire, d->registry, 0, "usuu", name, "wl_seat", version, id);
}

static bool seatLockPointer(BtrcWaylandDisplay *d, uint32_t id, uint32_t surface, uint32_t pointer) {
    return btrcWaylandSend(d->wire, d->pointerConstraints, 1, "uuuuu", id, surface, pointer, 0u, 1u);
}

static bool seatRelative(BtrcWaylandDisplay *d, uint32_t id, uint32_t pointer) {
    return btrcWaylandSend(d->wire, d->relativePointerManager, 1, "uu", id, pointer);
}

static bool seatInhibit(BtrcWaylandDisplay *d, uint32_t id, uint32_t surface, uint32_t seat) {
    return btrcWaylandSend(d->wire, d->shortcutsInhibitManager, 1, "uuu", id, surface, seat);
}

static bool seatRouteInput(BtrcWaylandDisplay *d, const BtrcShimEvent *event) {
    bool handled = false;
    return !d->routeInput || d->routeInput(d, event, &handled);
}
