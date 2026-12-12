/* Pointer lock and keyboard grab on Wayland for the toolkit modules
 * (WaylandModes.h). The protocols are not in wayland-client, so their
 * interfaces are written out here from pointer-constraints-unstable-v1.xml,
 * relative-pointer-unstable-v1.xml and keyboard-shortcuts-inhibit-
 * unstable-v1.xml, requests and events in opcode order.
 *
 * A lock is oneshot: the compositor's unlocked event destroys it, and the
 * next request makes a new one. Either mode that ends unasked waits for a
 * display sync before it says why, so the keyboard focus change that ended
 * it has arrived: FOCUS_LOST if the window is no longer active, else USER. */
#include "WaylandModes.h"
#include "../Shim/Shim.h"
#include <stdlib.h>
#include <string.h>
#include <wayland-client.h>

enum { LOCK, GRAB, MODE_COUNT };

static const struct wl_interface* scalarTypes[6];

static const struct wl_message lockedRequests[] = {
	{"destroy", "", NULL},
	{"set_cursor_position_hint", "ff", scalarTypes},
	{"set_region", "?o", scalarTypes},
};
static const struct wl_message lockedEvents[] = {{"locked", "", NULL}, {"unlocked", "", NULL}};
static const struct wl_interface lockedInterface = {"zwp_locked_pointer_v1", 1, 3, lockedRequests, 2, lockedEvents};
static const struct wl_interface* lockTypes[] = {&lockedInterface, &wl_surface_interface, &wl_pointer_interface, &wl_region_interface, NULL};
static const struct wl_message constraintsRequests[] = {
	{"destroy", "", NULL},
	{"lock_pointer", "noo?ou", lockTypes},
	{"confine_pointer", "noo?ou", lockTypes},
};
static const struct wl_interface constraintsInterface = {"zwp_pointer_constraints_v1", 1, 3, constraintsRequests, 0, NULL};

static const struct wl_message relativeRequests[] = {{"destroy", "", NULL}};
static const struct wl_message relativeEvents[] = {{"relative_motion", "uuffff", scalarTypes}};
static const struct wl_interface relativeInterface = {"zwp_relative_pointer_v1", 1, 1, relativeRequests, 1, relativeEvents};
static const struct wl_interface* relativeTypes[] = {&relativeInterface, &wl_pointer_interface};
static const struct wl_message relativeManagerRequests[] = {
	{"destroy", "", NULL},
	{"get_relative_pointer", "no", relativeTypes},
};
static const struct wl_interface relativeManagerInterface = {"zwp_relative_pointer_manager_v1", 1, 2, relativeManagerRequests, 0, NULL};

static const struct wl_message inhibitorRequests[] = {{"destroy", "", NULL}};
static const struct wl_message inhibitorEvents[] = {{"active", "", NULL}, {"inactive", "", NULL}};
static const struct wl_interface inhibitorInterface = {"zwp_keyboard_shortcuts_inhibitor_v1", 1, 1, inhibitorRequests, 2, inhibitorEvents};
static const struct wl_interface* inhibitTypes[] = {&inhibitorInterface, &wl_surface_interface, &wl_seat_interface};
static const struct wl_message inhibitManagerRequests[] = {
	{"destroy", "", NULL},
	{"inhibit_shortcuts", "noo", inhibitTypes},
};
static const struct wl_interface inhibitManagerInterface = {"zwp_keyboard_shortcuts_inhibit_manager_v1", 1, 2, inhibitManagerRequests, 0, NULL};

/* One mode: the protocol object that holds it, whether the compositor said
 * it is on, and the sync that decides why it ended. */
typedef struct {
	struct wl_proxy* object;
	struct wl_callback* ending;
	bool on;
} Mode;

struct BtrcWaylandModes {
	struct wl_display* display;
	BtrcWaylandModeHost host;
	struct wl_proxy* constraints;
	struct wl_proxy* relativeManager;
	struct wl_proxy* inhibitManager;
	struct wl_proxy* relative;
	Mode modes[MODE_COUNT];
};

typedef struct {
	void (*first)(void* data, struct wl_proxy* object);
	void (*second)(void* data, struct wl_proxy* object);
} PairListener;

typedef struct {
	void (*motion)(void* data, struct wl_proxy* object, uint32_t timeHigh, uint32_t timeLow, wl_fixed_t dx, wl_fixed_t dy,
		wl_fixed_t rawX, wl_fixed_t rawY);
} RelativeListener;

static int shimMode(int index) { return index == LOCK ? BTRC_SHIM_WINDOW_MODE_POINTER_LOCK : BTRC_SHIM_WINDOW_MODE_KEYBOARD_GRAB; }

static int indexOf(int mode) {
	if (mode == BTRC_SHIM_WINDOW_MODE_POINTER_LOCK) { return LOCK; }
	if (mode == BTRC_SHIM_WINDOW_MODE_KEYBOARD_GRAB) { return GRAB; }
	return -1;
}

static void destroyProxy(struct wl_proxy** proxy) {
	if (*proxy == NULL) { return; }
	wl_proxy_marshal_flags(*proxy, 0, NULL, wl_proxy_get_version(*proxy), WL_MARSHAL_FLAG_DESTROY);
	*proxy = NULL;
}

/* Destroy what a mode holds and say nothing. */
static void dropMode(BtrcWaylandModes* modes, int index) {
	Mode* mode = &modes->modes[index];
	destroyProxy(&mode->object);
	if (index == LOCK) { destroyProxy(&modes->relative); }
	if (mode->ending != NULL) { wl_callback_destroy(mode->ending); }
	mode->ending = NULL;
	mode->on = false;
}

/* End a mode and report it off. One the compositor never turned on was only
 * a request, and its end answers that request as refused. */
static void endMode(BtrcWaylandModes* modes, int index, int reason) {
	Mode* mode = &modes->modes[index];
	if (mode->object == NULL && mode->ending == NULL) { return; }
	bool told = mode->on || mode->ending != NULL;
	dropMode(modes, index);
	if (index == LOCK && told) { modes->host.hidePointer(modes->host.owner, false); }
	modes->host.changed(modes->host.owner, shimMode(index), false, told ? reason : BTRC_SHIM_WINDOW_MODE_REFUSED);
}

static int unaskedReason(BtrcWaylandModes* modes) {
	return modes->host.active(modes->host.owner) ? BTRC_SHIM_WINDOW_MODE_USER : BTRC_SHIM_WINDOW_MODE_FOCUS_LOST;
}

static void ended(void* data, struct wl_callback* callback, uint32_t time) {
	BtrcWaylandModes* modes = (BtrcWaylandModes*)data;
	(void)time;
	for (int index = 0; index < MODE_COUNT; index++) {
		if (modes->modes[index].ending == callback) {
			endMode(modes, index, unaskedReason(modes));
			return;
		}
	}
}

static const struct wl_callback_listener endedListener = {ended};

static int owning(BtrcWaylandModes* modes, struct wl_proxy* object) {
	for (int index = 0; index < MODE_COUNT; index++) {
		if (modes->modes[index].object == object) { return index; }
	}
	return -1;
}

/* locked, or active. */
static void started(void* data, struct wl_proxy* object) {
	BtrcWaylandModes* modes = (BtrcWaylandModes*)data;
	int index = owning(modes, object);
	if (index < 0 || modes->modes[index].on) { return; }
	modes->modes[index].on = true;
	if (index == LOCK) { modes->host.hidePointer(modes->host.owner, true); }
	modes->host.changed(modes->host.owner, shimMode(index), true, BTRC_SHIM_WINDOW_MODE_REQUESTED);
}

/* unlocked, or inactive: a mode never turned on was refused. One that was
 * on ends once a sync says why. */
static void stopped(void* data, struct wl_proxy* object) {
	BtrcWaylandModes* modes = (BtrcWaylandModes*)data;
	int index = owning(modes, object);
	if (index < 0) { return; }
	Mode* mode = &modes->modes[index];
	if (!mode->on) {
		endMode(modes, index, BTRC_SHIM_WINDOW_MODE_REFUSED);
		return;
	}
	destroyProxy(&mode->object);
	if (index == LOCK) { destroyProxy(&modes->relative); }
	mode->on = false;
	mode->ending = wl_display_sync(modes->display);
	if (mode->ending == NULL) {
		modes->host.changed(modes->host.owner, shimMode(index), false, unaskedReason(modes));
		return;
	}
	wl_callback_add_listener(mode->ending, &endedListener, modes);
}

static const PairListener modeListener = {started, stopped};

static void relativeMotion(void* data, struct wl_proxy* object, uint32_t timeHigh, uint32_t timeLow, wl_fixed_t dx, wl_fixed_t dy,
	wl_fixed_t rawX, wl_fixed_t rawY) {
	BtrcWaylandModes* modes = (BtrcWaylandModes*)data;
	(void)timeHigh;
	(void)timeLow;
	(void)dx;
	(void)dy;
	if (object != modes->relative || !modes->modes[LOCK].on || (rawX == 0 && rawY == 0)) { return; }
	modes->host.moved(modes->host.owner, wl_fixed_to_double(rawX), wl_fixed_to_double(rawY));
}

static const RelativeListener relativeListener = {relativeMotion};

static void modesGlobal(void* data, struct wl_registry* registry, uint32_t name, const char* interface, uint32_t version) {
	BtrcWaylandModes* modes = (BtrcWaylandModes*)data;
	(void)version;
	struct wl_proxy** slot = NULL;
	const struct wl_interface* wanted = NULL;
	if (strcmp(interface, constraintsInterface.name) == 0) {
		slot = &modes->constraints;
		wanted = &constraintsInterface;
	} else if (strcmp(interface, relativeManagerInterface.name) == 0) {
		slot = &modes->relativeManager;
		wanted = &relativeManagerInterface;
	} else if (strcmp(interface, inhibitManagerInterface.name) == 0) {
		slot = &modes->inhibitManager;
		wanted = &inhibitManagerInterface;
	}
	if (slot != NULL && *slot == NULL) { *slot = (struct wl_proxy*)wl_registry_bind(registry, name, wanted, 1); }
}

static void modesGlobalRemoved(void* data, struct wl_registry* registry, uint32_t name) {
	(void)data;
	(void)registry;
	(void)name;
}

static const struct wl_registry_listener modesRegistryListener = {modesGlobal, modesGlobalRemoved};

/* The globals are found on a private queue, so the toolkit's own dispatch
 * sees none of it, then move to the default queue with what they create. */
BtrcWaylandModes* btrcWaylandModesNew(struct wl_display* display, BtrcWaylandModeHost host) {
	if (display == NULL) { return NULL; }
	BtrcWaylandModes* modes = (BtrcWaylandModes*)calloc(1, sizeof *modes);
	if (modes == NULL) { return NULL; }
	modes->display = display;
	modes->host = host;
	struct wl_event_queue* queue = wl_display_create_queue(display);
	struct wl_display* wrapper = (struct wl_display*)wl_proxy_create_wrapper(display);
	struct wl_registry* registry = NULL;
	if (queue != NULL && wrapper != NULL) {
		wl_proxy_set_queue((struct wl_proxy*)wrapper, queue);
		registry = wl_display_get_registry(wrapper);
	}
	if (registry != NULL) {
		wl_registry_add_listener(registry, &modesRegistryListener, modes);
		(void)wl_display_roundtrip_queue(display, queue);
		wl_registry_destroy(registry);
	}
	if (wrapper != NULL) { wl_proxy_wrapper_destroy(wrapper); }
	struct wl_proxy* globals[] = {modes->constraints, modes->relativeManager, modes->inhibitManager};
	for (size_t index = 0; index < sizeof globals / sizeof globals[0]; index++) {
		if (globals[index] != NULL) { wl_proxy_set_queue(globals[index], NULL); }
	}
	if (queue != NULL) { wl_event_queue_destroy(queue); }
	if (modes->constraints == NULL && modes->inhibitManager == NULL) {
		destroyProxy(&modes->relativeManager);
		free(modes);
		return NULL;
	}
	return modes;
}

void btrcWaylandModesFree(BtrcWaylandModes* modes) {
	if (modes == NULL) { return; }
	for (int index = 0; index < MODE_COUNT; index++) { dropMode(modes, index); }
	destroyProxy(&modes->constraints);
	destroyProxy(&modes->relativeManager);
	destroyProxy(&modes->inhibitManager);
	free(modes);
}

bool btrcWaylandModesSupports(const BtrcWaylandModes* modes, int mode) {
	if (modes == NULL) { return false; }
	if (mode == BTRC_SHIM_WINDOW_MODE_POINTER_LOCK) { return modes->constraints != NULL && modes->relativeManager != NULL; }
	return mode == BTRC_SHIM_WINDOW_MODE_KEYBOARD_GRAB && modes->inhibitManager != NULL;
}

bool btrcWaylandModesActive(const BtrcWaylandModes* modes, int mode) {
	int index = indexOf(mode);
	return modes != NULL && index >= 0 && modes->modes[index].on;
}

void btrcWaylandModesRequest(BtrcWaylandModes* modes, int mode, bool on, struct wl_surface* surface,
	struct wl_pointer* pointer, struct wl_seat* seat) {
	int index = indexOf(mode);
	if (modes == NULL || index < 0) { return; }
	Mode* held = &modes->modes[index];
	if (held->object != NULL || held->ending != NULL) {
		if (held->ending == NULL) {
			if (on) { return; }
			if (!held->on) { dropMode(modes, index); }
			else { endMode(modes, index, BTRC_SHIM_WINDOW_MODE_REQUESTED); }
			return;
		}
		/* The compositor ended it and the reason is still on its way. Off
		 * is where it is heading; on needs that end told first. */
		if (!on) { return; }
		endMode(modes, index, unaskedReason(modes));
	}
	if (!on) { return; }
	bool lock = index == LOCK;
	if (!btrcWaylandModesSupports(modes, mode) || surface == NULL || (lock ? pointer == NULL : seat == NULL) ||
		!modes->host.active(modes->host.owner)) {
		modes->host.changed(modes->host.owner, mode, false, BTRC_SHIM_WINDOW_MODE_REFUSED);
		return;
	}
	if (lock) {
		/* lock_pointer(id, surface, pointer, no region, lifetime oneshot). */
		held->object = wl_proxy_marshal_flags(modes->constraints, 1, &lockedInterface, 1, 0, (void*)0, surface, pointer, (void*)0, 1u);
		modes->relative = wl_proxy_marshal_flags(modes->relativeManager, 1, &relativeInterface, 1, 0, (void*)0, pointer);
		if (modes->relative != NULL) {
			wl_proxy_add_listener(modes->relative, (void (**)(void))(void*)&relativeListener, modes);
		}
	} else {
		held->object = wl_proxy_marshal_flags(modes->inhibitManager, 1, &inhibitorInterface, 1, 0, (void*)0, surface, seat);
	}
	if (held->object == NULL || (lock && modes->relative == NULL)) {
		dropMode(modes, index);
		modes->host.changed(modes->host.owner, mode, false, BTRC_SHIM_WINDOW_MODE_REFUSED);
		return;
	}
	wl_proxy_add_listener(held->object, (void (**)(void))(void*)&modeListener, modes);
	wl_display_flush(modes->display);
}

/* A lock ends, asked for or on. A grab ends only once the window was told
 * it is on: a compositor may take the keyboard to ask about a grab. */
void btrcWaylandModesFocusLost(BtrcWaylandModes* modes) {
	if (modes == NULL) { return; }
	endMode(modes, LOCK, BTRC_SHIM_WINDOW_MODE_FOCUS_LOST);
	Mode* grab = &modes->modes[GRAB];
	if (grab->on || grab->ending != NULL) { endMode(modes, GRAB, BTRC_SHIM_WINDOW_MODE_FOCUS_LOST); }
}
