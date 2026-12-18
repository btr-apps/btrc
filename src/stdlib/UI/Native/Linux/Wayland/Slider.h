/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef BTRC_WAYLAND_SLIDER_H
#define BTRC_WAYLAND_SLIDER_H
#include "ButtonHost.h"

typedef struct {
    double minimum, maximum, step, value;
    bool hasAccent;
    unsigned char accent[4];
    bool hasTrack;
    unsigned char track[4];
} BtrcWaylandSlider;
bool btrcWaylandSliderMarked(const BtrcWaylandSlider *slider);
double btrcWaylandSliderCenter(const BtrcWaylandSlider *slider, BtrcWaylandRect frame);
double btrcWaylandSliderPosition(const BtrcWaylandSlider *slider, BtrcWaylandRect frame, double x);
void btrcWaylandSliderPaint(const BtrcWaylandSlider *slider, const BtrcWaylandControlCanvas *canvas);
#endif
