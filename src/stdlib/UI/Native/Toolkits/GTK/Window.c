/* The GTK toolkit's windows and its event queue.
 *
 * Signals and controller events are flattened into one queue of plain
 * events. BTRC polls it each turn, so its own dispatch runs between GTK's
 * callbacks and never inside one. */
#include "Gtk.h"
#include "../WaylandModes.h"
#include "../../Shim/ShimInjectUtil.h"

static long long clockMicros(void) { return g_get_monotonic_time(); }
static int runPollers(void) { return btrcGtkRunPollers(); }
static void turn(void) { btrcGtkTurn(); }
static int pop(BtrcShimEvent* out);
static void awaitContext(int milliseconds);
#include "../ToolkitEvents.generated.h"
#include "../ToolkitPicture.generated.h"

static BtrcShimLiveResizeFn liveResize;
static void nativeLiveResize(unsigned int id, int width, int height) {
	if (liveResize != NULL) { liveResize(id, width, height); }
}
static void nativePlaceWindow(BtrcShimWindow* window) { btrcGtkPlaceSurface(window); }
static void nativeLinkDisplay(BtrcShimWindow* window) { btrcGtkLinkDisplay(window); }
static bool enqueueWindowEvent(const BtrcShimEvent* event, const char* text) { return btrcGtkPush(event, text); }
static void nativeFullScreen(BtrcShimWindow* window, bool on) {
	if (on) { gtk_window_fullscreen(GTK_WINDOW(window->window)); }
	else { gtk_window_unfullscreen(GTK_WINDOW(window->window)); }
}
static void setMomentumClock(BtrcShimWindow* window, bool active);
static void nativeWaylandRequest(BtrcShimWindow* window, int mode, bool on);
static BtrcShimWindow* nativeWindowWithId(unsigned int id) { return btrcGtkWindowWithId(id); }
static bool nativeClickButton(BtrcShimWindow* window, double x, double y);
static void nativeTextInput(BtrcShimWindow* window, bool enabled);
static void nativePixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale);
static unsigned char* nativeCopyPicture(BtrcShimWindow* window, int width, int height);
static BtrcShimInjectEmitFn windowEmitter(void);
#include "../ToolkitWindow.generated.h"
static BtrcShimInjectEmitFn windowEmitter(void) { return injected; }

static int headerHeight(GtkWidget* widget);
static void probeWindow(GtkWidget* widget, int* width, int* height);
static void defaultSize(GtkWidget* widget, int width, int height);
static void nativeSetShortcuts(void* surface, bool on) {
	if (on) { gdk_toplevel_inhibit_system_shortcuts(GDK_TOPLEVEL(surface), NULL); }
	else { gdk_toplevel_restore_system_shortcuts(GDK_TOPLEVEL(surface)); }
}
struct ClipboardRead;
static void nativeReadClipboard(GdkDisplay* display, struct ClipboardRead* read);
#include "GtkWindowPolicy.generated.h"

static const WindowKeys nativeKeys = {
	.escape = GDK_KEY_Escape,
	.enter = GDK_KEY_Return,
	.keypadEnter = GDK_KEY_KP_Enter,
	.left = GDK_KEY_Left,
	.right = GDK_KEY_Right,
	.up = GDK_KEY_Up,
	.down = GDK_KEY_Down,
	.tab = GDK_KEY_Tab,
	.backtab = GDK_KEY_ISO_Left_Tab,
	.backspace = GDK_KEY_BackSpace,
	.forwardDelete = GDK_KEY_Delete,
	.home = GDK_KEY_Home,
	.end = GDK_KEY_End,
	.leftShift = GDK_KEY_Shift_L,
	.rightShift = GDK_KEY_Shift_R,
	.leftAlt = GDK_KEY_Alt_L,
	.rightAlt = GDK_KEY_Alt_R,
	.pageUp = GDK_KEY_Page_Up,
	.pageDown = GDK_KEY_Page_Down,
	.f10 = GDK_KEY_F10,
	.menu = GDK_KEY_Menu,
	.firstLetter = GDK_KEY_a,
	.shiftedLeft = GDK_KEY_bracketleft,
	.shiftedRight = GDK_KEY_bracketright,
};

static GThread* mainThread;
static bool ready;
static char failure[256];
static GMutex queueLock;
static WindowQueue pending;
static BtrcShimEvent queue[TOOLKIT_EVENT_CAPACITY];
static char* takenText;
static unsigned int modifiers;
static unsigned int nextWindowId = 1;
static GList* windows;
/* Counts what the display server delivered: input, focus and close requests. */
static unsigned long arrivals;

void btrcGtkFail(const char* reason) { g_strlcpy(failure, reason == NULL ? "" : reason, sizeof failure); }

GList* btrcGtkWindowList(void) { return windows; }

BtrcShimWindow* btrcGtkWindowWithId(unsigned int id) {
	for (GList* link = windows; link != NULL; link = link->next) {
		BtrcShimWindow* window = link->data;
		if (window->id == id) { return window; }
	}
	return NULL;
}

bool btrcGtkPush(const BtrcShimEvent* event, const char* text) {
	char* copy = text == NULL ? NULL : g_strdup(text);
	g_mutex_lock(&queueLock);
	int slot = reserveWindowEvent(&pending, copy);
	if (slot >= 0) {
		queue[slot] = *event;
		queue[slot].text = NULL;
	}
	g_mutex_unlock(&queueLock);
	if (slot < 0) { g_free(copy); }
	g_main_context_wakeup(NULL);
	return slot >= 0;
}

static int pop(BtrcShimEvent* out) {
	g_free(takenText);
	g_mutex_lock(&queueLock);
	int slot = takeWindowEvent(&pending, &takenText);
	if (slot >= 0) { *out = queue[slot]; }
	g_mutex_unlock(&queueLock);
	if (slot >= 0) { out->text = takenText; }
	return slot >= 0;
}

void btrcGtkPushWindow(BtrcShimWindow* window, unsigned int type) {
	pushWindow(window, type);
}

static unsigned int modifiersOf(GdkModifierType state) {
	return windowModifiers(state & GDK_SHIFT_MASK, state & GDK_CONTROL_MASK,
		state & GDK_ALT_MASK, state & (GDK_SUPER_MASK | GDK_META_MASK));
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
	windowFocus(window, active, !active && toplevelFocused(window));
}

static void onToplevelState(GObject* object, GParamSpec* property, gpointer data) {
	BtrcShimWindow* window = data;
	(void)property;
	GdkToplevelState state = gdk_toplevel_get_state(GDK_TOPLEVEL(object));
	windowStateChanged(window, (state & GDK_TOPLEVEL_STATE_MINIMIZED) != 0, (state & GDK_TOPLEVEL_STATE_FULLSCREEN) != 0,
		(state & GDK_TOPLEVEL_STATE_FOCUSED) == 0 && !gtk_window_is_active(GTK_WINDOW(window->window)));
}

static void onShortcutsInhibited(GObject* object, GParamSpec* property, gpointer data) {
	BtrcShimWindow* window = data;
	(void)property;
	gboolean inhibited = FALSE;
	g_object_get(object, "shortcuts-inhibited", &inhibited, NULL);
	shortcutsChanged(window, inhibited, (gdk_toplevel_get_state(GDK_TOPLEVEL(object)) & GDK_TOPLEVEL_STATE_FOCUSED) != 0);
}

static void modeChanged(void* owner, int mode, bool on, int reason) { pushMode(owner, mode, on, reason); }

static void heldPointerMoved(void* owner, double dx, double dy) {
	windowPointer(owner, BTRC_SHIM_EVENT_POINTER_MOTION_RELATIVE, dx, dy, 0, 0, 0);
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
	windowScaleChanged(data);
}

static void onMap(GtkWidget* content, gpointer data) {
	(void)content;
	syncChromeFromAllocation(data);
	windowShown(data);
}

static void onUnmap(GtkWidget* content, gpointer data) {
	(void)content;
	windowHidden(data, NULL);
}

static void onResize(GtkWidget* content, int width, int height, gpointer data) {
	(void)content;
	if (width <= 0 || height <= 0) { return; }
	syncChromeFromAllocation(data);
	resizeContent(data, width, height);
}

static void onEnter(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	btrcGtkPushWindow(data, BTRC_SHIM_EVENT_WINDOW_MOUSE_ENTER);
	windowPointer(data, BTRC_SHIM_EVENT_MOUSE_MOTION, x, y, 0, 0, 0);
}

static void onLeave(GtkEventControllerMotion* controller, gpointer data) {
	(void)controller;
	btrcGtkPushWindow(data, BTRC_SHIM_EVENT_WINDOW_MOUSE_LEAVE);
}

static void onMotion(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	windowPointer(data, BTRC_SHIM_EVENT_MOUSE_MOTION, x, y, 0, 0, 0);
}

static void onPressed(GtkGestureClick* gesture, int presses, double x, double y, gpointer data) {
	BtrcShimWindow* window = data;
	observeModifiers(GTK_EVENT_CONTROLLER(gesture));
	gtk_widget_grab_focus(window->content);
	windowPointer(window, BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN, x, y, gtk_gesture_single_get_current_button(GTK_GESTURE_SINGLE(gesture)), 1, (unsigned int)presses);
}

static void onReleased(GtkGestureClick* gesture, int presses, double x, double y, gpointer data) {
	observeModifiers(GTK_EVENT_CONTROLLER(gesture));
	windowPointer(data, BTRC_SHIM_EVENT_MOUSE_BUTTON_UP, x, y, gtk_gesture_single_get_current_button(GTK_GESTURE_SINGLE(gesture)), 0, (unsigned int)presses);
}

static double frameTime(GdkFrameClock* clock) { return (double)gdk_frame_clock_get_frame_time(clock) / 1e6; }

static gboolean onKineticTick(GtkWidget* widget, GdkFrameClock* clock, gpointer data) {
	BtrcShimWindow* window = data;
	(void)widget;
	if (advanceMomentum(window, &window->kinetic, frameTime(clock))) { return G_SOURCE_CONTINUE; }
	window->kineticTick = 0;
	return G_SOURCE_REMOVE;
}

static void setMomentumClock(BtrcShimWindow* window, bool active) {
	if (active && window->kineticTick == 0) {
		window->kineticTick = gtk_widget_add_tick_callback(window->content, onKineticTick, window, NULL);
	} else if (!active && window->kineticTick != 0) {
		gtk_widget_remove_tick_callback(window->content, window->kineticTick);
		window->kineticTick = 0;
	}
}

static void onScrollBegin(GtkEventControllerScroll* controller, gpointer data) {
	BtrcShimWindow* window = data;
	GdkEvent* event = gtk_event_controller_get_current_event(GTK_EVENT_CONTROLLER(controller));
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	scrollBegin(window, &window->kinetic, event != NULL && gdk_event_get_event_type(event) == GDK_SCROLL
		&& gdk_scroll_event_get_unit(event) == GDK_SCROLL_UNIT_SURFACE);
}

static void onScrollEnd(GtkEventControllerScroll* controller, gpointer data) {
	(void)controller;
	scrollEnd(data);
}

/* GTK's velocity at the lift, in points a second. */
static void onDecelerate(GtkEventControllerScroll* controller, double velocityX, double velocityY, gpointer data) {
	BtrcShimWindow* window = data;
	(void)controller;
	GdkFrameClock* clock = gtk_widget_get_frame_clock(window->content);
	if (clock != NULL) { scrollLift(window, &window->kinetic, frameTime(clock), velocityX, velocityY); }
}

static gboolean onScroll(GtkEventControllerScroll* controller, double dx, double dy, gpointer data) {
	BtrcShimWindow* window = data;
	observeModifiers(GTK_EVENT_CONTROLLER(controller));
	bool precise = gtk_event_controller_scroll_get_unit(controller) == GDK_SCROLL_UNIT_SURFACE;
	scrollChange(window, &window->kinetic, dx, dy, precise);
	return TRUE;
}

static gboolean onTouchpad(GtkEventControllerLegacy* controller, GdkEvent* event, gpointer data) {
	(void)controller;
	unsigned int kind;
	switch (gdk_event_get_event_type(event)) {
	case GDK_TOUCHPAD_SWIPE: kind = PAD_SWIPE; break;
	case GDK_TOUCHPAD_PINCH: kind = PAD_PINCH; break;
	case GDK_TOUCHPAD_HOLD: kind = PAD_HOLD; break;
	default: return FALSE;
	}
	unsigned int phase;
	switch (gdk_touchpad_event_get_gesture_phase(event)) {
	case GDK_TOUCHPAD_GESTURE_PHASE_BEGIN: phase = PAD_GESTURE_BEGIN; break;
	case GDK_TOUCHPAD_GESTURE_PHASE_UPDATE: phase = PAD_GESTURE_CHANGE; break;
	case GDK_TOUCHPAD_GESTURE_PHASE_END: phase = PAD_GESTURE_END; break;
	default: phase = PAD_GESTURE_CANCEL; break;
	}
	double dx = 0.0, dy = 0.0, scale = 1.0, rotation = 0.0;
	if (phase == PAD_GESTURE_CHANGE && kind != PAD_HOLD) { gdk_touchpad_event_get_deltas(event, &dx, &dy); }
	if (phase == PAD_GESTURE_CHANGE && kind == PAD_PINCH) {
		scale = gdk_touchpad_event_get_pinch_scale(event);
		rotation = gdk_touchpad_event_get_pinch_angle_delta(event);
	}
	touchpadGesture(data, kind, phase, gdk_touchpad_event_get_n_fingers(event),
		modifiersOf(gdk_event_get_modifier_state(event)), dx, dy, scale, rotation);
	return TRUE;
}

static void pushKey(BtrcShimWindow* window, GtkEventController* controller, guint keyval, guint keycode, GdkModifierType state, int down) {
	guint base = 0;
	GdkEvent* current = gtk_event_controller_get_current_event(controller);
	if (current != NULL) {
		guint unshifted = 0;
		GdkDisplay* display = gtk_widget_get_display(window->window);
		if (gdk_display_translate_key(display, keycode, 0, gdk_key_event_get_layout(current), &unshifted, NULL, NULL, NULL)) {
			base = gdk_keyval_to_lower(unshifted);
		}
	}
	modifiers = modifiersOf(state);
	pushWindowKey(window, &nativeKeys, gdk_keyval_to_lower(keyval), base, keycode, down != 0, false);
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
		if (keyTypesText(character, (state & (GDK_CONTROL_MASK | GDK_ALT_MASK | GDK_SUPER_MASK)) != 0)) {
			char text[8] = {0};
			g_unichar_to_utf8(character, text);
			pushWindowText(window, text, false, 0);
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
	(void)input;
	pushWindowText(data, text, false, 0);
}

static void onPreedit(GtkIMContext* input, gpointer data) {
	char* text = NULL;
	int cursor = 0;
	gtk_im_context_get_preedit_string(input, &text, NULL, &cursor);
	pushWindowText(data, text, true, cursor);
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
	observeLocalPointer(window, local.x, local.y);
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

void btrcShimWindowSetTitle(BtrcShimWindow* window, const char* title) { gtk_window_set_title(GTK_WINDOW(window->window), title); }

static int headerHeight(GtkWidget* widget) {
	int minimum = 0, natural = 0;
	gtk_widget_measure(widget, GTK_ORIENTATION_VERTICAL, -1, &minimum, &natural, NULL, NULL);
	return natural > minimum ? natural : minimum;
}

static void probeWindow(GtkWidget* widget, int* width, int* height) {
	gtk_widget_measure(widget, GTK_ORIENTATION_HORIZONTAL, -1, width, NULL, NULL, NULL);
	gtk_widget_measure(widget, GTK_ORIENTATION_VERTICAL, -1, height, NULL, NULL, NULL);
}

static void defaultSize(GtkWidget* widget, int width, int height) {
	gtk_window_set_default_size(GTK_WINDOW(widget), width, height);
}

void btrcShimWindowSetSize(BtrcShimWindow* window, int width, int height) { sizeWindow(window, width, height); }

void btrcShimWindowSetMinimumSize(BtrcShimWindow* window, int width, int height) {
	window->minimumWidth = width;
	window->minimumHeight = height;
	gtk_widget_set_size_request(window->content, width, height);
}

double btrcShimWindowPixelDensity(BtrcShimWindow* window) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	return surface == NULL ? 1.0 : gdk_surface_get_scale(surface);
}

static GdkMonitor* monitorOf(BtrcShimWindow* window) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	return surface == NULL ? NULL : gdk_display_get_monitor_at_surface(gtk_widget_get_display(window->window), surface);
}

int btrcShimWindowRefreshRateMillihertz(BtrcShimWindow* window) {
	GdkMonitor* monitor = monitorOf(window);
	int rate = monitor == NULL ? 0 : gdk_monitor_get_refresh_rate(monitor);
	return displayRate(rate);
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

void btrcGtkDisplayFrame(BtrcShimWindow* window) {
	unsigned long long now = btrcShimTicksNS();
	int rate = __atomic_load_n(&window->frameRate, __ATOMIC_RELAXED);
	double density = 1.0;
	__atomic_load(&window->frameDensity, &density, __ATOMIC_RELAXED);
	unsigned long long sequence = __atomic_add_fetch(&window->frameSequence, 1ULL, __ATOMIC_RELAXED);
	btrcWaylandFramesWatch(window->frames);
	pushDisplayFrame(window, now, rate, density, sequence);
}

static gboolean onTick(GtkWidget* widget, GdkFrameClock* clock, gpointer data) {
	(void)widget;
	(void)clock;
	btrcGtkDisplayFrame(data);
	return G_SOURCE_CONTINUE;
}

void btrcGtkLinkDisplay(BtrcShimWindow* window) {
	WindowTiming timing = windowTiming(window, window->linked, window->frames != NULL);
	__atomic_store_n(&window->frameRate, timing.rate, __ATOMIC_RELAXED);
	__atomic_store(&window->frameDensity, &timing.density, __ATOMIC_RELAXED);
	if (timing.toolkitClock && window->tick == 0) { window->tick = gtk_widget_add_tick_callback(window->content, onTick, window, NULL); }
	if (!timing.toolkitClock && window->tick != 0) {
		gtk_widget_remove_tick_callback(window->content, window->tick);
		window->tick = 0;
	}
	btrcWaylandFramesSetPeriod(window->frames, timing.period);
}

void btrcShimWindowSetDisplayFrameActive(BtrcShimWindow* window, bool active) {
	if (window != NULL) { setDisplayActive(window, &window->linked, active); }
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
	CursorMetrics metrics;
	cursorMetrics(&metrics, gdk_texture_get_width(window->cursorPicture), gdk_texture_get_height(window->cursorPicture),
		window->cursorHotX, window->cursorHotY, window->cursorScale);
	*width = metrics.width;
	*height = metrics.height;
	*hotX = metrics.hotX;
	*hotY = metrics.hotY;
	return g_object_ref(window->cursorPicture);
}

static void nativePixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale) {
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
}

/* Pointer lock is Wayland's pointer constraints, which GTK does not offer
 * its applications: the window asks the compositor itself, on GTK's
 * connection (WaylandModes.h). So does the keyboard grab on Wayland, so
 * that a grab the compositor never grants is answered as refused; on X11
 * GDK grabs the keyboard. */
bool btrcShimWindowSupportsMode(BtrcShimWindow* window, int mode) {
	return supportsWindowMode(window, mode, !GDK_IS_WAYLAND_DISPLAY(gtk_widget_get_display(window->window)));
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

static void nativeWaylandRequest(BtrcShimWindow* window, int mode, bool on) {
	struct wl_pointer* pointer;
	struct wl_seat* seat;
	struct wl_surface* own = waylandSurface(window, &pointer, &seat);
	btrcWaylandModesRequest(window->modes, mode, on, own, pointer, seat);
}

void btrcShimWindowRequestMode(BtrcShimWindow* window, int mode, bool on) {
	gtkRequestWindowMode(window, mode, on, gtk_native_get_surface(GTK_NATIVE(window->window)));
}

bool btrcShimWindowModeActive(BtrcShimWindow* window, int mode) {
	return activeWindowMode(window, mode, window->keyboardGrab);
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
	pixels = keepWindowPicture(&window->picture, &window->pictureWidth, &window->pictureHeight, pixels, pixelWidth, pixelHeight);
	btrcGtkCanvasSetPicture(window->content, pixels, pixelWidth, pixelHeight);
}

/* While text is being entered the input method is told so: it may then
 * compose, and show what it composes beside the text input area. */
static void nativeTextInput(BtrcShimWindow* window, bool enabled) {
	if (enabled) { gtk_im_context_focus_in(window->input); }
	else { gtk_im_context_focus_out(window->input); }
}

void btrcShimWindowClearComposition(BtrcShimWindow* window) { gtk_im_context_reset(window->input); }

void btrcShimWindowSetTextInputArea(BtrcShimWindow* window, int x, int y, int width, int height) {
	GdkRectangle area = {x, y, width, height};
	gtk_im_context_set_cursor_location(window->input, &area);
}

unsigned int btrcShimModState(void) { return modifiers; }

/* Touchscreens reach GTK widgets as GTK's own gestures; BTRC's drawn views
 * get a touch as the pointer events GTK makes of it. */
const char* btrcShimTouchLimitation(void) { return "the GTK toolkit gives drawn views a touchscreen's touches as pointer events"; }

/* Text is laid out by Pango in the desktop's sans face and drawn through
 * cairo as coverage; the picture is that coverage as white's alpha. */
unsigned char* btrcShimRasterizeText(const char* text, double pixelSize, bool bold, int lineHeight, int* width, int* height) {
	if (!validTextRun(text, pixelSize, width, height)) {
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
	TextBounds bounds;
	unsigned char* pixels = NULL;
	if (measureTextRun(&bounds, ink.x, (double)ink.x + ink.width, ink.y, (double)ink.y + ink.height,
	                   (double)logical.x + logical.width, logical.y, (double)logical.y + logical.height, lineHeight, true)) {
		cairo_surface_t* surface = cairo_image_surface_create(CAIRO_FORMAT_A8, bounds.width, bounds.height);
		cairo_t* cairo = cairo_create(surface);
		cairo_move_to(cairo, bounds.x, bounds.y);
		pango_cairo_show_layout(cairo, layout);
		cairo_destroy(cairo);
		cairo_surface_flush(surface);
		if (cairo_surface_status(surface) == CAIRO_STATUS_SUCCESS) {
			pixels = textRunMask(&bounds, cairo_image_surface_get_data(surface), NULL,
			                     (size_t)cairo_image_surface_get_stride(surface), width, height);
		}
		cairo_surface_destroy(surface);
	}
	if (pixels == NULL) { btrcGtkFail("the text run cannot be drawn"); }
	pango_font_description_free(font);
	g_object_unref(layout);
	g_object_unref(context);
	return pixels;
}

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

static void onClipboardText(GObject* source, GAsyncResult* result, gpointer data) {
	finishClipboardRead(data, gdk_clipboard_read_text_finish(GDK_CLIPBOARD(source), result, NULL));
}

static void nativeReadClipboard(GdkDisplay* display, ClipboardRead* read) {
	gdk_clipboard_read_text_async(gdk_display_get_clipboard(display), NULL, onClipboardText, read);
}

char* btrcShimGetClipboardText(void) { return readClipboardText(gdk_display_get_default()); }

int btrcShimPollEvent(BtrcShimEvent* out) {
	for (int turn = 0; turn < 64 && g_main_context_pending(NULL); turn++) { g_main_context_iteration(NULL, FALSE); }
	(void)btrcGtkRunPollers();
	return pop(out);
}

static gboolean onWaitElapsed(gpointer data) {
	*(bool*)data = true;
	return G_SOURCE_REMOVE;
}

static void awaitContext(int milliseconds) {
	bool elapsed = false;
	guint timer = milliseconds >= 0 ? g_timeout_add((guint)milliseconds, onWaitElapsed, &elapsed) : 0;
	g_main_context_iteration(NULL, TRUE);
	if (timer != 0 && !elapsed) { g_source_remove(timer); }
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
	return awaitWindowInput(&arrivals, serial, timeoutMilliseconds, false);
}

int btrcShimAutomationWindows(void) { return (int)g_list_length(windows); }

int btrcShimAutomationTextFocused(unsigned int window) {
	BtrcShimWindow* candidate = btrcGtkWindowWithId(window);
	if (candidate == NULL) { return 0; }
	GtkWidget* focus = gtk_window_get_focus(GTK_WINDOW(candidate->window));
	return focus != NULL && (GTK_IS_TEXT(focus) || GTK_IS_TEXT_VIEW(focus) || gtk_widget_get_ancestor(focus, GTK_TYPE_ENTRY) != NULL) ? 1 : 0;
}

static bool nativeClickButton(BtrcShimWindow* window, double x, double y) {
	btrcGtkCanvasSettle(window->content);
	GtkWidget* hit = gtk_widget_pick(window->content, x, y, GTK_PICK_INSENSITIVE);
	for (; hit != NULL && hit != window->content; hit = gtk_widget_get_parent(hit)) {
		if (GTK_IS_BUTTON(hit)) {
			if (gtk_widget_is_sensitive(hit)) { gtk_widget_activate(hit); }
			return true;
		}
	}
	return false;
}

static unsigned char* nativeCopyPicture(BtrcShimWindow* window, int width, int height) {
#ifdef GDK_WINDOWING_WAYLAND
	if (window->child != NULL && window->picture == NULL) { return NULL; }
#endif
	return copyWindowPicture(window->picture, window->pictureWidth, window->pictureHeight, (size_t)window->pictureWidth * 4u, width, height);
}
