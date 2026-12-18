/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "Platform.h"
#include "Client.h"
#include "Label.h"
#include "TextField.h"
#include <linux/input-event-codes.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static bool hasModal(BtrcWaylandDisplay *display) { return display->modalFilter != NULL; }
static void setModal(BtrcWaylandDisplay *display, BtrcWaylandWindow *window, void *alert);

#include "AlertPolicy.generated.h"

static void setModal(BtrcWaylandDisplay *display, BtrcWaylandWindow *window, void *alert) {
    display->modal = alert;
    display->modalWindow = window;
    display->modalFilter = alert ? filter : NULL;
}
