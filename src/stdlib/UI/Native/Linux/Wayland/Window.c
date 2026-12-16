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
static void freeBuffer(BtrcWaylandBuffer *buffer);
static BtrcWaylandBuffer *newBuffer(BtrcWaylandWindow *window, int width, int height);
static bool sizeBuffer(BtrcWaylandBuffer *buffer, int width, int height);
static uint32_t windowObject(BtrcWaylandWire *wire, void *owner, int kind);
static uint32_t windowBind(BtrcWaylandDisplay *display, uint32_t name, const char *protocol);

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
    };
    return btrcWaylandObject(wire, bindings[kind].name, owner, bindings[kind].dispatch, 0);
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

static void freeBuffer(BtrcWaylandBuffer *b) {
    destroyRequest(b->window->display->wire, b->object, 0);
    destroyRequest(b->window->display->wire, b->pool, 1);
    munmap(b->memory, b->capacity);
    free(b);
}

static bool shellEvent(void *owner, uint32_t object, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    return opcode == 0 && btrcWaylandSend(event->wire, object, 3, "u", btrcWaylandUint(event));
}

static bool shmEvent(void *owner, uint32_t object, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)object;
    if (opcode != 0) { return false; }
    (void)btrcWaylandUint(event); /* ARGB8888 and XRGB8888 are mandatory. */
    return true;
}

static bool queryOutputImageDescription(BtrcWaylandOutput *out);

static bool colorManagerEvent(void *owner, uint32_t object, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)object;
    switch (opcode) {
    case 0: /* supported_intent */
    case 1: /* supported_feature */
    case 2: /* supported_tf_named */
    case 3: /* supported_primaries_named */
        (void)btrcWaylandUint(event);
        return true;
    case 4: /* done */
        return true;
    default:
        return false;
    }
}

static bool imageDescInfoEvent(void *owner, uint32_t object, unsigned opcode, BtrcWaylandEvent *event) {
    BtrcWaylandOutput *out = owner;
    switch (opcode) {
    case 0: { /* done (destructor) */
        if (out->imageDescInfo == object) { out->imageDescInfo = 0; }
        btrcWaylandRetire(event->wire, object);
        if (out->imageDesc) {
            destroyRequest(event->wire, out->imageDesc, 0);
            out->imageDesc = 0;
        }
        bool changed = out->maxLuminance != out->pendingMaxLuminance ||
                       out->referenceLuminance != out->pendingReferenceLuminance;
        out->maxLuminance = out->pendingMaxLuminance;
        out->referenceLuminance = out->pendingReferenceLuminance;
        for (BtrcWaylandWindow *w = out->display->windows; w; w = w->next) {
            const BtrcWaylandOutput *primary = windowPrimaryOutput(w);
            if (primary == out) {
                w->edrHeadroom = outputHeadroom(out);
                if (changed) {
                    BtrcShimEvent ev = {.type = BTRC_SHIM_EVENT_WINDOW_SCREEN_CHANGED, .window = w->id};
                    (void)btrcWaylandQueueEvent(out->display, ev);
                }
            }
        }
        return true;
    }
    case 1: { /* icc_file(fd icc, uint icc_size) */
        int fd = btrcWaylandFd(event);
        (void)btrcWaylandUint(event);
        if (fd >= 0) { close(fd); }
        return true;
    }
    case 2: /* primaries(8 ints) */
    case 7: /* target_primaries(8 ints) */
        for (unsigned i = 0; i < 8; i++) { (void)btrcWaylandInt(event); }
        return true;
    case 3: /* primaries_named */
    case 4: /* tf_power */
    case 5: /* tf_named */
    case 9: /* target_max_cll */
    case 10: /* target_max_fall */
        (void)btrcWaylandUint(event);
        return true;
    case 6: { /* luminances(uint min_lum, uint max_lum, uint reference_lum) */
        (void)btrcWaylandUint(event);
        uint32_t maxLum = btrcWaylandUint(event);
        uint32_t refLum = btrcWaylandUint(event);
        out->pendingMaxLuminance = (double)maxLum;
        out->pendingReferenceLuminance = (double)refLum;
        return true;
    }
    case 8: /* target_luminance(uint min_lum, uint max_lum) */
        (void)btrcWaylandUint(event);
        (void)btrcWaylandUint(event);
        return true;
    default:
        return false;
    }
}

static bool imageDescEvent(void *owner, uint32_t object, unsigned opcode, BtrcWaylandEvent *event) {
    BtrcWaylandOutput *out = owner;
    switch (opcode) {
    case 0: /* failed(uint cause, string msg) */
        (void)btrcWaylandUint(event);
        (void)btrcWaylandString(event);
        if (out->imageDesc == object) {
            out->imageDesc = 0;
            out->maxLuminance = 0.0;
            out->referenceLuminance = 0.0;
        }
        destroyRequest(event->wire, object, 0);
        return true;
    case 1: /* ready(uint identity) */
    case 2: /* ready2(uint identity_hi, uint identity_lo) */
        (void)btrcWaylandUint(event);
        if (opcode == 2) { (void)btrcWaylandUint(event); }
        if (out->imageDesc != object) {
            destroyRequest(event->wire, object, 0);
            return true;
        }
        out->pendingMaxLuminance = 0.0;
        out->pendingReferenceLuminance = 0.0;
        if (out->imageDescInfo) {
            btrcWaylandRetire(event->wire, out->imageDescInfo);
            out->imageDescInfo = 0;
        }
        /* Opcode 1 (icc_file) carries a file descriptor. */
        out->imageDescInfo = btrcWaylandObject(event->wire, "wp_image_description_info_v1", out, imageDescInfoEvent, 1u << 1);
        if (!out->imageDescInfo) { return false; }
        if (!btrcWaylandSend(event->wire, object, 1, "u", out->imageDescInfo)) {
            btrcWaylandRetire(event->wire, out->imageDescInfo);
            out->imageDescInfo = 0;
            return false;
        }
        return true;
    default:
        return false;
    }
}

static bool queryOutputImageDescription(BtrcWaylandOutput *out) {
    if (!out || !out->display || !out->colorOutput) { return true; }
    BtrcWaylandWire *wire = out->display->wire;
    if (out->imageDescInfo) {
        btrcWaylandRetire(wire, out->imageDescInfo);
        out->imageDescInfo = 0;
    }
    if (out->imageDesc) {
        destroyRequest(wire, out->imageDesc, 0);
        out->imageDesc = 0;
    }
    out->imageDesc = btrcWaylandObject(wire, "wp_image_description_v1", out, imageDescEvent, 0);
    if (!out->imageDesc) { return false; }
    if (!btrcWaylandSend(wire, out->colorOutput, 1, "u", out->imageDesc)) {
        btrcWaylandRetire(wire, out->imageDesc);
        out->imageDesc = 0;
        return false;
    }
    return true;
}

static bool colorOutputEvent(void *owner, uint32_t object, unsigned opcode, BtrcWaylandEvent *event) {
    (void)object;
    (void)event;
    BtrcWaylandOutput *out = owner;
    if (opcode == 0) { /* image_description_changed */
        return queryOutputImageDescription(out);
    }
    return false;
}

static bool bindColorOutput(BtrcWaylandOutput *out) {
    if (!out || !out->display || !out->display->colorManager || !out->object || out->colorOutput) { return true; }
    BtrcWaylandWire *wire = out->display->wire;
    out->colorOutput = btrcWaylandObject(wire, "wp_color_management_output_v1", out, colorOutputEvent, 0);
    if (!out->colorOutput) { return false; }
    if (!btrcWaylandSend(wire, out->display->colorManager, 1, "uu", out->colorOutput, out->object)) {
        btrcWaylandRetire(wire, out->colorOutput);
        out->colorOutput = 0;
        return false;
    }
    return queryOutputImageDescription(out);
}

static uint32_t bindGlobal(BtrcWaylandDisplay *d, uint32_t name, const char *interface, uint32_t version, void *owner, BtrcWaylandDispatch dispatch) {
    uint32_t id = btrcWaylandObject(d->wire, interface, owner, dispatch, 0);
    return id && btrcWaylandSend(d->wire, d->registry, 0, "usuu", name, interface, version, id) ? id : 0;
}

static uint32_t windowBind(BtrcWaylandDisplay *display, uint32_t name, const char *protocol) {
    return bindGlobal(display, name, protocol, 1, display, NULL);
}

/* ext_background_effect_manager_v1.capabilities: which effects it applies now. */
static bool effectManagerEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)id;
    BtrcWaylandDisplay *d = owner;
    if (opcode != 0) { return false; }
    d->effectCapabilities = btrcWaylandUint(event);
    return event->valid;
}

static bool registryEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)id;
    BtrcWaylandDisplay *d = owner;
    uint32_t name = btrcWaylandUint(event);
    if (opcode == 1) {
        if (name == d->gesturesName) {
            uint32_t manager=d->gestures;
            d->gestures=d->gesturesName=0;
            if (!btrcWaylandBindGestures(d)) return false;
            if (d->gestureVersion>=2) destroyRequest(d->wire,manager,2);
            else btrcWaylandRetire(d->wire,manager);
        }
        if (name == d->dialogManagerName) { d->dialogManagerName = 0; }
        if (name == d->effectManagerName) {
            destroyRequest(d->wire, d->effectManager, 0);
            d->effectManager = d->effectManagerName = d->effectCapabilities = 0;
        }
        if (name == d->blurManagerName) {
            btrcWaylandRetire(d->wire, d->blurManager);
            d->blurManager = d->blurManagerName = 0;
        }
        if (name == d->subcompositorName) { d->subcompositorName = 0; }
        for (int i = 0; i < 2; ++i) {
            if (name == d->exporterName[i]) {
                d->exporterName[i] = 0;
                destroyRequest(d->wire, d->exporter[i], 0);
                d->exporter[i] = 0;
            }
        }
        removeOutput(d, name);
        btrcWaylandSeatRemove(d, name);
        return true;
    }
    if (opcode) { return false; }
    const char *interface = btrcWaylandString(event);
    uint32_t version = btrcWaylandUint(event);
    if (!event->valid || !version) { return false; }
    if (!strcmp(interface, "wl_compositor") && !d->compositor) {
        d->compositorVersion = version < 6 ? version : 6;
        return (d->compositor = bindGlobal(d, name, "wl_compositor", d->compositorVersion, d, NULL)) != 0;
    }
    if (!strcmp(interface, "zxdg_exporter_v2")) { d->exporterName[1] = name; return true; }
    if (!strcmp(interface, "zxdg_exporter_v1")) { d->exporterName[0] = name; return true; }
    if (!strcmp(interface, "wl_subcompositor")) { d->subcompositorName = name; return true; }
    if (!strcmp(interface, "wl_shm") && !d->shm) {
        return (d->shm = bindGlobal(d, name, "wl_shm", 1, d, shmEvent)) != 0;
    }
    if (!strcmp(interface, "xdg_wm_dialog_v1")) { d->dialogManagerName = name; return true; }
    if (!strcmp(interface, "wp_cursor_shape_manager_v1") && !d->cursorManager) {
        return (d->cursorManager = bindGlobal(d, name, "wp_cursor_shape_manager_v1", 1, d, NULL)) != 0;
    }
    if (!strcmp(interface, "wp_fractional_scale_manager_v1") && !d->fractionalScaleManager) {
        return (d->fractionalScaleManager = bindGlobal(d, name, "wp_fractional_scale_manager_v1", 1, d, NULL)) != 0;
    }
    if (!strcmp(interface, "xdg_activation_v1") && !d->activation) {
        return (d->activation = bindGlobal(d, name, "xdg_activation_v1", 1, d, NULL)) != 0;
    }
    if (!strcmp(interface, "wp_viewporter") && !d->viewporter) {
        return (d->viewporter = bindGlobal(d, name, "wp_viewporter", 1, d, NULL)) != 0;
    }
    if (!strcmp(interface, "zwp_pointer_constraints_v1") && !d->pointerConstraints) {
        return (d->pointerConstraints = bindGlobal(d, name, "zwp_pointer_constraints_v1", 1, d, NULL)) != 0;
    }
    if (!strcmp(interface, "zwp_relative_pointer_manager_v1") && !d->relativePointerManager) {
        return (d->relativePointerManager = bindGlobal(d, name, "zwp_relative_pointer_manager_v1", 1, d, NULL)) != 0;
    }
    if (!strcmp(interface, "zwp_keyboard_shortcuts_inhibit_manager_v1") && !d->shortcutsInhibitManager) {
        return (d->shortcutsInhibitManager = bindGlobal(d, name, "zwp_keyboard_shortcuts_inhibit_manager_v1", 1, d, NULL)) != 0;
    }
    if (!strcmp(interface,"zwp_pointer_gestures_v1") && !d->gestures) {
        d->gestureVersion = version < 3 ? version : 3;
        d->gesturesName = name;
        d->gestures = bindGlobal(d,name,interface,d->gestureVersion,d,NULL);
        return d->gestures && btrcWaylandBindGestures(d);
    }
    if (!strcmp(interface, "zwp_text_input_manager_v3") && !d->textManager) {
        d->textManager = bindGlobal(d, name, "zwp_text_input_manager_v3", 1, d, NULL);
        return d->textManager && btrcWaylandBindTextInputs(d);
    }
    if (!strcmp(interface, "wl_data_device_manager") && !d->dataManager) {
        d->dataVersion = version < 3 ? version : 3;
        d->dataManager = bindGlobal(d, name, "wl_data_device_manager", d->dataVersion, d, NULL);
        return d->dataManager && btrcWaylandBindClipboards(d);
    }
    if (!strcmp(interface, "xdg_wm_base") && !d->shell) {
        return (d->shell = bindGlobal(d, name, "xdg_wm_base", version < 6 ? version : 6, d, shellEvent)) != 0;
    }
    if (!strcmp(interface, "wl_output")) {
        BtrcWaylandOutput *out = calloc(1, sizeof(*out));
        if (!out) { return false; }
        out->display = d;
        out->name = name;
        out->version = version < 4 ? version : 4;
        out->scale = out->pendingScale = 1;
        out->object = bindGlobal(d, name, "wl_output", out->version, out, outputEvent);
        out->next = d->outputs;
        d->outputs = out;
        return out->object != 0 && bindColorOutput(out);
    }
    if (!strcmp(interface, "wp_color_manager_v1") && !d->colorManager) {
        d->colorManager = bindGlobal(d, name, interface, 1, d, colorManagerEvent);
        if (!d->colorManager) { return false; }
        for (BtrcWaylandOutput *out = d->outputs; out; out = out->next) {
            if (!bindColorOutput(out)) { return false; }
        }
        return true;
    }
    if (!strcmp(interface, "wl_seat")) { return btrcWaylandSeatBind(d, name, version); }
    if (!strcmp(interface, "ext_background_effect_manager_v1") && !d->effectManager) {
        d->effectManagerName = name;
        return (d->effectManager = bindGlobal(d, name, interface, 1, d, effectManagerEvent)) != 0;
    }
    if (!strcmp(interface, "org_kde_kwin_blur_manager") && !d->blurManager) {
        d->blurManagerName = name;
        return (d->blurManager = bindGlobal(d, name, interface, 1, d, NULL)) != 0;
    }
    return true;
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


/* A wl_buffer has fixed dimensions. Once released, its mapping can back a
 * new wl_buffer with a different stride. Neither the old paint history nor
 * the menu bar describes the new rows. */
static bool sizeBuffer(BtrcWaylandBuffer *b, int width, int height) {
    size_t size = (size_t)width * height * 4;
    if (b->busy || b->popup || size > b->capacity) { return false; }
    BtrcWaylandWire *wire = b->window->display->wire;
    uint32_t object = btrcWaylandObject(wire, "wl_buffer", b, bufferEvent, 0);
    if (!object) { return false; }
    if (!btrcWaylandSend(wire, b->pool, 0, "uiiiiu", object, 0, width, height, width * 4, 0u)) {
        btrcWaylandRetire(wire, object);
        return false;
    }
    destroyRequest(wire, b->object, 0);
    b->object = object;
    b->width = width;
    b->height = height;
    b->size = size;
    b->painted = b->bar = 0;
    return true;
}

static BtrcWaylandBuffer *newBuffer(BtrcWaylandWindow *w, int width, int height) {
    if (!dimensions(width, height, 1)) { return NULL; }
    size_t capacity = btrcWaylandFrameCapacity(0, (size_t)width * height * 4);
    int fd = memfd_create("btrc-wayland-buffer", MFD_CLOEXEC);
    if (fd < 0) { return NULL; }
    void *memory = MAP_FAILED;
    if (ftruncate(fd, (off_t)capacity) == 0) { memory = mmap(NULL, capacity, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0); }
    BtrcWaylandBuffer *b = memory != MAP_FAILED ? calloc(1, sizeof(*b)) : NULL;
    BtrcWaylandWire *wire = w->display->wire;
    uint32_t pool = b ? btrcWaylandObject(wire, "wl_shm_pool", NULL, NULL, 0) : 0;
    bool made = pool && btrcWaylandSend(wire, w->display->shm, 0, "uhi", pool, fd, (int)capacity);
    close(fd);
    if (!made) {
        if (pool) { btrcWaylandRetire(wire, pool); }
        if (memory != MAP_FAILED) { munmap(memory, capacity); }
        free(b);
        return NULL;
    }
    b->window = w;
    b->pool = pool;
    b->memory = memory;
    b->capacity = capacity;
    if (!sizeBuffer(b, width, height)) { freeBuffer(b); return NULL; }
    b->next = w->buffers;
    w->buffers = b;
    return b;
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
