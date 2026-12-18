/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
/* Match ShimWindow's full-window painter and per-view GPU subsurfaces.
 * A transparent CPU overlay draws placed controls, and holes reveal the
 * driver's surfaces below it. Each surface is a Wayland subsurface on the
 * window's libwayland connection, because Vulkan's VK_KHR_wayland_surface
 * needs a libwayland wl_display and wl_surface, which the shim's own wire
 * does not provide. */
#include "../../Shim/ShimBuiltinNames.h"
#include "Platform.h"
#include "../../Shim/ShimSurface.h"
#include <math.h>
#include <stdlib.h>

static void installDetach(BtrcShimWindow *window);
static bool surfaceSource(BtrcWaylandGPUView *view, BtrcGpuSurfaceSource *source);

#include "WaylandSurfacePolicy.generated.h"

static void installDetach(BtrcShimWindow *window) {
    window->releaseChildSurfaces = detachChildSurfaces;
}

static bool surfaceSource(BtrcWaylandGPUView *view, BtrcGpuSurfaceSource *source) {
    void *display = btrcWaylandGPUViewDisplay(view);
    void *surface = btrcWaylandGPUViewSurface(view);
    if (!display || !surface) { return false; }
    *source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WAYLAND, .first = display, .second = surface};
    return true;
}
