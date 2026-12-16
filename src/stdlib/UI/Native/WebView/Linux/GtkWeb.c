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
static struct BtrcGtkWeb* allocateWeb(void);
static void createWebView(struct BtrcGtkWeb* web);
static void connectWebView(struct BtrcGtkWeb* web);
static void connectWebHost(struct BtrcGtkWeb* web);
static BtrcShimControl* createWebControl(unsigned int id, struct BtrcGtkWeb* web);
static void reportWebNavigation(struct BtrcGtkWeb* web, const char* uri, bool allowed, bool external);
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

static void reportWebNavigation(BtrcGtkWeb* web, const char* uri, bool allowed, bool external) {
	int outcome = allowed ? BTRC_SHIM_WEB_NAVIGATION_ALLOWED :
		external ? BTRC_SHIM_WEB_NAVIGATION_HANDED_TO_SYSTEM : BTRC_SHIM_WEB_NAVIGATION_REFUSED;
	btrcShimExternalPushText(web->control, BTRC_SHIM_EVENT_CONTROL_WEB_NAVIGATION, outcome, uri);
}

static gboolean btrcGtkOnWebDecide(WebKitWebView* view, WebKitPolicyDecision* decision, WebKitPolicyDecisionType type, gpointer data) {
	(void)view;
	if (type != WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION && type != WEBKIT_POLICY_DECISION_TYPE_NEW_WINDOW_ACTION) { return FALSE; }
	WebKitNavigationAction* action = webkit_navigation_policy_decision_get_navigation_action(WEBKIT_NAVIGATION_POLICY_DECISION(decision));
	const char* uri = webkit_uri_request_get_uri(webkit_navigation_action_get_request(action));
	return decideWebNavigation(data, decision, uri, type == WEBKIT_POLICY_DECISION_TYPE_NEW_WINDOW_ACTION,
		webkit_navigation_action_get_navigation_type(action) == WEBKIT_NAVIGATION_TYPE_LINK_CLICKED,
		webkit_navigation_action_is_user_gesture(action));
}

static void btrcGtkOnWebLoad(WebKitWebView* view, WebKitLoadEvent event, gpointer data) {
	(void)view;
	switch (event) {
	case WEBKIT_LOAD_STARTED: webLoadChanged(data, WEB_LOAD_START); break;
	case WEBKIT_LOAD_COMMITTED: webLoadChanged(data, WEB_LOAD_COMMIT); break;
	case WEBKIT_LOAD_FINISHED: webLoadChanged(data, WEB_LOAD_FINISH); break;
	default: break;
	}
}

static void btrcGtkOnWebMessage(WebKitUserContentManager* manager, JSCValue* value, gpointer data) {
	(void)manager;
	receiveWebMessage(data, value);
}

static void btrcGtkWebHostDestroy(void* state) {
	destroyWeb(state, &btrcGtkWebActiveCount);
}

static void btrcGtkWebHostPlace(void* state, int x, int y, int width, int height, bool visible, double scale) {
	(void)x;
	(void)y;
	(void)scale;
	placeWeb(state, width, height, visible);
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
	return createWeb(id, &btrcGtkWebActiveCount);
}

static BtrcGtkWeb* allocateWeb(void) {
	BtrcGtkWeb* web = g_new0(BtrcGtkWeb, 1);
	web->files = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, (GDestroyNotify)g_bytes_unref);
	return web;
}

static BtrcShimControl* createWebControl(unsigned int id, BtrcGtkWeb* web) {
	return btrcShimExternalCreate(id, web, &btrcGtkWebMethods);
}

static void createWebView(BtrcGtkWeb* web) {
	WebKitWebContext* context = webkit_web_context_new();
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
}

static void connectWebHost(BtrcGtkWeb* web) {
	g_signal_connect(web->window, "realize", G_CALLBACK(btrcGtkWebOnRealize), web);
}

static void connectWebView(BtrcGtkWeb* web) {
	g_signal_connect(web->view, "decide-policy", G_CALLBACK(btrcGtkOnWebDecide), web);
	g_signal_connect(web->view, "load-changed", G_CALLBACK(btrcGtkOnWebLoad), web);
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
