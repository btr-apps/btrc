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

struct BtrcShimChildSurface {
    BtrcShimWindow *window;
    BtrcWaylandGPUView *view;
    BtrcShimChildSurface *next;
    int x;
    int y;
    int width;
    int height;
    bool visible;
    bool placed;
};

static void detachChildSurfaces(BtrcShimWindow *window) {
    BtrcShimChildSurface *cur = (BtrcShimChildSurface *)window->childSurfaces;
    while (cur) {
        BtrcShimChildSurface *next = cur->next;
        cur->next = NULL;
        cur->window = NULL;
        if (cur->view) {
            btrcWaylandGPUViewDestroy(cur->view);
            cur->view = NULL;
        }
        cur = next;
    }
    window->childSurfaces = NULL;
}

bool btrcShimWindowSurfaceSource(BtrcShimWindow *window, BtrcGpuSurfaceSource *source) {
    if (!window || !source) { return false; }
    BtrcWaylandGPUView *child = window->gpu;
    if (!child) {
        child = btrcWaylandWindowAttachGPU(window->native, 0, 0);
        if (!child) { return false; }
        if (!btrcWaylandGPUViewPlaceBelowParent(child)) { btrcWaylandGPUViewDestroy(child); return false; }
        window->gpu = child;
        btrcWaylandSceneDamageAll(window);
        if (!btrcWaylandScenePresent(window)) {
            window->gpu = NULL;
            btrcWaylandGPUViewDestroy(child);
            return false;
        }
    }
    void *display = btrcWaylandGPUViewDisplay(child);
    void *surface = btrcWaylandGPUViewSurface(child);
    if (!display || !surface) { return false; }
    *source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WAYLAND, .first = display, .second = surface};
    return true;
}

BtrcShimChildSurface *btrcShimChildSurfaceCreate(BtrcShimWindow *window) {
    if (!window || !window->native) { return NULL; }
    BtrcWaylandGPUView *view = btrcWaylandWindowAttachGPU(window->native, 0, 0);
    if (!view) { return NULL; }
    /* Placed directly below the parent overlay surface: above the window's
     * background GPU surface and below the parent's control layer. */
    if (!btrcWaylandGPUViewPlaceBelowParent(view)) {
        btrcWaylandGPUViewDestroy(view);
        return NULL;
    }
    BtrcShimChildSurface *child = calloc(1u, sizeof(*child));
    if (!child) {
        btrcWaylandGPUViewDestroy(view);
        return NULL;
    }
    child->window = window;
    child->view = view;
    child->next = (BtrcShimChildSurface *)window->childSurfaces;
    window->childSurfaces = child;
    window->releaseChildSurfaces = detachChildSurfaces;
    return child;
}

bool btrcShimChildSurfaceSource(BtrcShimChildSurface *surface, BtrcGpuSurfaceSource *source) {
    if (!surface || !source || !surface->view) { return false; }
    void *display = btrcWaylandGPUViewDisplay(surface->view);
    void *wlSurface = btrcWaylandGPUViewSurface(surface->view);
    if (!display || !wlSurface) { return false; }
    *source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WAYLAND, .first = display, .second = wlSurface};
    return true;
}

void btrcShimChildSurfacePlace(BtrcShimChildSurface *surface, double x, double y, double width, double height, bool visible) {
    if (!surface || !surface->view || !surface->window) { return; }
    int ix = (int)llround(x);
    int iy = (int)llround(y);
    int iw = width > 0.0 ? (int)llround(width) : 0;
    int ih = height > 0.0 ? (int)llround(height) : 0;
    bool shown = visible && iw > 0 && ih > 0;
    if (surface->placed && surface->visible == shown && (!shown || (surface->x == ix && surface->y == iy && surface->width == iw && surface->height == ih))) {
        return;
    }
    surface->x = ix;
    surface->y = iy;
    surface->width = iw;
    surface->height = ih;
    surface->visible = shown;
    surface->placed = true;
    /* Keep the subsurface at its logical origin when visible, or parked far
     * off-canvas when hidden so it never peeks through adjacent holes. */
    if (shown) {
        (void)btrcWaylandGPUViewPlaceBelowParent(surface->view);
        (void)btrcWaylandGPUViewMove(surface->view, ix, iy);
    } else {
        (void)btrcWaylandGPUViewMove(surface->view, -16384, -16384);
    }
}

void btrcShimChildSurfaceDestroy(BtrcShimChildSurface *surface) {
    if (!surface) { return; }
    if (surface->window) {
        BtrcShimChildSurface **where = (BtrcShimChildSurface **)&surface->window->childSurfaces;
        while (*where && *where != surface) { where = &(*where)->next; }
        if (*where) { *where = surface->next; }
        surface->window = NULL;
    }
    if (surface->view) {
        btrcWaylandGPUViewDestroy(surface->view);
        surface->view = NULL;
    }
    free(surface);
}
