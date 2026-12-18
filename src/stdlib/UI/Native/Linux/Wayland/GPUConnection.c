/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "WirePrivate.h"
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

/* The native display library is required by Vulkan/EGL to present on a
 * Wayland surface. Load its public C ABI on first GPU attachment only. An
 * ordinary window needs neither the library nor its development headers. */
struct wl_proxy;
struct wl_display;
struct wl_event_queue;
struct wl_interface;
struct wl_message {
    const char *name;
    const char *signature;
    const struct wl_interface **types;
};
struct wl_interface {
    const char *name;
    int version;
    int method_count;
    const struct wl_message *methods;
    int event_count;
    const struct wl_message *events;
};
struct wl_array { size_t size, alloc; void *data; };
union wl_argument {
    int32_t i;
    uint32_t u;
    int32_t f;
    const char *s;
    struct wl_proxy *o;
    uint32_t n;
    struct wl_array *a;
    int32_t h;
};
typedef int (*Dispatcher)(const void *, void *, uint32_t, const struct wl_message *, union wl_argument *);

typedef struct {
    struct wl_proxy *handle;
    const struct wl_interface *type;
} Proxy;

struct BtrcWaylandGPUWire {
    BtrcWaylandWire *wire;
    void *library;
    struct wl_display *display;
    struct wl_event_queue *queue;
    Proxy *objects;
    size_t capacity;
    Proxy *offers;
    size_t offerCapacity;
    bool restoringOffers;

    struct wl_display *(*connect)(int);
    void (*disconnect)(struct wl_display *);
    struct wl_event_queue *(*createQueue)(struct wl_display *);
    void (*destroyQueue)(struct wl_event_queue *);
    void (*setQueue)(struct wl_proxy *, struct wl_event_queue *);
    int (*prepare)(struct wl_display *, struct wl_event_queue *);
    void (*cancel)(struct wl_display *);
    int (*read)(struct wl_display *);
    int (*dispatch)(struct wl_display *, struct wl_event_queue *);
    int (*dispatchBlocking)(struct wl_display *, struct wl_event_queue *);
    int (*flush)(struct wl_display *);
    int (*error)(struct wl_display *);
    struct wl_proxy *(*create)(struct wl_proxy *, const struct wl_interface *);
    void (*destroy)(struct wl_proxy *);
    uint32_t (*id)(struct wl_proxy *);
    int (*listen)(struct wl_proxy *, Dispatcher, const void *, void *);
    struct wl_proxy *(*marshal)(struct wl_proxy *, uint32_t, const struct wl_interface *, uint32_t, uint32_t, union wl_argument *);
};

/* Non-core requests/events used by the window provider. Unused opcodes
 * occupy their specified positions. Core interfaces come from the loaded
 * driver-facing library. */
static const struct wl_interface *arguments[8];
static const struct wl_message shellRequests[] = {
    {"destroy", "", NULL}, {"create_positioner", "n", arguments},
    {"get_xdg_surface", "no", arguments}, {"pong", "u", arguments}
};
static const struct wl_message shellEvents[] = {{"ping", "u", arguments}};
static const struct wl_message surfaceRequests[] = {
    {"destroy", "", NULL}, {"get_toplevel", "n", arguments}, {"get_popup", "n?oo", arguments},
    {"set_window_geometry", "iiii", arguments}, {"ack_configure", "u", arguments}
};
static const struct wl_message surfaceEvents[] = {{"configure", "u", arguments}};
static const struct wl_message positionerRequests[] = {
    {"destroy", "", NULL}, {"set_size", "ii", arguments}, {"set_anchor_rect", "iiii", arguments},
    {"set_anchor", "u", arguments}, {"set_gravity", "u", arguments},
    {"set_constraint_adjustment", "u", arguments}, {"set_offset", "ii", arguments}
};
static const struct wl_message popupRequests[] = {{"destroy", "", NULL}, {"grab", "ou", arguments}};
static const struct wl_message popupEvents[] = {{"configure", "iiii", arguments}, {"popup_done", "", NULL}, {"repositioned", "u", arguments}};
static const struct wl_message toplevelRequests[] = {
    {"destroy", "", NULL}, {"set_parent", "?o", arguments}, {"set_title", "s", arguments},
    {"set_app_id", "s", arguments}, {"show_window_menu", "ouii", arguments}, {"move", "ou", arguments},
    {"resize", "ouu", arguments}, {"set_max_size", "ii", arguments}, {"set_min_size", "ii", arguments},
    {"set_maximized", "", NULL}, {"unset_maximized", "", NULL}, {"set_fullscreen", "?o", arguments},
    {"unset_fullscreen", "", NULL}, {"set_minimized", "", NULL}
};
static const struct wl_message toplevelEvents[] = {{"configure", "iia", arguments}, {"close", "", NULL},
    {"configure_bounds", "4ii", arguments}, {"wm_capabilities", "5a", arguments}};
static const struct wl_message cursorManagerRequests[] = {
    {"destroy", "", NULL}, {"get_pointer", "no", arguments}, {"get_tablet_tool_v2", "no", arguments}
};
static const struct wl_message cursorRequests[] = {{"destroy", "", NULL}, {"set_shape", "uu", arguments}};
static const struct wl_message fractionalScaleManagerRequests[] = {
    {"destroy", "", NULL}, {"get_fractional_scale", "no", arguments}
};
static const struct wl_message fractionalScaleRequests[] = {{"destroy", "", NULL}};
static const struct wl_message fractionalScaleEvents[] = {{"preferred_scale", "u", arguments}};
static const struct wl_message viewporterRequests[] = {
    {"destroy", "", NULL}, {"get_viewport", "no", arguments}
};
static const struct wl_message viewportRequests[] = {
    {"destroy", "", NULL}, {"set_source", "ffff", arguments}, {"set_destination", "ii", arguments}
};
static const struct wl_message textManagerRequests[] = {{"destroy", "", NULL}, {"get_text_input", "no", arguments}};
static const struct wl_message textRequests[] = {
    {"destroy", "", NULL}, {"enable", "", NULL}, {"disable", "", NULL}, {"set_surrounding_text", "sii", arguments},
    {"set_text_change_cause", "u", arguments}, {"set_content_type", "uu", arguments},
    {"set_cursor_rectangle", "iiii", arguments}, {"commit", "", NULL}
};
static const struct wl_message textEvents[] = {
    {"enter", "o", arguments}, {"leave", "o", arguments}, {"preedit_string", "?sii", arguments},
    {"commit_string", "?s", arguments}, {"delete_surrounding_text", "uu", arguments}, {"done", "u", arguments}
};
static const struct wl_message exporterRequestsV1[] = {{"destroy", "", NULL}, {"export", "no", arguments}};
static const struct wl_message exporterRequestsV2[] = {{"destroy", "", NULL}, {"export_toplevel", "no", arguments}};
static const struct wl_message exportedRequests[] = {{"destroy", "", NULL}};
static const struct wl_message exportedEvents[] = {{"handle", "s", arguments}};
static const struct wl_message dialogManagerRequests[] = {{"destroy", "", NULL}, {"get_xdg_dialog", "no", arguments}};
static const struct wl_message dialogRequests[] = {{"destroy", "", NULL}, {"set_modal", "", NULL}, {"unset_modal", "", NULL}};
static const struct wl_message colorManagerRequests[] = {
    {"destroy", "", NULL}, {"get_output", "no", arguments}, {"get_surface", "no", arguments},
    {"get_surface_feedback", "no", arguments}, {"create_icc_creator", "n", arguments},
    {"create_parametric_creator", "n", arguments}, {"create_windows_scrgb", "n", arguments}
};
static const struct wl_message colorManagerEvents[] = {
    {"supported_intent", "u", arguments}, {"supported_feature", "u", arguments},
    {"supported_tf_named", "u", arguments}, {"supported_primaries_named", "u", arguments},
    {"done", "", NULL}
};
static const struct wl_message colorOutputRequests[] = {
    {"destroy", "", NULL}, {"get_image_description", "n", arguments}
};
static const struct wl_message colorOutputEvents[] = {{"image_description_changed", "", NULL}};
static const struct wl_message imageDescRequests[] = {
    {"destroy", "", NULL}, {"get_information", "n", arguments}
};
static const struct wl_message imageDescEvents[] = {
    {"failed", "us", arguments}, {"ready", "u", arguments}, {"ready2", "2uu", arguments}
};
static const struct wl_message imageDescInfoEvents[] = {
    {"done", "", NULL}, {"icc_file", "hu", arguments}, {"primaries", "iiiiiiii", arguments},
    {"primaries_named", "u", arguments}, {"tf_power", "u", arguments}, {"tf_named", "u", arguments},
    {"luminances", "uuu", arguments}, {"target_primaries", "iiiiiiii", arguments},
    {"target_luminance", "uu", arguments}, {"target_max_cll", "u", arguments}, {"target_max_fall", "u", arguments}
};
static const struct wl_message pointerGesturesRequests[] = {
    {"get_swipe_gesture", "no", arguments}, {"get_pinch_gesture", "no", arguments},
    {"release", "2", NULL}, {"get_hold_gesture", "3no", arguments}
};
static const struct wl_message pointerGestureDestroyRequests[] = {{"destroy", "", NULL}};
static const struct wl_message swipeGestureEvents[] = {
    {"begin", "uuou", arguments}, {"update", "uff", arguments}, {"end", "uui", arguments}
};
static const struct wl_message pinchGestureEvents[] = {
    {"begin", "uuou", arguments}, {"update", "uffff", arguments}, {"end", "uui", arguments}
};
static const struct wl_message holdGestureEvents[] = {
    {"begin", "uuou", arguments}, {"end", "uui", arguments}
};
static const struct wl_message dmabufRequests[] = {
    {"destroy", "", NULL}, {"create_params", "n", arguments},
    {"get_default_feedback", "4n", arguments}, {"get_surface_feedback", "4no", arguments}
};
static const struct wl_message dmabufEvents[] = {{"format", "u", arguments}, {"modifier", "3uuu", arguments}};
static const struct wl_message dmabufParamsRequests[] = {
    {"destroy", "", NULL}, {"add", "huuuuu", arguments}, {"create", "iiuu", arguments},
    {"create_immed", "2niiuu", arguments}
};
static const struct wl_message dmabufParamsEvents[] = {{"created", "n", arguments}, {"failed", "", NULL}};
static const struct wl_message dmabufFeedbackRequests[] = {{"destroy", "", NULL}};
static const struct wl_message dmabufFeedbackEvents[] = {
    {"done", "", NULL}, {"format_table", "hu", arguments}, {"main_device", "a", arguments},
    {"tranche_done", "", NULL}, {"tranche_target_device", "a", arguments},
    {"tranche_formats", "a", arguments}, {"tranche_flags", "u", arguments}
};
static const struct wl_message pointerConstraintsRequests[] = {
    {"destroy", "", NULL}, {"lock_pointer", "noo?ou", arguments}, {"confine_pointer", "noo?ou", arguments}
};
static const struct wl_message lockedPointerRequests[] = {
    {"destroy", "", NULL}, {"set_cursor_position_hint", "ff", arguments}, {"set_region", "?o", arguments}
};
static const struct wl_message lockedPointerEvents[] = {{"locked", "", NULL}, {"unlocked", "", NULL}};
static const struct wl_message relativePointerManagerRequests[] = {
    {"destroy", "", NULL}, {"get_relative_pointer", "no", arguments}
};
static const struct wl_message relativePointerRequests[] = {{"destroy", "", NULL}};
static const struct wl_message relativePointerEvents[] = {{"relative_motion", "uuffff", arguments}};
static const struct wl_message shortcutsInhibitManagerRequests[] = {
    {"destroy", "", NULL}, {"inhibit_shortcuts", "noo", arguments}
};
static const struct wl_message shortcutsInhibitorRequests[] = {{"destroy", "", NULL}};
static const struct wl_message shortcutsInhibitorEvents[] = {{"active", "", NULL}, {"inactive", "", NULL}};
static const struct wl_message activationRequests[] = {
    {"destroy", "", NULL}, {"get_activation_token", "n", arguments}, {"activate", "so", arguments}
};
static const struct wl_message activationTokenRequests[] = {
    {"set_serial", "uo", arguments}, {"set_app_id", "s", arguments}, {"set_surface", "o", arguments},
    {"commit", "", NULL}, {"destroy", "", NULL}
};
static const struct wl_message activationTokenEvents[] = {{"done", "s", arguments}};
static const struct wl_message backgroundEffectManagerRequests[] = {
    {"destroy", "", NULL}, {"get_background_effect", "no", arguments}
};
static const struct wl_message backgroundEffectManagerEvents[] = {{"capabilities", "u", arguments}};
static const struct wl_message backgroundEffectSurfaceRequests[] = {
    {"destroy", "", NULL}, {"set_blur_region", "?o", arguments}
};
static const struct wl_message kwinBlurManagerRequests[] = {
    {"create", "no", arguments}, {"unset", "o", arguments}
};
static const struct wl_message kwinBlurRequests[] = {
    {"commit", "", NULL}, {"set_region", "?o", arguments}, {"release", "", NULL}
};
static const struct wl_interface shellInterfaces[] = {
    {"zwp_linux_dmabuf_v1", 4, 4, dmabufRequests, 2, dmabufEvents},
    {"zwp_linux_buffer_params_v1", 4, 4, dmabufParamsRequests, 2, dmabufParamsEvents},
    {"zwp_linux_dmabuf_feedback_v1", 4, 1, dmabufFeedbackRequests, 7, dmabufFeedbackEvents},
    {"zxdg_exporter_v1", 1, 2, exporterRequestsV1, 0, NULL}, {"zxdg_exporter_v2", 1, 2, exporterRequestsV2, 0, NULL},
    {"zxdg_exported_v1", 1, 1, exportedRequests, 1, exportedEvents}, {"zxdg_exported_v2", 1, 1, exportedRequests, 1, exportedEvents},
    {"xdg_wm_dialog_v1", 1, 2, dialogManagerRequests, 0, NULL},
    {"xdg_dialog_v1", 1, 3, dialogRequests, 0, NULL},
    {"xdg_activation_v1", 1, 3, activationRequests, 0, NULL},
    {"xdg_activation_token_v1", 1, 5, activationTokenRequests, 1, activationTokenEvents},
    {"ext_background_effect_manager_v1", 1, 2, backgroundEffectManagerRequests, 1, backgroundEffectManagerEvents},
    {"ext_background_effect_surface_v1", 1, 2, backgroundEffectSurfaceRequests, 0, NULL},
    {"org_kde_kwin_blur_manager", 1, 2, kwinBlurManagerRequests, 0, NULL},
    {"org_kde_kwin_blur", 1, 3, kwinBlurRequests, 0, NULL},
    {"wp_color_manager_v1", 2, 7, colorManagerRequests, 5, colorManagerEvents},
    {"wp_color_management_output_v1", 2, 2, colorOutputRequests, 1, colorOutputEvents},
    {"wp_image_description_v1", 2, 2, imageDescRequests, 3, imageDescEvents},
    {"wp_image_description_info_v1", 2, 0, NULL, 11, imageDescInfoEvents},
    {"zwp_pointer_constraints_v1", 1, 3, pointerConstraintsRequests, 0, NULL},
    {"zwp_locked_pointer_v1", 1, 3, lockedPointerRequests, 2, lockedPointerEvents},
    {"zwp_relative_pointer_manager_v1", 1, 2, relativePointerManagerRequests, 0, NULL},
    {"zwp_relative_pointer_v1", 1, 1, relativePointerRequests, 1, relativePointerEvents},
    {"zwp_keyboard_shortcuts_inhibit_manager_v1", 1, 2, shortcutsInhibitManagerRequests, 0, NULL},
    {"zwp_keyboard_shortcuts_inhibitor_v1", 1, 1, shortcutsInhibitorRequests, 2, shortcutsInhibitorEvents},
    {"zwp_pointer_gestures_v1", 3, 4, pointerGesturesRequests, 0, NULL},
    {"zwp_pointer_gesture_swipe_v1", 3, 1, pointerGestureDestroyRequests, 3, swipeGestureEvents},
    {"zwp_pointer_gesture_pinch_v1", 3, 1, pointerGestureDestroyRequests, 3, pinchGestureEvents},
    {"zwp_pointer_gesture_hold_v1", 3, 1, pointerGestureDestroyRequests, 2, holdGestureEvents},
    {"zwp_text_input_manager_v3", 1, 2, textManagerRequests, 0, NULL},
    {"zwp_text_input_v3", 1, 8, textRequests, 6, textEvents},
    {"wp_cursor_shape_manager_v1", 1, 3, cursorManagerRequests, 0, NULL},
    {"wp_cursor_shape_device_v1", 1, 2, cursorRequests, 0, NULL},
    {"wp_fractional_scale_manager_v1", 1, 2, fractionalScaleManagerRequests, 0, NULL},
    {"wp_fractional_scale_v1", 1, 1, fractionalScaleRequests, 1, fractionalScaleEvents},
    {"wp_viewporter", 1, 2, viewporterRequests, 0, NULL},
    {"wp_viewport", 1, 3, viewportRequests, 0, NULL},
    {"xdg_wm_base", 6, 4, shellRequests, 1, shellEvents},
    {"xdg_surface", 6, 5, surfaceRequests, 1, surfaceEvents},
    {"xdg_positioner", 6, 7, positionerRequests, 0, NULL}, {"xdg_popup", 6, 2, popupRequests, 3, popupEvents},
    {"xdg_toplevel", 6, 14, toplevelRequests, 4, toplevelEvents}
};

static size_t proxyShellCount(void) { return sizeof shellInterfaces / sizeof shellInterfaces[0]; }
static const char *proxyShellName(size_t i) { return shellInterfaces[i].name; }
static const void *proxyShellType(size_t i) { return &shellInterfaces[i]; }

struct ProxySymbol;
static const void *proxyCoreType(BtrcWaylandGPUWire *gpu, const struct ProxySymbol *symbol);

/* Keep dlsym's POSIX function-pointer conversion outside ISO C casts. */
static bool loadFunction(void *library, const char *name, void *slot, size_t size) {
    void *address = dlsym(library, name);
    if (!address || size != sizeof(address)) { return false; }
    memcpy(slot, &address, size);
    return true;
}

static bool loadAPI(BtrcWaylandGPUWire *gpu) {
#define LOAD(field, name) loadFunction(gpu->library, name, &gpu->field, sizeof(gpu->field))
    return LOAD(connect, "wl_display_connect_to_fd") && LOAD(disconnect, "wl_display_disconnect") &&
           LOAD(createQueue, "wl_display_create_queue") && LOAD(destroyQueue, "wl_event_queue_destroy") &&
           LOAD(setQueue, "wl_proxy_set_queue") && LOAD(prepare, "wl_display_prepare_read_queue") && LOAD(cancel, "wl_display_cancel_read") &&
           LOAD(read, "wl_display_read_events") && LOAD(dispatch, "wl_display_dispatch_queue_pending") &&
           LOAD(dispatchBlocking, "wl_display_dispatch_queue") &&
           LOAD(flush, "wl_display_flush") && LOAD(error, "wl_display_get_error") &&
           LOAD(create, "wl_proxy_create") && LOAD(destroy, "wl_proxy_destroy") &&
           LOAD(id, "wl_proxy_get_id") && LOAD(listen, "wl_proxy_add_dispatcher") &&
           LOAD(marshal, "wl_proxy_marshal_array_flags");
#undef LOAD
}

static const char *proxyName(const Object *object) { return object->interface; }
static int proxyDispatch(BtrcWaylandGPUWire *gpu) { return gpu->dispatch(gpu->display, gpu->queue); }
static int proxyPrepare(BtrcWaylandGPUWire *gpu) { return gpu->prepare(gpu->display, gpu->queue); }
static int proxyError(BtrcWaylandGPUWire *gpu) { return gpu->error(gpu->display); }

static void *proxyLibrary(void) { return dlopen("libwayland-client.so.0", RTLD_NOW | RTLD_LOCAL); }
static bool proxyPair(int *pair) { return socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair) == 0; }
static bool proxyReplace(int original, int copy) { return dup3(original, copy, O_CLOEXEC) == copy; }
static int proxyDuplicate(int fd) { return fcntl(fd, F_DUPFD_CLOEXEC, 0); }

static void *proxyConnect(BtrcWaylandGPUWire *gpu, int fd) { return gpu->connect(fd); }
static void *proxyCreateQueue(BtrcWaylandGPUWire *gpu) { return gpu->createQueue(gpu->display); }
static void proxyDestroyQueue(BtrcWaylandGPUWire *gpu) { gpu->destroyQueue(gpu->queue); }
static void proxyDisconnect(BtrcWaylandGPUWire *gpu) { gpu->disconnect(gpu->display); }

static void *proxyCreate(BtrcWaylandGPUWire *gpu, const void *type) {
    return gpu->create((struct wl_proxy *)gpu->display, type);
}

static void proxyDestroy(BtrcWaylandGPUWire *gpu, void *handle) { gpu->destroy(handle); }
static uint32_t proxyId(BtrcWaylandGPUWire *gpu, void *handle) { return gpu->id(handle); }
static int dispatchOffer(BtrcWaylandGPUWire *gpu) { return gpu->dispatchBlocking(gpu->display, gpu->queue); }

static bool proxyInterrupted(void) { return errno == EINTR; }

static ssize_t sendOffer(int peer, const uint32_t *message, size_t size) {
    return send(peer, message, size, MSG_NOSIGNAL);
}

static int forwardEvent(const void *, void *, uint32_t, const struct wl_message *, union wl_argument *);

static bool proxyListen(BtrcWaylandGPUWire *gpu, void *handle) {
    gpu->setQueue(handle, gpu->queue);
    return gpu->listen(handle, forwardEvent, gpu, NULL) >= 0;
}

static uint32_t argumentWord(const void *values, unsigned i) { return ((const union wl_argument *)values)[i].u; }
static int argumentFd(const void *values, unsigned i) { return ((const union wl_argument *)values)[i].h; }
static void *argumentObject(const void *values, unsigned i) { return ((const union wl_argument *)values)[i].o; }
static const char *argumentText(const void *values, unsigned i) { return ((const union wl_argument *)values)[i].s; }

static const void *argumentType(const void *message, unsigned i) {
    const struct wl_message *m = message;
    return m->types ? m->types[i] : NULL;
}

static const void *argumentBytes(const void *values, unsigned i, size_t *length) {
    const struct wl_array *a = ((const union wl_argument *)values)[i].a;
    *length = a->size;
    return a->data;
}

static int proxyFlush(BtrcWaylandGPUWire *gpu) {
    return gpu->flush(gpu->display) >= 0 ? 1 : errno == EAGAIN ? 0 : -1;
}

static int proxyRead(BtrcWaylandGPUWire *gpu) { return gpu->read(gpu->display); }
static void proxyCancel(BtrcWaylandGPUWire *gpu) { gpu->cancel(gpu->display); }

static int pollWire(BtrcWaylandWire *w, int timeout, bool writing, bool *readable) {
    struct pollfd fds[] = {{w->socket, POLLIN | (writing ? POLLOUT : 0), 0}, {w->wake, POLLIN, 0},
                           {w->auxiliary, POLLIN, 0}, {w->accessibility, POLLIN, 0}};
    int ready = poll(fds, 4, timeout);
    if (ready <= 0) { return ready < 0 && errno != EINTR ? -1 : 0; }
    *readable = (fds[0].revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL)) != 0;
    return (fds[1].revents & POLLIN) ? 2 : 1;
}

static ssize_t proxyReadWake(int fd) {
    uint64_t count;
    return read(fd, &count, sizeof count);
}

/* va_list and wl_argument have platform-specific layouts. The policy
 * checks the signature and slot bounds before consuming each argument. */
struct ProxyCall {
    va_list args;
    union wl_argument values[16];
};

static const char *proxyMethod(const void *type, unsigned opcode) {
    const struct wl_interface *interface = type;
    return interface->method_count > 0 && opcode < (unsigned)interface->method_count ? interface->methods[opcode].signature : NULL;
}

static uint32_t proxyObjectId(struct ProxyCall *call) { return va_arg(call->args, uint32_t); }

static void proxySetObject(struct ProxyCall *call, size_t index, void *object) {
    call->values[index].o = object;
}

static void proxySetInteger(struct ProxyCall *call, size_t i) { call->values[i].i = va_arg(call->args, int32_t); }
static void proxySetFixed(struct ProxyCall *call, size_t i) { call->values[i].f = va_arg(call->args, int32_t); }
static void proxySetUnsigned(struct ProxyCall *call, size_t i) { call->values[i].u = va_arg(call->args, uint32_t); }
static void proxySetFd(struct ProxyCall *call, size_t i) { call->values[i].h = va_arg(call->args, int); }
static void proxySetText(struct ProxyCall *call, size_t i) { call->values[i].s = va_arg(call->args, const char *); }

static void proxyMarshal(BtrcWaylandGPUWire *gpu, void *target, unsigned opcode, struct ProxyCall *call) {
    gpu->marshal(target, opcode, NULL, 0, 0, call->values);
}

#include "GPUConnectionPolicy.generated.h"

static const void *proxyCoreType(BtrcWaylandGPUWire *gpu, const ProxySymbol *symbol) {
    return dlsym(gpu->library, symbol->text);
}

static int forwardEvent(const void *context, void *target, uint32_t opcode, const struct wl_message *message, union wl_argument *values) {
    return proxyEvent((BtrcWaylandGPUWire *)context, target, opcode, message->signature, message, values);
}

bool btrcWaylandGPUSend(BtrcWaylandGPUWire *gpu, uint32_t id, unsigned opcode, const char *signature, va_list args) {
    struct ProxyCall call = {0};
    va_copy(call.args, args);
    bool sent = proxySend(gpu, id, opcode, signature, &call, sizeof call.values / sizeof call.values[0]);
    va_end(call.args);
    return sent;
}
