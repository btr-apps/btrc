/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef BTRC_WAYLAND_BUTTON_HOST_H
#define BTRC_WAYLAND_BUTTON_HOST_H
#include "Platform.h"

typedef struct BtrcWaylandButton BtrcWaylandButton;

typedef struct {
    unsigned char *rgba;
    int width, height;
    double scale;
    BtrcWaylandRect frame, clip;
    bool dark, enabled, focused, pressed, hovered;
} BtrcWaylandControlCanvas;

typedef struct {
    void (*destroy)(BtrcWaylandButton *button);
    int (*measure)(BtrcWaylandButton *button, bool horizontal, int forWidth);
    void (*paint)(BtrcWaylandButton *button, const BtrcWaylandControlCanvas *canvas);
    void (*setFont)(BtrcWaylandButton *button, double size, bool bold);
    /* Optional activation hook returning data1 for BTRC_SHIM_EVENT_CONTROL_ACTIVATED (used by switches). */
    int (*onActivate)(BtrcWaylandButton *button);
    /* Optional pointer-position activation hook (returns < 0 to suppress activation). */
    int (*onActivateAt)(BtrcWaylandButton *button, double localX, double frameWidth);
    /* Optional horizontal arrow step hook (returns < 0 when unchanged). */
    int (*onStepKey)(BtrcWaylandButton *button, int delta);
} BtrcWaylandButtonMethods;

/* Takes ownership of the state, including on allocation failure. Methods live
 * for the duration of the process. Rectangles are logical points. */
BtrcShimControl *btrcWaylandAdoptButton(unsigned id, BtrcWaylandButton *state, const BtrcWaylandButtonMethods *methods);
BtrcWaylandButton *btrcWaylandButtonState(BtrcShimControl *control);
void btrcWaylandControlChanged(BtrcShimControl *control);
void btrcWaylandControlDamaged(BtrcShimControl *control);

/* Blend straight-alpha RGBA into the clipped scene at backing-pixel x,y. */
void btrcWaylandPaintPixel(const BtrcWaylandControlCanvas *canvas, int x, int y, const unsigned char color[4]);
#endif
