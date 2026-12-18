/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef BTRC_WAYLAND_ALERT_H
#define BTRC_WAYLAND_ALERT_H
#include "../../Shim/Shim.h"

int btrcWaylandShowAlert(BtrcShimWindowRef parent, const char *title, const char *message);
int btrcWaylandShowConfirm(BtrcShimWindowRef parent, const char *title, const char *message, const char *packedButtons, int count);
char *btrcWaylandShowPrompt(BtrcShimWindowRef parent, const char *title, const char *message, const char *defaultValue, const char *placeholder, const char *confirmLabel, const char *cancelLabel);

#endif
