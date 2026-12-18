/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "Client.h"
#include "ControlText.h"
#include "Select.h"
#include "../../Shim/Menu.h"
#include <ctype.h>
#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static BtrcShimMenu *applicationBar;
static BtrcShimMenu *getApplicationBar(void) { return applicationBar; }
static void setApplicationBar(BtrcShimMenu *menu) { applicationBar = menu; }
static bool attachMenuBar(BtrcWaylandWindow *window, int height);
static bool openMenu(BtrcWaylandWindow *window, bool nested, int x, int y, int aw, int ah,
                     int width, int height, uint32_t *pixels, size_t count, void *level);

#include "MenusPolicy.generated.h"

static bool attachMenuBar(BtrcWaylandWindow *window, int height) {
    return btrcWaylandWindowMenuBar(window, height, height ? paintBar : NULL);
}

static bool openMenu(BtrcWaylandWindow *window, bool nested, int x, int y, int aw, int ah,
                     int width, int height, uint32_t *pixels, size_t count, void *level) {
    static const BtrcWaylandMenuEvents events = {popupInput, dismissed};
    return (nested ? btrcWaylandWindowSubmenu : btrcWaylandWindowMenu)(
        window, x, y, aw, ah, width, height, pixels, count, &events, level);
}
