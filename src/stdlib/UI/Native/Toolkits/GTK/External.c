/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
/* External controls of the GTK toolkit (ShimExternal.h). A library that
 * makes its own GTK widget, as WebKitGTK does, hands it over and it is
 * placed like any control: the web view is a real WebKitWebView in the
 * window, with GTK's input, focus, accessibility and input methods. Any
 * other library paints into a drawing area, which forwards it the input. */
#include "Gtk.h"
#include "GtkControlsPolicy.generated.h"

typedef struct Poller {
	int (*poll)(void* context);
	void* context;
} Poller;

static GArray* pollers;

static guint pollerCount(void) { return pollers == NULL ? 0 : pollers->len; }

static int runPoller(guint index) {
	Poller poller = g_array_index(pollers, Poller, index);
	return poller.poll(poller.context);
}

static bool samePoller(guint index, const Poller* poller) {
	Poller known = g_array_index(pollers, Poller, index);
	return known.poll == poller->poll && known.context == poller->context;
}

static void appendPoller(const Poller* poller) {
	if (pollers == NULL) { pollers = g_array_new(FALSE, FALSE, sizeof(Poller)); }
	g_array_append_vals(pollers, poller, 1);
}

static bool widgetOrigin(GtkWidget* widget, GtkWidget* content, int* x, int* y) {
	graphene_rect_t bounds = GRAPHENE_RECT_INIT(0.0f, 0.0f, 0.0f, 0.0f);
	bool placed = gtk_widget_compute_bounds(widget, content, &bounds);
	*x = (int)bounds.origin.x;
	*y = (int)bounds.origin.y;
	return placed;
}

static void destroyLibrary(const BtrcShimExternalMethods* methods, void* state) {
	if (methods->destroy != NULL) { methods->destroy(state); }
}

static bool canPaint(const BtrcShimExternalMethods* methods) { return methods->paint != NULL; }
static bool canPlace(const BtrcShimExternalMethods* methods) { return methods->place != NULL; }

struct External;
static bool paintLibrary(struct External* external, unsigned char* pixels, size_t stride, int width, int height);
static void placeLibrary(struct External* external, int x, int y, int width, int height, bool visible, double scale);
static void keyLibrary(struct External* external, unsigned int type, unsigned int modifiers);
static void textLibrary(struct External* external, const char* text);
static BtrcShimControl* createDrawingArea(unsigned int id, struct External* external);
static void bindRelease(struct External* external);

#include "GtkExternalPolicy.generated.h"

static const BtrcShimExternalMethods* methodsOf(External* external) { return external->methods; }

static bool paintLibrary(External* external, unsigned char* pixels, size_t stride, int width, int height) {
	return methodsOf(external)->paint(external->state, pixels, stride, width, height);
}

static void placeLibrary(External* external, int x, int y, int width, int height, bool visible, double scale) {
	methodsOf(external)->place(external->state, x, y, width, height, visible, scale);
}

static void keyLibrary(External* external, unsigned int type, unsigned int modifiers) {
	if (methodsOf(external)->key != NULL) { methodsOf(external)->key(external->state, type, 0, 0, modifiers, false); }
}

static void textLibrary(External* external, const char* text) {
	if (methodsOf(external)->text != NULL) { methodsOf(external)->text(external->state, text); }
}

int btrcGtkRunPollers(void) { return pollLibraries(); }

static void externalRegisterPoller(int (*poll)(void* context), void* context) {
	Poller poller = {poll, context};
	if (poll != NULL) { registerLibrary(&poller); }
}

static void release(void* data) { releaseLibrary(data); }

static void bindRelease(External* external) { btrcGtkControlOnDestroy(external->control, release, external); }

static void onDraw(GtkDrawingArea* area, cairo_t* cairo, int width, int height, gpointer data) {
	drawExternal(data, cairo, width, height, gtk_widget_get_scale_factor(GTK_WIDGET(area)), CAIRO_FORMAT_ARGB32);
}

static void onResize(GtkDrawingArea* area, int width, int height, gpointer data) {
	(void)area;
	(void)width;
	(void)height;
	tellPlace(data, true);
}

static void onMap(GtkWidget* widget, gpointer data) {
	(void)widget;
	tellPlace(data, true);
}

static void onUnmap(GtkWidget* widget, gpointer data) {
	(void)widget;
	tellPlace(data, false);
}

static unsigned int modifiersOf(GtkEventController* controller) {
	GdkModifierType state = gtk_event_controller_get_current_event_state(controller);
	unsigned int mask = 0;
	if (state & GDK_SHIFT_MASK) { mask |= BTRC_SHIM_MOD_SHIFT; }
	if (state & GDK_CONTROL_MASK) { mask |= BTRC_SHIM_MOD_CTRL; }
	if (state & GDK_ALT_MASK) { mask |= BTRC_SHIM_MOD_ALT; }
	if (state & (GDK_SUPER_MASK | GDK_META_MASK)) { mask |= BTRC_SHIM_MOD_GUI; }
	return mask;
}

static void onMotion(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	External* external = data;
	if (methodsOf(external)->pointer != NULL) { methodsOf(external)->pointer(external->state, BTRC_SHIM_EVENT_MOUSE_MOTION, x, y, 0, modifiersOf(GTK_EVENT_CONTROLLER(controller))); }
}

static void onPressed(GtkGestureClick* gesture, int presses, double x, double y, gpointer data) {
	External* external = data;
	(void)presses;
	gtk_widget_grab_focus(btrcGtkControlWidget(external->control));
	if (methodsOf(external)->pointer != NULL) { methodsOf(external)->pointer(external->state, BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN, x, y, gtk_gesture_single_get_current_button(GTK_GESTURE_SINGLE(gesture)), modifiersOf(GTK_EVENT_CONTROLLER(gesture))); }
}

static void onReleased(GtkGestureClick* gesture, int presses, double x, double y, gpointer data) {
	External* external = data;
	(void)presses;
	if (methodsOf(external)->pointer != NULL) { methodsOf(external)->pointer(external->state, BTRC_SHIM_EVENT_MOUSE_BUTTON_UP, x, y, gtk_gesture_single_get_current_button(GTK_GESTURE_SINGLE(gesture)), modifiersOf(GTK_EVENT_CONTROLLER(gesture))); }
}

static gboolean onScroll(GtkEventControllerScroll* controller, double dx, double dy, gpointer data) {
	External* external = data;
	if (methodsOf(external)->scroll == NULL) { return FALSE; }
	bool precise = gtk_event_controller_scroll_get_unit(controller) == GDK_SCROLL_UNIT_SURFACE;
	methodsOf(external)->scroll(external->state, 0.0, 0.0, dx, -dy, precise, modifiersOf(GTK_EVENT_CONTROLLER(controller)));
	return TRUE;
}

static gboolean onKeyPressed(GtkEventControllerKey* controller, guint keyval, guint keycode, GdkModifierType state, gpointer data) {
	(void)keycode;
	(void)state;
	externalKey(data, keyval, modifiersOf(GTK_EVENT_CONTROLLER(controller)));
	return TRUE;
}

static void onFocusEnter(GtkEventControllerFocus* controller, gpointer data) {
	External* external = data;
	(void)controller;
	if (methodsOf(external)->focus != NULL) { methodsOf(external)->focus(external->state, true); }
}

static void onFocusLeave(GtkEventControllerFocus* controller, gpointer data) {
	External* external = data;
	(void)controller;
	if (methodsOf(external)->focus != NULL) { methodsOf(external)->focus(external->state, false); }
}

static BtrcShimControl* createDrawingArea(unsigned int id, External* external) {
	GtkWidget* area = gtk_drawing_area_new();
	gtk_widget_set_focusable(area, TRUE);
	gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(area), onDraw, external, NULL);
	g_signal_connect(area, "resize", G_CALLBACK(onResize), external);
	g_signal_connect(area, "map", G_CALLBACK(onMap), external);
	g_signal_connect(area, "unmap", G_CALLBACK(onUnmap), external);
	GtkEventController* motion = gtk_event_controller_motion_new();
	g_signal_connect(motion, "motion", G_CALLBACK(onMotion), external);
	gtk_widget_add_controller(area, motion);
	GtkGesture* click = gtk_gesture_click_new();
	gtk_gesture_single_set_button(GTK_GESTURE_SINGLE(click), 0);
	g_signal_connect(click, "pressed", G_CALLBACK(onPressed), external);
	g_signal_connect(click, "released", G_CALLBACK(onReleased), external);
	gtk_widget_add_controller(area, GTK_EVENT_CONTROLLER(click));
	GtkEventController* scroll = gtk_event_controller_scroll_new(GTK_EVENT_CONTROLLER_SCROLL_BOTH_AXES);
	g_signal_connect(scroll, "scroll", G_CALLBACK(onScroll), external);
	gtk_widget_add_controller(area, scroll);
	GtkEventController* keys = gtk_event_controller_key_new();
	g_signal_connect(keys, "key-pressed", G_CALLBACK(onKeyPressed), external);
	gtk_widget_add_controller(area, keys);
	GtkEventController* focus = gtk_event_controller_focus_new();
	g_signal_connect(focus, "enter", G_CALLBACK(onFocusEnter), external);
	g_signal_connect(focus, "leave", G_CALLBACK(onFocusLeave), external);
	gtk_widget_add_controller(area, focus);
	return btrcGtkControlNew(id, area);
}

static BtrcShimControl* externalCreate(unsigned int id, void* state, const BtrcShimExternalMethods* methods) {
	return createExternal(id, state, methods);
}

const BtrcShimExternalFamily btrcGtkExternalFamily = {
	.size = sizeof(BtrcShimExternalFamily),
	.externalCreate = externalCreate,
	.externalState = externalState,
	.externalMarkDirty = externalMarkDirty,
	.externalPushText = btrcGtkControlPushText,
	.externalRegisterPoller = externalRegisterPoller,
	.externalAdoptWidget = externalAdoptWidget,
};
