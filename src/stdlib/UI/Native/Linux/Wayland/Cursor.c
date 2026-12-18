/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
/* Prefer the compositor's themed cursor. On a core-protocol compositor an
 * immutable shared-memory image supplies the default and text shapes.
 *
 * A pixel cursor of width by height pixels at `scale` pixels per point covers
 * width / scale by height / scale points. Three ways reach that, tried in
 * this order:
 *   1. A whole-number scale that divides both sides becomes the surface's
 *      buffer scale (wl_surface.set_buffer_scale, in wl_compositor since
 *      version 3) and the pixels are sent as they are.
 *   2. Otherwise, with wp_viewporter, the image is attached as it is and
 *      wp_viewport.set_destination names the points it covers, so the
 *      compositor samples the full image for each output.
 *   3. Otherwise the image is resampled by area averaging to the window's
 *      integer output scale and attached with that buffer scale. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "Cursor.h"
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

static void destroy(BtrcWaylandWire *wire, uint32_t id, unsigned opcode) {
    if (id) {
        btrcWaylandSend(wire, id, opcode, "");
        btrcWaylandRetire(wire, id);
    }
}

static bool surfaceEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)id;
    if (opcode > 3) { return false; }
    (void)btrcWaylandUint(event);
    return true;
}

static bool bufferEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)id;
    (void)event;
    return opcode == 0; /* release; the immutable pixels may be attached again */
}

/* A wl_buffer holding a copy of `width` by `height` premultiplied ARGB pixels. */
static uint32_t pixelBuffer(BtrcWaylandDisplay *d, const uint32_t *argb, int width, int height) {
    size_t bytes = (size_t)width * (size_t)height * 4u;
    int fd = memfd_create("btrc-wayland-pixel-cursor", MFD_CLOEXEC);
    if (fd < 0) { return 0; }
    uint32_t buffer = 0;
    if (write(fd, argb, bytes) == (ssize_t)bytes) {
        uint32_t pool = btrcWaylandObject(d->wire, "wl_shm_pool", NULL, NULL, 0);
        if (pool && btrcWaylandSend(d->wire, d->shm, 0, "uhi", pool, fd, (int)bytes)) {
            buffer = btrcWaylandObject(d->wire, "wl_buffer", NULL, bufferEvent, 0);
            if (buffer && !btrcWaylandSend(d->wire, pool, 0, "uiiiiu", buffer, 0, width, height, width * 4, 0u)) {
                btrcWaylandRetire(d->wire, buffer);
                buffer = 0;
            }
            destroy(d->wire, pool, 1);
        }
    }
    close(fd);
    return buffer;
}

static uint32_t cursorNewSurface(BtrcWaylandDisplay *d) {
    uint32_t id = btrcWaylandObject(d->wire, "wl_surface", NULL, surfaceEvent, 0);
    if (id && !btrcWaylandSend(d->wire, d->compositor, 0, "u", id)) {
        btrcWaylandRetire(d->wire, id);
        return 0;
    }
    return id;
}

static uint32_t cursorNewDevice(BtrcWaylandDisplay *d, const char *name, uint32_t manager, uint32_t target) {
    uint32_t id = btrcWaylandObject(d->wire, name, NULL, NULL, 0);
    if (id && !btrcWaylandSend(d->wire, manager, 1, "uu", id, target)) {
        btrcWaylandRetire(d->wire, id);
        return 0;
    }
    return id;
}

static bool cursorScale(BtrcWaylandDisplay *d, uint32_t surface, int scale) {
    return btrcWaylandSend(d->wire, surface, 8, "i", scale);
}

static bool cursorSize(BtrcWaylandDisplay *d, uint32_t viewport, int width, int height) {
    return btrcWaylandSend(d->wire, viewport, 2, "ii", width, height);
}

static bool cursorSetShape(BtrcWaylandDisplay *d, uint32_t device, uint32_t serial, uint32_t shape) {
    return btrcWaylandSend(d->wire, device, 1, "uu", serial, shape);
}

static bool cursorSetSurface(BtrcWaylandDisplay *d, uint32_t pointer, uint32_t serial, uint32_t surface, int x, int y) {
    return btrcWaylandSend(d->wire, pointer, 0, "uuii", serial, surface, x, y);
}

static bool cursorAttach(BtrcWaylandDisplay *d, uint32_t surface, uint32_t buffer, int width, int height) {
    return btrcWaylandSend(d->wire, surface, 1, "uii", buffer, 0, 0) &&
        btrcWaylandSend(d->wire, surface, 2, "iiii", 0, 0, width, height) &&
        btrcWaylandSend(d->wire, surface, 6, "");
}

#include "CursorPolicy.generated.h"
