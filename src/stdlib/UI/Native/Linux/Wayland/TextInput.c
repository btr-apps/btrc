/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#define _POSIX_C_SOURCE 200809L
#include "../../Shim/ShimBuiltinNames.h"
#include "TextInput.h"
#include <stdlib.h>
#include <string.h>

static bool textRequest(BtrcWaylandWire *wire, uint32_t object, unsigned opcode);
static bool textSurrounding(BtrcWaylandWire *wire, uint32_t object, const BtrcEditContext *context);
static bool textRectangle(BtrcWaylandWire *wire, uint32_t object, const int *rect);
static bool textContext(BtrcWaylandWindow *window, BtrcEditContext *context);
static bool textDelete(BtrcWaylandWindow *window, unsigned before, unsigned after);
static uint32_t textObject(BtrcWaylandTextInput *input, BtrcWaylandDisplay *display, uint32_t seat);

#include "TextInputPolicy.generated.h"

static bool textRequest(BtrcWaylandWire *wire, uint32_t object, unsigned opcode) {
    return btrcWaylandSend(wire, object, opcode, "");
}

static bool textSurrounding(BtrcWaylandWire *wire, uint32_t object, const BtrcEditContext *context) {
    return btrcWaylandSend(wire, object, 3, "sii", context->text, context->cursor, context->anchor);
}

static bool textRectangle(BtrcWaylandWire *wire, uint32_t object, const int *rect) {
    return btrcWaylandSend(wire, object, 6, "iiii", rect[0], rect[1], rect[2], rect[3]);
}

static bool textContext(BtrcWaylandWindow *window, BtrcEditContext *context) {
    return window->display->editContext && window->display->editContext(window, context);
}

static bool textDelete(BtrcWaylandWindow *window, unsigned before, unsigned after) {
    return !window->display->deleteAround || window->display->deleteAround(window, before, after);
}

static uint32_t textObject(BtrcWaylandTextInput *input, BtrcWaylandDisplay *display, uint32_t seat) {
    uint32_t id = btrcWaylandObject(display->wire, "zwp_text_input_v3", input, textEvent, 0);
    if (id && !btrcWaylandSend(display->wire, display->textManager, 1, "uu", id, seat)) {
        btrcWaylandRetire(display->wire, id);
        return 0;
    }
    return id;
}
