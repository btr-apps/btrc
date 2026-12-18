/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef BTRC_WAYLAND_SLIDER_BRIDGE_H
#define BTRC_WAYLAND_SLIDER_BRIDGE_H

#include <stdbool.h>

typedef bool (*BtrcWaylandSliderMarkedFn)(double minimum, double maximum, double step);
typedef double (*BtrcWaylandSliderCenterFn)(double minimum, double maximum, double value, double frameX,
                                            double frameWidth);
typedef double (*BtrcWaylandSliderPositionFn)(double minimum, double maximum, double frameX, double frameWidth,
                                              double x);
typedef void (*BtrcWaylandSliderPaintFn)(double minimum, double maximum, double step, double value,
                                         unsigned char *rgba, int width, int height, double scale, double frameX,
                                         double frameY, double frameW, double frameH, double clipX, double clipY,
                                         double clipW, double clipH, bool dark, bool enabled, bool focused);

void btrcWaylandSliderPublish(BtrcWaylandSliderMarkedFn markedFn, BtrcWaylandSliderCenterFn centerFn,
                              BtrcWaylandSliderPositionFn positionFn, BtrcWaylandSliderPaintFn paintFn);

#endif
