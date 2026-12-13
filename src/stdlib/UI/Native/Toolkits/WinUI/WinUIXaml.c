/* XAML on the toolkit's thread (WinUIPrivate.h): the dispatcher queue, the
 * XAML manager, the application that carries the WinUI control styles, and
 * the islands controls are shown in. */
#include "../../Shim/ShimBuiltinNames.h"
#include "WinUIPrivate.h"
#include <stdint.h>
#include <stdio.h>
#include <wchar.h>

/* The application object XAML asks for type information: an outer object
 * over Microsoft.UI.Xaml.Application whose IXamlMetadataProvider forwards
 * to the WinUI controls' own provider. Its methods sit in the slots the
 * metadata gives them, so its table is filled when XAML starts. */
typedef struct BtrcXamlOuter {
	BtrcRtSlot const* table;
	LONG references;
	/* The application's non-delegating inner object, and the controls'
	 * metadata provider as IXamlMetadataProvider. */
	IInspectable* inner;
	void* provider;
} BtrcXamlOuter;

static BtrcRtSlot outerTable[9];
static BtrcXamlOuter outer;
static void* dispatcherQueue;
static void* xamlManager;
static void* application;
/* The WinUI control styles, XamlControlsResources as IMap<Object, Object>. */
static void* styleMap;

static const IID btrcXamlIUnknown = {0x00000000, 0x0000, 0x0000, {0xc0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46}};
static const IID btrcXamlIInspectable = {0xaf86e2e0, 0xb12d, 0x4c6a, {0x9c, 0x5a, 0xd7, 0xaa, 0x65, 0x10, 0x1e, 0x90}};

static HRESULT STDMETHODCALLTYPE outerQuery(BtrcXamlOuter* self, REFIID iid, void** object) {
	if (object == NULL) { return E_POINTER; }
	*object = NULL;
	const IID* provider = btrcRtIid(BTRC_RT_XamlMetadataProvider);
	if (IsEqualIID(iid, &btrcXamlIUnknown) || IsEqualIID(iid, &btrcXamlIInspectable) || (provider != NULL && IsEqualIID(iid, provider))) {
		*object = self;
		InterlockedIncrement(&self->references);
		return S_OK;
	}
	if (self->inner == NULL) { return E_NOINTERFACE; }
	return self->inner->lpVtbl->QueryInterface(self->inner, iid, object);
}

/* The outer object lives as long as the process. */
static ULONG STDMETHODCALLTYPE outerRetain(BtrcXamlOuter* self) { return (ULONG)InterlockedIncrement(&self->references); }
static ULONG STDMETHODCALLTYPE outerRelease(BtrcXamlOuter* self) { return (ULONG)InterlockedDecrement(&self->references); }

static HRESULT STDMETHODCALLTYPE outerIids(BtrcXamlOuter* self, ULONG* count, IID** iids) {
	(void)self;
	*count = 0u;
	*iids = NULL;
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE outerClassName(BtrcXamlOuter* self, HSTRING* name) {
	(void)self;
	*name = btrcRtWide(L"Btrc.WinUI.Application");
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE outerTrust(BtrcXamlOuter* self, INT32* level) {
	(void)self;
	*level = 0;
	return S_OK;
}

typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlTypeFn)(void* self, BtrcRtTypeName type, void** result);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlTypeByNameFn)(void* self, HSTRING name, void** result);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlXmlnsFn)(void* self, UINT32* count, void** definitions);

static HRESULT STDMETHODCALLTYPE outerType(BtrcXamlOuter* self, BtrcRtTypeName type, void** result) {
	return ((BtrcXamlTypeFn)btrcRtMethod(self->provider, BTRC_RT_M_XamlMetadataProvider_GetXamlType))(self->provider, type, result);
}

static HRESULT STDMETHODCALLTYPE outerTypeByName(BtrcXamlOuter* self, HSTRING name, void** result) {
	return ((BtrcXamlTypeByNameFn)btrcRtMethod(self->provider, BTRC_RT_M_XamlMetadataProvider_GetXamlTypeByFullName))(self->provider, name, result);
}

static HRESULT STDMETHODCALLTYPE outerXmlns(BtrcXamlOuter* self, UINT32* count, void** definitions) {
	return ((BtrcXamlXmlnsFn)btrcRtMethod(self->provider, BTRC_RT_M_XamlMetadataProvider_GetXmlnsDefinitions))(self->provider, count, definitions);
}

typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlOutFn)(void* self, void** result);

/* Fills the outer object's table: IInspectable's six, then the provider's
 * three where the metadata puts them. */
static bool buildOuter(void) {
	int typeSlot = 0;
	int byNameSlot = 0;
	int xmlnsSlot = 0;
	for (int slot = 6; slot < 9; slot++) {
		if (btrcRtSlotOf(BTRC_RT_M_XamlMetadataProvider_GetXamlType) == slot) { typeSlot = slot; }
		if (btrcRtSlotOf(BTRC_RT_M_XamlMetadataProvider_GetXamlTypeByFullName) == slot) { byNameSlot = slot; }
		if (btrcRtSlotOf(BTRC_RT_M_XamlMetadataProvider_GetXmlnsDefinitions) == slot) { xmlnsSlot = slot; }
	}
	if (typeSlot == 0 || byNameSlot == 0 || xmlnsSlot == 0) { return false; }
	outerTable[0] = (BtrcRtSlot)outerQuery;
	outerTable[1] = (BtrcRtSlot)outerRetain;
	outerTable[2] = (BtrcRtSlot)outerRelease;
	outerTable[3] = (BtrcRtSlot)outerIids;
	outerTable[4] = (BtrcRtSlot)outerClassName;
	outerTable[5] = (BtrcRtSlot)outerTrust;
	outerTable[typeSlot] = (BtrcRtSlot)outerType;
	outerTable[byNameSlot] = (BtrcRtSlot)outerTypeByName;
	outerTable[xmlnsSlot] = (BtrcRtSlot)outerXmlns;
	outer.table = outerTable;
	outer.references = 1;
	return true;
}

static bool fail(char* reason, size_t size, const char* step, HRESULT result) {
	char detail[384];
	btrcRtLastError(result, detail, sizeof detail);
	(void)snprintf(reason, size, "%s (0x%08lx)%s%s", step, (unsigned long)result, detail[0] != '\0' ? ": " : "", detail);
	return false;
}

/* A window's WindowId. The runtime has no Windows Runtime class for it: the
 * SDK's Microsoft.UI.Interop.h calls Windowing_GetWindowIdFromWindow, which
 * the runtime's Microsoft.Internal.FrameworkUdk.dll exports, and so does
 * this toolkit. The runtime is in the process's package graph by now, so the
 * library resolves to the runtime's copy. */
typedef HRESULT(WINAPI* BtrcXamlWindowIdFn)(HWND window, BtrcRtWindowId* id);
static BtrcXamlWindowIdFn windowIdOf;

static bool findWindowId(void) {
	if (windowIdOf != NULL) { return true; }
	HMODULE framework = NULL;
	/* The guard tells the stdlib dependency audit this load is Windows'
	 * (tests/stdlib-dependencies.toml, feature-loads). */
#if defined(_WIN32)
	framework = LoadLibraryExW(L"Microsoft.Internal.FrameworkUdk.dll", NULL, 0u);
#endif
	if (framework == NULL) { return false; }
	union { FARPROC procedure; BtrcXamlWindowIdFn function; } entry;
	entry.procedure = GetProcAddress(framework, "Windowing_GetWindowIdFromWindow");
	windowIdOf = entry.function;
	return windowIdOf != NULL;
}

static HRESULT windowId(HWND window, BtrcRtWindowId* id) { return windowIdOf == NULL ? E_NOTIMPL : windowIdOf(window, id); }

/* Resources. XamlControlsResources loads the WinUI control styles from
 * ms-appx:///Microsoft.UI.Xaml/Themes/themeresources.xaml, which XAML finds
 * through the process's resource index. In an unpackaged process that is
 * the program's own resources.pri or <program>.pri, the file a WinUI
 * program's build merges the runtime's resources into. Adding the runtime to
 * the package graph does not make its index the program's, and without one
 * the styles cannot be made. So when the program has no index, the toolkit
 * answers XAML's ResourceManagerRequested with a resource manager over the
 * runtime's own resources.pri, beside Microsoft.UI.Xaml.dll. */

typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlManagerFn)(void* self, HSTRING file, void** manager);

/* Replaces the file name of `path` with `name`; false when it does not fit. */
static bool beside(wchar_t* path, size_t capacity, const wchar_t* name) {
	wchar_t* slash = wcsrchr(path, L'\\');
	if (slash == NULL) { return false; }
	size_t used = (size_t)(slash + 1 - path);
	if (used + wcslen(name) + 1u > capacity) { return false; }
	wcscpy(slash + 1, name);
	return true;
}

static bool exists(const wchar_t* path) { return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES; }

/* Whether the program carries an index: resources.pri or <program>.pri
 * beside it. */
static bool programHasIndex(void) {
	wchar_t path[MAX_PATH];
	DWORD length = GetModuleFileNameW(NULL, path, MAX_PATH);
	if (length == 0u || length >= MAX_PATH) { return false; }
	wchar_t named[MAX_PATH];
	wcscpy(named, path);
	wchar_t* dot = wcsrchr(named, L'.');
	if (dot != NULL && dot > wcsrchr(named, L'\\') && (size_t)(dot - named) + 5u <= MAX_PATH) {
		wcscpy(dot, L".pri");
		if (exists(named)) { return true; }
	}
	return beside(path, MAX_PATH, L"resources.pri") && exists(path);
}

/* The runtime's index, resources.pri beside Microsoft.UI.Xaml.dll. */
static bool runtimeIndex(wchar_t* path, size_t capacity) {
	HMODULE xaml = GetModuleHandleW(L"Microsoft.UI.Xaml.dll");
	DWORD length = xaml == NULL ? 0u : GetModuleFileNameW(xaml, path, (DWORD)capacity);
	return length != 0u && length < capacity && beside(path, capacity, L"resources.pri") && exists(path);
}

static void onResourceManagerRequested(void* context, void* sender, void* args) {
	(void)context;
	(void)sender;
	wchar_t path[MAX_PATH];
	if (!runtimeIndex(path, MAX_PATH)) { return; }
	void* managers = btrcRtFactory(L"Microsoft.Windows.ApplicationModel.Resources.ResourceManager", BTRC_RT_ResourceManagerFactory);
	HSTRING file = btrcRtWide(path);
	void* manager = NULL;
	HRESULT result = managers == NULL || file == NULL ? E_FAIL : ((BtrcXamlManagerFn)btrcRtMethod(managers, BTRC_RT_M_ResourceManagerFactory_CreateInstance))(managers, file, &manager);
	btrcRtDrop(file);
	btrcRtRelease(managers);
	void* custom = SUCCEEDED(result) ? btrcRtAs(manager, BTRC_RT_ResourceManager) : NULL;
	btrcRtRelease(manager);
	if (custom != NULL) { (void)btrcRtSetObject(args, BTRC_RT_M_ResourceManagerRequestedEventArgs_put_CustomResourceManager, custom); }
	btrcRtRelease(custom);
}

/* Gives XAML the runtime's index when the program has none of its own. */
static bool offerRuntimeIndex(char* reason, size_t size);

/* The thread XAML started on, and the reason it could not. */
static DWORD xamlThread;
static char xamlFailure[512];

static bool startOnce(char* reason, size_t size);

bool btrcXamlStart(char* reason, size_t size) {
	if (xamlThread != 0u) {
		if (xamlThread == GetCurrentThreadId()) { return true; }
		(void)snprintf(reason, size, "XAML started on thread %lu, not this one", (unsigned long)xamlThread);
		return false;
	}
	if (xamlFailure[0] != '\0') {
		(void)snprintf(reason, size, "%s", xamlFailure);
		return false;
	}
	if (startOnce(reason, size)) {
		xamlThread = GetCurrentThreadId();
		return true;
	}
	(void)snprintf(xamlFailure, sizeof xamlFailure, "%s", reason);
	/* What was made is let go; the runtime stays in the package graph,
	 * because its libraries are loaded and may still run. */
	if (xamlManager != NULL) { (void)btrcRtCall(xamlManager, BTRC_RT_M_Closable_Close); }
	btrcRtRelease(xamlManager);
	xamlManager = NULL;
	btrcRtRelease(styleMap);
	styleMap = NULL;
	return false;
}

static bool startOnce(char* reason, size_t size) {
	if (!findWindowId()) { return fail(reason, size, "the Windows App Runtime has no Windowing_GetWindowIdFromWindow in Microsoft.Internal.FrameworkUdk.dll", E_NOTIMPL); }
	void* queues = btrcRtFactory(L"Microsoft.UI.Dispatching.DispatcherQueueController", BTRC_RT_DispatcherQueueControllerStatics);
	HRESULT result = queues == NULL ? E_NOINTERFACE : ((BtrcXamlOutFn)btrcRtMethod(queues, BTRC_RT_M_DispatcherQueueControllerStatics_CreateOnCurrentThread))(queues, &dispatcherQueue);
	btrcRtRelease(queues);
	if (FAILED(result)) { return fail(reason, size, "a dispatcher queue cannot be made on this thread", result); }

	IInspectable* controlsProvider = btrcRtActivate(L"Microsoft.UI.Xaml.XamlTypeInfo.XamlControlsXamlMetaDataProvider");
	outer.provider = btrcRtAs(controlsProvider, BTRC_RT_XamlMetadataProvider);
	btrcRtRelease(controlsProvider);
	if (outer.provider == NULL) { return fail(reason, size, "the WinUI controls' metadata provider cannot be made", E_NOINTERFACE); }
	if (!buildOuter()) { return fail(reason, size, "IXamlMetadataProvider has methods this toolkit does not know", E_NOTIMPL); }
	void* inner = NULL;
	application = btrcRtComposeWith(L"Microsoft.UI.Xaml.Application", BTRC_RT_ApplicationFactory, BTRC_RT_M_ApplicationFactory_CreateInstance, &outer, &inner);
	outer.inner = inner;
	if (application == NULL) { return fail(reason, size, "the XAML application cannot be made", E_FAIL); }
	if (!offerRuntimeIndex(reason, size)) { return false; }

	void* managers = btrcRtFactory(L"Microsoft.UI.Xaml.Hosting.WindowsXamlManager", BTRC_RT_WindowsXamlManagerStatics);
	result = managers == NULL ? E_NOINTERFACE : ((BtrcXamlOutFn)btrcRtMethod(managers, BTRC_RT_M_WindowsXamlManagerStatics_InitializeForCurrentThread))(managers, &xamlManager);
	btrcRtRelease(managers);
	if (FAILED(result)) { return fail(reason, size, "XAML cannot start on this thread", result); }

	/* The runtime's metadata gives XamlControlsResources no composing
	 * factory, only a default constructor. */
	void* styles = btrcRtActivate(L"Microsoft.UI.Xaml.Controls.XamlControlsResources");
	if (styles == NULL) { return fail(reason, size, "the WinUI control styles (XamlControlsResources) cannot be made", btrcRtLastActivation()); }
	void* dictionary = btrcRtAs(styles, BTRC_RT_ResourceDictionary);
	btrcRtRelease(styles);
	if (dictionary == NULL) { return fail(reason, size, "XamlControlsResources is not a ResourceDictionary", E_NOINTERFACE); }
	void* resources = NULL;
	void* merged = NULL;
	result = btrcRtGetObject(application, BTRC_RT_M_Application_get_Resources, &resources);
	if (FAILED(result) || resources == NULL) {
		btrcRtRelease(dictionary);
		return fail(reason, size, "the XAML application has no resources", FAILED(result) ? result : E_POINTER);
	}
	result = btrcRtGetObject(resources, BTRC_RT_M_ResourceDictionary_get_MergedDictionaries, &merged);
	if (SUCCEEDED(result)) { result = btrcRtVectorAppend(merged, dictionary); }
	btrcRtRelease(merged);
	btrcRtRelease(resources);
	if (SUCCEEDED(result)) { styleMap = btrcRtObjectMap(dictionary); }
	btrcRtRelease(dictionary);
	if (FAILED(result)) { return fail(reason, size, "the WinUI control styles cannot be merged into the application's resources", result); }
	return true;
}

static bool offerRuntimeIndex(char* reason, size_t size) {
	if (programHasIndex()) { return true; }
	wchar_t path[MAX_PATH];
	if (!runtimeIndex(path, MAX_PATH)) { return fail(reason, size, "the program has no resources.pri and the Windows App Runtime has none beside Microsoft.UI.Xaml.dll", E_FAIL); }
	IID type;
	if (!btrcRtTypedObjectHandler("Microsoft.UI.Xaml.ResourceManagerRequestedEventArgs", BTRC_RT_ResourceManagerRequestedEventArgs, &type)) {
		return fail(reason, size, "the ResourceManagerRequested handler's type cannot be derived", E_NOINTERFACE);
	}
	void* handler = btrcRtDelegate(&type, onResourceManagerRequested, NULL);
	INT64 token = 0;
	HRESULT result = handler == NULL ? E_OUTOFMEMORY : btrcRtListen(application, BTRC_RT_M_Application2_add_ResourceManagerRequested, handler, &token);
	btrcRtRelease(handler);
	if (FAILED(result)) { return fail(reason, size, "the toolkit cannot give XAML the runtime's resources", result); }
	return true;
}

/* Islands. */

typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlInitializeFn)(void* self, BtrcRtWindowId parent);
typedef struct { INT32 x, y, width, height; } BtrcXamlRectInt32;
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlResizeFn)(void* self, BtrcXamlRectInt32 bounds);

static HRESULT fitIsland(BtrcXamlIsland* island) {
	RECT client;
	if (!GetClientRect(island->host, &client)) { return E_HANDLE; }
	/* Placement can adopt the host before its first positive size. */
	if (IsRectEmpty(&client)) { return S_OK; }
	BtrcXamlRectInt32 bounds = {0, 0, client.right, client.bottom};
	BtrcXamlResizeFn resize = (BtrcXamlResizeFn)btrcRtMethod(island->bridge, BTRC_RT_M_DesktopSiteBridge_MoveAndResize);
	return resize(island->bridge, bounds);
}

static LRESULT CALLBACK islandProcedure(HWND host, UINT message, WPARAM wide, LPARAM value, UINT_PTR id, DWORD_PTR data) {
	BtrcXamlIsland* island = (BtrcXamlIsland*)data;
	if (message == WM_SIZE && FAILED(fitIsland(island))) { btrcWinFail("WinUI cannot resize the XAML island"); }
	if (message == WM_NCDESTROY) {
		RemoveWindowSubclass(host, islandProcedure, id);
		island->host = NULL;
	}
	return DefSubclassProc(host, message, wide, value);
}

bool btrcXamlIslandOpen(BtrcXamlIsland* island, HWND host, void* content) {
	HWND top = GetAncestor(host, GA_ROOT);
	if (top == NULL || top == btrcWinNurseryWindow()) {
		btrcWinFail("WinUI needs a window for the XAML host");
		return false;
	}
	BtrcRtWindowId parent = {0u};
	HRESULT result = windowId(host, &parent);
	if (FAILED(result)) { btrcWinFail("WinUI cannot identify the XAML host window"); return false; }
	void* instance = btrcRtCompose(L"Microsoft.UI.Xaml.Hosting.DesktopWindowXamlSource", BTRC_RT_DesktopWindowXamlSourceFactory, BTRC_RT_M_DesktopWindowXamlSourceFactory_CreateInstance);
	void* source = btrcRtAs(instance, BTRC_RT_DesktopWindowXamlSource);
	btrcRtRelease(instance);
	if (source == NULL) { btrcWinFail("WinUI cannot create DesktopWindowXamlSource"); return false; }
	island->source = source;
	island->host = host;
	result = ((BtrcXamlInitializeFn)btrcRtMethod(source, BTRC_RT_M_DesktopWindowXamlSource_Initialize))(source, parent);
	void* bridge = NULL;
	if (SUCCEEDED(result)) { result = btrcRtGetObject(source, BTRC_RT_M_DesktopWindowXamlSource_get_SiteBridge, &bridge); }
	if (SUCCEEDED(result)) { result = btrcRtSetInt(bridge, BTRC_RT_M_DesktopChildSiteBridge_put_ResizePolicy, BTRC_XAML_RESIZE_CONTENT_TO_PARENT); }
	island->bridge = btrcRtAs(bridge, BTRC_RT_DesktopSiteBridge);
	btrcRtRelease(bridge);
	void* root = btrcRtAs(content, BTRC_RT_UIElement);
	if (SUCCEEDED(result) && (root == NULL || island->bridge == NULL)) { result = E_NOINTERFACE; }
	if (SUCCEEDED(result)) { result = btrcRtSetObject(source, BTRC_RT_M_DesktopWindowXamlSource_put_Content, root); }
	btrcRtRelease(root);
	if (SUCCEEDED(result) && !SetWindowSubclass(host, islandProcedure, (UINT_PTR)island, (DWORD_PTR)island)) { result = E_FAIL; }
	if (SUCCEEDED(result)) { result = fitIsland(island); }
	if (SUCCEEDED(result)) { result = btrcRtCall(island->bridge, BTRC_RT_M_DesktopSiteBridge_Show); }
	if (FAILED(result)) {
		char reason[160];
		snprintf(reason, sizeof reason, "WinUI cannot mount the XAML island (HRESULT 0x%08lx)", (unsigned long)result);
		btrcXamlIslandClose(island);
		btrcWinFail(reason);
		return false;
	}
	return true;
}

void btrcXamlSetStyle(void* element, const char* key) {
	void* name = styleMap == NULL ? NULL : btrcRtBoxText(key);
	void* found = NULL;
	if (name != NULL && SUCCEEDED(btrcRtMapLookup(styleMap, name, &found))) {
		void* style = btrcRtAs(found, BTRC_RT_Style);
		if (style != NULL) { (void)btrcRtSetObject(element, BTRC_RT_M_FrameworkElement_put_Style, style); }
		btrcRtRelease(style);
	}
	btrcRtRelease(found);
	btrcRtRelease(name);
}

void btrcXamlIslandClose(BtrcXamlIsland* island) {
	if (island->source == NULL) { return; }
	if (island->host != NULL) { RemoveWindowSubclass(island->host, islandProcedure, (UINT_PTR)island); }
	(void)btrcRtSetObject(island->source, BTRC_RT_M_DesktopWindowXamlSource_put_Content, NULL);
	btrcRtRelease(island->bridge);
	(void)btrcRtCall(island->source, BTRC_RT_M_Closable_Close);
	btrcRtRelease(island->source);
	*island = (BtrcXamlIsland){0};
}

void btrcXamlApplyTheme(void* element) { (void)btrcRtSetInt(element, BTRC_RT_M_FrameworkElement_put_RequestedTheme, btrcWinIsDark() ? BTRC_XAML_THEME_DARK : BTRC_XAML_THEME_LIGHT); }

typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlBrushFn)(void* self, BtrcRtColor color, void** brush);

void* btrcXamlBrush(int red, int green, int blue, int alpha) {
	static void* brushes;
	if (brushes == NULL) { brushes = btrcRtFactory(L"Microsoft.UI.Xaml.Media.SolidColorBrush", BTRC_RT_SolidColorBrushFactory); }
	if (brushes == NULL) { return NULL; }
	BtrcRtColor color = {(BYTE)alpha, (BYTE)red, (BYTE)green, (BYTE)blue};
	void* brush = NULL;
	if (FAILED(((BtrcXamlBrushFn)btrcRtMethod(brushes, BTRC_RT_M_SolidColorBrushFactory_CreateInstanceWithColor))(brushes, color, &brush))) { return NULL; }
	return brush;
}

BtrcRtThickness btrcXamlThickness(double width) { return (BtrcRtThickness){width, width, width, width}; }
