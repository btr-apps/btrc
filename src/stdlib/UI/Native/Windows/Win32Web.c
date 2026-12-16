/* The Win32 shim's web view; ../Shim/ShimWeb.h is the contract.
 *
 * The engine is WebView2 (Microsoft Edge's Evergreen WebView2 Runtime, which
 * ships with Windows 11). The shim locates EmbeddedBrowserWebView.dll via
 * WEBVIEW2_BROWSER_EXECUTABLE_FOLDER or the EdgeUpdate registry keys, loads it
 * by absolute path, and activates it through its runtime entry point; without
 * the engine, no web view can be made and the shim says so. The engine answers
 * in its own time, on this thread's message loop, so what a program asks of a
 * view before the engine has made it is kept and done then.
 *
 * A view's bundle is the origin app://bundle: the scheme is registered with
 * the engine as a secure one, and every request to it is answered here from
 * the bundle's directory or files. */
#include "../Shim/ShimBuiltinNames.h"
#include "../Shim/ShimToolkit.h"
#include "Win32ShimPrivate.h"

#include <shellapi.h>
#include <shlwapi.h>
#include <stdio.h>
#include <wchar.h>
#include "WebView2Interfaces.h"

#define BTRC_SHIM_ENTRY(type, function, member, parameters, arguments) .member = function,
#define BTRC_SHIM_ENTRY_VOID(function, member, parameters, arguments) .member = function,
const BtrcShimWebFamily btrcShimBuiltinWeb = {.size = sizeof(BtrcShimWebFamily), BTRC_SHIM_WEB(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};

#define BTRC_WIN_GUID(name, a, b, c, d0, d1, d2, d3, d4, d5, d6, d7) static const GUID name = {a, b, c, {d0, d1, d2, d3, d4, d5, d6, d7}}
BTRC_WIN_GUID(btrcWinIidUnknown, 0x00000000, 0x0000, 0x0000, 0xc0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46);
BTRC_WIN_GUID(btrcWinIidEnvironmentCompleted, 0x4e8a3389, 0xc9d8, 0x4bd2, 0xb6, 0xb5, 0x12, 0x4f, 0xee, 0x6c, 0xc1, 0x4d);
BTRC_WIN_GUID(btrcWinIidControllerCompleted, 0x6c4819f3, 0xc9b7, 0x4260, 0x81, 0x27, 0xc9, 0xf5, 0xbd, 0xe7, 0xf6, 0x8c);
BTRC_WIN_GUID(btrcWinIidBridgeCompleted, 0xb99369f3, 0x9b11, 0x47b5, 0xbc, 0x6f, 0x8e, 0x78, 0x95, 0xfc, 0xea, 0x17);
BTRC_WIN_GUID(btrcWinIidWebMessageReceived, 0x57213f19, 0x00e6, 0x49fa, 0x8e, 0x07, 0x89, 0x8e, 0xa0, 0x1e, 0xcb, 0xd2);
BTRC_WIN_GUID(btrcWinIidNavigationStarting, 0x9adbe429, 0xf36d, 0x432b, 0x9d, 0xdc, 0xf8, 0x88, 0x1f, 0xbd, 0x76, 0xe3);
BTRC_WIN_GUID(btrcWinIidNavigationCompleted, 0xd33a35bf, 0x1c49, 0x4f98, 0x93, 0xab, 0x00, 0x6e, 0x05, 0x33, 0xfe, 0x1c);
BTRC_WIN_GUID(btrcWinIidNewWindowRequested, 0xd4c185fe, 0xc81c, 0x4989, 0x97, 0xaf, 0x2d, 0x3f, 0xa7, 0xab, 0x56, 0x51);
BTRC_WIN_GUID(btrcWinIidWebResourceRequested, 0xab00b74c, 0x15f1, 0x4646, 0x80, 0xe8, 0xe7, 0x63, 0x41, 0xd2, 0x5d, 0x71);
BTRC_WIN_GUID(btrcWinIidEnvironmentOptions, 0x2fde08a8, 0x1e9a, 0x4766, 0x8c, 0x05, 0x95, 0xa9, 0xce, 0xb9, 0xd1, 0xc5);
BTRC_WIN_GUID(btrcWinIidEnvironmentOptions4, 0xac52d13f, 0x0d38, 0x475a, 0x9d, 0xca, 0x87, 0x65, 0x80, 0xd6, 0x79, 0x3e);
BTRC_WIN_GUID(btrcWinIidCustomSchemeRegistration, 0xd60ac92c, 0x37a6, 0x4b26, 0xa3, 0x9e, 0x95, 0xcf, 0xe5, 0x90, 0x47, 0xbb);
BTRC_WIN_GUID(btrcWinIidEnvironment10, 0xee0eb9df, 0x6f12, 0x46ce, 0xb5, 0x3f, 0x3f, 0x47, 0xb9, 0xc9, 0x28, 0xe0);

/* The engine version this file was written against: reported to the runtime
 * through ICoreWebView2EnvironmentOptions::get_TargetCompatibleBrowserVersion. */
#define BTRC_WIN_WEBVIEW2_VERSION L"131.0.2903.40"

#if defined(__aarch64__) || defined(_M_ARM64)
#define BTRC_WIN_WEBVIEW2_ARCH L"arm64"
#elif defined(__x86_64__) || defined(_M_X64)
#define BTRC_WIN_WEBVIEW2_ARCH L"x64"
#elif defined(__i386__) || defined(_M_IX86)
#define BTRC_WIN_WEBVIEW2_ARCH L"x86"
#else
#error "Unsupported Windows architecture for WebView2 runtime discovery"
#endif

#define BTRC_WIN_WEBVIEW2_CLIENT_GUID L"{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
#define BTRC_WIN_WEBVIEW2_CLIENT_STATE_KEY L"SOFTWARE\\Microsoft\\EdgeUpdate\\ClientState\\" BTRC_WIN_WEBVIEW2_CLIENT_GUID
#define BTRC_WIN_WEBVIEW2_CLIENTS_KEY L"SOFTWARE\\Microsoft\\EdgeUpdate\\Clients\\" BTRC_WIN_WEBVIEW2_CLIENT_GUID
#define BTRC_WIN_WEBVIEW2_DLL_SUFFIX L"EBWebView\\" BTRC_WIN_WEBVIEW2_ARCH L"\\EmbeddedBrowserWebView.dll"

typedef struct BtrcWinWeb BtrcWinWeb;
static void webPostJson(BtrcWinWeb* web, const wchar_t* json);
static HANDLE webOpenFile(const wchar_t* path);
static LONGLONG webFileSize(HANDLE handle);
static bool webReadFile(HANDLE handle, unsigned char* bytes, UINT32 length);
static void webRespond(ICoreWebView2WebResourceRequestedEventArgs* args, IStream* stream, int status, const wchar_t* headers);
static void webReleaseStream(IStream* stream);
static void webKeepEnvironment(ICoreWebView2Environment* environment);
static void webEnvironmentFailure(HRESULT result);
static bool webAttachController(BtrcWinWeb* web, ICoreWebView2Controller* controller);
static void webListen(BtrcWinWeb* web);
static bool webInstallBridge(BtrcWinWeb* web);
static void webShowController(BtrcWinWeb* web);
static void btrcWinWebResize(BtrcWinWeb* web);
static void webBlockWindow(ICoreWebView2NewWindowRequestedEventArgs* args);
static void webCancelNavigation(ICoreWebView2NavigationStartingEventArgs* args);
static wchar_t* webEventText(int kind, void* payload);
static void webDetach(BtrcWinWeb* web);
static bool webRegisterHost(void);
static bool btrcWinWebIsDirectory(const wchar_t* path);
static bool btrcWinWebIsRegularFile(const wchar_t* path);

static void btrcWinWebStart(BtrcWinWeb* web);
static void btrcWinWebFailMissingDll(const wchar_t* missingPath);
struct WebWideSpan;
struct WebRegistryRead;
static struct WebRegistryRead webReadRegistry(HKEY key, const wchar_t* name, struct WebWideSpan output);
static bool webLaunch(const wchar_t* dllPath, int runtimeType);
static void webNavigate(BtrcWinWeb* web, const wchar_t* address);
static void webReport(BtrcWinWeb* web, bool navigation, int outcome, const char* text);

static HKEY webRegistryKey(bool machine, bool alternate, bool state) {
	HKEY key = NULL;
	HKEY hive = machine ? HKEY_LOCAL_MACHINE : HKEY_CURRENT_USER;
	REGSAM access = KEY_READ | (alternate ? (machine ? KEY_WOW64_64KEY : 0u) : KEY_WOW64_32KEY);
	const wchar_t* name = state ? BTRC_WIN_WEBVIEW2_CLIENT_STATE_KEY : BTRC_WIN_WEBVIEW2_CLIENTS_KEY;
	return RegOpenKeyExW(hive, name, 0u, access, &key) == ERROR_SUCCESS ? key : NULL;
}

#define webRegistryName(name) L##name
#define webEnvironment(name, output, capacity) GetEnvironmentVariableW(L##name, output, capacity)
#define webApplicationFolder() L"Microsoft\\EdgeWebView\\Application"
#define webOpenExternal(address) ShellExecuteW(NULL, L"open", address, NULL, NULL, SW_SHOWNORMAL)
#include "Win32WebPolicy.generated.h"
#undef webRegistryName
#undef webEnvironment
#undef webApplicationFolder
#undef webOpenExternal

_Static_assert(WEB_ALLOW == BTRC_SHIM_WEB_NAVIGATION_ALLOWED && WEB_REFUSE == BTRC_SHIM_WEB_NAVIGATION_REFUSED &&
	WEB_EXTERNAL == BTRC_SHIM_WEB_NAVIGATION_HANDED_TO_SYSTEM, "WebView navigation decisions");
_Static_assert(WEB_ORDINAL_EQUAL == CSTR_EQUAL, "Win32 ordinal equality");

struct BtrcWinWeb {
	LONG references;
	BtrcShimControl* control;
	HWND host;
	ICoreWebView2Controller* controller;
	ICoreWebView2* view;
	WinWebState state;
};

/* One engine for the process, made on first use. */
static struct {
	HMODULE loader;
	ICoreWebView2Environment* environment;
	WebEngine state;
} btrcWinEngine;

/* The control and each COM handler hold a reference. A handler can outlive
 * the HWND while an asynchronous operation completes. */
static void btrcWinWebRelease(BtrcWinWeb* web) {
	if (web != NULL && InterlockedDecrement(&web->references) == 0) { free(web); }
}

static LPWSTR btrcWinWebTaskCopy(const wchar_t* text) {
	size_t bytes = (wcslen(text) + 1u) * sizeof *text;
	LPWSTR copy = CoTaskMemAlloc(bytes);
	if (copy != NULL) { memcpy(copy, text, bytes); }
	return copy;
}

/* An event handler: every WebView2 handler interface is IUnknown and one
 * Invoke of two arguments. `kind` says which, and which arguments. */
typedef struct BtrcWinHandler BtrcWinHandler;
typedef struct BtrcWinHandlerVtbl {
	HRESULT (STDMETHODCALLTYPE* QueryInterface)(BtrcWinHandler* self, REFIID identity, void** object);
	ULONG (STDMETHODCALLTYPE* AddRef)(BtrcWinHandler* self);
	ULONG (STDMETHODCALLTYPE* Release)(BtrcWinHandler* self);
	HRESULT (STDMETHODCALLTYPE* Invoke)(BtrcWinHandler* self, void* first, void* second);
} BtrcWinHandlerVtbl;
struct BtrcWinHandler {
	const BtrcWinHandlerVtbl* lpVtbl;
	LONG references;
	int kind;
	const GUID* identity;
	BtrcWinWeb* web;
};

static HRESULT STDMETHODCALLTYPE btrcWinHandlerQuery(BtrcWinHandler* self, REFIID identity, void** object) {
	if (object == NULL) { return E_POINTER; }
	if (IsEqualGUID(identity, &btrcWinIidUnknown) || IsEqualGUID(identity, self->identity)) {
		*object = self;
		InterlockedIncrement(&self->references);
		return S_OK;
	}
	*object = NULL;
	return E_NOINTERFACE;
}

static ULONG STDMETHODCALLTYPE btrcWinHandlerAddRef(BtrcWinHandler* self) { return (ULONG)InterlockedIncrement(&self->references); }

static ULONG STDMETHODCALLTYPE btrcWinHandlerRelease(BtrcWinHandler* self) {
	LONG left = InterlockedDecrement(&self->references);
	if (left == 0) { btrcWinWebRelease(self->web); free(self); }
	return (ULONG)left;
}

static HANDLE webOpenFile(const wchar_t* path) {
	HANDLE handle = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}

static LONGLONG webFileSize(HANDLE handle) {
	LARGE_INTEGER size;
	return GetFileSizeEx(handle, &size) ? size.QuadPart : -1;
}

static bool webReadFile(HANDLE handle, unsigned char* bytes, UINT32 length) {
	DWORD read = 0;
	return ReadFile(handle, bytes, length, &read, NULL) && read == length;
}

static void webPostJson(BtrcWinWeb* web, const wchar_t* json) {
	if (web->view != NULL) { web->view->lpVtbl->PostWebMessageAsJson(web->view, json); }
}

static void webNavigate(BtrcWinWeb* web, const wchar_t* address) {
	if (web->view != NULL) { web->view->lpVtbl->Navigate(web->view, address); }
}

static void btrcWinWebResize(BtrcWinWeb* web) {
	RECT bounds;
	if (web->controller != NULL && GetClientRect(web->host, &bounds)) { web->controller->lpVtbl->put_Bounds(web->controller, bounds); }
}

static BtrcWinHandler* btrcWinHandlerNew(int kind, const GUID* identity, BtrcWinWeb* web);

static bool webAttachController(BtrcWinWeb* web, ICoreWebView2Controller* controller) {
	web->controller = controller;
	controller->lpVtbl->AddRef(controller);
	ICoreWebView2* view = NULL;
	if (FAILED(controller->lpVtbl->get_CoreWebView2(controller, &view)) || view == NULL) { return false; }
	if (web->state.closed) { view->lpVtbl->Release(view); return false; }
	web->view = view;
	/* A web view's input window may belong to its browser process. Let a
	 * private test session verify that process against the hosting view. */
	wchar_t session[2];
	UINT32 browser = 0;
	if (GetEnvironmentVariableW(L"BTRC_UI_PRIVATE_SESSION", session, 2) == 1 && session[0] == L'1' &&
		SUCCEEDED(web->view->lpVtbl->get_BrowserProcessId(web->view, &browser)) && browser != 0 && !web->state.closed) {
		SetPropW(web->host, L"BtrcWebBrowserProcess", (HANDLE)(UINT_PTR)browser);
	}
	if (web->state.closed) { return false; }
	ICoreWebView2Settings* settings = NULL;
	if (SUCCEEDED(web->view->lpVtbl->get_Settings(web->view, &settings)) && settings != NULL) {
		settings->lpVtbl->put_IsStatusBarEnabled(settings, FALSE);
		settings->lpVtbl->put_AreDevToolsEnabled(settings, FALSE);
		settings->lpVtbl->Release(settings);
	}
	return true;
}

static void webListen(BtrcWinWeb* web) {
	EventRegistrationToken token;
	static const struct { int kind; const GUID* identity; } events[] = {
		{BTRC_WIN_MESSAGE, &btrcWinIidWebMessageReceived}, {BTRC_WIN_STARTING, &btrcWinIidNavigationStarting}, {BTRC_WIN_COMPLETED, &btrcWinIidNavigationCompleted},
		{BTRC_WIN_NEW_WINDOW, &btrcWinIidNewWindowRequested}, {BTRC_WIN_RESOURCE, &btrcWinIidWebResourceRequested},
	};
	for (size_t index = 0; !web->state.closed && index < sizeof events / sizeof events[0]; index++) {
		BtrcWinHandler* handler = btrcWinHandlerNew(events[index].kind, events[index].identity, web);
		if (handler == NULL) { continue; }
		switch (events[index].kind) {
		case BTRC_WIN_MESSAGE: web->view->lpVtbl->add_WebMessageReceived(web->view, (ICoreWebView2WebMessageReceivedEventHandler*)handler, &token); break;
		case BTRC_WIN_STARTING: web->view->lpVtbl->add_NavigationStarting(web->view, (ICoreWebView2NavigationStartingEventHandler*)handler, &token); break;
		case BTRC_WIN_COMPLETED: web->view->lpVtbl->add_NavigationCompleted(web->view, (ICoreWebView2NavigationCompletedEventHandler*)handler, &token); break;
		case BTRC_WIN_NEW_WINDOW: web->view->lpVtbl->add_NewWindowRequested(web->view, (ICoreWebView2NewWindowRequestedEventHandler*)handler, &token); break;
		default: web->view->lpVtbl->add_WebResourceRequested(web->view, (ICoreWebView2WebResourceRequestedEventHandler*)handler, &token); break;
		}
		handler->lpVtbl->Release(handler);
	}
	if (web->state.closed) { return; }
	web->view->lpVtbl->AddWebResourceRequestedFilter(web->view, L"app://bundle/*", COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL);
}

static bool webInstallBridge(BtrcWinWeb* web) {
	/* The page's side of the bridge. It also says when a person clicks a
	 * link: the engine calls a navigation "user initiated" when a script
	 * the program ran started it, so only a click the browser itself
	 * vouches for (isTrusted) counts as a person's. */
	BtrcWinHandler* bridge = btrcWinHandlerNew(BTRC_WIN_BRIDGE, &btrcWinIidBridgeCompleted, web);
	if (bridge == NULL) { btrcWinFail("out of memory"); return false; }
	HRESULT requested = web->view->lpVtbl->AddScriptToExecuteOnDocumentCreated(web->view,
		L"window.btrc = { onMessage: null, post: function (value) { window.chrome.webview.postMessage(JSON.stringify(value)); } };"
		L"window.chrome.webview.addEventListener('message', function (event) {"
		L" if (window.btrc && typeof window.btrc.onMessage === 'function') { window.btrc.onMessage(event.data); } });"
		L"document.addEventListener('click', function (event) {"
		L" var link = event.isTrusted && event.target && event.target.closest ? event.target.closest('a[href]') : null;"
		L" if (link) { window.chrome.webview.postMessage('\\u0001link:' + link.href); } }, true);", (ICoreWebView2AddScriptToExecuteOnDocumentCreatedCompletedHandler*)bridge);
	bridge->lpVtbl->Release(bridge);
	if (FAILED(requested)) { btrcWinFail("the WebView2 page bridge could not be registered"); return false; }
	return true;
}

static void webShowController(BtrcWinWeb* web) {
	web->controller->lpVtbl->put_IsVisible(web->controller, TRUE);
}

static void btrcWinWebStart(BtrcWinWeb* web) {
	BtrcWinHandler* handler = btrcWinHandlerNew(BTRC_WIN_CONTROLLER, &btrcWinIidControllerCompleted, web);
	if (handler == NULL) { return; }
	/* A view keeps nothing: its profile is a private one, where the engine
	 * is new enough to have them. */
	ICoreWebView2Environment10* modern = NULL;
	ICoreWebView2ControllerOptions* options = NULL;
	ICoreWebView2CreateCoreWebView2ControllerCompletedHandler* completed = (ICoreWebView2CreateCoreWebView2ControllerCompletedHandler*)handler;
	if (SUCCEEDED(btrcWinEngine.environment->lpVtbl->QueryInterface(btrcWinEngine.environment, &btrcWinIidEnvironment10, (void**)&modern)) && modern != NULL &&
			SUCCEEDED(modern->lpVtbl->CreateCoreWebView2ControllerOptions(modern, &options)) && options != NULL) {
		options->lpVtbl->put_IsInPrivateModeEnabled(options, TRUE);
		modern->lpVtbl->CreateCoreWebView2ControllerWithOptions(modern, web->host, options, completed);
	} else {
		btrcWinEngine.environment->lpVtbl->CreateCoreWebView2Controller(btrcWinEngine.environment, web->host, completed);
	}
	if (options != NULL) { options->lpVtbl->Release(options); }
	if (modern != NULL) { modern->lpVtbl->Release(modern); }
	handler->lpVtbl->Release(handler);
}

static void webReport(BtrcWinWeb* web, bool navigation, int outcome, const char* text) {
	if (!web->state.closed) {
		btrcWinControlPushText(web->control, navigation ? BTRC_SHIM_EVENT_CONTROL_WEB_NAVIGATION :
			BTRC_SHIM_EVENT_CONTROL_WEB_MESSAGE, outcome, text);
	}
}

static void webEnvironmentFailure(HRESULT result) {
	char message[160];
	snprintf(message, sizeof message, "WebView2 environment creation failed (HRESULT 0x%08lX)", (unsigned long)result);
	btrcWinFail(message);
}

static void webKeepEnvironment(ICoreWebView2Environment* environment) {
	btrcWinEngine.environment = environment;
	environment->lpVtbl->AddRef(environment);
}

static void webBlockWindow(ICoreWebView2NewWindowRequestedEventArgs* args) {
	args->lpVtbl->put_Handled(args, TRUE);
}

static void webCancelNavigation(ICoreWebView2NavigationStartingEventArgs* args) {
	args->lpVtbl->put_Cancel(args, TRUE);
}

/* Each argument interface lends the handler a task-allocated string. */
static wchar_t* webEventText(int kind, void* payload) {
	LPWSTR text = NULL;
	HRESULT result = E_FAIL;
	switch (kind) {
	case BTRC_WIN_MESSAGE: {
		ICoreWebView2WebMessageReceivedEventArgs* args = payload;
		result = args->lpVtbl->TryGetWebMessageAsString(args, &text);
		break;
	}
	case BTRC_WIN_STARTING: {
		ICoreWebView2NavigationStartingEventArgs* args = payload;
		result = args->lpVtbl->get_Uri(args, &text);
		break;
	}
	case BTRC_WIN_NEW_WINDOW: {
		ICoreWebView2NewWindowRequestedEventArgs* args = payload;
		result = args->lpVtbl->get_Uri(args, &text);
		break;
	}
	case BTRC_WIN_RESOURCE: {
		ICoreWebView2WebResourceRequestedEventArgs* args = payload;
		ICoreWebView2WebResourceRequest* request = NULL;
		if (SUCCEEDED(args->lpVtbl->get_Request(args, &request)) && request != NULL) {
			result = request->lpVtbl->get_Uri(request, &text);
			request->lpVtbl->Release(request);
		}
		break;
	}
	}
	if (FAILED(result)) { CoTaskMemFree(text); return NULL; }
	return text;
}

static void webRespond(ICoreWebView2WebResourceRequestedEventArgs* args, IStream* stream, int status, const wchar_t* headers) {
	ICoreWebView2WebResourceResponse* response = NULL;
	ICoreWebView2Environment* environment = btrcWinEngine.environment;
	if (SUCCEEDED(environment->lpVtbl->CreateWebResourceResponse(environment, stream, status, status == 200 ? L"OK" : L"Not Found", headers, &response)) && response) {
		args->lpVtbl->put_Response(args, response);
		response->lpVtbl->Release(response);
	}
}

static void webReleaseStream(IStream* stream) { stream->lpVtbl->Release(stream); }

static HRESULT STDMETHODCALLTYPE btrcWinHandlerInvoke(BtrcWinHandler* self, void* first, void* second) {
	/* A nested COM callback can close the view and remove its handlers. */
	btrcWinHandlerAddRef(self);
	WinWebState* state = self->web ? &self->web->state : NULL;
	webEvent(&btrcWinEngine.state, state, self->kind, (HRESULT)(INT_PTR)first, second);
	btrcWinHandlerRelease(self);
	return S_OK;
}

static const BtrcWinHandlerVtbl btrcWinHandlerMethods = {btrcWinHandlerQuery, btrcWinHandlerAddRef, btrcWinHandlerRelease, btrcWinHandlerInvoke};

static BtrcWinHandler* btrcWinHandlerNew(int kind, const GUID* identity, BtrcWinWeb* web) {
	BtrcWinHandler* handler = calloc(1, sizeof *handler);
	if (handler == NULL) { return NULL; }
	handler->lpVtbl = &btrcWinHandlerMethods;
	handler->references = 1;
	handler->kind = kind;
	handler->identity = identity;
	handler->web = web;
	if (web != NULL) { InterlockedIncrement(&web->references); }
	return handler;
}

/* The engine's options: the app scheme, registered as a secure one with an
 * authority (app://bundle), reachable from any origin the page is on. The
 * runtime asks for the options and then for their scheme registrations. */
typedef struct BtrcWinOptions {
	const ICoreWebView2EnvironmentOptionsVtbl* options;
	const ICoreWebView2EnvironmentOptions4Vtbl* schemes;
	const ICoreWebView2CustomSchemeRegistrationVtbl* scheme;
} BtrcWinOptions;
static BtrcWinOptions btrcWinOptions;

/* The three interfaces are one static object: nothing to count. */
static ULONG STDMETHODCALLTYPE btrcWinStaticAddRef(void* self) { (void)self; return 2u; }
static ULONG STDMETHODCALLTYPE btrcWinStaticRelease(void* self) { (void)self; return 1u; }

static HRESULT STDMETHODCALLTYPE btrcWinOptionsQuery(void* self, REFIID identity, void** object) {
	(void)self;
	if (object == NULL) { return E_POINTER; }
	if (IsEqualGUID(identity, &btrcWinIidUnknown) || IsEqualGUID(identity, &btrcWinIidEnvironmentOptions)) { *object = &btrcWinOptions.options; return S_OK; }
	if (IsEqualGUID(identity, &btrcWinIidEnvironmentOptions4)) { *object = &btrcWinOptions.schemes; return S_OK; }
	*object = NULL;
	return E_NOINTERFACE;
}

static HRESULT STDMETHODCALLTYPE btrcWinSchemeQuery(void* self, REFIID identity, void** object) {
	(void)self;
	if (object == NULL) { return E_POINTER; }
	if (IsEqualGUID(identity, &btrcWinIidUnknown) || IsEqualGUID(identity, &btrcWinIidCustomSchemeRegistration)) { *object = &btrcWinOptions.scheme; return S_OK; }
	*object = NULL;
	return E_NOINTERFACE;
}

static HRESULT btrcWinOptionsText(LPWSTR* value, const wchar_t* text) {
	if (value == NULL) { return E_POINTER; }
	*value = btrcWinWebTaskCopy(text);
	return *value != NULL ? S_OK : E_OUTOFMEMORY;
}

static HRESULT STDMETHODCALLTYPE btrcWinOptionsGetArguments(ICoreWebView2EnvironmentOptions* self, LPWSTR* value) { (void)self; return btrcWinOptionsText(value, L""); }
static HRESULT STDMETHODCALLTYPE btrcWinOptionsGetLanguage(ICoreWebView2EnvironmentOptions* self, LPWSTR* value) { (void)self; return btrcWinOptionsText(value, L""); }
static HRESULT STDMETHODCALLTYPE btrcWinOptionsGetVersion(ICoreWebView2EnvironmentOptions* self, LPWSTR* value) { (void)self; return btrcWinOptionsText(value, BTRC_WIN_WEBVIEW2_VERSION); }
static HRESULT STDMETHODCALLTYPE btrcWinOptionsPutText(ICoreWebView2EnvironmentOptions* self, LPCWSTR value) { (void)self; (void)value; return S_OK; }
static HRESULT STDMETHODCALLTYPE btrcWinOptionsGetSignOn(ICoreWebView2EnvironmentOptions* self, BOOL* value) { (void)self; if (value == NULL) { return E_POINTER; } *value = FALSE; return S_OK; }
static HRESULT STDMETHODCALLTYPE btrcWinOptionsPutSignOn(ICoreWebView2EnvironmentOptions* self, BOOL value) { (void)self; (void)value; return S_OK; }

static HRESULT STDMETHODCALLTYPE btrcWinOptionsGetSchemes(ICoreWebView2EnvironmentOptions4* self, UINT32* count, ICoreWebView2CustomSchemeRegistration*** registrations) {
	(void)self;
	if (count == NULL || registrations == NULL) { return E_POINTER; }
	*registrations = CoTaskMemAlloc(sizeof **registrations);
	if (*registrations == NULL) { *count = 0u; return E_OUTOFMEMORY; }
	(*registrations)[0] = (ICoreWebView2CustomSchemeRegistration*)&btrcWinOptions.scheme;
	*count = 1u;
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcWinOptionsSetSchemes(ICoreWebView2EnvironmentOptions4* self, UINT32 count, ICoreWebView2CustomSchemeRegistration** registrations) {
	(void)self;
	(void)count;
	(void)registrations;
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcWinSchemeName(ICoreWebView2CustomSchemeRegistration* self, LPWSTR* value) { (void)self; return btrcWinOptionsText(value, L"app"); }
static HRESULT STDMETHODCALLTYPE btrcWinSchemeGetFlag(ICoreWebView2CustomSchemeRegistration* self, BOOL* value) { (void)self; if (value == NULL) { return E_POINTER; } *value = TRUE; return S_OK; }
static HRESULT STDMETHODCALLTYPE btrcWinSchemePutFlag(ICoreWebView2CustomSchemeRegistration* self, BOOL value) { (void)self; (void)value; return S_OK; }

static HRESULT STDMETHODCALLTYPE btrcWinSchemeGetOrigins(ICoreWebView2CustomSchemeRegistration* self, UINT32* count, LPWSTR** origins) {
	(void)self;
	if (count == NULL || origins == NULL) { return E_POINTER; }
	*origins = CoTaskMemAlloc(sizeof **origins);
	if (*origins == NULL) { *count = 0u; return E_OUTOFMEMORY; }
	(*origins)[0] = btrcWinWebTaskCopy(L"*");
	*count = 1u;
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcWinSchemeSetOrigins(ICoreWebView2CustomSchemeRegistration* self, UINT32 count, LPCWSTR* origins) {
	(void)self;
	(void)count;
	(void)origins;
	return S_OK;
}

static const ICoreWebView2EnvironmentOptionsVtbl btrcWinOptionsMethods = {
	(HRESULT (STDMETHODCALLTYPE*)(ICoreWebView2EnvironmentOptions*, REFIID, void**))btrcWinOptionsQuery,
	(ULONG (STDMETHODCALLTYPE*)(ICoreWebView2EnvironmentOptions*))btrcWinStaticAddRef,
	(ULONG (STDMETHODCALLTYPE*)(ICoreWebView2EnvironmentOptions*))btrcWinStaticRelease,
	btrcWinOptionsGetArguments, btrcWinOptionsPutText, btrcWinOptionsGetLanguage, btrcWinOptionsPutText, btrcWinOptionsGetVersion, btrcWinOptionsPutText, btrcWinOptionsGetSignOn, btrcWinOptionsPutSignOn,
};
static const ICoreWebView2EnvironmentOptions4Vtbl btrcWinSchemesMethods = {
	(HRESULT (STDMETHODCALLTYPE*)(ICoreWebView2EnvironmentOptions4*, REFIID, void**))btrcWinOptionsQuery,
	(ULONG (STDMETHODCALLTYPE*)(ICoreWebView2EnvironmentOptions4*))btrcWinStaticAddRef,
	(ULONG (STDMETHODCALLTYPE*)(ICoreWebView2EnvironmentOptions4*))btrcWinStaticRelease,
	btrcWinOptionsGetSchemes, btrcWinOptionsSetSchemes,
};
static const ICoreWebView2CustomSchemeRegistrationVtbl btrcWinSchemeMethods = {
	(HRESULT (STDMETHODCALLTYPE*)(ICoreWebView2CustomSchemeRegistration*, REFIID, void**))btrcWinSchemeQuery,
	(ULONG (STDMETHODCALLTYPE*)(ICoreWebView2CustomSchemeRegistration*))btrcWinStaticAddRef,
	(ULONG (STDMETHODCALLTYPE*)(ICoreWebView2CustomSchemeRegistration*))btrcWinStaticRelease,
	btrcWinSchemeName, btrcWinSchemeGetFlag, btrcWinSchemePutFlag, btrcWinSchemeGetOrigins, btrcWinSchemeSetOrigins, btrcWinSchemeGetFlag, btrcWinSchemePutFlag,
};

static bool btrcWinWebIsDirectory(const wchar_t* path) {
	DWORD attributes = GetFileAttributesW(path);
	return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0u;
}

static bool btrcWinWebIsRegularFile(const wchar_t* path) {
	DWORD attributes = GetFileAttributesW(path);
	return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY) == 0u;
}

static void btrcWinWebFailMissingDll(const wchar_t* missingPath) {
	char* narrow = btrcWinNarrow(missingPath);
	char message[160];
	if (narrow != NULL && narrow[0] != '\0') {
		snprintf(message, sizeof message, "EmbeddedBrowserWebView.dll not found at %s", narrow);
	} else {
		snprintf(message, sizeof message, "EmbeddedBrowserWebView.dll not found in WebView2 runtime directory");
	}
	free(narrow);
	btrcWinFail(message);
}

static WebRegistryRead webReadRegistry(HKEY key, const wchar_t* name, WebWideSpan output) {
	DWORD type = 0;
	DWORD bytes = (DWORD)((output.capacity - 1u) * sizeof *output.data);
	LONG status = RegQueryValueExW(key, name, NULL, &type, (BYTE*)output.data, &bytes);
	if (status != ERROR_SUCCESS || (type != REG_SZ && type != REG_EXPAND_SZ)) { return (WebRegistryRead){0}; }
	return (WebRegistryRead){bytes, type == REG_EXPAND_SZ};
}

/* Ask for the engine once. Its data lives in the user's temporary folder:
 * a program's own folder may not be writable. */
static bool webLaunch(const wchar_t* dllPath, int runtimeType) {
	typedef HRESULT (STDAPICALLTYPE* BtrcWinCreateEnvironmentInternal)(bool, int, PCWSTR, IUnknown*, ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler*);
	btrcWinEngine.loader = LoadLibraryExW(dllPath, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
	if (btrcWinEngine.loader == NULL) {
		DWORD error = GetLastError();
		char message[160];
		snprintf(message, sizeof message, "EmbeddedBrowserWebView.dll could not be loaded (Win32 error %lu)", (unsigned long)error);
		btrcWinFail(message);
		return false;
	}
	BtrcWinCreateEnvironmentInternal create = (BtrcWinCreateEnvironmentInternal)(void (*)(void))GetProcAddress(
		btrcWinEngine.loader, "CreateWebViewEnvironmentWithOptionsInternal");
	if (create == NULL) {
		FreeLibrary(btrcWinEngine.loader);
		btrcWinEngine.loader = NULL;
		btrcWinFail("EmbeddedBrowserWebView.dll has no CreateWebViewEnvironmentWithOptionsInternal export");
		return false;
	}
	wchar_t folder[MAX_PATH];
	DWORD length = GetTempPathW(MAX_PATH, folder);
	if (length == 0u || length > MAX_PATH - 32u) {
		FreeLibrary(btrcWinEngine.loader);
		btrcWinEngine.loader = NULL;
		btrcWinFail("the user's temporary folder cannot be found");
		return false;
	}
	wcscat(folder, L"btrc-webview2");
	btrcWinOptions.options = &btrcWinOptionsMethods;
	btrcWinOptions.schemes = &btrcWinSchemesMethods;
	btrcWinOptions.scheme = &btrcWinSchemeMethods;
	CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
	BtrcWinHandler* handler = btrcWinHandlerNew(BTRC_WIN_ENVIRONMENT, &btrcWinIidEnvironmentCompleted, NULL);
	if (handler == NULL) {
		FreeLibrary(btrcWinEngine.loader);
		btrcWinEngine.loader = NULL;
		btrcWinFail("out of memory");
		return false;
	}
	HRESULT asked = create(true, runtimeType, folder, (IUnknown*)&btrcWinOptions.options, (ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler*)handler);
	handler->lpVtbl->Release(handler);
	if (FAILED(asked)) { webEnvironmentFailure(asked); return false; }
	return true;
}

static LRESULT CALLBACK btrcWinWebHostProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	BtrcWinWeb* web = (BtrcWinWeb*)GetWindowLongPtrW(handle, GWLP_USERDATA);
	if (web != NULL && web->controller != NULL) {
		if (message == WM_SIZE) { btrcWinWebResize(web); }
		if (message == WM_SHOWWINDOW) { web->controller->lpVtbl->put_IsVisible(web->controller, wide != 0); }
		if (message == WM_SETFOCUS) { web->controller->lpVtbl->MoveFocus(web->controller, COREWEBVIEW2_MOVE_FOCUS_REASON_PROGRAMMATIC); }
	}
	if (message == WM_ERASEBKGND) { return 1; }
	return DefWindowProcW(handle, message, wide, value);
}

static void webDetach(BtrcWinWeb* web) {
	RemovePropW(web->host, L"BtrcWebBrowserProcess");
	if (web->controller != NULL) { web->controller->lpVtbl->Close(web->controller); web->controller->lpVtbl->Release(web->controller); web->controller = NULL; }
	if (web->view != NULL) { web->view->lpVtbl->Release(web->view); web->view = NULL; }
	SetWindowLongPtrW(web->host, GWLP_USERDATA, 0);
}

static void btrcWinWebFree(void* data) {
	BtrcWinWeb* web = data;
	webClose(&btrcWinEngine.state, &web->state);
	btrcWinWebRelease(web);
}

static bool webRegisterHost(void) {
	WNDCLASSEXW host = {0};
	host.cbSize = sizeof host;
	host.lpfnWndProc = btrcWinWebHostProcedure;
	host.hInstance = btrcWinModule();
	host.lpszClassName = L"BtrcShimWebHost";
	return RegisterClassExW(&host) != 0;
}

BtrcShimControl* btrcShimWebCreate(unsigned int id) {
	if (!webPrepare(&btrcWinEngine.state, BTRC_WIN_WEBVIEW2_DLL_SUFFIX)) { return NULL; }
	BtrcWinWeb* web = calloc(1, sizeof *web);
	if (web == NULL) { return NULL; }
	web->references = 1;
	web->state.host = web;
	web->control = btrcWinControlHost(id, L"BtrcShimWebHost", web, btrcWinWebFree);
	if (web->control == NULL) { free(web); return NULL; }
	web->host = btrcWinControlHandle(web->control);
	SetWindowLongPtrW(web->host, GWLP_USERDATA, (LONG_PTR)web);
	if (!webOpen(&btrcWinEngine.state, &web->state)) {
		btrcShimControlDestroy(web->control);
		btrcWinFail("out of memory");
		return NULL;
	}
	return web->control;
}

static BtrcWinWeb* btrcWinWebOf(BtrcShimControl* control) { return btrcWinControlExtension(control); }

void btrcShimWebServeDirectory(BtrcShimControl* control, const char* directory) {
	web_bundle(&btrcWinWebOf(control)->state, btrcWinWide(directory));
}

void btrcShimWebServeFiles(BtrcShimControl* control) {
	web_bundle(&btrcWinWebOf(control)->state, NULL);
}

void btrcShimWebServeFile(BtrcShimControl* control, const char* path, const unsigned char* bytes, unsigned long long length) {
	web_file(&btrcWinWebOf(control)->state, path, bytes, length);
}

void btrcShimWebAllowOrigin(BtrcShimControl* control, const char* origin) {
	web_allow_origin(&btrcWinWebOf(control)->state, origin);
}

void btrcShimWebLoad(BtrcShimControl* control, const char* entryPath) {
	webLoad(&btrcWinWebOf(control)->state, entryPath);
}

void btrcShimWebPost(BtrcShimControl* control, const char* json) {
	web_post(&btrcWinWebOf(control)->state, json);
}
