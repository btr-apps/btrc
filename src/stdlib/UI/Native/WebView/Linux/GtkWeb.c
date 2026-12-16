/* Linux WebKitGTK adapter for the shim toolkit's external controls
 * (Shim/ShimExternal.h): a widget of a GTK toolkit, or a picture the engine
 * paints for any other toolkit. */
#include "../Backend.h"
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wpedantic"
#include <webkit/webkit.h>
#pragma GCC diagnostic pop

struct BtrcGtkWeb;
static void btrcGtkWebClearInputRegion(GtkWidget* window);
static void startWebSnapshot(struct BtrcGtkWeb* web);
#include "GtkWebPolicy.generated.h"

static bool btrcGtkWebInitialized;
static int btrcGtkWebActiveCount;

static int btrcGtkWebPoll(void* context) {
	(void)context;
	return pollWeb(btrcGtkWebActiveCount);
}

static BtrcGtkWeb* btrcGtkWebOf(BtrcShimControl* control) {
	return (BtrcGtkWeb*)btrcShimExternalState(control);
}

static void btrcGtkWebOnSurfaceLayout(GdkSurface* surface, gint width, gint height, gpointer data) {
	(void)width;
	(void)height;
	(void)data;
	cairo_region_t* empty = cairo_region_create();
	gdk_surface_set_input_region(surface, empty);
	cairo_region_destroy(empty);
}

static void btrcGtkWebClearInputRegion(GtkWidget* window) {
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window));
	if (surface != NULL) { btrcGtkWebOnSurfaceLayout(surface, 0, 0, NULL); }
}

static void btrcGtkWebOnRealize(GtkWidget* window, gpointer data) {
	(void)data;
	GdkSurface* surface = gtk_native_get_surface(GTK_NATIVE(window));
	if (surface != NULL) {
		g_signal_connect(surface, "layout", G_CALLBACK(btrcGtkWebOnSurfaceLayout), NULL);
		btrcGtkWebClearInputRegion(window);
	}
}

static void btrcGtkWebOnSnapshot(GObject* source, GAsyncResult* result, gpointer data) {
	BtrcGtkWeb* web = data;
	GError* error = NULL;
	GdkTexture* texture = webkit_web_view_get_snapshot_finish(WEBKIT_WEB_VIEW(source), result, &error);
	if (error != NULL) { g_error_free(error); }
	finishWebSnapshot(web, texture);
}

static void startWebSnapshot(BtrcGtkWeb* web) {
	webkit_web_view_get_snapshot(
		WEBKIT_WEB_VIEW(web->view),
		WEBKIT_SNAPSHOT_REGION_VISIBLE,
		WEBKIT_SNAPSHOT_OPTIONS_NONE,
		web->snapshotCancel,
		btrcGtkWebOnSnapshot,
		web
	);
}

static void btrcGtkOnWebRequest(WebKitURISchemeRequest* request, gpointer data) {
	BtrcGtkWeb* web = data;
	const char* uri = webkit_uri_scheme_request_get_uri(request);
	GBytes* bytes = web->destroyed ? NULL : webFile(web, uri, webkit_uri_scheme_request_get_path(request));
	if (bytes == NULL) {
		GError* missing = g_error_new(G_IO_ERROR, G_IO_ERROR_NOT_FOUND, "The bundle has no %s", uri);
		webkit_uri_scheme_request_finish_error(request, missing);
		g_error_free(missing);
		return;
	}
	GInputStream* stream = g_memory_input_stream_new_from_bytes(bytes);
	WebKitURISchemeResponse* response = webkit_uri_scheme_response_new(stream, (gint64)g_bytes_get_size(bytes));
	SoupMessageHeaders* headers = soup_message_headers_new(SOUP_MESSAGE_HEADERS_RESPONSE);
	char* policy = btrcGtkWebPolicy(web);
	soup_message_headers_append(headers, "Content-Security-Policy", policy);
	g_free(policy);
	webkit_uri_scheme_response_set_content_type(response, btrcGtkWebType(webkit_uri_scheme_request_get_path(request)));
	webkit_uri_scheme_response_set_http_headers(response, headers);
	webkit_uri_scheme_request_finish_with_response(request, response);
	g_object_unref(response);
	g_object_unref(stream);
	g_bytes_unref(bytes);
}

/* Every navigation is decided here, at once: inside the bundle or to an
 * allowed origin it goes ahead. Anywhere else it does not; a link a person
 * clicked is handed to the system, which opens it in a browser. */
static gboolean btrcGtkOnWebDecide(WebKitWebView* view, WebKitPolicyDecision* decision, WebKitPolicyDecisionType type, gpointer data) {
	BtrcGtkWeb* web = data;
	if (web->destroyed) { return FALSE; }
	if (type != WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION && type != WEBKIT_POLICY_DECISION_TYPE_NEW_WINDOW_ACTION) { return FALSE; }
	WebKitNavigationAction* action = webkit_navigation_policy_decision_get_navigation_action(WEBKIT_NAVIGATION_POLICY_DECISION(decision));
	const char* uri = webkit_uri_request_get_uri(webkit_navigation_action_get_request(action));
	int outcome = BTRC_SHIM_WEB_NAVIGATION_ALLOWED;
	if (type == WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION && btrcGtkWebReaches(web, uri)) {
		webkit_policy_decision_use(decision);
	} else {
		webkit_policy_decision_ignore(decision);
		outcome = BTRC_SHIM_WEB_NAVIGATION_REFUSED;
		if (webExternalLink(uri, webkit_navigation_action_get_navigation_type(action) == WEBKIT_NAVIGATION_TYPE_LINK_CLICKED,
		                    webkit_navigation_action_is_user_gesture(action))) {
			GtkUriLauncher* launcher = gtk_uri_launcher_new(uri);
			GtkRoot* root = gtk_widget_get_root(GTK_WIDGET(view));
			gtk_uri_launcher_launch(launcher, GTK_IS_WINDOW(root) ? GTK_WINDOW(root) : NULL, NULL, NULL, NULL);
			g_object_unref(launcher);
			outcome = BTRC_SHIM_WEB_NAVIGATION_HANDED_TO_SYSTEM;
		}
	}
	btrcShimExternalPushText(web->control, BTRC_SHIM_EVENT_CONTROL_WEB_NAVIGATION, outcome, uri);
	return TRUE;
}

static void btrcGtkOnWebLoad(WebKitWebView* view, WebKitLoadEvent event, gpointer data) {
	BtrcGtkWeb* web = data;
	if (web->destroyed) { return; }
	if (event == WEBKIT_LOAD_STARTED) { web->loaded = false; }
	if (event == WEBKIT_LOAD_COMMITTED) { gtk_widget_queue_draw(GTK_WIDGET(view)); return; }
	if (event == WEBKIT_LOAD_FINISHED) { finishWebLoad(web); }
}

/* The page's window.btrc.post hands over the JSON of its value. */
static void btrcGtkOnWebMessage(WebKitUserContentManager* manager, JSCValue* value, gpointer data) {
	BtrcGtkWeb* web = data;
	(void)manager;
	if (web->destroyed) { return; }
	char* json = jsc_value_to_string(value);
	btrcShimExternalPushText(web->control, BTRC_SHIM_EVENT_CONTROL_WEB_MESSAGE, 0, json);
	g_free(json);
}

static void btrcGtkWebHostDestroy(void* state) {
	BtrcGtkWeb* web = state;
	if (!stopWeb(web, &btrcGtkWebActiveCount)) { return; }
	if (web->manager != NULL) { g_signal_handlers_disconnect_by_data(web->manager, web); }
	if (web->view != NULL) { g_signal_handlers_disconnect_by_data(web->view, web); }
	if (web->window != NULL) {
		g_signal_handlers_disconnect_by_data(web->window, web);
		gtk_window_destroy(GTK_WINDOW(web->window));
		web->window = NULL;
	}
	/* An adopted view belongs to the toolkit, which lets go of it next. */
	web->view = NULL;
	btrcGtkWebUnref(web);
}

static void btrcGtkWebHostPlace(void* state, int x, int y, int width, int height, bool visible, double scale) {
	(void)x;
	(void)y;
	(void)scale;
	placeWeb(state, width, height, visible);
}

static WebModifiers webModifiers(unsigned int mask) {
	return (WebModifiers){
		.shift = (mask & BTRC_SHIM_MOD_SHIFT) != 0,
		.control = (mask & BTRC_SHIM_MOD_CTRL) != 0,
		.alt = (mask & BTRC_SHIM_MOD_ALT) != 0,
		.meta = (mask & BTRC_SHIM_MOD_GUI) != 0,
	};
}

static void btrcGtkWebHostPointer(void* state, unsigned int type, double x, double y, unsigned int button, unsigned int modifiers) {
	WebModifiers keys = webModifiers(modifiers);
	webPointer(state, type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN, type == BTRC_SHIM_EVENT_MOUSE_BUTTON_UP,
	           type == BTRC_SHIM_EVENT_MOUSE_MOTION, x, y, button, &keys);
}

static void btrcGtkWebHostScroll(void* state, double x, double y, double dx, double dy, bool precise, unsigned int modifiers) {
	WebModifiers keys = webModifiers(modifiers);
	webScroll(state, x, y, dx, dy, precise, &keys);
}

static const char* btrcGtkWebKeyName(unsigned int key) {
	switch (key) {
	case BTRC_SHIM_KEY_ESCAPE: return "Escape";
	case BTRC_SHIM_KEY_RETURN:
	case BTRC_SHIM_KEY_KP_ENTER: return "Enter";
	case BTRC_SHIM_KEY_SPACE: return " ";
	case BTRC_SHIM_KEY_LEFT: return "ArrowLeft";
	case BTRC_SHIM_KEY_RIGHT: return "ArrowRight";
	case BTRC_SHIM_KEY_UP: return "ArrowUp";
	case BTRC_SHIM_KEY_DOWN: return "ArrowDown";
	case BTRC_SHIM_KEY_TAB: return "Tab";
	case BTRC_SHIM_KEY_BACKSPACE: return "Backspace";
	case BTRC_SHIM_KEY_DELETE: return "Delete";
	case BTRC_SHIM_KEY_HOME: return "Home";
	case BTRC_SHIM_KEY_END: return "End";
	default: return NULL;
	}
}

static void btrcGtkWebHostKey(void* state, unsigned int type, unsigned int key, unsigned int scancode, unsigned int modifiers, bool repeat) {
	WebModifiers keys = webModifiers(modifiers);
	webKey(state, type == BTRC_SHIM_EVENT_KEY_DOWN, btrcGtkWebKeyName(key), scancode, &keys, repeat);
}

static const BtrcShimExternalMethods btrcGtkWebMethods = {
	.destroy = btrcGtkWebHostDestroy,
	.place = btrcGtkWebHostPlace,
	.paint = btrcGtkWebHostPaint,
	.pointer = btrcGtkWebHostPointer,
	.scroll = btrcGtkWebHostScroll,
	.key = btrcGtkWebHostKey,
	.text = btrcGtkWebHostText,
	.focus = btrcGtkWebHostFocus,
};

static BtrcShimControl* btrcEmbeddedWebCreate(unsigned int id) {
	if (!btrcGtkWebInitialized) {
		if (!gtk_init_check()) { return NULL; }
		static const BtrcEmbeddedWebSnapshots snapshots = {&btrcGtkWebMethods, btrcGtkWebBorrow};
		btrcEmbeddedWebRegisterSnapshots(&snapshots);
		btrcShimExternalRegisterPoller(btrcGtkWebPoll, NULL);
		btrcGtkWebInitialized = true;
	}
	BtrcGtkWeb* web = g_new0(BtrcGtkWeb, 1);
	web->refs = 1;
	web->snapshotCancel = g_cancellable_new();
	web->files = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, (GDestroyNotify)g_bytes_unref);
	/* Its own context, so that app: means this view's bundle and no other's,
	 * and a session that keeps nothing. */
	WebKitWebContext* context = webkit_web_context_new();
	/* An adopted view may keep its scheme handler past control destruction. */
	web->refs++;
	webkit_web_context_register_uri_scheme(context, "app", btrcGtkOnWebRequest, web, btrcGtkWebUnref);
	webkit_security_manager_register_uri_scheme_as_secure(webkit_web_context_get_security_manager(context), "app");
	WebKitNetworkSession* session = webkit_network_session_new_ephemeral();
	WebKitUserContentManager* manager = webkit_user_content_manager_new();
	WebKitUserScript* bridge = webkit_user_script_new(
		"window.btrc = { onMessage: null, post: function (value) { window.webkit.messageHandlers.btrc.postMessage(JSON.stringify(value)); } };",
		WEBKIT_USER_CONTENT_INJECT_TOP_FRAME, WEBKIT_USER_SCRIPT_INJECT_AT_DOCUMENT_START, NULL, NULL);
	webkit_user_content_manager_add_script(manager, bridge);
	webkit_user_script_unref(bridge);
	webkit_user_content_manager_register_script_message_handler(manager, "btrc", NULL);
	GtkWidget* view = g_object_new(WEBKIT_TYPE_WEB_VIEW, "web-context", context, "network-session", session, "user-content-manager", manager, NULL);
	g_signal_connect(manager, "script-message-received::btrc", G_CALLBACK(btrcGtkOnWebMessage), web);
	web->manager = manager;
	g_object_unref(session);
	g_object_unref(context);
	web->view = view;
	web->placedWidth = 320;
	web->placedHeight = 240;
	web->control = btrcShimExternalCreate(id, web, &btrcGtkWebMethods);
	if (web->control == NULL) {
		btrcGtkWebActiveCount++;
		g_object_ref_sink(view);
		g_object_unref(view);
		web->view = NULL;
		btrcGtkWebHostDestroy(web);
		return NULL;
	}
	/* A GTK toolkit shows the web view itself, as one of its widgets. */
	if (!btrcShimExternalAdoptWidget(web->control, view)) {
		/* Otherwise host the WebKitWebView in a click-through backing
		 * GtkWindow at minimal non-zero opacity (user_alpha = 1/255) so GTK4
		 * does not short-circuit gtk_widget_create_render_node() and skip
		 * WebKitWebView::snapshot(), keeping WebKit's frame clock and
		 * requestAnimationFrame ticks active while the toolkit's window owns
		 * visible stacking, focus, and pointer z-order. */
		GtkWidget* host = gtk_window_new();
		gtk_window_set_decorated(GTK_WINDOW(host), FALSE);
		gtk_window_set_resizable(GTK_WINDOW(host), TRUE);
		gtk_window_set_default_size(GTK_WINDOW(host), 320, 240);
		gtk_widget_set_opacity(host, 0.005);
		gtk_widget_set_can_target(host, FALSE);
		gtk_widget_set_focusable(host, FALSE);
		gtk_window_set_child(GTK_WINDOW(host), view);
		g_signal_connect(host, "realize", G_CALLBACK(btrcGtkWebOnRealize), web);
		gtk_widget_set_visible(host, TRUE);
		btrcGtkWebClearInputRegion(host);
		web->window = host;
	}
	btrcGtkWebActiveCount++;
	g_signal_connect(view, "decide-policy", G_CALLBACK(btrcGtkOnWebDecide), web);
	g_signal_connect(view, "load-changed", G_CALLBACK(btrcGtkOnWebLoad), web);
	return web->control;
}

static void btrcEmbeddedWebServeDirectory(BtrcShimControl* control, const char* directory) {
	serveWebRoot(btrcGtkWebOf(control), directory);
}

static void btrcEmbeddedWebServeFiles(BtrcShimControl* control) {
	serveWebRoot(btrcGtkWebOf(control), NULL);
}

static void btrcEmbeddedWebServeFile(BtrcShimControl* control, const char* path, const unsigned char* bytes, unsigned long long length) {
	serveWebFile(btrcGtkWebOf(control), path, bytes, length);
}

static void btrcEmbeddedWebAllowOrigin(BtrcShimControl* control, const char* origin) {
	BtrcGtkWeb* web = btrcGtkWebOf(control);
	if (web == NULL) { return; }
	appendWebString(&web->origins, origin);
}

static void btrcEmbeddedWebLoad(BtrcShimControl* control, const char* entryPath) {
	loadWeb(btrcGtkWebOf(control), entryPath);
}

static void btrcEmbeddedWebPost(BtrcShimControl* control, const char* json) {
	postWebMessage(btrcGtkWebOf(control), json);
}
