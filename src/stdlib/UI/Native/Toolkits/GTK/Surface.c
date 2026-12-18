/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
/* The GPU surface below a GTK window. On Wayland it is a subsurface of the
 * toplevel, placed below it under the content and taking no input, so the
 * pointer reaches GTK. The GPU driver makes its swapchain on it, and the
 * canvas cuts holes in what GTK draws where the drawn content shows. */
#include "Gtk.h"
#include <math.h>
#include <stdlib.h>

#ifdef GDK_WINDOWING_WAYLAND
/* wp_viewporter, stable since 2016, which wayland-client does not carry:
 * the subsurface is shown at the content's size in points whatever size
 * the swapchain's buffers are. viewporter.xml defines these requests in
 * opcode order; neither interface has events. */
enum { VIEWPORT_DESTROY, VIEWPORT_SET_SOURCE, VIEWPORT_SET_DESTINATION };
enum { VIEWPORTER_DESTROY, VIEWPORTER_GET_VIEWPORT };

static const struct wl_interface* scalarArguments[4];
static const struct wl_message viewportRequests[] = {
	[VIEWPORT_DESTROY] = {"destroy", "", NULL},
	[VIEWPORT_SET_SOURCE] = {"set_source", "ffff", scalarArguments},
	[VIEWPORT_SET_DESTINATION] = {"set_destination", "ii", scalarArguments},
};
static const struct wl_interface viewportInterface = {"wp_viewport", 1, 3, viewportRequests, 0, NULL};
static const struct wl_interface* creationArguments[] = {&viewportInterface, &wl_surface_interface};
static const struct wl_message viewporterRequests[] = {
	[VIEWPORTER_DESTROY] = {"destroy", "", NULL},
	[VIEWPORTER_GET_VIEWPORT] = {"get_viewport", "no", creationArguments},
};
static const struct wl_interface viewporterInterface = {"wp_viewporter", 1, 2, viewporterRequests, 0, NULL};

typedef struct Globals {
	struct wl_display* display;
	struct wl_compositor* compositor;
	struct wl_subcompositor* subcompositor;
	struct wl_proxy* viewporter;
} Globals;

static Globals globals;

static void onGlobal(void* data, struct wl_registry* registry, uint32_t name, const char* interface, uint32_t version) {
	Globals* found = data;
	(void)version;
	if (strcmp(interface, wl_compositor_interface.name) == 0) { found->compositor = wl_registry_bind(registry, name, &wl_compositor_interface, 4); }
	else if (strcmp(interface, wl_subcompositor_interface.name) == 0) { found->subcompositor = wl_registry_bind(registry, name, &wl_subcompositor_interface, 1); }
	else if (strcmp(interface, viewporterInterface.name) == 0) { found->viewporter = wl_registry_bind(registry, name, &viewporterInterface, 1); }
}

static void onGlobalRemoved(void* data, struct wl_registry* registry, uint32_t name) {
	(void)data;
	(void)registry;
	(void)name;
}

static const struct wl_registry_listener registryListener = {onGlobal, onGlobalRemoved};

/* The globals a subsurface needs, bound on a queue of their own so that
 * nothing of GTK's is dispatched while they arrive. The objects are then
 * moved to the display's default queue, which GDK dispatches. */
static bool bindGlobals(struct wl_display* display) {
	if (globals.display == display) { return globals.compositor != NULL && globals.subcompositor != NULL && globals.viewporter != NULL; }
	memset(&globals, 0, sizeof globals);
	globals.display = display;
	struct wl_event_queue* queue = wl_display_create_queue(display);
	struct wl_display* wrapped = wl_proxy_create_wrapper(display);
	wl_proxy_set_queue((struct wl_proxy*)wrapped, queue);
	struct wl_registry* registry = wl_display_get_registry(wrapped);
	wl_proxy_wrapper_destroy(wrapped);
	wl_registry_add_listener(registry, &registryListener, &globals);
	wl_display_roundtrip_queue(display, queue);
	if (globals.compositor != NULL) { wl_proxy_set_queue((struct wl_proxy*)globals.compositor, NULL); }
	if (globals.subcompositor != NULL) { wl_proxy_set_queue((struct wl_proxy*)globals.subcompositor, NULL); }
	if (globals.viewporter != NULL) { wl_proxy_set_queue(globals.viewporter, NULL); }
	wl_registry_destroy(registry);
	wl_event_queue_destroy(queue);
	return globals.compositor != NULL && globals.subcompositor != NULL && globals.viewporter != NULL;
}

static struct wl_proxy* viewportFor(struct wl_surface* surface) {
	return wl_proxy_marshal_flags(globals.viewporter, VIEWPORTER_GET_VIEWPORT, &viewportInterface, wl_proxy_get_version(globals.viewporter), 0, NULL, surface);
}

static void resizeViewport(struct wl_proxy* viewport, int width, int height) {
	wl_proxy_marshal_flags(viewport, VIEWPORT_SET_DESTINATION, NULL, wl_proxy_get_version(viewport), 0, width, height);
}

static void destroyViewport(struct wl_proxy* viewport) { wl_proxy_marshal_flags(viewport, VIEWPORT_DESTROY, NULL, wl_proxy_get_version(viewport), WL_MARSHAL_FLAG_DESTROY); }

/* Where the content sits on the toplevel's surface: below the header bar
 * and inside the window's shadow. */
static void contentOrigin(BtrcShimWindow* window, double* x, double* y) {
	graphene_rect_t bounds;
	double surfaceX = 0.0;
	double surfaceY = 0.0;
	*x = 0.0;
	*y = 0.0;
	if (!gtk_widget_compute_bounds(window->content, window->window, &bounds)) { return; }
	gtk_native_get_surface_transform(GTK_NATIVE(window->window), &surfaceX, &surfaceY);
	*x = bounds.origin.x + surfaceX;
	*y = bounds.origin.y + surfaceY;
}

static struct wl_surface* parentSurface(GtkWidget* widget) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(widget));
	return surface == NULL ? NULL : gdk_wayland_surface_get_wl_surface(surface);
}

static void onAfterPaint(GdkFrameClock* clock, gpointer data) {
	(void)clock;
	*(bool*)data = true;
}

static gboolean onWaited(gpointer data) {
	*(bool*)data = true;
	return G_SOURCE_REMOVE;
}

static gulong watchPaint(GdkFrameClock* clock, bool* painted) {
	return g_signal_connect(clock, "after-paint", G_CALLBACK(onAfterPaint), painted);
}

static void waitForPaint(void) {
	bool waited = false;
	guint timer = g_timeout_add(20, onWaited, &waited);
	g_main_context_iteration(NULL, TRUE);
	if (!waited) { g_source_remove(timer); }
}

#include "GtkSurfacePolicy.generated.h"
#endif

void btrcGtkPlaceSurface(BtrcShimWindow* window) {
#ifdef GDK_WINDOWING_WAYLAND
	if (window == NULL) { return; }
	window->subsurface = placeWindowLayer(window, window->window, window->content, window->mapped, globals.subcompositor,
		window->child, window->subsurface, window->viewport, window->childSurfaces);
#else
	(void)window;
#endif
}

#ifdef GDK_WINDOWING_WAYLAND
/* A beat of the display link, on the frames' thread. */
static void onBeat(void* owner, unsigned long long at) {
	(void)at;
	btrcGtkDisplayFrame(owner);
}
#endif

bool btrcGtkEnsureSurface(BtrcShimWindow* window) {
#ifdef GDK_WINDOWING_WAYLAND
	if (window->child != NULL) { return true; }
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window->window));
	GdkDisplay* display = gdk_surface_get_display(surface);
	if (!GDK_IS_WAYLAND_DISPLAY(display)) {
		btrcGtkFail("the GTK toolkit presents GPU frames on Wayland only");
		return false;
	}
	window->display = gdk_wayland_display_get_wl_display(display);
	if (!bindGlobals(window->display)) {
		btrcGtkFail("the compositor offers no subsurfaces or viewports");
		return false;
	}
	void* viewport = NULL;
	window->child = createLayer(globals.compositor, window->width, window->height, &viewport);
	if (window->child == NULL) {
		btrcGtkFail("could not create the Wayland rendering surface");
		return false;
	}
	window->viewport = viewport;
	btrcGtkPlaceSurface(window);
	commitSubsurface(window->window, &window->mapped);
	window->frames = btrcWaylandFramesNew(window->display, window->child, onBeat, window);
	btrcGtkLinkDisplay(window);
	return true;
#else
	(void)window;
	btrcGtkFail("the GTK toolkit presents GPU frames on Wayland only");
	return false;
#endif
}

void btrcGtkDestroySurface(BtrcShimWindow* window) {
#ifdef GDK_WINDOWING_WAYLAND
	detachChildLayers(&window->childSurfaces);
	btrcWaylandFramesFree(window->frames);
	window->frames = NULL;
	btrcGtkLinkDisplay(window);
	releaseLayer(window->child, window->subsurface, window->viewport);
	window->viewport = NULL;
	window->subsurface = NULL;
	window->child = NULL;
#else
	(void)window;
#endif
}

bool btrcShimWindowSurfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source) {
	if (window == NULL || source == NULL || !btrcGtkEnsureSurface(window)) { return false; }
#ifdef GDK_WINDOWING_WAYLAND
	*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WAYLAND, .first = window->display, .second = window->child};
	return true;
#else
	return false;
#endif
}

static BtrcShimChildSurface* gtkChildSurfaceCreate(BtrcShimWindow* window) {
#ifdef GDK_WINDOWING_WAYLAND
	if (window == NULL || !btrcGtkEnsureSurface(window)) { return NULL; }
	return createChildLayer(window, globals.compositor, &window->childSurfaces);
#else
	(void)window;
	return NULL;
#endif
}

static bool gtkChildSurfaceSource(BtrcShimChildSurface* surface, BtrcGpuSurfaceSource* source) {
#ifdef GDK_WINDOWING_WAYLAND
	if (surface == NULL || source == NULL || surface->window == NULL || surface->surface == NULL) { return false; }
	BtrcShimWindow* window = surface->window;
	*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_WAYLAND, .first = window->display, .second = surface->surface};
	return true;
#else
	(void)surface;
	(void)source;
	return false;
#endif
}

static void gtkChildSurfacePlace(BtrcShimChildSurface* surface, double x, double y, double width, double height, bool visible) {
#ifdef GDK_WINDOWING_WAYLAND
	if (surface == NULL || surface->window == NULL) { return; }
	BtrcShimWindow* window = surface->window;
	updateChildLayer(surface, globals.subcompositor, window->window, window->mapped, x, y, width, height, visible);
#else
	(void)surface; (void)x; (void)y; (void)width; (void)height; (void)visible;
#endif
}

static void gtkChildSurfaceDestroy(BtrcShimChildSurface* surface) {
#ifdef GDK_WINDOWING_WAYLAND
	if (surface == NULL) { return; }
	BtrcShimWindow* window = surface->window;
	destroyChildLayer(surface, window == NULL ? NULL : &window->childSurfaces);
#else
	(void)surface;
#endif
}

const BtrcShimChildSurfaceFamily btrcGtkChildSurfaceFamily = {
	.size = sizeof(BtrcShimChildSurfaceFamily),
	.childSurfaceCreate = gtkChildSurfaceCreate,
	.childSurfaceSource = gtkChildSurfaceSource,
	.childSurfacePlace = gtkChildSurfacePlace,
	.childSurfaceDestroy = gtkChildSurfaceDestroy,
};
