/* Calls the linked-in toolkit directly: this test links its sources without the dispatcher. */
#include "../../../../src/stdlib/UI/Native/Shim/ShimBuiltinNames.h"
#include "Placement.h"
#include "UI/Native/Linux/Wayland/Window.h"
#include "UI/Native/Shim/ShimControls.h"
#include "VulkanPresent.h"

static int placed;
static int passes;
static int frames;

/* Link-only observation: every call is delegated unchanged. */
void __real_btrcShimWindowBeginPlacement(BtrcShimWindow *window);
void __wrap_btrcShimWindowBeginPlacement(BtrcShimWindow *window) {
    placed = 0;
    passes++;
    __real_btrcShimWindowBeginPlacement(window);
}

void __real_btrcShimWindowPlace(BtrcShimWindow *window, BtrcShimControl *control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void __wrap_btrcShimWindowPlace(BtrcShimWindow *window, BtrcShimControl *control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
    placed++;
    __real_btrcShimWindowPlace(window, control, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

static void observedPresent(VkSurfaceKHR surface) { (void)surface; frames++; }

bool __real_btrcWaylandWindowPaintDamage(BtrcWaylandWindow *window, const uint32_t *pixels, int width, int height, size_t stride, const BtrcWaylandDamage *damage);
bool __wrap_btrcWaylandWindowPaintDamage(BtrcWaylandWindow *window, const uint32_t *pixels, int width, int height, size_t stride, const BtrcWaylandDamage *damage) {
    bool ok = __real_btrcWaylandWindowPaintDamage(window, pixels, width, height, stride, damage);
    if (ok && btrcWaylandWindowMapped(window)) { frames++; }
    return ok;
}

void __real_btrcWaylandWindowDidMap(BtrcWaylandWindow *window);
void __wrap_btrcWaylandWindowDidMap(BtrcWaylandWindow *window) {
    __real_btrcWaylandWindowDidMap(window);
    frames++;
}

int placementPlaced(void) { return placed; }
int placementPasses(void) { return passes; }
int placementFrames(void) { return frames; }
