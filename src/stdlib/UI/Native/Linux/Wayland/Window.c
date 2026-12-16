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

struct BtrcWaylandEventQueue {
    BtrcWindowRing ring;
    BtrcShimEvent events[];
};

static BtrcWaylandEventQueue *newEventQueue(void) {
    size_t count = (size_t)windowEventLimit(false);
    BtrcWaylandEventQueue *queue = malloc(sizeof(*queue) + count * sizeof(*queue->events));
    if (queue) { queue->ring = (BtrcWindowRing){0}; }
    return queue;
}

static bool acceptsEvent(BtrcWaylandDisplay *d, const BtrcShimEvent *event) {
    pthread_mutex_lock(&d->queueLock);
    bool (*filter)(const BtrcShimEvent *) = d->queueFilter;
    pthread_mutex_unlock(&d->queueLock);
    return !filter || filter(event);
}

static bool appendEvent(BtrcWaylandDisplay *d, BtrcShimEvent event, const char *text, bool direct) {
    char *copy = text ? strdup(text) : NULL;
    if (text && !copy) { return false; }
    pthread_mutex_lock(&d->queueLock);
    if (!d->queue) { d->queue = newEventQueue(); }
    BtrcWaylandEventQueue *q = d->queue;
    if (q && !direct && q->ring.count) {
        BtrcShimEvent *last = &q->events[windowEventIndex(&q->ring, q->ring.count - 1)];
        if (windowCoalesce(last, &event)) {
            pthread_mutex_unlock(&d->queueLock);
            free(copy);
            return true;
        }
    }
    int index = q ? windowEventReserve(&q->ring, direct) : -1;
    if (index >= 0) {
        if (!event.timestampNs) { event.timestampNs = monotonicTicksNS(); }
        event.text = copy;
        q->events[index] = event;
    }
    pthread_mutex_unlock(&d->queueLock);
    if (index < 0) { free(copy); return false; }
    return true;
}

bool btrcWaylandQueueEvent(BtrcWaylandDisplay *d, BtrcShimEvent event) {
    if (!acceptsEvent(d, &event)) { return true; }
    if (event.type == BTRC_SHIM_EVENT_CONTROL_TEXT_CHANGED && d->accessibilityChanged) { d->accessibilityChanged(); }
    if (event.type != BTRC_SHIM_EVENT_USER && event.type != BTRC_SHIM_EVENT_WINDOW_EXPOSED) { ++d->arrivals; }
    if (d->modalFilter) {
        bool consumed = false;
        if (!d->modalFilter(d->modal, &event, &consumed)) { d->failed = true; return false; }
        if (consumed) { return true; }
    }
    if (d->routeInput && windowRouteInput(&event)) {
        bool handled = false;
        if (!d->routeInput(d, &event, &handled)) { d->failed = true; return false; }
        if (handled) { return true; }
    }
    if (!appendEvent(d, event, event.text, false)) { d->failed = true; return false; }
    return true;
}

bool btrcWaylandDisplayPushDirect(BtrcWaylandDisplay *d, const BtrcShimEvent *event, const char *text) {
    if (!d || !event || !acceptsEvent(d, event) || !appendEvent(d, *event, text, true)) { return false; }
    btrcWaylandDisplayWake(d);
    return true;
}

int btrcWaylandDisplayQueued(BtrcWaylandDisplay *d, unsigned int firstType, unsigned int lastType) {
    if (!d) { return 0; }
    pthread_mutex_lock(&d->queueLock);
    const BtrcWaylandEventQueue *q = d->queue;
    int count = q ? windowCountEvents(&q->ring, q->events, firstType, lastType) : 0;
    pthread_mutex_unlock(&d->queueLock);
    return count;
}

void btrcWaylandDisplayFlush(BtrcWaylandDisplay *d) {
    if (!d) { return; }
    pthread_mutex_lock(&d->queueLock);
    BtrcWaylandEventQueue *q = d->queue;
    d->queue = NULL;
    pthread_mutex_unlock(&d->queueLock);
    if (!q) { return; }
    int index;
    while ((index = windowEventTake(&q->ring)) >= 0) { free((char *)q->events[index].text); }
    free(q);
}

void btrcWaylandDisplayFilter(BtrcWaylandDisplay *d, bool (*accept)(const BtrcShimEvent *)) {
    if (!d) { return; }
    pthread_mutex_lock(&d->queueLock);
    d->queueFilter = accept;
    pthread_mutex_unlock(&d->queueLock);
}

bool btrcWaylandDisplayPop(BtrcWaylandDisplay *d, BtrcShimEvent *event) {
    if (!event) { return false; }
    pthread_mutex_lock(&d->queueLock);
    BtrcWaylandEventQueue *q = d->queue;
    int index = q ? windowEventTake(&q->ring) : -1;
    if (index >= 0) { *event = q->events[index]; }
    pthread_mutex_unlock(&d->queueLock);
    if (index < 0) { return false; }
    free(d->lastText);
    d->lastText = (char *)event->text;
    if (windowDeliveredValue(event)) { d->accessibilityValuePending = false; }
    return true;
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

BtrcWaylandDisplay *btrcWaylandDisplayOpen(void) {
    BtrcWaylandDisplay *d = calloc(1, sizeof(*d));
    if (!d) { return NULL; }
    if (pthread_mutex_init(&d->queueLock, NULL) != 0) { free(d); return NULL; }
    d->wire = btrcWaylandConnect();
    if (!d->wire) { pthread_mutex_destroy(&d->queueLock); free(d); return NULL; }
    d->queue = newEventQueue();
    if (!d->queue) { btrcWaylandDisconnect(d->wire); pthread_mutex_destroy(&d->queueLock); free(d); return NULL; }
    d->registry = btrcWaylandObject(d->wire, "wl_registry", d, registryEvent, 0);
    if (!d->registry || !btrcWaylandSend(d->wire, 1, 1, "u", d->registry) || !btrcWaylandRoundtrip(d->wire, 5000) ||
        !d->compositor || !d->shm || !d->shell || !btrcWaylandRoundtrip(d->wire, 5000) ||
        (d->colorManager && !btrcWaylandRoundtrip(d->wire, 5000))) {
        btrcWaylandDisplayClose(d);
        errno = EPROTO;
        return NULL;
    }
    return d;
}

int btrcWaylandDisplayPoll(BtrcWaylandDisplay *d, int timeout) {
    if (d->failed) { return -1; }
    /* Modal, clipboard and normal event loops all poll this display. An
     * assistive action can complete the caller's wait without a queued event. */
    int dispatched = 0;
    if (d->accessibilityService) { d->wire->accessibility = d->accessibilityService(&dispatched, &timeout); }
    int result = btrcWaylandPoll(d->wire, btrcWaylandRepeatTimeout(d, dispatched ? 0 : timeout));
    if (result < 0) { return -1; }
    if (result == 2 && !btrcWaylandQueueEvent(d, (BtrcShimEvent){.type = BTRC_SHIM_EVENT_USER})) { return -1; }
    btrcWaylandClipboardTransfers(d);
    int repeated = btrcWaylandSendRepeats(d);
    if (repeated < 0) { return repeated; }
    if (result) { return result; }
    return repeated ? repeated : dispatched;
}

bool btrcWaylandDisplayWake(BtrcWaylandDisplay *d) { return btrcWaylandWake(d->wire); }

const char *btrcWaylandDisplayError(BtrcWaylandDisplay *d) {
    return d->failed ? "Wayland window or event allocation failed" : btrcWaylandError(d->wire);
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

void btrcWaylandWindowDestroy(BtrcWaylandWindow *w) {
    if (!w) { return; }
    BtrcWaylandDisplay *d = w->display;
    windowDetach(w);
    btrcWaylandSeatForget(d, w);
    w->displayFrameActive = false;
    windowCancelFrames(w);
    btrcWaylandCursorDestroyBuffer(d, w->customCursorImage.buffer);
    free(w->customCursorSource.rgba);
    windowReleaseSurface(w);
}

void btrcWaylandDisplayClose(BtrcWaylandDisplay *d) {
    if (!d) { return; }
    while (d->windows) { btrcWaylandWindowDestroy(d->windows); }
    while (d->outputs) { removeOutput(d, d->outputs->name); }
    destroyRequest(d->wire, d->colorManager, 0);
    destroyRequest(d->wire, d->effectManager, 0);
    btrcWaylandRetire(d->wire, d->blurManager);
    destroyRequest(d->wire, d->fractionalScaleManager, 0);
    destroyRequest(d->wire, d->viewporter, 0);
    btrcWaylandSeatsClose(d);
    destroyRequest(d->wire, d->pointerConstraints, 0);
    destroyRequest(d->wire, d->relativePointerManager, 0);
    destroyRequest(d->wire, d->shortcutsInhibitManager, 0);
    btrcWaylandClipboardStop(d);
    btrcWaylandDisplayFlush(d);
    free(d->lastText);
    btrcWaylandDisconnect(d->wire);
    pthread_mutex_destroy(&d->queueLock);
    free(d);
}
