/* What the Qt toolkit does on Wayland itself: the GPU surface below a
 * window, and a window's handle for the desktop portal's dialogs.
 *
 * Qt's Wayland platform shares its connection (QWaylandApplication) and
 * names a window's own surface by its window id. The GPU surface is a
 * subsurface of that one, placed below it under the content and taking no
 * input, so the pointer reaches Qt. A window Qt hides loses its surface,
 * and the subsurface follows the new one when it shows again.
 *
 * Pointer lock and the keyboard grab ask the compositor on the same
 * connection (../WaylandModes.h).
 *
 * wp_viewporter and zxdg_exporter_v2 are not in wayland-client: their
 * interfaces are written out here from viewporter.xml and
 * xdg-foreign-unstable-v2.xml, requests and events in opcode order. */
#include "Qt.h"
#include <QtCore/QCoreApplication>
#include <QtCore/QDeadlineTimer>
#include <QtGui/QGuiApplication>
#include <QtGui/QWindow>
#include <math.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sys/stat.h>
#include <unistd.h>
#include <wayland-client.h>
/* The modes' own code, compiled here so that it stays inside the module;
 * the system's headers come first, so their functions keep their visibility. */
#pragma GCC visibility push(hidden)
#include "../WaylandModes.c"
#include "../WaylandFrames.c"
#pragma GCC visibility pop

namespace {

enum { VIEWPORT_DESTROY, VIEWPORT_SET_SOURCE, VIEWPORT_SET_DESTINATION };
enum { VIEWPORTER_DESTROY, VIEWPORTER_GET_VIEWPORT };
enum { EXPORTER_DESTROY, EXPORTER_EXPORT_TOPLEVEL };
enum { EXPORTED_DESTROY };

const wl_interface* scalarArguments[4];
const wl_message viewportRequests[] = {
	{"destroy", "", nullptr},
	{"set_source", "ffff", scalarArguments},
	{"set_destination", "ii", scalarArguments},
};
const wl_interface viewportInterface = {"wp_viewport", 1, 3, viewportRequests, 0, nullptr};
const wl_interface* viewportCreation[] = {&viewportInterface, &wl_surface_interface};
const wl_message viewporterRequests[] = {
	{"destroy", "", nullptr},
	{"get_viewport", "no", viewportCreation},
};
const wl_interface viewporterInterface = {"wp_viewporter", 1, 2, viewporterRequests, 0, nullptr};

const wl_message exportedRequests[] = {{"destroy", "", nullptr}};
const wl_message exportedEvents[] = {{"handle", "s", scalarArguments}};
const wl_interface exportedInterface = {"zxdg_exported_v2", 1, 1, exportedRequests, 1, exportedEvents};
const wl_interface* exportCreation[] = {&exportedInterface, &wl_surface_interface};
const wl_message exporterRequests[] = {
	{"destroy", "", nullptr},
	{"export_toplevel", "no", exportCreation},
};
const wl_interface exporterInterface = {"zxdg_exporter_v2", 1, 2, exporterRequests, 0, nullptr};

/* linux-dmabuf-v1 (version 3), as far as a buffer of a frame's planes. */
enum { DMABUF_DESTROY, DMABUF_CREATE_PARAMS };
enum { PARAMS_DESTROY, PARAMS_ADD, PARAMS_CREATE };
const wl_interface* planeArguments[6];
const wl_interface* bufferCreation[] = {&wl_buffer_interface};
const wl_message paramsRequests[] = {
	{"destroy", "", nullptr},
	{"add", "huuuuu", planeArguments},
	{"create", "iiuu", planeArguments},
};
const wl_message paramsEvents[] = {{"created", "n", bufferCreation}, {"failed", "", nullptr}};
const wl_interface paramsInterface = {"zwp_linux_buffer_params_v1", 3, 3, paramsRequests, 2, paramsEvents};
const wl_interface* paramsCreation[] = {&paramsInterface};
const wl_message dmabufRequests[] = {{"destroy", "", nullptr}, {"create_params", "n", paramsCreation}};
const wl_message dmabufEvents[] = {{"format", "u", planeArguments}, {"modifier", "3uuu", planeArguments}};
const wl_interface dmabufInterface = {"zwp_linux_dmabuf_v1", 3, 2, dmabufRequests, 2, dmabufEvents};

struct Globals {
	wl_display* display = nullptr;
	wl_compositor* compositor = nullptr;
	wl_subcompositor* subcompositor = nullptr;
	wl_proxy* viewporter = nullptr;
	wl_proxy* exporter = nullptr;
	wl_proxy* dmabuf = nullptr;
};

Globals globals;

void onGlobal(void* data, wl_registry* registry, uint32_t name, const char* interface, uint32_t version) {
	auto* found = static_cast<Globals*>(data);
	if (strcmp(interface, wl_compositor_interface.name) == 0) { found->compositor = static_cast<wl_compositor*>(wl_registry_bind(registry, name, &wl_compositor_interface, 4)); }
	else if (strcmp(interface, wl_subcompositor_interface.name) == 0) { found->subcompositor = static_cast<wl_subcompositor*>(wl_registry_bind(registry, name, &wl_subcompositor_interface, 1)); }
	else if (strcmp(interface, viewporterInterface.name) == 0) { found->viewporter = static_cast<wl_proxy*>(wl_registry_bind(registry, name, &viewporterInterface, 1)); }
	else if (strcmp(interface, exporterInterface.name) == 0) { found->exporter = static_cast<wl_proxy*>(wl_registry_bind(registry, name, &exporterInterface, 1)); }
	else if (strcmp(interface, dmabufInterface.name) == 0 && version >= 3) { found->dmabuf = static_cast<wl_proxy*>(wl_registry_bind(registry, name, &dmabufInterface, 3)); }
}

void onGlobalRemoved(void* data, wl_registry* registry, uint32_t name) {
	(void)data;
	(void)registry;
	(void)name;
}

const wl_registry_listener registryListener = {onGlobal, onGlobalRemoved};

/* Qt's connection, when Qt runs on Wayland. */
wl_display* displayOfQt() {
	auto* wayland = qApp == nullptr ? nullptr : qApp->nativeInterface<QNativeInterface::QWaylandApplication>();
	return wayland == nullptr ? nullptr : wayland->display();
}

/* The globals, bound on a queue of their own so that nothing of Qt's is
 * dispatched while they arrive. The objects are then moved to the default
 * queue, which Qt dispatches; none of them has events. */
bool bindGlobals(wl_display* display) {
	if (globals.display == display) { return true; }
	globals = Globals();
	globals.display = display;
	wl_event_queue* queue = wl_display_create_queue(display);
	auto* wrapped = static_cast<wl_display*>(wl_proxy_create_wrapper(display));
	wl_proxy_set_queue(reinterpret_cast<wl_proxy*>(wrapped), queue);
	wl_registry* registry = wl_display_get_registry(wrapped);
	wl_proxy_wrapper_destroy(wrapped);
	wl_registry_add_listener(registry, &registryListener, &globals);
	wl_display_roundtrip_queue(display, queue);
	for (wl_proxy* proxy : {reinterpret_cast<wl_proxy*>(globals.compositor), reinterpret_cast<wl_proxy*>(globals.subcompositor), globals.viewporter, globals.exporter, globals.dmabuf}) {
		if (proxy != nullptr) { wl_proxy_set_queue(proxy, nullptr); }
	}
	wl_registry_destroy(registry);
	wl_event_queue_destroy(queue);
	return true;
}

/* The window's own surface, which Qt names by its id on Wayland: none until
 * the window first shows. */
wl_surface* surfaceOf(BtrcShimWindow* window) {
	QWindow* native = window->window->windowHandle();
	return native == nullptr || !window->window->isVisible() ? nullptr : reinterpret_cast<wl_surface*>(native->winId());
}

/* Where the content sits on that surface: below the menu bar, and inside
 * the frame where Qt draws the decorations itself. */
QPoint contentOrigin(BtrcShimWindow* window) {
	QPoint origin = window->content->mapTo(window->window, QPoint(0, 0));
	QWindow* native = window->window->windowHandle();
	if (native != nullptr) { origin += QPoint(native->frameMargins().left(), native->frameMargins().top()); }
	return origin;
}

/* The parent the subsurface hangs from, and where it last put it. */
QHash<BtrcShimWindow*, wl_surface*> parents;
QHash<BtrcShimWindow*, QRect> placements;

void unlink(BtrcShimWindow* window) {
	if (window->subsurface != nullptr) {
		wl_subsurface_destroy(window->subsurface);
		window->subsurface = nullptr;
	}
	parents.remove(window);
	placements.remove(window);
}

void modeChanged(void* owner, int mode, bool on, int reason) {
	BtrcShimEvent event = {};
	event.type = BTRC_SHIM_EVENT_WINDOW_MODE_CHANGED;
	event.window = static_cast<BtrcShimWindow*>(owner)->id;
	event.data1 = mode;
	event.data2 = reason;
	event.down = on ? 1 : 0;
	btrcQtPush(event);
}

void heldPointerMoved(void* owner, double dx, double dy) {
	BtrcShimEvent event = {};
	event.type = BTRC_SHIM_EVENT_POINTER_MOTION_RELATIVE;
	event.window = static_cast<BtrcShimWindow*>(owner)->id;
	event.x = (float)dx;
	event.y = (float)dy;
	event.modifiers = btrcShimModState();
	event.timestampNs = btrcShimTicksNS();
	btrcQtPush(event);
}

bool windowActive(void* owner) { return static_cast<BtrcShimWindow*>(owner)->focused; }

/* The held pointer is hidden; the program's cursor waits for its release. */
void hidePointer(void* owner, bool hidden) {
	auto* window = static_cast<BtrcShimWindow*>(owner);
	if (hidden == window->pointerHidden) { return; }
	if (hidden) { window->heldCursor = window->content->cursor(); }
	window->pointerHidden = hidden;
	window->content->setCursor(hidden ? QCursor(Qt::BlankCursor) : window->heldCursor);
}

} // namespace

void btrcQtModesCreate(BtrcShimWindow* window) {
	BtrcWaylandModeHost host = {window, modeChanged, heldPointerMoved, windowActive, hidePointer};
	window->modes = btrcWaylandModesNew(displayOfQt(), host);
}

/* Qt's own seat: the one its pointer and keyboard come from. */
void btrcQtModesRequest(BtrcShimWindow* window, int mode, bool on) {
	auto* wayland = qApp->nativeInterface<QNativeInterface::QWaylandApplication>();
	wl_pointer* pointer = wayland == nullptr ? nullptr : wayland->pointer();
	wl_seat* seat = wayland == nullptr ? nullptr : wayland->seat();
	btrcWaylandModesRequest(window->modes, mode, on, window->mapped ? surfaceOf(window) : nullptr, pointer, seat);
}

struct BtrcShimChildSurface {
	BtrcShimWindow* window = nullptr;
	BtrcShimChildSurface* next = nullptr;
	wl_surface* surface = nullptr;
	wl_surface* parent = nullptr;
	wl_subsurface* subsurface = nullptr;
	wl_proxy* viewport = nullptr;
	int x = 0;
	int y = 0;
	int width = 0;
	int height = 0;
	bool visible = false;
	bool placed = false;
};

static void placeChildSurface(BtrcShimChildSurface* child, bool commitNow) {
	if (child == nullptr || child->window == nullptr || child->surface == nullptr) { return; }
	BtrcShimWindow* window = child->window;
	wl_surface* parent = (window->mapped && child->visible && child->width > 0 && child->height > 0) ? surfaceOf(window) : nullptr;
	if (parent != child->parent) {
		if (child->subsurface != nullptr) {
			wl_subsurface_destroy(child->subsurface);
			child->subsurface = nullptr;
		}
		child->parent = nullptr;
		if (parent != nullptr) {
			child->subsurface = wl_subcompositor_get_subsurface(globals.subcompositor, child->surface, parent);
			wl_subsurface_place_below(child->subsurface, parent);
			wl_subsurface_set_desync(child->subsurface);
			child->parent = parent;
		}
	}
	if (child->subsurface == nullptr) {
		if (commitNow && window->window != nullptr) { window->window->update(); }
		return;
	}
	QPoint origin = contentOrigin(window);
	wl_subsurface_set_position(child->subsurface, origin.x() + child->x, origin.y() + child->y);
	wl_proxy_marshal_flags(child->viewport, VIEWPORT_SET_DESTINATION, nullptr, wl_proxy_get_version(child->viewport), 0, child->width, child->height);
	if (commitNow && window->window != nullptr) { window->window->update(); }
}

/* Keep the GPU surface under the content. Its place applies with the
 * window's next commit, which the update brings. */
void btrcQtPlaceSurface(BtrcShimWindow* window) {
	if (window == nullptr) { return; }
	if (window->child != nullptr) {
		wl_surface* parent = window->mapped ? surfaceOf(window) : nullptr;
		if (parent != parents.value(window)) {
			unlink(window);
			if (parent != nullptr) {
				window->subsurface = wl_subcompositor_get_subsurface(globals.subcompositor, window->child, parent);
				wl_subsurface_place_below(window->subsurface, parent);
				wl_subsurface_set_desync(window->subsurface);
				parents.insert(window, parent);
			}
		}
		int width = window->content->width();
		int height = window->content->height();
		if (window->subsurface != nullptr && width > 0 && height > 0) {
			QPoint origin = contentOrigin(window);
			/* The window repaints only to commit a new place: each paint asks to
			 * place the surface again, and an idle window paints nothing. */
			QRect placement(origin, QSize(width, height));
			if (placements.value(window) != placement) {
				placements.insert(window, placement);
				wl_subsurface_set_position(window->subsurface, origin.x(), origin.y());
				wl_proxy_marshal_flags(window->viewport, VIEWPORT_SET_DESTINATION, nullptr, wl_proxy_get_version(window->viewport), 0, width, height);
				window->window->update();
			}
		}
	}
	for (BtrcShimChildSurface* cur = window->childSurfaces; cur != nullptr; cur = cur->next) {
		placeChildSurface(cur, false);
	}
}

namespace {

/* A beat of the display link, on the frames' thread. */
void onBeat(void* owner, unsigned long long at) {
	(void)at;
	btrcQtDisplayFrame(static_cast<BtrcShimWindow*>(owner));
}

} // namespace

bool btrcQtEnsureSurface(BtrcShimWindow* window) {
	if (window->child != nullptr) { return true; }
	wl_display* display = displayOfQt();
	if (display == nullptr) {
		btrcQtFail("the Qt toolkit presents GPU frames on Wayland only");
		return false;
	}
	bindGlobals(display);
	if (globals.compositor == nullptr || globals.subcompositor == nullptr || globals.viewporter == nullptr) {
		btrcQtFail("the compositor offers no subsurfaces or viewports");
		return false;
	}
	/* The GPU surface shows only once the window's own surface is on screen
	 * and has committed the subsurface; until then the compositor reports no
	 * frame of it, and a present on this thread waits on a frame that never
	 * comes, with Qt unable to run to show the window. So the window is shown
	 * first, and commits the subsurface at once. A window not shown within a
	 * few seconds is handed over as it is. */
	QDeadlineTimer deadline(3000);
	while (!deadline.hasExpired() && (window->window->windowHandle() == nullptr || !window->window->windowHandle()->isExposed())) {
		QCoreApplication::processEvents(QEventLoop::AllEvents, 20);
	}
	window->display = display;
	window->child = wl_compositor_create_surface(globals.compositor);
	window->viewport = wl_proxy_marshal_flags(globals.viewporter, VIEWPORTER_GET_VIEWPORT, &viewportInterface, wl_proxy_get_version(globals.viewporter), 0, nullptr, window->child);
	wl_proxy_marshal_flags(window->viewport, VIEWPORT_SET_DESTINATION, nullptr, wl_proxy_get_version(window->viewport), 0, qMax(1, window->width), qMax(1, window->height));
	wl_region* none = wl_compositor_create_region(globals.compositor);
	wl_surface_set_input_region(window->child, none);
	wl_region_destroy(none);
	btrcQtPlaceSurface(window);
	if (window->subsurface != nullptr) { wl_surface_commit(parents.value(window)); }
	window->presents = btrcWaylandFramesNew(display, window->child, onBeat, window);
	btrcQtLinkDisplay(window);
	return true;
}

void btrcQtDestroySurface(BtrcShimWindow* window) {
	for (BtrcShimChildSurface* cur = window->childSurfaces; cur != nullptr; ) {
		BtrcShimChildSurface* next = cur->next;
		cur->next = nullptr;
		cur->window = nullptr;
		cur->parent = nullptr;
		if (cur->viewport != nullptr) {
			wl_proxy_marshal_flags(cur->viewport, VIEWPORT_DESTROY, nullptr, wl_proxy_get_version(cur->viewport), WL_MARSHAL_FLAG_DESTROY);
			cur->viewport = nullptr;
		}
		if (cur->subsurface != nullptr) { wl_subsurface_destroy(cur->subsurface); cur->subsurface = nullptr; }
		if (cur->surface != nullptr) { wl_surface_destroy(cur->surface); cur->surface = nullptr; }
		cur = next;
	}
	window->childSurfaces = nullptr;
	btrcWaylandFramesFree(window->presents);
	window->presents = nullptr;
	btrcQtLinkDisplay(window);
	unlink(window);
	if (window->viewport != nullptr) {
		wl_proxy_marshal_flags(window->viewport, VIEWPORT_DESTROY, nullptr, wl_proxy_get_version(window->viewport), WL_MARSHAL_FLAG_DESTROY);
		window->viewport = nullptr;
	}
	if (window->child != nullptr) {
		wl_surface_destroy(window->child);
		window->child = nullptr;
	}
}

bool btrcShimWindowSurfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source) {
	if (window == nullptr || source == nullptr || !btrcQtEnsureSurface(window)) { return false; }
	*source = BtrcGpuSurfaceSource{};
	source->kind = BTRC_GPU_SURFACE_WAYLAND;
	source->first = window->display;
	source->second = window->child;
	return true;
}

namespace {

BtrcShimChildSurface* qtChildSurfaceCreate(BtrcShimWindow* window) {
	if (window == nullptr || !btrcQtEnsureSurface(window)) { return nullptr; }
	auto* child = new BtrcShimChildSurface();
	child->window = window;
	child->surface = wl_compositor_create_surface(globals.compositor);
	if (child->surface == nullptr) { delete child; return nullptr; }
	child->viewport = wl_proxy_marshal_flags(globals.viewporter, VIEWPORTER_GET_VIEWPORT, &viewportInterface, wl_proxy_get_version(globals.viewporter), 0, nullptr, child->surface);
	wl_proxy_marshal_flags(child->viewport, VIEWPORT_SET_DESTINATION, nullptr, wl_proxy_get_version(child->viewport), 0, 1, 1);
	wl_region* none = wl_compositor_create_region(globals.compositor);
	wl_surface_set_input_region(child->surface, none);
	wl_region_destroy(none);
	child->next = window->childSurfaces;
	window->childSurfaces = child;
	return child;
}

bool qtChildSurfaceSource(BtrcShimChildSurface* surface, BtrcGpuSurfaceSource* source) {
	if (surface == nullptr || source == nullptr || surface->window == nullptr || surface->surface == nullptr) { return false; }
	*source = BtrcGpuSurfaceSource{};
	source->kind = BTRC_GPU_SURFACE_WAYLAND;
	source->first = surface->window->display;
	source->second = surface->surface;
	return true;
}

void qtChildSurfacePlace(BtrcShimChildSurface* surface, double x, double y, double width, double height, bool visible) {
	if (surface == nullptr || surface->window == nullptr) { return; }
	int ix = static_cast<int>(llround(x));
	int iy = static_cast<int>(llround(y));
	int iw = width > 0.0 ? static_cast<int>(llround(width)) : 0;
	int ih = height > 0.0 ? static_cast<int>(llround(height)) : 0;
	bool shown = visible && iw > 0 && ih > 0;
	if (surface->placed && surface->visible == shown && (!shown || (surface->x == ix && surface->y == iy && surface->width == iw && surface->height == ih))) {
		return;
	}
	surface->x = ix;
	surface->y = iy;
	surface->width = iw;
	surface->height = ih;
	surface->visible = shown;
	surface->placed = true;
	placeChildSurface(surface, true);
}

void qtChildSurfaceDestroy(BtrcShimChildSurface* surface) {
	if (surface == nullptr) { return; }
	if (surface->window != nullptr) {
		BtrcShimChildSurface** where = &surface->window->childSurfaces;
		while (*where != nullptr && *where != surface) { where = &(*where)->next; }
		if (*where != nullptr) { *where = surface->next; }
		surface->window = nullptr;
	}
	if (surface->viewport != nullptr) {
		wl_proxy_marshal_flags(surface->viewport, VIEWPORT_DESTROY, nullptr, wl_proxy_get_version(surface->viewport), WL_MARSHAL_FLAG_DESTROY);
		surface->viewport = nullptr;
	}
	if (surface->subsurface != nullptr) { wl_subsurface_destroy(surface->subsurface); surface->subsurface = nullptr; }
	if (surface->surface != nullptr) { wl_surface_destroy(surface->surface); surface->surface = nullptr; }
	delete surface;
}

} // namespace

const BtrcShimChildSurfaceFamily btrcQtChildSurfaceFamily = {
	.size = sizeof(BtrcShimChildSurfaceFamily),
	.childSurfaceCreate = qtChildSurfaceCreate,
	.childSurfaceSource = qtChildSurfaceSource,
	.childSurfacePlace = qtChildSurfacePlace,
	.childSurfaceDestroy = qtChildSurfaceDestroy,
};

/* A window named for the portal: on Wayland an xdg-foreign handle the
 * compositor gives for the window's surface, which comes back on a queue of
 * the export's own; on X11 the window's id. */
struct BtrcShimWindowExport {
	QByteArray identifier;
	wl_event_queue* queue = nullptr;
	wl_proxy* exported = nullptr;
};

namespace {

void onHandle(void* data, wl_proxy* exported, const char* handle) {
	auto* record = static_cast<BtrcShimWindowExport*>(data);
	(void)exported;
	if (handle != nullptr && handle[0] != '\0') { record->identifier = QByteArray("wayland:") + handle; }
}

/* A listener is an array of function pointers in event order. */
struct ExportedListener {
	void (*handle)(void* data, wl_proxy* exported, const char* handle);
};

const ExportedListener exportedListener = {onHandle};

BtrcShimWindowExport* portalExport(BtrcShimWindow* window) {
	if (window == nullptr || !window->window->isVisible()) { return nullptr; }
	QString platform = QGuiApplication::platformName();
	if (platform == QLatin1String("xcb")) {
		auto* record = new BtrcShimWindowExport;
		record->identifier = QByteArray("x11:") + QByteArray::number((qulonglong)window->window->winId(), 16);
		return record;
	}
	wl_display* display = displayOfQt();
	wl_surface* surface = display == nullptr ? nullptr : surfaceOf(window);
	if (surface == nullptr) { return nullptr; }
	bindGlobals(display);
	if (globals.exporter == nullptr) { return nullptr; }
	auto* record = new BtrcShimWindowExport;
	record->queue = wl_display_create_queue(display);
	auto* exporter = static_cast<wl_proxy*>(wl_proxy_create_wrapper(globals.exporter));
	wl_proxy_set_queue(exporter, record->queue);
	record->exported = wl_proxy_marshal_flags(exporter, EXPORTER_EXPORT_TOPLEVEL, &exportedInterface, wl_proxy_get_version(exporter), 0, nullptr, surface);
	wl_proxy_wrapper_destroy(exporter);
	wl_proxy_add_listener(record->exported, reinterpret_cast<void (**)(void)>(const_cast<ExportedListener*>(&exportedListener)), record);
	wl_display_flush(display);
	return record;
}

/* Empty until the compositor has answered: each call reads what has come. */
const char* portalIdentifier(BtrcShimWindowExport* record) {
	if (record == nullptr) { return nullptr; }
	if (record->identifier.isEmpty() && record->queue != nullptr) {
		wl_display* display = displayOfQt();
		if (display != nullptr) { wl_display_roundtrip_queue(display, record->queue); }
	}
	return record->identifier.isEmpty() ? nullptr : record->identifier.constData();
}

void portalRelease(BtrcShimWindowExport* record) {
	if (record == nullptr) { return; }
	if (record->exported != nullptr) { wl_proxy_marshal_flags(record->exported, EXPORTED_DESTROY, nullptr, wl_proxy_get_version(record->exported), WL_MARSHAL_FLAG_DESTROY); }
	if (record->queue != nullptr) { wl_event_queue_destroy(record->queue); }
	delete record;
}

} // namespace

const BtrcShimPortalFamily btrcQtPortalFamily = {
	.size = sizeof(BtrcShimPortalFamily),
	.portalExport = portalExport,
	.portalIdentifier = portalIdentifier,
	.portalRelease = portalRelease,
};

/* Frame layers. Each shared frame view shows its frames on a subsurface of its own, above the
 * window's surface where the view is: the compositor takes each frame's dma-buf as it is, and the
 * window is not repainted for it. A buffer is made once for each dma-buf a producer sends, known
 * by its inode, and kept while the producer cycles through its few. */

struct BtrcQtFrameLayer {
	struct Kept {
		dev_t device = 0;
		ino_t inode = 0;
		BtrcQtDmaBuf frame = {};
		wl_buffer* buffer = nullptr;
		unsigned long long used = 0;
	};
	wl_display* display = nullptr;
	wl_event_queue* queue = nullptr;
	wl_proxy* dmabuf = nullptr;
	wl_surface* surface = nullptr;
	wl_proxy* viewport = nullptr;
	wl_subsurface* subsurface = nullptr;
	wl_surface* parent = nullptr;
	Kept kept[6];
	unsigned long long uses = 0;
	wl_buffer* attached = nullptr;
	/* Where it shows on the parent, and the part of the frame shown there. */
	QRect target;
	QRectF source;
	/* A layout the compositor declined: such frames are copied instead. */
	uint32_t declinedFourcc = 0;
	uint64_t declinedModifier = 0;
};

namespace {

bool sameLayout(const BtrcQtDmaBuf& a, const BtrcQtDmaBuf& b) {
	if (a.width != b.width || a.height != b.height || a.fourcc != b.fourcc || a.modifier != b.modifier || a.planes != b.planes) { return false; }
	for (int plane = 0; plane < a.planes; plane++) {
		if (a.offset[plane] != b.offset[plane] || a.stride[plane] != b.stride[plane]) { return false; }
	}
	return true;
}

struct Creation {
	wl_buffer* buffer = nullptr;
	bool done = false;
};

void onCreated(void* data, wl_proxy* params, wl_buffer* buffer) {
	(void)params;
	auto* creation = static_cast<Creation*>(data);
	creation->buffer = buffer;
	creation->done = true;
}

void onFailed(void* data, wl_proxy* params) {
	(void)params;
	static_cast<Creation*>(data)->done = true;
}

struct ParamsListener {
	void (*created)(void* data, wl_proxy* params, wl_buffer* buffer);
	void (*failed)(void* data, wl_proxy* params);
};

const ParamsListener paramsListener = {onCreated, onFailed};

/* A buffer of the frame's planes, asked of the compositor on the layer's own queue so that nothing
 * of Qt's runs meanwhile. Null when the compositor declines the layout. */
wl_buffer* createBuffer(BtrcQtFrameLayer* layer, const BtrcQtDmaBuf& frame) {
	wl_proxy* params = wl_proxy_marshal_flags(layer->dmabuf, DMABUF_CREATE_PARAMS, &paramsInterface, 3, 0, nullptr);
	Creation creation;
	wl_proxy_add_listener(params, reinterpret_cast<void (**)(void)>(const_cast<ParamsListener*>(&paramsListener)), &creation);
	for (int plane = 0; plane < frame.planes; plane++) {
		wl_proxy_marshal_flags(params, PARAMS_ADD, nullptr, 3, 0, frame.fd[plane], (uint32_t)plane, frame.offset[plane], frame.stride[plane], (uint32_t)(frame.modifier >> 32), (uint32_t)(frame.modifier & 0xffffffffu));
	}
	wl_proxy_marshal_flags(params, PARAMS_CREATE, nullptr, 3, 0, (int32_t)frame.width, (int32_t)frame.height, frame.fourcc, 0u);
	while (!creation.done && wl_display_roundtrip_queue(layer->display, layer->queue) >= 0) {}
	wl_proxy_marshal_flags(params, PARAMS_DESTROY, nullptr, 3, WL_MARSHAL_FLAG_DESTROY);
	/* Its release events go where Qt dispatches them, and are ignored. */
	if (creation.buffer != nullptr) { wl_proxy_set_queue(reinterpret_cast<wl_proxy*>(creation.buffer), nullptr); }
	return creation.buffer;
}

wl_buffer* bufferFor(BtrcQtFrameLayer* layer, const BtrcQtDmaBuf& frame) {
	struct stat status;
	if (fstat(frame.fd[0], &status) != 0) { return nullptr; }
	BtrcQtFrameLayer::Kept* slot = nullptr;
	for (BtrcQtFrameLayer::Kept& kept : layer->kept) {
		if (kept.buffer != nullptr && kept.device == status.st_dev && kept.inode == status.st_ino && sameLayout(kept.frame, frame)) {
			kept.used = ++layer->uses;
			return kept.buffer;
		}
		/* The slot to fill: an empty one, else the one shown longest ago that is not on screen. */
		bool spare = kept.buffer == nullptr || kept.buffer != layer->attached;
		if (spare && (slot == nullptr || kept.used < slot->used)) { slot = &kept; }
	}
	if (frame.fourcc == layer->declinedFourcc && frame.modifier == layer->declinedModifier) { return nullptr; }
	wl_buffer* buffer = createBuffer(layer, frame);
	if (buffer == nullptr) {
		layer->declinedFourcc = frame.fourcc;
		layer->declinedModifier = frame.modifier;
		return nullptr;
	}
	if (slot->buffer != nullptr) { wl_buffer_destroy(slot->buffer); }
	slot->device = status.st_dev;
	slot->inode = status.st_ino;
	slot->frame = frame;
	slot->buffer = buffer;
	slot->used = ++layer->uses;
	return buffer;
}

BtrcShimWindow* windowOf(QWidget* widget) {
	for (BtrcShimWindow* window : btrcQtWindows()) {
		if (window->window == widget->window()) { return window; }
	}
	return nullptr;
}

/* The part of `place` that shows: inside every container of the widget, and false when a widget
 * in front of it covers any of it, which the layer above the window would hide. */
bool visiblePart(QWidget* widget, QRectF place, QRectF& shown) {
	shown = place & QRectF(widget->rect());
	for (QWidget* at = widget; !at->isWindow() && at->parentWidget() != nullptr; at = at->parentWidget()) {
		QWidget* container = at->parentWidget();
		QPoint offset = widget->mapFrom(container, QPoint(0, 0));
		shown &= QRectF(QRect(offset, container->size()));
		const QObjectList& children = container->children();
		for (qsizetype index = children.indexOf(at) + 1; index < children.size(); index++) {
			auto* above = qobject_cast<QWidget*>(children[index]);
			if (above == nullptr || above->isWindow() || !above->isVisible()) { continue; }
			if (QRectF(QRect(offset + above->pos(), above->size())).intersects(shown)) { return false; }
		}
	}
	return true;
}

/* Hangs the layer from the window's surface, which Qt makes again each time the window shows. */
bool link(BtrcQtFrameLayer* layer, QWidget* widget) {
	BtrcShimWindow* window = windowOf(widget);
	wl_surface* parent = window == nullptr ? nullptr : surfaceOf(window);
	if (parent == layer->parent) { return parent != nullptr; }
	if (layer->subsurface != nullptr) { wl_subsurface_destroy(layer->subsurface); }
	layer->subsurface = nullptr;
	layer->parent = parent;
	layer->target = QRect();
	if (parent == nullptr) { return false; }
	layer->subsurface = wl_subcompositor_get_subsurface(globals.subcompositor, layer->surface, parent);
	wl_subsurface_place_above(layer->subsurface, parent);
	wl_subsurface_set_desync(layer->subsurface);
	return true;
}

wl_fixed_t fixed(double value) { return wl_fixed_from_double(value); }

/* Puts the layer over `place`, cut to what shows; false when it cannot show there. A new place
 * applies with the window's next commit, which the widget's update brings. */
bool position(BtrcQtFrameLayer* layer, QWidget* widget, QRectF place, const BtrcQtDmaBuf& frame) {
	QRectF shown;
	if (!link(layer, widget) || !visiblePart(widget, place, shown) || place.width() < 1.0 || place.height() < 1.0) { return false; }
	BtrcShimWindow* window = windowOf(widget);
	QPoint origin = widget->mapTo(window->window, QPoint(0, 0));
	if (QWindow* native = window->window->windowHandle()) { origin += QPoint(native->frameMargins().left(), native->frameMargins().top()); }
	QRect target(origin.x() + (int)lround(shown.x()), origin.y() + (int)lround(shown.y()), (int)lround(shown.width()), (int)lround(shown.height()));
	if (target.width() < 1 || target.height() < 1) { return false; }
	double scaleX = frame.width / place.width();
	double scaleY = frame.height / place.height();
	QRectF source((shown.x() - place.x()) * scaleX, (shown.y() - place.y()) * scaleY, shown.width() * scaleX, shown.height() * scaleY);
	source &= QRectF(0.0, 0.0, frame.width, frame.height);
	if (source.width() <= 0.0 || source.height() <= 0.0) { return false; }
	if (target == layer->target && source == layer->source) { return true; }
	if (target.topLeft() != layer->target.topLeft()) {
		wl_subsurface_set_position(layer->subsurface, target.x(), target.y());
		widget->update();
	}
	layer->target = target;
	layer->source = source;
	wl_proxy_marshal_flags(layer->viewport, VIEWPORT_SET_SOURCE, nullptr, wl_proxy_get_version(layer->viewport), 0, fixed(source.x()), fixed(source.y()), fixed(source.width()), fixed(source.height()));
	wl_proxy_marshal_flags(layer->viewport, VIEWPORT_SET_DESTINATION, nullptr, wl_proxy_get_version(layer->viewport), 0, target.width(), target.height());
	return true;
}

} // namespace

BtrcQtFrameLayer* btrcQtFrameLayerNew() {
	wl_display* display = displayOfQt();
	if (display == nullptr || !bindGlobals(display) || globals.dmabuf == nullptr || globals.viewporter == nullptr || globals.subcompositor == nullptr) { return nullptr; }
	auto* layer = new BtrcQtFrameLayer;
	layer->display = display;
	layer->queue = wl_display_create_queue(display);
	layer->dmabuf = static_cast<wl_proxy*>(wl_proxy_create_wrapper(globals.dmabuf));
	wl_proxy_set_queue(layer->dmabuf, layer->queue);
	layer->surface = wl_compositor_create_surface(globals.compositor);
	layer->viewport = wl_proxy_marshal_flags(globals.viewporter, VIEWPORTER_GET_VIEWPORT, &viewportInterface, wl_proxy_get_version(globals.viewporter), 0, nullptr, layer->surface);
	wl_region* none = wl_compositor_create_region(globals.compositor);
	wl_surface_set_input_region(layer->surface, none);
	wl_region_destroy(none);
	return layer;
}

bool btrcQtFrameLayerShow(BtrcQtFrameLayer* layer, QWidget* widget, const BtrcQtDmaBuf& frame, QRectF place) {
	if (frame.planes < 1 || frame.planes > 4 || !position(layer, widget, place, frame)) { return false; }
	wl_buffer* buffer = bufferFor(layer, frame);
	if (buffer == nullptr) { return false; }
	bool mapping = layer->attached == nullptr;
	wl_surface_attach(layer->surface, buffer, 0, 0);
	wl_surface_damage_buffer(layer->surface, 0, 0, INT32_MAX, INT32_MAX);
	wl_surface_commit(layer->surface);
	wl_display_flush(layer->display);
	layer->attached = buffer;
	/* A subsurface maps with its parent's next commit. */
	if (mapping) { widget->update(); }
	return true;
}

bool btrcQtFrameLayerPlace(BtrcQtFrameLayer* layer, QWidget* widget, QRectF place, const BtrcQtDmaBuf& frame) {
	if (layer->attached == nullptr) { return true; }
	if (position(layer, widget, place, frame)) {
		wl_surface_commit(layer->surface);
		return true;
	}
	btrcQtFrameLayerHide(layer);
	return false;
}

void btrcQtFrameLayerHide(BtrcQtFrameLayer* layer) {
	if (layer->attached == nullptr) { return; }
	wl_surface_attach(layer->surface, nullptr, 0, 0);
	wl_surface_commit(layer->surface);
	wl_display_flush(layer->display);
	layer->attached = nullptr;
	layer->target = QRect();
}

void btrcQtFrameLayerFree(BtrcQtFrameLayer* layer) {
	if (layer == nullptr) { return; }
	if (layer->subsurface != nullptr) { wl_subsurface_destroy(layer->subsurface); }
	wl_proxy_marshal_flags(layer->viewport, VIEWPORT_DESTROY, nullptr, wl_proxy_get_version(layer->viewport), WL_MARSHAL_FLAG_DESTROY);
	wl_surface_destroy(layer->surface);
	for (BtrcQtFrameLayer::Kept& kept : layer->kept) {
		if (kept.buffer != nullptr) { wl_buffer_destroy(kept.buffer); }
	}
	wl_proxy_wrapper_destroy(layer->dmabuf);
	wl_event_queue_destroy(layer->queue);
	delete layer;
}
