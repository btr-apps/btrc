/* The GTK toolkit's windows and its event queue.
 *
 * Signals and controller events are flattened into one queue of plain
 * events. BTRC polls it each turn, so its own dispatch runs between GTK's
 * callbacks and never inside one. */
#include "Gtk.h"
#include "../WaylandModes.h"
#include "../../Shim/ShimInjectUtil.h"

enum { QUEUE_CAPACITY = 16384 };

static GThread* mainThread;
static bool ready;
static char failure[256];
static GMutex queueLock;
static BtrcShimEvent queue[QUEUE_CAPACITY];
static char* queueText[QUEUE_CAPACITY];
static unsigned int queueHead;
static unsigned int queueCount;
static char* takenText;
static unsigned int modifiers;
static unsigned int nextWindowId = 1;
static GList* windows;
/* Counts what the display server delivered: input, focus and close requests. */
static unsigned long arrivals;
static BtrcShimLiveResizeFn liveResize;

void btrcGtkFail(const char* reason) { g_strlcpy(failure, reason == NULL ? "" : reason, sizeof failure); }

GList* btrcGtkWindowList(void) { return windows; }

BtrcShimWindow* btrcGtkWindowWithId(unsigned int id) {
	for (GList* link = windows; link != NULL; link = link->next) {
		BtrcShimWindow* window = link->data;
		if (window->id == id) { return window; }
	}
	return NULL;
}

/* When the queue is full the newest event is refused, never an older one
 * dropped. */
bool btrcGtkPush(const BtrcShimEvent* event, const char* text) {
	char* copy = text == NULL ? NULL : g_strdup(text);
	g_mutex_lock(&queueLock);
	bool accepted = queueCount < QUEUE_CAPACITY;
	if (accepted) {
		unsigned int slot = (queueHead + queueCount) % QUEUE_CAPACITY;
		queue[slot] = *event;
		queue[slot].text = NULL;
		queueText[slot] = copy;
		queueCount++;
	}
	g_mutex_unlock(&queueLock);
	if (!accepted) { g_free(copy); }
	g_main_context_wakeup(NULL);
	return accepted;
}

static int pop(BtrcShimEvent* out) {
	g_free(takenText);
	takenText = NULL;
	g_mutex_lock(&queueLock);
	bool available = queueCount > 0;
	if (available) {
		*out = queue[queueHead];
		takenText = queueText[queueHead];
		queueText[queueHead] = NULL;
		queueHead = (queueHead + 1) % QUEUE_CAPACITY;
		queueCount--;
	}
	g_mutex_unlock(&queueLock);
	if (available) { out->text = takenText; }
	return available ? 1 : 0;
}

void btrcGtkPushWindow(BtrcShimWindow* window, unsigned int type) {
	BtrcShimEvent event = {0};
	event.type = type;
	event.window = window->id;
	event.timestampNs = btrcShimTicksNS();
	btrcGtkPush(&event, NULL);
}

static unsigned int modifiersOf(GdkModifierType state) {
	unsigned int mask = 0;
	if (state & GDK_SHIFT_MASK) { mask |= BTRC_SHIM_MOD_SHIFT; }
	if (state & GDK_CONTROL_MASK) { mask |= BTRC_SHIM_MOD_CTRL; }
	if (state & GDK_ALT_MASK) { mask |= BTRC_SHIM_MOD_ALT; }
	if (state & (GDK_SUPER_MASK | GDK_META_MASK)) { mask |= BTRC_SHIM_MOD_GUI; }
	return mask;
}

static void observeModifiers(GtkEventController* controller) { modifiers = modifiersOf(gtk_event_controller_get_current_event_state(controller)); }

void btrcGtkTurn(void) {
	if (!g_main_context_iteration(NULL, FALSE)) { g_usleep(500); }
}

/* Signals and controllers, each turned into queued events. */

static gboolean onCloseRequest(GtkWindow* native, gpointer data) {
	(void)native;
	arrivals++;
	btrcGtkPushWindow(data, BTRC_SHIM_EVENT_WINDOW_CLOSE_REQUESTED);
	return TRUE;
}

/* The compositor's activated state: a seat without a keyboard never
 * makes the window active in GTK's sense, yet it can hold the pointer. */
static bool toplevelFocused(BtrcShimWindow* window) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	return surface != NULL && (gdk_toplevel_get_state(GDK_TOPLEVEL(surface)) & GDK_TOPLEVEL_STATE_FOCUSED) != 0;
}

static void onActive(GObject* object, GParamSpec* property, gpointer data) {
	(void)property;
	arrivals++;
	BtrcShimWindow* window = data;
	bool active = gtk_window_is_active(GTK_WINDOW(object));
	btrcGtkPushWindow(window, active ? BTRC_SHIM_EVENT_WINDOW_FOCUS_GAINED : BTRC_SHIM_EVENT_WINDOW_FOCUS_LOST);
	if (!active && !toplevelFocused(window)) { btrcWaylandModesFocusLost(window->modes); }
}

static void pushMode(BtrcShimWindow* window, int mode, bool on, int reason) {
	BtrcShimEvent event = {0};
	event.type = BTRC_SHIM_EVENT_WINDOW_MODE_CHANGED;
	event.window = window->id;
	event.data1 = mode;
	event.data2 = reason;
	event.down = on ? 1 : 0;
	btrcGtkPush(&event, NULL);
}

static void onToplevelState(GObject* object, GParamSpec* property, gpointer data) {
	BtrcShimWindow* window = data;
	(void)property;
	GdkToplevelState state = gdk_toplevel_get_state(GDK_TOPLEVEL(object));
	bool minimized = (state & GDK_TOPLEVEL_STATE_MINIMIZED) != 0;
	if (minimized != window->minimized) {
		window->minimized = minimized;
		btrcGtkPushWindow(window, minimized ? BTRC_SHIM_EVENT_WINDOW_MINIMIZED : BTRC_SHIM_EVENT_WINDOW_RESTORED);
	}
	if ((state & GDK_TOPLEVEL_STATE_FOCUSED) == 0 && !gtk_window_is_active(GTK_WINDOW(window->window))) { btrcWaylandModesFocusLost(window->modes); }
	bool fullScreen = (state & GDK_TOPLEVEL_STATE_FULLSCREEN) != 0;
	if (fullScreen != window->fullScreen) {
		window->fullScreen = fullScreen;
		pushMode(window, BTRC_SHIM_WINDOW_MODE_FULL_SCREEN, fullScreen, window->fullScreenAsked ? BTRC_SHIM_WINDOW_MODE_REQUESTED : BTRC_SHIM_WINDOW_MODE_USER);
		window->fullScreenAsked = false;
	}
}

static void onShortcutsInhibited(GObject* object, GParamSpec* property, gpointer data) {
	BtrcShimWindow* window = data;
	(void)property;
	gboolean inhibited = FALSE;
	g_object_get(object, "shortcuts-inhibited", &inhibited, NULL);
	if ((bool)inhibited == window->keyboardGrab) { return; }
	window->keyboardGrab = inhibited;
	/* The compositor ends an inhibition when the window loses the keyboard. */
	bool focused = (gdk_toplevel_get_state(GDK_TOPLEVEL(object)) & GDK_TOPLEVEL_STATE_FOCUSED) != 0;
	int reason = window->keyboardGrabAsked ? BTRC_SHIM_WINDOW_MODE_REQUESTED : (!inhibited && !focused ? BTRC_SHIM_WINDOW_MODE_FOCUS_LOST : BTRC_SHIM_WINDOW_MODE_USER);
	pushMode(window, BTRC_SHIM_WINDOW_MODE_KEYBOARD_GRAB, inhibited, reason);
	window->keyboardGrabAsked = false;
}

static void modeChanged(void* owner, int mode, bool on, int reason) { pushMode(owner, mode, on, reason); }

static void heldPointerMoved(void* owner, double dx, double dy) {
	BtrcShimWindow* window = owner;
	BtrcShimEvent event = {0};
	event.type = BTRC_SHIM_EVENT_POINTER_MOTION_RELATIVE;
	event.window = window->id;
	event.x = (float)dx;
	event.y = (float)dy;
	event.modifiers = modifiers;
	event.timestampNs = btrcShimTicksNS();
	btrcGtkPush(&event, NULL);
}

static bool windowActive(void* owner) {
	BtrcShimWindow* window = owner;
	return gtk_window_is_active(GTK_WINDOW(window->window)) || toplevelFocused(window);
}

/* The program's cursor, unless the pointer is held: then it waits. */
static void showCursor(BtrcShimWindow* window, GdkCursor* cursor) {
	if (!window->pointerHidden) {
		gtk_widget_set_cursor(window->content, cursor);
		return;
	}
	g_clear_object(&window->heldCursor);
	window->heldCursor = cursor != NULL ? g_object_ref(cursor) : NULL;
}

static void hidePointer(void* owner, bool hidden) {
	BtrcShimWindow* window = owner;
	if (hidden == window->pointerHidden) { return; }
	if (hidden) {
		GdkCursor* current = gtk_widget_get_cursor(window->content);
		window->heldCursor = current != NULL ? g_object_ref(current) : NULL;
		window->pointerHidden = true;
		gtk_widget_set_cursor_from_name(window->content, "none");
		return;
	}
	window->pointerHidden = false;
	gtk_widget_set_cursor(window->content, window->heldCursor);
	g_clear_object(&window->heldCursor);
}

static void onScale(GObject* object, GParamSpec* property, gpointer data) {
	(void)object;
	(void)property;
	btrcGtkPushWindow(data, BTRC_SHIM_EVENT_WINDOW_DISPLAY_SCALE_CHANGED);
	btrcGtkPushWindow(data, BTRC_SHIM_EVENT_WINDOW_PIXEL_SIZE_CHANGED);
	btrcGtkPlaceSurface(data);
	btrcGtkLinkDisplay(data);
}

static void syncChromeFromAllocation(BtrcShimWindow* window) {
	int winW = gtk_widget_get_width(window->window);
	int winH = gtk_widget_get_height(window->window);
	int contentW = gtk_widget_get_width(window->content);
	int contentH = gtk_widget_get_height(window->content);
	if (winW > 0 && winH > 0 && contentW > 0 && contentH > 0) {
		int cw = winW - contentW;
		int ch = winH - contentH;
		window->chromeWidth = cw > 0 ? cw : 0;
		window->chromeHeight = ch > 0 ? ch : 0;
		window->chromeMeasured = true;
	}
}

static void onMap(GtkWidget* content, gpointer data) {
	BtrcShimWindow* window = data;
	(void)content;
	window->mapped = true;
	syncChromeFromAllocation(window);
	btrcGtkPlaceSurface(window);
	btrcGtkPushWindow(window, BTRC_SHIM_EVENT_WINDOW_SHOWN);
	btrcGtkPushWindow(window, BTRC_SHIM_EVENT_WINDOW_EXPOSED);
}

static void onUnmap(GtkWidget* content, gpointer data) {
	BtrcShimWindow* window = data;
	(void)content;
	window->mapped = false;
	btrcGtkPlaceSurface(window);
	btrcGtkPushWindow(window, BTRC_SHIM_EVENT_WINDOW_HIDDEN);
}

static void onResize(GtkWidget* content, int width, int height, gpointer data) {
	BtrcShimWindow* window = data;
	(void)content;
	if (width <= 0 || height <= 0) { return; }
	syncChromeFromAllocation(window);
	bool changed = width != window->width || height != window->height;
	window->width = width;
	window->height = height;
	btrcGtkPlaceSurface(window);
	if (!changed) { return; }
	btrcGtkPushWindow(window, BTRC_SHIM_EVENT_WINDOW_RESIZED);
	btrcGtkPushWindow(window, BTRC_SHIM_EVENT_WINDOW_PIXEL_SIZE_CHANGED);
	btrcGtkPushWindow(window, BTRC_SHIM_EVENT_WINDOW_EXPOSED);
	if (liveResize != NULL) { liveResize(window->id, width, height); }
}

static void pushPointer(BtrcShimWindow* window, unsigned int type, double x, double y, unsigned int button, int down, unsigned int clicks) {
	/* A held pointer moves only as relative motion. */
	if (type == BTRC_SHIM_EVENT_MOUSE_MOTION && btrcWaylandModesActive(window->modes, BTRC_SHIM_WINDOW_MODE_POINTER_LOCK)) { return; }
	BtrcShimEvent event = {0};
	event.type = type;
	event.window = window->id;
	event.x = (float)x;
	event.y = (float)y;
	event.button = button;
	event.down = down;
	event.clicks = clicks;
	event.modifiers = modifiers;
	event.timestampNs = btrcShimTicksNS();
	btrcGtkPush(&event, NULL);
}

static void onEnter(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	btrcGtkPushWindow(data, BTRC_SHIM_EVENT_WINDOW_MOUSE_ENTER);
	pushPointer(data, BTRC_SHIM_EVENT_MOUSE_MOTION, x, y, 0, 0, 0);
}

static void onLeave(GtkEventControllerMotion* controller, gpointer data) {
	(void)controller;
	btrcGtkPushWindow(data, BTRC_SHIM_EVENT_WINDOW_MOUSE_LEAVE);
}

static void onMotion(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	pushPointer(data, BTRC_SHIM_EVENT_MOUSE_MOTION, x, y, 0, 0, 0);
}

static void onPressed(GtkGestureClick* gesture, int presses, double x, double y, gpointer data) {
	BtrcShimWindow* window = data;
	observeModifiers(GTK_EVENT_CONTROLLER(gesture));
	gtk_widget_grab_focus(window->content);
	pushPointer(window, BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN, x, y, gtk_gesture_single_get_current_button(GTK_GESTURE_SINGLE(gesture)), 1, (unsigned int)presses);
}

static void onReleased(GtkGestureClick* gesture, int presses, double x, double y, gpointer data) {
	observeModifiers(GTK_EVENT_CONTROLLER(gesture));
	pushPointer(data, BTRC_SHIM_EVENT_MOUSE_BUTTON_UP, x, y, gtk_gesture_single_get_current_button(GTK_GESTURE_SINGLE(gesture)), 0, (unsigned int)presses);
}

/* GTK scrolls down with a positive dy; the shim's wheel is positive away
 * from the user. A scroll event carries no position: the wheel turns where
 * the pointer was last seen. A touchpad's own scrolling arrives in points,
 * between a begin and an end, and its momentum follows (KineticScroll.h). */
static void pushScroll(BtrcShimWindow* window, double dx, double dy, bool precise, int phase, int momentum) {
	BtrcShimEvent event = {0};
	event.type = BTRC_SHIM_EVENT_MOUSE_WHEEL;
	event.window = window->id;
	event.x = (float)window->pointerX;
	event.y = (float)window->pointerY;
	event.wheelX = (float)dx;
	event.wheelY = (float)dy;
	event.modifiers = modifiers;
	event.data1 = precise ? 1 : 0;
	event.data2 = BTRC_SHIM_SCROLL_PHASES(phase, momentum);
	event.timestampNs = btrcShimTicksNS();
	btrcGtkPush(&event, NULL);
}

static double seconds(void) { return (double)btrcShimTicksNS() / 1e9; }

/* Momentum stops where new fingers touch down; it owes its end first. */
static void stopMomentum(BtrcShimWindow* window) {
	if (window->kineticTick != 0) {
		gtk_widget_remove_tick_callback(window->content, window->kineticTick);
		window->kineticTick = 0;
	}
	if (btrcKineticStop(&window->kinetic)) { pushScroll(window, 0.0, 0.0, true, BTRC_SHIM_SCROLL_NONE, BTRC_SHIM_SCROLL_ENDED); }
}

/* One step of momentum a frame, at the frame clock's time. */
static gboolean onKineticTick(GtkWidget* widget, GdkFrameClock* clock, gpointer data) {
	BtrcShimWindow* window = data;
	(void)widget;
	double dx = 0.0;
	double dy = 0.0;
	int phase = btrcKineticStep(&window->kinetic, (double)gdk_frame_clock_get_frame_time(clock) / 1e6, &dx, &dy);
	if (phase != 0) { pushScroll(window, dx, dy, true, BTRC_SHIM_SCROLL_NONE, phase); }
	if (btrcKineticActive(&window->kinetic)) { return G_SOURCE_CONTINUE; }
	window->kineticTick = 0;
	return G_SOURCE_REMOVE;
}

/* GTK begins and ends a wheel's turns too, after a pause: only a scroll in
 * points, a touchpad's, has phases and momentum. */
static void onScrollBegin(GtkEventControllerScroll* controller, gpointer data) {
	BtrcShimWindow* window = data;
	GdkEvent* event = gtk_event_controller_get_current_event(GTK_EVENT_CONTROLLER(controller));
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	stopMomentum(window);
	if (event == NULL || gdk_event_get_event_type(event) != GDK_SCROLL || gdk_scroll_event_get_unit(event) != GDK_SCROLL_UNIT_SURFACE) { return; }
	window->scrolling = true;
	window->lifted = false;
	btrcKineticBegin(&window->kinetic);
	pushScroll(window, 0.0, 0.0, true, BTRC_SHIM_SCROLL_BEGAN, BTRC_SHIM_SCROLL_NONE);
}

static void onScrollEnd(GtkEventControllerScroll* controller, gpointer data) {
	BtrcShimWindow* window = data;
	(void)controller;
	if (!window->scrolling) { return; }
	window->scrolling = false;
	window->lifted = true;
	pushScroll(window, 0.0, 0.0, true, BTRC_SHIM_SCROLL_ENDED, BTRC_SHIM_SCROLL_NONE);
}

/* GTK's velocity at the lift, in points a second. */
static void onDecelerate(GtkEventControllerScroll* controller, double velocityX, double velocityY, gpointer data) {
	BtrcShimWindow* window = data;
	(void)controller;
	if (!window->scrolling && !window->lifted) { return; }
	window->lifted = false;
	if (!btrcKineticRelease(&window->kinetic, seconds(), true, velocityX, -velocityY)) { return; }
	window->kinetic.last = (double)gdk_frame_clock_get_frame_time(gtk_widget_get_frame_clock(window->content)) / 1e6;
	if (window->kineticTick == 0) { window->kineticTick = gtk_widget_add_tick_callback(window->content, onKineticTick, window, NULL); }
}

static gboolean onScroll(GtkEventControllerScroll* controller, double dx, double dy, gpointer data) {
	BtrcShimWindow* window = data;
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	bool precise = gtk_event_controller_scroll_get_unit(controller) == GDK_SCROLL_UNIT_SURFACE;
	if (!window->scrolling) { stopMomentum(window); }
	pushScroll(window, dx, -dy, precise, window->scrolling ? BTRC_SHIM_SCROLL_CHANGED : BTRC_SHIM_SCROLL_NONE, BTRC_SHIM_SCROLL_NONE);
	return TRUE;
}

/* A touchpad's swipe, pinch and hold, as BTRC_SHIM_EVENT_TOUCH_GESTURE
 * reports them: from where the pointer is, with the swipe's travel, the
 * pinch's scale and its rotation counterclockwise, all from the beginning. */
static gboolean onTouchpad(GtkEventControllerLegacy* controller, GdkEvent* event, gpointer data) {
	BtrcShimWindow* window = data;
	(void)controller;
	GdkEventType type = gdk_event_get_event_type(event);
	unsigned int kind = type == GDK_TOUCHPAD_SWIPE ? 1u : type == GDK_TOUCHPAD_PINCH ? 2u : type == GDK_TOUCHPAD_HOLD ? 3u : 0u;
	if (kind == 0u) { return FALSE; }
	BtrcShimEvent* gesture = &window->gesture;
	GdkTouchpadGesturePhase phase = gdk_touchpad_event_get_gesture_phase(event);
	if (phase == GDK_TOUCHPAD_GESTURE_PHASE_BEGIN) {
		memset(gesture, 0, sizeof *gesture);
		gesture->type = BTRC_SHIM_EVENT_TOUCH_GESTURE;
		gesture->window = window->id;
		gesture->gestureKind = kind;
		gesture->gestureFingers = gdk_touchpad_event_get_n_fingers(event);
		gesture->gestureScale = 1.0;
		gesture->x = (float)window->pointerX;
		gesture->y = (float)window->pointerY;
		gesture->touchWidth = window->width;
		gesture->touchHeight = window->height;
	} else if (gesture->gestureKind != kind) {
		return TRUE;
	}
	gesture->gesturePhase = phase == GDK_TOUCHPAD_GESTURE_PHASE_BEGIN ? 1u : phase == GDK_TOUCHPAD_GESTURE_PHASE_UPDATE ? 2u : phase == GDK_TOUCHPAD_GESTURE_PHASE_END ? 3u : 4u;
	if (kind != 3u && phase == GDK_TOUCHPAD_GESTURE_PHASE_UPDATE) {
		double dx = 0.0;
		double dy = 0.0;
		gdk_touchpad_event_get_deltas(event, &dx, &dy);
		gesture->gestureX += dx;
		gesture->gestureY += dy;
	}
	/* GDK turns clockwise in radians. */
	if (kind == 2u && phase == GDK_TOUCHPAD_GESTURE_PHASE_UPDATE) {
		gesture->gestureScale = gdk_touchpad_event_get_pinch_scale(event);
		gesture->gestureRotation -= gdk_touchpad_event_get_pinch_angle_delta(event);
	}
	gesture->modifiers = modifiersOf(gdk_event_get_modifier_state(event));
	gesture->touchTime = seconds();
	gesture->timestampNs = btrcShimTicksNS();
	btrcGtkPush(gesture, NULL);
	if (gesture->gesturePhase >= 3u) { gesture->gestureKind = 0u; }
	return TRUE;
}

static unsigned int keyOf(guint keyval) {
	switch (keyval) {
	case GDK_KEY_Escape: return BTRC_SHIM_KEY_ESCAPE;
	case GDK_KEY_Return: return BTRC_SHIM_KEY_RETURN;
	case GDK_KEY_KP_Enter: return BTRC_SHIM_KEY_KP_ENTER;
	case GDK_KEY_space: return BTRC_SHIM_KEY_SPACE;
	case GDK_KEY_Left: return BTRC_SHIM_KEY_LEFT;
	case GDK_KEY_Right: return BTRC_SHIM_KEY_RIGHT;
	case GDK_KEY_Up: return BTRC_SHIM_KEY_UP;
	case GDK_KEY_Down: return BTRC_SHIM_KEY_DOWN;
	case GDK_KEY_Tab:
	case GDK_KEY_ISO_Left_Tab: return BTRC_SHIM_KEY_TAB;
	case GDK_KEY_BackSpace: return BTRC_SHIM_KEY_BACKSPACE;
	case GDK_KEY_Delete: return BTRC_SHIM_KEY_DELETE;
	case GDK_KEY_Home: return BTRC_SHIM_KEY_HOME;
	case GDK_KEY_End: return BTRC_SHIM_KEY_END;
	case GDK_KEY_Shift_L: return BTRC_SHIM_KEY_LSHIFT;
	case GDK_KEY_Shift_R: return BTRC_SHIM_KEY_RSHIFT;
	case GDK_KEY_Alt_L: return BTRC_SHIM_KEY_LALT;
	case GDK_KEY_Alt_R: return BTRC_SHIM_KEY_RALT;
	case GDK_KEY_Page_Up: return BTRC_SHIM_KEY_PAGE_UP;
	case GDK_KEY_Page_Down: return BTRC_SHIM_KEY_PAGE_DOWN;
	case GDK_KEY_F10: return BTRC_SHIM_KEY_F10;
	case GDK_KEY_Menu: return BTRC_SHIM_KEY_MENU;
	case GDK_KEY_a: return BTRC_SHIM_KEY_A;
	case GDK_KEY_c: return BTRC_SHIM_KEY_C;
	case GDK_KEY_v: return BTRC_SHIM_KEY_V;
	default: return BTRC_SHIM_KEY_UNKNOWN;
	}
}

static unsigned int scancodeOf(guint lower) {
	if ((lower >= GDK_KEY_a && lower <= GDK_KEY_z) || lower == GDK_KEY_bracketleft || lower == GDK_KEY_bracketright) { return lower; }
	if (lower == GDK_KEY_BackSpace) { return BTRC_SHIM_SCANCODE_BACKSPACE; }
	if (lower == GDK_KEY_Left) { return BTRC_SHIM_SCANCODE_LEFT; }
	if (lower == GDK_KEY_End) { return BTRC_SHIM_SCANCODE_END; }
	return 0;
}

/* Letters and brackets are named by the key a person pressed, whatever the
 * layout's shift level made of it. */
static void pushKey(BtrcShimWindow* window, GtkEventController* controller, guint keyval, guint keycode, GdkModifierType state, int down) {
	BtrcShimEvent event = {0};
	guint lower = gdk_keyval_to_lower(keyval);
	GdkEvent* current = gtk_event_controller_get_current_event(controller);
	if (current != NULL) {
		guint unshifted = 0;
		GdkDisplay* display = gtk_widget_get_display(window->window);
		if (gdk_display_translate_key(display, keycode, 0, gdk_key_event_get_layout(current), &unshifted, NULL, NULL, NULL)) {
			guint base = gdk_keyval_to_lower(unshifted);
			if (scancodeOf(base) != 0) { lower = base; }
		}
	}
	modifiers = modifiersOf(state);
	event.type = down ? BTRC_SHIM_EVENT_KEY_DOWN : BTRC_SHIM_EVENT_KEY_UP;
	event.window = window->id;
	event.key = keyOf(lower);
	event.scancode = scancodeOf(lower);
	if (keycode != 0) {
		event.physicalSet = BTRC_SHIM_PHYSICAL_XKB;
		event.physicalCode = keycode;
	}
	event.modifiers = modifiers;
	event.down = down;
	event.timestampNs = btrcShimTicksNS();
	btrcGtkPush(&event, NULL);
}

/* Every key the controls leave is queued as a key and then offered to the
 * input method, whose text follows it in the queue. */
/* A content dialog (Views.c) shown in the window has its keys, Escape
 * among them: the window takes no input meanwhile. */
static bool dialogShown(BtrcShimWindow* window) { return adw_window_get_visible_dialog(ADW_WINDOW(window->window)) != NULL; }

static gboolean onKeyPressed(GtkEventControllerKey* controller, guint keyval, guint keycode, GdkModifierType state, gpointer data) {
	BtrcShimWindow* window = data;
	arrivals++;
	if (dialogShown(window)) { return FALSE; }
	pushKey(window, GTK_EVENT_CONTROLLER(controller), keyval, keycode, state, 1);
	GdkEvent* event = gtk_event_controller_get_current_event(GTK_EVENT_CONTROLLER(controller));
	if (event != NULL && !gtk_im_context_filter_keypress(window->input, event)) {
		gunichar character = gdk_keyval_to_unicode(keyval);
		if (character >= 0x20u && character != 0x7fu && (state & (GDK_CONTROL_MASK | GDK_ALT_MASK | GDK_SUPER_MASK)) == 0) {
			char text[8] = {0};
			g_unichar_to_utf8(character, text);
			BtrcShimEvent typed = {0};
			typed.type = BTRC_SHIM_EVENT_TEXT_INPUT;
			typed.window = window->id;
			btrcGtkPush(&typed, text);
		}
	}
	return TRUE;
}

static void onKeyReleased(GtkEventControllerKey* controller, guint keyval, guint keycode, GdkModifierType state, gpointer data) {
	BtrcShimWindow* window = data;
	if (dialogShown(window)) { return; }
	pushKey(window, GTK_EVENT_CONTROLLER(controller), keyval, keycode, state, 0);
	GdkEvent* event = gtk_event_controller_get_current_event(GTK_EVENT_CONTROLLER(controller));
	if (event != NULL) { gtk_im_context_filter_keypress(window->input, event); }
}

static void onCommit(GtkIMContext* input, const char* text, gpointer data) {
	BtrcShimWindow* window = data;
	BtrcShimEvent event = {0};
	(void)input;
	event.type = BTRC_SHIM_EVENT_TEXT_INPUT;
	event.window = window->id;
	btrcGtkPush(&event, text);
}

static void onPreedit(GtkIMContext* input, gpointer data) {
	BtrcShimWindow* window = data;
	BtrcShimEvent event = {0};
	char* text = NULL;
	int cursor = 0;
	gtk_im_context_get_preedit_string(input, &text, NULL, &cursor);
	event.type = BTRC_SHIM_EVENT_TEXT_EDITING;
	event.window = window->id;
	event.data1 = cursor;
	event.data2 = 0;
	btrcGtkPush(&event, text == NULL ? "" : text);
	g_free(text);
}

/* Everything the window is sent, seen before any widget handles it. These
 * only observe: they count arrivals and remember where the pointer is over
 * the content, for the automation hooks. */
static gboolean onAnyEvent(GtkEventControllerLegacy* controller, GdkEvent* event, gpointer data) {
	(void)controller;
	(void)event;
	(void)data;
	arrivals++;
	return FALSE;
}

static void observePointer(BtrcShimWindow* window, double x, double y) {
	graphene_point_t point = GRAPHENE_POINT_INIT((float)x, (float)y);
	graphene_point_t local;
	arrivals++;
	if (!gtk_widget_compute_point(window->window, window->content, &point, &local)) {
		window->pointerInside = false;
		return;
	}
	/* GTK's transform works in floats: put the point back on the 1/256 of a
	 * point that Wayland positions are given in, so that a whole position
	 * reads back whole. */
	window->pointerX = round(local.x * 256.0) / 256.0;
	window->pointerY = round(local.y * 256.0) / 256.0;
	window->pointerInside = local.x >= 0.0f && local.y >= 0.0f && local.x < (float)gtk_widget_get_width(window->content) && local.y < (float)gtk_widget_get_height(window->content);
}

static void onObservedEnter(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	(void)controller;
	observePointer(data, x, y);
}

static void onObservedMotion(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	(void)controller;
	observePointer(data, x, y);
}

static void onObservedLeave(GtkEventControllerMotion* controller, gpointer data) {
	BtrcShimWindow* window = data;
	(void)controller;
	arrivals++;
	window->pointerInside = false;
}

/* The window's background is clear where no control covers the drawn
 * content, which lies on a surface below it. A level bar is a capacity:
 * the theme's success, warning and error colours from its levels. */
static const char* const style =
	"window.btrc-surface, window.btrc-surface > .btrc-content { background: transparent; }"
	"window.btrc-surface .btrc-canvas { background: transparent; }"
	"levelbar block.btrc-normal { background-color: var(--success-bg-color, #2ec27e); }"
	"levelbar block.btrc-warning { background-color: var(--warning-bg-color, #e5a50a); }"
	"levelbar block.btrc-critical { background-color: var(--error-bg-color, #e01b24); }"
	"button.btrc-transparent { background: none; border-color: transparent; box-shadow: none; outline-color: transparent; }";

bool btrcShimInit(void) {
	if (ready) { return true; }
	if (!gtk_init_check()) {
		btrcGtkFail("GTK cannot open a display");
		return false;
	}
	adw_init();
	mainThread = g_thread_self();
	GtkCssProvider* provider = gtk_css_provider_new();
	gtk_css_provider_load_from_string(provider, style);
	gtk_style_context_add_provider_for_display(gdk_display_get_default(), GTK_STYLE_PROVIDER(provider), GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
	g_object_unref(provider);
	ready = true;
	return true;
}

const char* btrcShimError(void) { return failure; }

/* libadwaita has one colour scheme for the whole application. */
void btrcShimSetDarkAppearance(bool dark) {
	if (!ready) { return; }
	adw_style_manager_set_color_scheme(adw_style_manager_get_default(), dark ? ADW_COLOR_SCHEME_FORCE_DARK : ADW_COLOR_SCHEME_FORCE_LIGHT);
}

void btrcShimWindowSetDarkAppearance(BtrcShimWindow* window, bool dark) {
	(void)window;
	btrcShimSetDarkAppearance(dark);
}

void btrcShimWindowInheritAppearance(BtrcShimWindow* window) {
	(void)window;
	if (ready) { adw_style_manager_set_color_scheme(adw_style_manager_get_default(), ADW_COLOR_SCHEME_DEFAULT); }
}

void btrcShimSetLiveResizeCallback(BtrcShimLiveResizeFn callback) { liveResize = callback; }

bool btrcShimIsMainThread(void) { return mainThread == NULL || g_thread_self() == mainThread; }

unsigned long long btrcShimTicksNS(void) { return (unsigned long long)g_get_monotonic_time() * 1000ULL; }

BtrcShimWindow* btrcShimWindowCreate(const char* title, int width, int height) {
	BtrcShimWindow* window = calloc(1, sizeof *window);
	if (window == NULL) {
		btrcGtkFail("out of memory");
		return NULL;
	}
	window->id = nextWindowId++;
	window->width = width;
	window->height = height;
	window->window = adw_window_new();
	/* An Adwaita window asks for 360 by 200 unless told otherwise: the
	 * content's own minimum governs here. */
	gtk_widget_set_size_request(window->window, 1, 1);
	gtk_widget_add_css_class(window->window, "btrc-surface");
	gtk_window_set_title(GTK_WINDOW(window->window), title);
	GtkWidget* column = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
	gtk_widget_add_css_class(column, "btrc-content");
	window->header = adw_header_bar_new();
	gtk_box_append(GTK_BOX(column), window->header);
	window->content = btrcGtkCanvasNew();
	gtk_widget_add_css_class(window->content, "btrc-canvas");
	gtk_widget_set_hexpand(window->content, TRUE);
	gtk_widget_set_vexpand(window->content, TRUE);
	gtk_widget_set_focusable(window->content, TRUE);
	window->toasts = adw_toast_overlay_new();
	adw_toast_overlay_set_child(ADW_TOAST_OVERLAY(window->toasts), window->content);
	gtk_widget_set_vexpand(window->toasts, TRUE);
	gtk_box_append(GTK_BOX(column), window->toasts);
	adw_window_set_content(ADW_WINDOW(window->window), column);
	g_signal_connect(window->window, "close-request", G_CALLBACK(onCloseRequest), window);
	g_signal_connect(window->window, "notify::is-active", G_CALLBACK(onActive), window);
	g_signal_connect(window->window, "notify::scale-factor", G_CALLBACK(onScale), window);
	g_signal_connect(window->content, "map", G_CALLBACK(onMap), window);
	g_signal_connect(window->content, "unmap", G_CALLBACK(onUnmap), window);
	g_signal_connect(window->content, "resized", G_CALLBACK(onResize), window);
	GtkEventController* motion = gtk_event_controller_motion_new();
	g_signal_connect(motion, "enter", G_CALLBACK(onEnter), window);
	g_signal_connect(motion, "leave", G_CALLBACK(onLeave), window);
	g_signal_connect(motion, "motion", G_CALLBACK(onMotion), window);
	gtk_widget_add_controller(window->content, motion);
	GtkGesture* click = gtk_gesture_click_new();
	gtk_gesture_single_set_button(GTK_GESTURE_SINGLE(click), 0);
	g_signal_connect(click, "pressed", G_CALLBACK(onPressed), window);
	g_signal_connect(click, "released", G_CALLBACK(onReleased), window);
	gtk_widget_add_controller(window->content, GTK_EVENT_CONTROLLER(click));
	GtkEventController* scroll = gtk_event_controller_scroll_new(GTK_EVENT_CONTROLLER_SCROLL_BOTH_AXES | GTK_EVENT_CONTROLLER_SCROLL_KINETIC);
	g_signal_connect(scroll, "scroll", G_CALLBACK(onScroll), window);
	g_signal_connect(scroll, "scroll-begin", G_CALLBACK(onScrollBegin), window);
	g_signal_connect(scroll, "scroll-end", G_CALLBACK(onScrollEnd), window);
	g_signal_connect(scroll, "decelerate", G_CALLBACK(onDecelerate), window);
	gtk_widget_add_controller(window->content, scroll);
	GtkEventController* touchpad = gtk_event_controller_legacy_new();
	g_signal_connect(touchpad, "event", G_CALLBACK(onTouchpad), window);
	gtk_widget_add_controller(window->content, touchpad);
	window->keys = gtk_event_controller_key_new();
	g_signal_connect(window->keys, "key-pressed", G_CALLBACK(onKeyPressed), window);
	g_signal_connect(window->keys, "key-released", G_CALLBACK(onKeyReleased), window);
	gtk_widget_add_controller(window->window, window->keys);
	GtkEventController* every = gtk_event_controller_legacy_new();
	gtk_event_controller_set_propagation_phase(every, GTK_PHASE_CAPTURE);
	g_signal_connect(every, "event", G_CALLBACK(onAnyEvent), window);
	gtk_widget_add_controller(window->window, every);
	GtkEventController* watched = gtk_event_controller_motion_new();
	gtk_event_controller_set_propagation_phase(watched, GTK_PHASE_CAPTURE);
	g_signal_connect(watched, "enter", G_CALLBACK(onObservedEnter), window);
	g_signal_connect(watched, "motion", G_CALLBACK(onObservedMotion), window);
	g_signal_connect(watched, "leave", G_CALLBACK(onObservedLeave), window);
	gtk_widget_add_controller(window->window, watched);
	window->input = gtk_im_multicontext_new();
	g_signal_connect(window->input, "commit", G_CALLBACK(onCommit), window);
	g_signal_connect(window->input, "preedit-changed", G_CALLBACK(onPreedit), window);
	gtk_widget_realize(window->window);
	btrcShimWindowSetSize(window, width, height);
	gtk_im_context_set_client_widget(window->input, window->content);
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	g_signal_connect(surface, "notify::state", G_CALLBACK(onToplevelState), window);
	g_signal_connect(surface, "notify::shortcuts-inhibited", G_CALLBACK(onShortcutsInhibited), window);
#ifdef GDK_WINDOWING_WAYLAND
	GdkDisplay* display = gtk_widget_get_display(window->window);
	if (GDK_IS_WAYLAND_DISPLAY(display)) {
		BtrcWaylandModeHost host = {.owner = window, .changed = modeChanged, .moved = heldPointerMoved, .active = windowActive, .hidePointer = hidePointer};
		window->modes = btrcWaylandModesNew(gdk_wayland_display_get_wl_display(display), host);
	}
#endif
	windows = g_list_prepend(windows, window);
	btrcGtkAttachMenuBar(window);
	return window;
}

void btrcShimWindowDestroy(BtrcShimWindow* window) {
	if (window == NULL) { return; }
	windows = g_list_remove(windows, window);
	btrcGtkForgetWindowMenus(window);
	window->linked = false;
	if (window->tick != 0) { gtk_widget_remove_tick_callback(window->content, window->tick); }
	window->tick = 0;
	if (window->kineticTick != 0) { gtk_widget_remove_tick_callback(window->content, window->kineticTick); }
	g_signal_handlers_disconnect_by_data(window->window, window);
	g_signal_handlers_disconnect_by_data(window->content, window);
	g_signal_handlers_disconnect_by_data(window->input, window);
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	if (surface != NULL) {
		g_signal_handlers_disconnect_by_data(surface, window);
		if (window->keyboardGrab) { gdk_toplevel_restore_system_shortcuts(GDK_TOPLEVEL(surface)); }
	}
	btrcWaylandModesFree(window->modes);
	g_clear_object(&window->heldCursor);
	/* Controls still in the window leave it first: none keeps a pointer to it. */
	btrcShimWindowBeginPlacement(window);
	btrcShimWindowEndPlacement(window);
	btrcGtkDestroySurface(window);
	gtk_im_context_set_client_widget(window->input, NULL);
	g_object_unref(window->input);
	g_clear_object(&window->cursorPicture);
	free(window->picture);
	gtk_window_destroy(GTK_WINDOW(window->window));
	free(window);
}

unsigned int btrcShimWindowId(BtrcShimWindow* window) { return window == NULL ? 0u : window->id; }

bool btrcShimWindowShow(BtrcShimWindow* window) {
	gtk_window_present(GTK_WINDOW(window->window));
	return true;
}

/* A sheet is a dialog of its parent: modal, attached to it where the
 * desktop draws it so, and kept above it. */
bool btrcShimWindowPresentSheet(BtrcShimWindow* window, BtrcShimWindow* parent) {
	if (parent != NULL) {
		gtk_window_set_transient_for(GTK_WINDOW(window->window), GTK_WINDOW(parent->window));
		gtk_window_set_modal(GTK_WINDOW(window->window), TRUE);
	}
	gtk_window_present(GTK_WINDOW(window->window));
	return true;
}

bool btrcShimWindowHide(BtrcShimWindow* window) {
	gtk_widget_set_visible(window->window, FALSE);
	return true;
}

bool btrcShimWindowIsHidden(BtrcShimWindow* window) { return !gtk_widget_get_visible(window->window); }

bool btrcShimWindowIsMinimized(BtrcShimWindow* window) { return window->minimized; }

void btrcShimWindowSetTitle(BtrcShimWindow* window, const char* title) { gtk_window_set_title(GTK_WINDOW(window->window), title); }

static void measureChrome(BtrcShimWindow* window, int width, int height, int* chromeWidth, int* chromeHeight) {
	bool isMapped = window->mapped || gtk_widget_get_mapped(window->window);
	if (isMapped) {
		/* Never mutate gtk_widget_set_size_request on a live mapped surface:
		 * probing huge sizes on Wayland/AdwWindow blanks the mapped surface. */
		syncChromeFromAllocation(window);
		if (!window->chromeMeasured) {
			int headerMin = 0;
			int headerNat = 0;
			gtk_widget_measure(window->header, GTK_ORIENTATION_VERTICAL, -1, &headerMin, &headerNat, NULL, NULL);
			window->chromeWidth = 0;
			window->chromeHeight = headerNat > headerMin ? headerNat : headerMin;
			window->chromeMeasured = true;
		}
	} else if (!window->chromeMeasured) {
		int probeW = width > 512 ? width : 512;
		int probeH = height > 512 ? height : 512;
		if (probeW < window->minimumWidth) { probeW = window->minimumWidth; }
		if (probeH < window->minimumHeight) { probeH = window->minimumHeight; }
		int probedW = 0;
		int probedH = 0;
		gtk_widget_set_size_request(window->content, probeW, probeH);
		gtk_widget_measure(window->window, GTK_ORIENTATION_HORIZONTAL, -1, &probedW, NULL, NULL, NULL);
		gtk_widget_measure(window->window, GTK_ORIENTATION_VERTICAL, -1, &probedH, NULL, NULL, NULL);
		gtk_widget_set_size_request(window->content, window->minimumWidth, window->minimumHeight);
		int cw = probedW - probeW;
		int ch = probedH - probeH;
		window->chromeWidth = cw > 0 ? cw : 0;
		window->chromeHeight = ch > 0 ? ch : 0;
		window->chromeMeasured = true;
	}
	*chromeWidth = window->chromeWidth;
	*chromeHeight = window->chromeHeight;
}

/* The size asked for is the content's. The window adds its header bar and,
 * where the display does not composite, its drawn border. On a mapped window
 * we compute chrome from the live widget allocation without probing the
 * content's size request, and keep cached dimensions synced to the actual
 * compositor-allocated content size. */
void btrcShimWindowSetSize(BtrcShimWindow* window, int width, int height) {
	if (window == NULL || width <= 0 || height <= 0) { return; }
	int chromeWidth = 0;
	int chromeHeight = 0;
	measureChrome(window, width, height, &chromeWidth, &chromeHeight);
	bool isMapped = window->mapped || gtk_widget_get_mapped(window->window);
	gtk_window_set_default_size(GTK_WINDOW(window->window), width + chromeWidth, height + chromeHeight);
	if (isMapped) {
		int allocW = gtk_widget_get_width(window->content);
		int allocH = gtk_widget_get_height(window->content);
		if (allocW > 0 && allocH > 0) {
			window->width = allocW;
			window->height = allocH;
		}
	} else {
		window->width = width;
		window->height = height;
	}
}

void btrcShimWindowSetMinimumSize(BtrcShimWindow* window, int width, int height) {
	window->minimumWidth = width;
	window->minimumHeight = height;
	gtk_widget_set_size_request(window->content, width, height);
}

int btrcShimWindowWidth(BtrcShimWindow* window) { return window->width; }

int btrcShimWindowHeight(BtrcShimWindow* window) { return window->height; }

double btrcShimWindowPixelDensity(BtrcShimWindow* window) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	return surface == NULL ? 1.0 : gdk_surface_get_scale(surface);
}

int btrcShimWindowPixelWidth(BtrcShimWindow* window) { return (int)((double)window->width * btrcShimWindowPixelDensity(window) + 0.5); }

int btrcShimWindowPixelHeight(BtrcShimWindow* window) { return (int)((double)window->height * btrcShimWindowPixelDensity(window) + 0.5); }

static GdkMonitor* monitorOf(BtrcShimWindow* window) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	return surface == NULL ? NULL : gdk_display_get_monitor_at_surface(gtk_widget_get_display(window->window), surface);
}

int btrcShimWindowRefreshRateMillihertz(BtrcShimWindow* window) {
	GdkMonitor* monitor = monitorOf(window);
	int rate = monitor == NULL ? 0 : gdk_monitor_get_refresh_rate(monitor);
	return rate > 0 ? rate : 120000;
}

/* The monitor's place in the display's list, from one; zero when the
 * window is on none. */
long long btrcShimWindowDisplayId(BtrcShimWindow* window) {
	GdkMonitor* monitor = monitorOf(window);
	if (monitor == NULL) { return 0; }
	GListModel* monitors = gdk_display_get_monitors(gtk_widget_get_display(window->window));
	for (guint index = 0; index < g_list_model_get_n_items(monitors); index++) {
		GdkMonitor* candidate = g_list_model_get_item(monitors, index);
		g_object_unref(candidate);
		if (candidate == monitor) { return (long long)index + 1; }
	}
	return 0;
}

void btrcShimWindowSafeAreaInsets(BtrcShimWindow* window, double* top, double* bottom, double* left, double* right) {
	(void)window;
	if (top != NULL) { *top = 0.0; }
	if (bottom != NULL) { *bottom = 0.0; }
	if (left != NULL) { *left = 0.0; }
	if (right != NULL) { *right = 0.0; }
}

int btrcShimInputModality(void) { return 0; }

/* The display link. Once the window has its GPU surface, the frames'
 * thread beats it (../WaylandFrames.h): as the compositor shows each frame
 * while the surface presents, so the program draws the next with a whole
 * refresh to spare, and at the refresh rate while it presents nothing. GTK's
 * main loop does nothing for it. Before then, the window's frame clock
 * ticks at the monitor's rate. */
void btrcGtkDisplayFrame(BtrcShimWindow* window) {
	unsigned long long now = btrcShimTicksNS();
	int rate = __atomic_load_n(&window->frameRate, __ATOMIC_RELAXED);
	double density = 1.0;
	__atomic_load(&window->frameDensity, &density, __ATOMIC_RELAXED);
	BtrcShimEvent event = {0};
	event.type = BTRC_SHIM_EVENT_DISPLAY_FRAME;
	event.window = window->id;
	event.frameTimestampNs = now;
	event.frameTargetTimestampNs = now + (unsigned long long)(1e12 / (double)rate);
	event.frameRefreshRateMillihertz = rate;
	event.frameDisplayScale = density;
	event.frameSequence = __atomic_add_fetch(&window->frameSequence, 1ULL, __ATOMIC_RELAXED);
	event.timestampNs = now;
	btrcWaylandFramesWatch(window->frames);
	btrcGtkPush(&event, NULL);
}

static gboolean onTick(GtkWidget* widget, GdkFrameClock* clock, gpointer data) {
	(void)widget;
	(void)clock;
	btrcGtkDisplayFrame(data);
	return G_SOURCE_CONTINUE;
}

void btrcGtkLinkDisplay(BtrcShimWindow* window) {
	int rate = btrcShimWindowRefreshRateMillihertz(window);
	double density = btrcShimWindowPixelDensity(window);
	__atomic_store_n(&window->frameRate, rate > 0 ? rate : 120000, __ATOMIC_RELAXED);
	__atomic_store(&window->frameDensity, &density, __ATOMIC_RELAXED);
	bool ticking = window->linked && window->frames == NULL;
	if (ticking && window->tick == 0) { window->tick = gtk_widget_add_tick_callback(window->content, onTick, window, NULL); }
	if (!ticking && window->tick != 0) {
		gtk_widget_remove_tick_callback(window->content, window->tick);
		window->tick = 0;
	}
	btrcWaylandFramesSetPeriod(window->frames, window->linked ? (unsigned long long)(1e12 / (double)window->frameRate) : 0);
}

void btrcShimWindowSetDisplayFrameActive(BtrcShimWindow* window, bool active) {
	if (window == NULL || active == window->linked) { return; }
	window->linked = active;
	btrcGtkLinkDisplay(window);
}

static const char* cursorName(int cursor) {
	switch (cursor) {
	case BTRC_SHIM_CURSOR_TEXT: return "text";
	case BTRC_SHIM_CURSOR_POINTER: return "pointer";
	case BTRC_SHIM_CURSOR_CROSSHAIR: return "crosshair";
	case BTRC_SHIM_CURSOR_RESIZE_EW: return "ew-resize";
	case BTRC_SHIM_CURSOR_RESIZE_NS: return "ns-resize";
	case BTRC_SHIM_CURSOR_OPEN_HAND: return "grab";
	case BTRC_SHIM_CURSOR_CLOSED_HAND: return "grabbing";
	case BTRC_SHIM_CURSOR_RESIZE_NWSE: return "nwse-resize";
	case BTRC_SHIM_CURSOR_RESIZE_NESW: return "nesw-resize";
	case BTRC_SHIM_CURSOR_COPY: return "copy";
	case BTRC_SHIM_CURSOR_MOVE: return "move";
	case BTRC_SHIM_CURSOR_NOT_ALLOWED: return "not-allowed";
	case BTRC_SHIM_CURSOR_NONE: return "none";
	default: return "default";
	}
}

void btrcShimWindowSetCursor(BtrcShimWindow* window, int cursor) {
	g_clear_object(&window->cursorPicture);
	GdkCursor* named = gdk_cursor_new_from_name(cursorName(cursor), NULL);
	showCursor(window, named);
	g_clear_object(&named);
}

/* A picture cursor is drawn at its size in points, whatever the display's
 * scale: GDK asks for it at the size it shows it. */
static GdkTexture* cursorAtSize(GdkCursor* cursor, int size, double scale, int* width, int* height, int* hotX, int* hotY, gpointer data) {
	BtrcShimWindow* window = data;
	(void)cursor;
	(void)size;
	(void)scale;
	if (window->cursorPicture == NULL) { return NULL; }
	double points = window->cursorScale > 0.0 ? window->cursorScale : 1.0;
	*width = (int)ceil((double)gdk_texture_get_width(window->cursorPicture) / points);
	*height = (int)ceil((double)gdk_texture_get_height(window->cursorPicture) / points);
	*hotX = (int)((double)window->cursorHotX / points);
	*hotY = (int)((double)window->cursorHotY / points);
	return g_object_ref(window->cursorPicture);
}

bool btrcShimWindowSetPixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale) {
	if (rgba == NULL) {
		btrcShimWindowSetCursor(window, BTRC_SHIM_CURSOR_DEFAULT);
		return true;
	}
	if (width <= 0 || height <= 0 || width > 1024 || height > 1024) { return false; }
	GBytes* bytes = g_bytes_new(rgba, (gsize)width * (gsize)height * 4u);
	GdkTexture* texture = gdk_memory_texture_new(width, height, GDK_MEMORY_R8G8B8A8, bytes, (gsize)width * 4u);
	g_bytes_unref(bytes);
	g_clear_object(&window->cursorPicture);
	window->cursorPicture = texture;
	window->cursorScale = scale;
	window->cursorHotX = hotX;
	window->cursorHotY = hotY;
	GdkCursor* cursor = gdk_cursor_new_from_callback(cursorAtSize, window, NULL, NULL);
	showCursor(window, cursor);
	g_object_unref(cursor);
	return true;
}

/* Pointer lock is Wayland's pointer constraints, which GTK does not offer
 * its applications: the window asks the compositor itself, on GTK's
 * connection (WaylandModes.h). So does the keyboard grab on Wayland, so
 * that a grab the compositor never grants is answered as refused; on X11
 * GDK grabs the keyboard. */
bool btrcShimWindowSupportsMode(BtrcShimWindow* window, int mode) {
	if (mode == BTRC_SHIM_WINDOW_MODE_FULL_SCREEN) { return true; }
	if (window->modes != NULL) { return btrcWaylandModesSupports(window->modes, mode); }
	return mode == BTRC_SHIM_WINDOW_MODE_KEYBOARD_GRAB && !GDK_IS_WAYLAND_DISPLAY(gtk_widget_get_display(window->window));
}

static struct wl_surface* waylandSurface(BtrcShimWindow* window, struct wl_pointer** pointer, struct wl_seat** seat) {
	*pointer = NULL;
	*seat = NULL;
#ifdef GDK_WINDOWING_WAYLAND
	GdkSeat* gdkSeat = gdk_display_get_default_seat(gtk_widget_get_display(window->window));
	GdkDevice* device = gdkSeat != NULL ? gdk_seat_get_pointer(gdkSeat) : NULL;
	*pointer = device != NULL ? gdk_wayland_device_get_wl_pointer(device) : NULL;
	*seat = gdkSeat != NULL ? gdk_wayland_seat_get_wl_seat(gdkSeat) : NULL;
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	return surface != NULL && window->mapped ? gdk_wayland_surface_get_wl_surface(surface) : NULL;
#else
	(void)window;
	return NULL;
#endif
}

void btrcShimWindowRequestMode(BtrcShimWindow* window, int mode, bool on) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	if (mode == BTRC_SHIM_WINDOW_MODE_FULL_SCREEN) {
		if (on == window->fullScreen) { return; }
		window->fullScreenAsked = true;
		if (on) { gtk_window_fullscreen(GTK_WINDOW(window->window)); }
		else { gtk_window_unfullscreen(GTK_WINDOW(window->window)); }
	} else if (window->modes != NULL && btrcWaylandModesSupports(window->modes, mode)) {
		struct wl_pointer* pointer;
		struct wl_seat* seat;
		struct wl_surface* own = waylandSurface(window, &pointer, &seat);
		btrcWaylandModesRequest(window->modes, mode, on, own, pointer, seat);
	} else if (mode == BTRC_SHIM_WINDOW_MODE_KEYBOARD_GRAB && surface != NULL && btrcShimWindowSupportsMode(window, mode)) {
		if (on == window->keyboardGrab) { return; }
		window->keyboardGrabAsked = true;
		if (on) { gdk_toplevel_inhibit_system_shortcuts(GDK_TOPLEVEL(surface), NULL); }
		else { gdk_toplevel_restore_system_shortcuts(GDK_TOPLEVEL(surface)); }
	} else if (on) {
		pushMode(window, mode, false, BTRC_SHIM_WINDOW_MODE_REFUSED);
	}
}

bool btrcShimWindowModeActive(BtrcShimWindow* window, int mode) {
	if (mode == BTRC_SHIM_WINDOW_MODE_FULL_SCREEN) { return window->fullScreen; }
	if (window->modes != NULL) { return btrcWaylandModesActive(window->modes, mode); }
	if (mode == BTRC_SHIM_WINDOW_MODE_KEYBOARD_GRAB) { return window->keyboardGrab; }
	return false;
}

/* GTK lays out and commits a window at its next frame, whatever is batched. */
void btrcShimWindowBeginBatchUpdates(BtrcShimWindow* window) { (void)window; }

void btrcShimWindowEndBatchUpdates(BtrcShimWindow* window) { (void)window; }

/* GTK 4 presents no wider range than sRGB to its applications. */
void btrcShimWindowSetExtendedDynamicRange(BtrcShimWindow* window, bool enabled) {
	(void)window;
	(void)enabled;
}

double btrcShimWindowCurrentEdrHeadroom(BtrcShimWindow* window) {
	(void)window;
	return 1.0;
}

double btrcShimWindowPotentialEdrHeadroom(BtrcShimWindow* window) {
	(void)window;
	return 1.0;
}

void btrcShimWindowSetColorSpace(BtrcShimWindow* window, int colorSpace) {
	(void)window;
	(void)colorSpace;
}

/* Native controls and pictures show before any GPU device exists. */
bool btrcShimWindowSupportsSoftware(BtrcShimWindow* window) {
	(void)window;
	return true;
}

/* Wayland places the GPU surface below the window. X11 cannot, so there
 * the GPU's frames reach the screen as pictures under the controls. */
bool btrcShimWindowShowsPictures(BtrcShimWindow* window) {
#ifdef GDK_WINDOWING_WAYLAND
	return !GDK_IS_WAYLAND_DISPLAY(gtk_widget_get_display(window->window));
#else
	(void)window;
	return true;
#endif
}

void btrcShimWindowShowPicture(BtrcShimWindow* window, const unsigned char* pixels, int pixelWidth, int pixelHeight) {
	free(window->picture);
	window->picture = NULL;
	window->pictureWidth = 0;
	window->pictureHeight = 0;
	if (pixels != NULL && pixelWidth > 0 && pixelHeight > 0) {
		size_t length = (size_t)pixelWidth * (size_t)pixelHeight * 4u;
		window->picture = malloc(length);
		if (window->picture != NULL) {
			memcpy(window->picture, pixels, length);
			window->pictureWidth = pixelWidth;
			window->pictureHeight = pixelHeight;
		}
	}
	btrcGtkCanvasSetPicture(window->content, pixels, pixelWidth, pixelHeight);
}

/* While text is being entered the input method is told so: it may then
 * compose, and show what it composes beside the text input area. */
void btrcShimWindowStartTextInput(BtrcShimWindow* window) {
	if (window->textInput) { return; }
	window->textInput = true;
	gtk_im_context_focus_in(window->input);
}

void btrcShimWindowStopTextInput(BtrcShimWindow* window) {
	if (!window->textInput) { return; }
	window->textInput = false;
	gtk_im_context_focus_out(window->input);
}

bool btrcShimWindowTextInputActive(BtrcShimWindow* window) { return window->textInput; }

void btrcShimWindowClearComposition(BtrcShimWindow* window) { gtk_im_context_reset(window->input); }

void btrcShimWindowSetTextInputArea(BtrcShimWindow* window, int x, int y, int width, int height) {
	GdkRectangle area = {x, y, width, height};
	gtk_im_context_set_cursor_location(window->input, &area);
}

unsigned int btrcShimModState(void) { return modifiers; }

/* Touchscreens reach GTK widgets as GTK's own gestures; BTRC's drawn views
 * get a touch as the pointer events GTK makes of it. */
int btrcShimTouchCapability(void) { return 0; }

const char* btrcShimTouchLimitation(void) { return "the GTK toolkit gives drawn views a touchscreen's touches as pointer events"; }

/* Text is laid out by Pango in the desktop's sans face and drawn through
 * cairo as coverage; the picture is that coverage as white's alpha. */
unsigned char* btrcShimRasterizeText(const char* text, double pixelSize, bool bold, int lineHeight, int* width, int* height) {
	if (text == NULL || width == NULL || height == NULL || !(pixelSize > 0.0)) {
		btrcGtkFail("invalid text run");
		return NULL;
	}
	PangoFontMap* fonts = pango_cairo_font_map_get_default();
	PangoContext* context = pango_font_map_create_context(fonts);
	PangoLayout* layout = pango_layout_new(context);
	PangoFontDescription* font = pango_font_description_from_string("Sans");
	pango_font_description_set_absolute_size(font, pixelSize * PANGO_SCALE);
	pango_font_description_set_weight(font, bold ? PANGO_WEIGHT_BOLD : PANGO_WEIGHT_NORMAL);
	pango_layout_set_font_description(layout, font);
	pango_layout_set_text(layout, text, -1);
	PangoRectangle ink;
	PangoRectangle logical;
	pango_layout_get_pixel_extents(layout, &ink, &logical);
	/* Wide enough for the advance and for ink that reaches past it; tall
	 * enough for the line and for ink that reaches past that. */
	int left = MIN(0, ink.x);
	int right = MAX(logical.x + logical.width, ink.x + ink.width);
	int top = MIN(logical.y, ink.y);
	int bottom = MAX(logical.y + logical.height, ink.y + ink.height);
	int drawnWidth = MAX(1, right - left);
	int drawnHeight = MAX(lineHeight, bottom - top);
	unsigned char* pixels = NULL;
	if (drawnWidth <= 8192 && drawnHeight <= 8192) {
		cairo_surface_t* surface = cairo_image_surface_create(CAIRO_FORMAT_A8, drawnWidth, drawnHeight);
		cairo_t* cairo = cairo_create(surface);
		cairo_move_to(cairo, -left, (drawnHeight - (bottom - top)) / 2 - top);
		pango_cairo_show_layout(cairo, layout);
		cairo_destroy(cairo);
		cairo_surface_flush(surface);
		pixels = cairo_surface_status(surface) == CAIRO_STATUS_SUCCESS ? malloc((size_t)drawnWidth * (size_t)drawnHeight * 4u) : NULL;
		if (pixels != NULL) {
			const unsigned char* coverage = cairo_image_surface_get_data(surface);
			int stride = cairo_image_surface_get_stride(surface);
			for (int row = 0; row < drawnHeight; row++) {
				for (int column = 0; column < drawnWidth; column++) {
					unsigned char* pixel = pixels + ((size_t)row * (size_t)drawnWidth + (size_t)column) * 4u;
					pixel[0] = 255u;
					pixel[1] = 255u;
					pixel[2] = 255u;
					pixel[3] = coverage[row * stride + column];
				}
			}
			*width = drawnWidth;
			*height = drawnHeight;
		}
		cairo_surface_destroy(surface);
	}
	if (pixels == NULL) { btrcGtkFail("the text run cannot be drawn"); }
	pango_font_description_free(font);
	g_object_unref(layout);
	g_object_unref(context);
	return pixels;
}

void btrcShimFreePixels(unsigned char* pixels) { free(pixels); }

bool btrcShimSetClipboardText(const char* text) {
	GdkDisplay* display = gdk_display_get_default();
	if (display == NULL || text == NULL) { return false; }
	gdk_clipboard_set_text(gdk_display_get_clipboard(display), text);
	return true;
}

bool btrcShimHasClipboardText(void) {
	GdkDisplay* display = gdk_display_get_default();
	return display != NULL && gdk_content_formats_contain_gtype(gdk_clipboard_get_formats(gdk_display_get_clipboard(display)), G_TYPE_STRING);
}

typedef struct ClipboardRead {
	bool done;
	bool abandoned;
	char* text;
} ClipboardRead;

static void onClipboardText(GObject* source, GAsyncResult* result, gpointer data) {
	ClipboardRead* read = data;
	char* text = gdk_clipboard_read_text_finish(GDK_CLIPBOARD(source), result, NULL);
	if (read->abandoned) {
		g_free(text);
		free(read);
		return;
	}
	if (text != NULL) {
		read->text = strdup(text);
		g_free(text);
	}
	read->done = true;
}

/* Reading the clipboard asks its owner, which may be another process: wait
 * for the answer for at most a second. */
char* btrcShimGetClipboardText(void) {
	GdkDisplay* display = gdk_display_get_default();
	if (display == NULL) { return NULL; }
	ClipboardRead* read = calloc(1, sizeof *read);
	if (read == NULL) { return NULL; }
	gint64 deadline = g_get_monotonic_time() + G_USEC_PER_SEC;
	gdk_clipboard_read_text_async(gdk_display_get_clipboard(display), NULL, onClipboardText, read);
	while (!read->done && g_get_monotonic_time() < deadline) { btrcGtkTurn(); }
	if (!read->done) {
		/* The answer may still come: the callback frees the record then. */
		read->abandoned = true;
		return NULL;
	}
	char* text = read->text;
	free(read);
	return text;
}

void btrcShimFree(char* text) { free(text); }

int btrcShimPollEvent(BtrcShimEvent* out) {
	for (int turn = 0; turn < 64 && g_main_context_pending(NULL); turn++) { g_main_context_iteration(NULL, FALSE); }
	(void)btrcGtkRunPollers();
	return pop(out);
}

static gboolean onWaitElapsed(gpointer data) {
	*(bool*)data = true;
	return G_SOURCE_REMOVE;
}

int btrcShimWaitEvent(BtrcShimEvent* out, int timeoutMilliseconds) {
	if (btrcShimPollEvent(out)) { return 1; }
	if (timeoutMilliseconds == 0) { return 0; }
	gint64 deadline = timeoutMilliseconds < 0 ? -1 : g_get_monotonic_time() + (gint64)timeoutMilliseconds * 1000;
	for (;;) {
		int wait = btrcGtkRunPollers();
		gint64 now = g_get_monotonic_time();
		int left = deadline < 0 ? -1 : (int)((deadline - now + 999) / 1000);
		if (deadline >= 0 && left <= 0) { return pop(out); }
		if (wait >= 0 && (left < 0 || wait < left)) { left = wait; }
		bool elapsed = false;
		guint timer = left >= 0 ? g_timeout_add((guint)left, onWaitElapsed, &elapsed) : 0;
		g_main_context_iteration(NULL, TRUE);
		if (timer != 0 && !elapsed) { g_source_remove(timer); }
		if (pop(out)) { return 1; }
	}
}

bool btrcShimPushWake(void) {
	BtrcShimEvent event = {0};
	event.type = BTRC_SHIM_EVENT_USER;
	return btrcGtkPush(&event, NULL);
}

bool btrcShimApplicationActivate(void) {
	bool activated = false;
	for (GList* link = windows; link != NULL; link = link->next) {
		BtrcShimWindow* window = link->data;
		if (window != NULL && window->window != NULL && gtk_widget_get_visible(window->window)) {
			gtk_window_present(GTK_WINDOW(window->window));
			activated = true;
		}
	}
	return activated;
}

unsigned int btrcShimWindowNamed(const char* title) {
	for (GList* link = windows; link != NULL; link = link->next) {
		BtrcShimWindow* window = link->data;
		const char* candidate = gtk_window_get_title(GTK_WINDOW(window->window));
		if (title != NULL && candidate != NULL && strcmp(candidate, title) == 0) { return window->id; }
	}
	return 0;
}

int btrcShimAutomationDisplay(void) {
	GdkDisplay* display = gdk_display_get_default();
#ifdef GDK_WINDOWING_WAYLAND
	if (display != NULL && GDK_IS_WAYLAND_DISPLAY(display)) { return BTRC_SHIM_DISPLAY_WAYLAND; }
#endif
#ifdef GDK_WINDOWING_X11
	if (display != NULL && GDK_IS_X11_DISPLAY(display)) { return BTRC_SHIM_DISPLAY_X11; }
#endif
	(void)display;
	return BTRC_SHIM_DISPLAY_NONE;
}

unsigned long btrcShimAutomationSerial(void) { return arrivals; }

int btrcShimAutomationAwait(unsigned long serial, int timeoutMilliseconds) {
	gint64 deadline = g_get_monotonic_time() + (gint64)timeoutMilliseconds * 1000;
	while (arrivals == serial && g_get_monotonic_time() < deadline) { btrcGtkTurn(); }
	if (arrivals == serial) { return 0; }
	/* One act of input is several events: wait until they stop arriving. */
	unsigned long seen = arrivals;
	gint64 quiet = g_get_monotonic_time() + 20000;
	while (g_get_monotonic_time() < quiet) {
		btrcGtkTurn();
		if (arrivals != seen) {
			seen = arrivals;
			quiet = g_get_monotonic_time() + 20000;
		}
	}
	return 1;
}

int btrcShimAutomationPointer(unsigned int window, double* x, double* y) {
	BtrcShimWindow* candidate = btrcGtkWindowWithId(window);
	if (candidate == NULL || x == NULL || y == NULL) { return 0; }
	*x = candidate->pointerX;
	*y = candidate->pointerY;
	return candidate->pointerInside ? 1 : 0;
}

int btrcShimAutomationWindows(void) { return (int)g_list_length(windows); }

int btrcShimAutomationTextFocused(unsigned int window) {
	BtrcShimWindow* candidate = btrcGtkWindowWithId(window);
	if (candidate == NULL) { return 0; }
	GtkWidget* focus = gtk_window_get_focus(GTK_WINDOW(candidate->window));
	return focus != NULL && (GTK_IS_TEXT(focus) || GTK_IS_TEXT_VIEW(focus) || gtk_widget_get_ancestor(focus, GTK_TYPE_ENTRY) != NULL) ? 1 : 0;
}

/* Queue input for the views BTRC draws. Native buttons handle their own
 * activation, just as they do when a user presses them. */
static bool injected(void* context, const BtrcShimEvent* event, const char* text) {
	(void)context;
	return btrcGtkPush(event, text);
}

bool btrcShimInjectClick(unsigned int windowId, double x, double y, int button, int clickCount) {
	BtrcShimWindow* window = btrcGtkWindowWithId(windowId);
	if (window == NULL) { return false; }
	if (btrcShimMapDriverButton(button) == 1u) {
		btrcGtkCanvasSettle(window->content);
		GtkWidget* hit = gtk_widget_pick(window->content, x, y, GTK_PICK_INSENSITIVE);
		for (; hit != NULL && hit != window->content; hit = gtk_widget_get_parent(hit)) {
			if (GTK_IS_BUTTON(hit)) {
				if (gtk_widget_is_sensitive(hit)) { gtk_widget_activate(hit); }
				return true;
			}
		}
	}
	return btrcShimEmitClickEvents(injected, NULL, windowId, x, y, button, clickCount);
}

bool btrcShimInjectDrag(unsigned int windowId, double fromX, double fromY, double toX, double toY, int steps) {
	return btrcGtkWindowWithId(windowId) != NULL && btrcShimEmitDragEvents(injected, NULL, windowId, fromX, fromY, toX, toY, steps);
}

bool btrcShimInjectScroll(unsigned int windowId, double x, double y, double dx, double dy, bool momentum) {
	return btrcGtkWindowWithId(windowId) != NULL && btrcShimEmitScrollEvents(injected, NULL, windowId, x, y, dx, dy, momentum);
}

bool btrcShimInjectTwoFingerSwipe(unsigned int windowId, double x, double y, double dx, double dy, int steps) {
	return btrcGtkWindowWithId(windowId) != NULL && btrcShimEmitTwoFingerSwipeEvents(injected, NULL, windowId, x, y, dx, dy, steps, (double)btrcShimTicksNS() / 1e9);
}

bool btrcShimInjectPinch(unsigned int windowId, double x, double y, double magnification, int steps) {
	return btrcGtkWindowWithId(windowId) != NULL && btrcShimEmitPinchEvents(injected, NULL, windowId, x, y, magnification, steps, (double)btrcShimTicksNS() / 1e9);
}

bool btrcShimInjectKey(unsigned int windowId, const char* keyName, const char* text, unsigned int keyModifiers) {
	return btrcGtkWindowWithId(windowId) != NULL && btrcShimEmitKeyEvents(injected, NULL, windowId, keyName, text, keyModifiers);
}

/* The last picture BTRC showed, or opaque black, with the controls over it;
 * none for a window whose frames go to its GPU surface. */
unsigned char* btrcShimCaptureWindowRgba(unsigned int windowId, int* outWidth, int* outHeight) {
	if (outWidth == NULL || outHeight == NULL) { return NULL; }
	*outWidth = 0;
	*outHeight = 0;
	BtrcShimWindow* window = btrcGtkWindowWithId(windowId);
	/* What the GPU surface shows is the compositor's; a window that presents
	 * there is captured by drawing a frame off screen (ShimWindow.render). */
	if (window == NULL || (window->child != NULL && window->picture == NULL)) { return NULL; }
	int width = btrcShimWindowPixelWidth(window);
	int height = btrcShimWindowPixelHeight(window);
	if (width <= 0 || height <= 0 || (size_t)width > SIZE_MAX / 4u / (size_t)height) { return NULL; }
	size_t length = (size_t)width * (size_t)height * 4u;
	unsigned char* rgba = calloc(1, length);
	if (rgba == NULL) { return NULL; }
	if (window->picture != NULL && window->pictureWidth == width && window->pictureHeight == height) { memcpy(rgba, window->picture, length); }
	else {
		for (size_t index = 3; index < length; index += 4u) { rgba[index] = 255u; }
	}
	(void)btrcShimWindowDrawControls(window, rgba, width, height);
	*outWidth = width;
	*outHeight = height;
	return rgba;
}
