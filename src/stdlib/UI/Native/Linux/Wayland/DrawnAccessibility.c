/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
/* Drawn views on Wayland: their elements are published over AT-SPI2 by the
 * accessibility service (Accessibility.btrc), which enumerates them with
 * btrcWaylandDrawnChild, and their input-method events are the ones the
 * text-input-v3 client queues (TextInputPolicy.btrc). */
#define _POSIX_C_SOURCE 200809L
#include "../../Shim/ShimBuiltinNames.h"
#include "Accessibility.h"
#include "Client.h"
#include "Platform.h"
#include "../../Shim/ShimAccessibility.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *announcementQueue(void);

static void accessibleValue(char *target, size_t size, double value) {
    snprintf(target, size, "%g", value);
}

#include "DrawnAccessibilityPolicy.generated.h"

static void *announcementQueue(void) {
    static AnnouncementQueue queue;
    return &queue;
}
