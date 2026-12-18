/* btrc-native-justification: abi — pointer lock and keyboard grab for the GTK and Qt modules, which share the toolkits' own wl_display and need its C interface tables. */
/* Pointer lock and keyboard grab for a toolkit window on Wayland, through
 * zwp_pointer_constraints_v1 with zwp_relative_pointer_manager_v1, and
 * zwp_keyboard_shortcuts_inhibit_manager_v1. The toolkits share the
 * connection with GTK or Qt, which dispatch its default queue, so every
 * event here arrives on the toolkit's own thread.
 *
 * The rules are the shim's (Shim.h, BtrcShimWindowMode): one
 * BTRC_SHIM_EVENT_WINDOW_MODE_CHANGED per change, REFUSED for a request
 * the compositor never granted, FOCUS_LOST or USER for an end the window
 * did not ask for. This file compiles as C11 and as C++20. */
#ifndef BTRC_TOOLKIT_WAYLAND_MODES_H
#define BTRC_TOOLKIT_WAYLAND_MODES_H

#include <stdbool.h>

struct wl_display;
struct wl_surface;
struct wl_pointer;
struct wl_seat;

/* Inside the module only: hidden, like the shim's functions there. */
#pragma GCC visibility push(hidden)

typedef struct BtrcWaylandModes BtrcWaylandModes;

/* What the window that owns the modes answers and is told. */
typedef struct {
	void* owner;
	/* A mode turned on or off, with its BtrcShimWindowModeReason. */
	void (*changed)(void* owner, int mode, bool on, int reason);
	/* The held pointer moved, in surface points, without acceleration. */
	void (*moved)(void* owner, double dx, double dy);
	/* Whether the window is the active window now. */
	bool (*active)(void* owner);
	/* Hide the pointer while it is held, and show it again after. */
	void (*hidePointer)(void* owner, bool hidden);
} BtrcWaylandModeHost;

/* NULL when the display offers neither protocol. */
BtrcWaylandModes* btrcWaylandModesNew(struct wl_display* display, BtrcWaylandModeHost host);
/* Ends every mode without telling the host. */
void btrcWaylandModesFree(BtrcWaylandModes* modes);
bool btrcWaylandModesSupports(const BtrcWaylandModes* modes, int mode);
bool btrcWaylandModesActive(const BtrcWaylandModes* modes, int mode);
/* The window's surface, and the seat's pointer and seat, as the toolkit has
 * them now; any of them NULL refuses a request to turn a mode on. */
void btrcWaylandModesRequest(BtrcWaylandModes* modes, int mode, bool on, struct wl_surface* surface,
	struct wl_pointer* pointer, struct wl_seat* seat);
/* The window stopped being the active window. */
void btrcWaylandModesFocusLost(BtrcWaylandModes* modes);

#pragma GCC visibility pop

#endif
