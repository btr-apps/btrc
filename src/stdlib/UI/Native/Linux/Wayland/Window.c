/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "Client.h"
#include "Clipboard.h"
#include "Cursor.h"
#include "WirePrivate.h"

#include <errno.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

static unsigned long long monotonicTicksNS(void);
static int windowMapPixels(size_t capacity, void **memory) {
    int fd = memfd_create("btrc-wayland-buffer", MFD_CLOEXEC);
    if (fd < 0) { return -1; }
    if (ftruncate(fd, (off_t)capacity) == 0) {
        *memory = mmap(NULL, capacity, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        if (*memory != MAP_FAILED) { return fd; }
    }
    close(fd);
    return -1;
}

static bool windowSendBuffer(BtrcWaylandWire *wire, uint32_t pool, uint32_t id, int width, int height) {
    return btrcWaylandSend(wire, pool, 0, "uiiiiu", id, 0, width, height, width * 4, 0u);
}

static bool windowSendPool(BtrcWaylandWire *wire, uint32_t shm, uint32_t pool, int fd, int bytes) {
    return btrcWaylandSend(wire, shm, 0, "uhi", pool, fd, bytes);
}

static uint32_t windowObject(BtrcWaylandWire *wire, void *owner, int kind);
static uint32_t windowBind(BtrcWaylandDisplay *display, uint32_t name, const char *protocol);
static uint32_t windowBindGlobal(BtrcWaylandDisplay *d, uint32_t name, const char *protocol,
                                 uint32_t version, void *owner, int kind);

static bool paintWindowBar(BtrcWaylandWindow *window, void *pixels, int width, int height) {
    return window->paintBar(window, pixels, width, height, window->scale);
}

static void windowAccessibilityChanged(BtrcWaylandDisplay *display) {
    if (display->accessibilityChanged) { display->accessibilityChanged(); }
}

static void windowLiveResize(BtrcWaylandWindow *window) {
    if (window->display->liveResize) { window->display->liveResize(window->id, window->width, window->height); }
}

static bool dismissWindowMenu(const BtrcWaylandMenuEvents *events, void *target) {
    return events->dismissed(target);
}

static bool deliverWindowMenu(const BtrcWaylandMenuEvents *events, void *target, const BtrcShimEvent *event) {
    return events->input(target, event);
}

/* The transport uses varargs. Keep the argument types next to each signature. */
static bool windowSend(BtrcWaylandWire *wire, uint32_t object, unsigned opcode) {
    return btrcWaylandSend(wire, object, opcode, "");
}

static bool windowSendId(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, uint32_t id) {
    return btrcWaylandSend(wire, object, opcode, "u", id);
}

static bool windowSendPair(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, uint32_t first, uint32_t second) {
    return btrcWaylandSend(wire, object, opcode, "uu", first, second);
}

static bool windowSendTriple(BtrcWaylandWire *wire, uint32_t object, unsigned opcode,
                             uint32_t first, uint32_t second, uint32_t third) {
    return btrcWaylandSend(wire, object, opcode, "uuu", first, second, third);
}

static bool windowSendPoint(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, int x, int y) {
    return btrcWaylandSend(wire, object, opcode, "ii", x, y);
}

static bool windowSendRect(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, int x, int y, int width, int height) {
    return btrcWaylandSend(wire, object, opcode, "iiii", x, y, width, height);
}

static bool windowSendText(BtrcWaylandWire *wire, uint32_t object, unsigned opcode, const char *text) {
    return btrcWaylandSend(wire, object, opcode, "s", text);
}

static bool windowActivateSurface(BtrcWaylandWire *wire, uint32_t activation, const char *token, uint32_t surface) {
    return btrcWaylandSend(wire, activation, 2, "su", token, surface);
}

static bool windowAttach(BtrcWaylandWire *wire, uint32_t surface, uint32_t buffer) {
    return btrcWaylandSend(wire, surface, 1, "uii", buffer, 0, 0);
}

static bool windowSetScale(BtrcWaylandWire *wire, uint32_t surface, int scale) {
    return btrcWaylandSend(wire, surface, 8, "i", scale);
}

static bool acceptsEvent(BtrcWaylandDisplay *d, const BtrcShimEvent *event) {
    pthread_mutex_lock(&d->queueLock);
    bool (*filter)(const BtrcShimEvent *) = d->queueFilter;
    pthread_mutex_unlock(&d->queueLock);
    return !filter || filter(event);
}

void btrcWaylandDisplayFilter(BtrcWaylandDisplay *d, bool (*accept)(const BtrcShimEvent *)) {
    if (!d) { return; }
    pthread_mutex_lock(&d->queueLock);
    d->queueFilter = accept;
    pthread_mutex_unlock(&d->queueLock);
}

static BtrcWaylandDisplay *windowAllocateDisplay(void) {
    BtrcWaylandDisplay *d = calloc(1, sizeof(*d));
    if (!d) { return NULL; }
    if (pthread_mutex_init(&d->queueLock, NULL) != 0) { free(d); return NULL; }
    return d;
}

static void windowQueueLock(BtrcWaylandDisplay *d) { pthread_mutex_lock(&d->queueLock); }
static void windowQueueUnlock(BtrcWaylandDisplay *d) { pthread_mutex_unlock(&d->queueLock); }
static void windowDestroyLock(BtrcWaylandDisplay *d) { pthread_mutex_destroy(&d->queueLock); }
static void windowProtocolError(void) { errno = EPROTO; }

static bool windowFilterModal(BtrcWaylandDisplay *d, const BtrcShimEvent *event, bool *consumed) {
    return !d->modalFilter || d->modalFilter(d->modal, event, consumed);
}

static bool windowDispatchInput(BtrcWaylandDisplay *d, const BtrcShimEvent *event, bool *handled) {
    return !d->routeInput || d->routeInput(d, event, handled);
}

static int windowServiceAccessibility(BtrcWaylandDisplay *d, int *timeout) {
    int dispatched = 0;
    if (d->accessibilityService) { d->wire->accessibility = d->accessibilityService(&dispatched, timeout); }
    return dispatched;
}

static void windowReleaseCursor(BtrcWaylandWindow *w) {
    btrcWaylandCursorDestroyBuffer(w->display, w->customCursorImage.buffer);
    free(w->customCursorSource.rgba);
}

#include "WindowPolicy.generated.h"

_Static_assert((int)WINDOW_DAMAGE_CAPACITY == (int)BTRC_WAYLAND_DAMAGE_RECTS, "Window damage capacity");
_Static_assert(sizeof(int) == 4, "The Wayland wire uses 32-bit coordinates");
_Static_assert((PAINT_HISTORY & (PAINT_HISTORY - 1)) == 0, "The paint ring needs a power of two");
_Static_assert(PAINT_HISTORY == sizeof(((BtrcWaylandWindow *)0)->paintAreas) / sizeof(BtrcWaylandDamage),
               "Window paint history");
_Static_assert(WINDOW_MODE_COUNT == sizeof(((BtrcWaylandWindow *)0)->modes) / sizeof(bool), "Window modes");

/* Pair protocol names with the event handlers that implement them. */
static uint32_t windowObject(BtrcWaylandWire *wire, void *owner, int kind) {
    static const struct {
        const char *name;
        BtrcWaylandDispatch dispatch;
    } bindings[] = {
        [WINDOW_FULLSCREEN_SEEN] = {"wl_callback", fullscreenSeen},
        [WINDOW_WL_REGION] = {"wl_region", NULL},
        [WINDOW_EXT_BACKGROUND_EFFECT_SURFACE_V1] = {"ext_background_effect_surface_v1", NULL},
        [WINDOW_ORG_KDE_KWIN_BLUR] = {"org_kde_kwin_blur", NULL},
        [WINDOW_DISPLAY_FRAME_EVENT] = {"wl_callback", displayFrameEvent},
        [WINDOW_FRAME_EVENT] = {"wl_callback", frameEvent},
        [WINDOW_SURFACE_EVENT] = {"wl_surface", surfaceEvent},
        [WINDOW_XDG_EVENT] = {"xdg_surface", xdgEvent},
        [WINDOW_TOPLEVEL_EVENT] = {"xdg_toplevel", toplevelEvent},
        [WINDOW_FRACTIONAL_SCALE_EVENT] = {"wp_fractional_scale_v1", fractionalScaleEvent},
        [WINDOW_WP_VIEWPORT] = {"wp_viewport", NULL},
        [WINDOW_XDG_DIALOG_V1] = {"xdg_dialog_v1", NULL},
        [WINDOW_ACTIVATION_TOKEN_EVENT] = {"xdg_activation_token_v1", activationTokenEvent},
        [WINDOW_EXPORT_1] = {"zxdg_exported_v1", exportEvent},
        [WINDOW_EXPORT_2] = {"zxdg_exported_v2", exportEvent},
        [WINDOW_XDG_POSITIONER] = {"xdg_positioner", NULL},
        [WINDOW_CHILD_SURFACE_EVENT] = {"wl_surface", childSurfaceEvent},
        [WINDOW_POPUP_CONFIGURE] = {"xdg_surface", popupConfigure},
        [WINDOW_POPUP_ROLE_EVENT] = {"xdg_popup", popupRoleEvent},
        [WINDOW_WL_SUBSURFACE] = {"wl_subsurface", NULL},
        [WINDOW_REGISTRY] = {"wl_registry", registryEvent},
        [WINDOW_BUFFER] = {"wl_buffer", bufferEvent},
        [WINDOW_BUFFER_POOL] = {"wl_shm_pool", NULL},
        [WINDOW_COLOR_OUTPUT] = {"wp_color_management_output_v1", colorOutputEvent},
        [WINDOW_IMAGE_DESCRIPTION] = {"wp_image_description_v1", imageDescEvent},
        [WINDOW_IMAGE_INFO] = {"wp_image_description_info_v1", imageDescInfoEvent},
    };
    /* The icc_file event carries one file descriptor. */
    uint32_t fdEvents = kind == WINDOW_IMAGE_INFO ? 1u << 1 : 0;
    return btrcWaylandObject(wire, bindings[kind].name, owner, bindings[kind].dispatch, fdEvents);
}

static uint32_t windowBindGlobal(BtrcWaylandDisplay *d, uint32_t name, const char *protocol,
                                 uint32_t version, void *owner, int kind) {
    static const BtrcWaylandDispatch dispatch[] = {
        [GLOBAL_PLAIN] = NULL,
        [GLOBAL_OUTPUT] = outputEvent,
        [GLOBAL_SHM] = shmEvent,
        [GLOBAL_SHELL] = shellEvent,
        [GLOBAL_COLOR] = colorManagerEvent,
        [GLOBAL_EFFECT] = effectManagerEvent,
    };
    uint32_t id = btrcWaylandObject(d->wire, protocol, owner, dispatch[kind], 0);
    return id && btrcWaylandSend(d->wire, d->registry, 0, "usuu", name, protocol, version, id) ? id : 0;
}

static uint32_t windowBind(BtrcWaylandDisplay *display, uint32_t name, const char *protocol) {
    return windowBindGlobal(display, name, protocol, 1, display, GLOBAL_PLAIN);
}

static unsigned long long monotonicTicksNS(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (unsigned long long)now.tv_sec * 1000000000ULL + (unsigned long long)now.tv_nsec;
}

bool btrcWaylandWindowMenuBar(BtrcWaylandWindow *w, int height, BtrcWaylandBarPainter paint) {
    if (!windowMenuBarSize(w, height, paint != NULL)) { return false; }
    w->paintBar = paint;
    return windowUpdateMenuBar(w, height);
}

void *btrcWaylandGPUViewDisplay(BtrcWaylandGPUView *view) {
    return btrcWaylandGPUDisplay(view->window->display->wire->gpu);
}

void *btrcWaylandGPUViewSurface(BtrcWaylandGPUView *view) {
    return btrcWaylandGPUProxy(view->window->display->wire->gpu, view->surface);
}
