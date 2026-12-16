/* XAML on the toolkit's thread (WinUIPrivate.h): the dispatcher queue, the
 * XAML manager, the application that carries the WinUI control styles, and
 * the islands controls are shown in. */
#include "../../Shim/ShimBuiltinNames.h"
#include "WinUIPrivate.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>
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
static void publishOuter(void* provider, int typeSlot, int byNameSlot, int xmlnsSlot) {
	outer.provider = provider;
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

static bool exists(const wchar_t* path) { return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES; }

static size_t modulePath(bool runtime, wchar_t* path, size_t capacity) {
	HMODULE module = runtime ? GetModuleHandleW(L"Microsoft.UI.Xaml.dll") : NULL;
	if (runtime && module == NULL) { return 0u; }
	return GetModuleFileNameW(module, path, (DWORD)capacity);
}

static inline void giveRuntimeResources(void* args, uint16_t* path, size_t capacity);

static void onResourceManagerRequested(void* context, void* sender, void* args) {
	(void)context;
	(void)sender;
	wchar_t path[MAX_PATH];
	giveRuntimeResources(args, path, MAX_PATH);
}

static HRESULT createResourceManager(const wchar_t* path, void** manager) {
	void* managers = btrcRtFactory(L"Microsoft.Windows.ApplicationModel.Resources.ResourceManager", BTRC_RT_ResourceManagerFactory);
	HSTRING file = btrcRtWide(path);
	HRESULT result = managers == NULL || file == NULL ? E_FAIL : ((BtrcXamlManagerFn)btrcRtMethod(managers, BTRC_RT_M_ResourceManagerFactory_CreateInstance))(managers, file, manager);
	btrcRtDrop(file);
	btrcRtRelease(managers);
	return result;
}

static bool resourceHandler(const char* eventClass, int eventInterface, void** handler) {
	IID type;
	if (!btrcRtTypedObjectHandler(eventClass, eventInterface, &type)) { return false; }
	*handler = btrcRtDelegate(&type, onResourceManagerRequested, NULL);
	return true;
}

static HRESULT createThreadObject(const wchar_t* name, int index, int method, void** instance) {
	void* factory = btrcRtFactory(name, index);
	if (factory == NULL) { return E_NOINTERFACE; }
	HRESULT result = ((BtrcXamlOutFn)btrcRtMethod(factory, method))(factory, instance);
	btrcRtRelease(factory);
	return result;
}

static void* createApplication(void) {
	void* inner = NULL;
	void* application = btrcRtComposeWith(L"Microsoft.UI.Xaml.Application", BTRC_RT_ApplicationFactory,
		BTRC_RT_M_ApplicationFactory_CreateInstance, &outer, &inner);
	outer.inner = inner;
	return application;
}

static void copyReason(char* destination, size_t size, const char* text) {
	(void)snprintf(destination, size, "%s", text);
}

static void threadFailure(char* reason, size_t size, uint32_t thread) {
	(void)snprintf(reason, size, "XAML started on thread %lu, not this one", (unsigned long)thread);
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

static HRESULT parentId(HWND host, uint64_t* parent) {
	BtrcRtWindowId id = {0u};
	HRESULT result = windowId(host, &id);
	*parent = id.value;
	return result;
}

static HRESULT initializeIsland(void* source, uint64_t parent) {
	BtrcXamlInitializeFn initialize = (BtrcXamlInitializeFn)btrcRtMethod(source, BTRC_RT_M_DesktopWindowXamlSource_Initialize);
	return initialize(source, (BtrcRtWindowId){parent});
}

static bool attachIsland(BtrcXamlIsland* island) {
	return SetWindowSubclass(island->host, islandProcedure, (UINT_PTR)island, (DWORD_PTR)island) != 0;
}

static void detachIsland(BtrcXamlIsland* island) {
	RemoveWindowSubclass(island->host, islandProcedure, (UINT_PTR)island);
}

static void islandFailure(HRESULT result) {
	char reason[160];
	snprintf(reason, sizeof reason, "WinUI cannot mount the XAML island (HRESULT 0x%08lx)", (unsigned long)result);
	btrcWinFail(reason);
}

#define topWindow(host) GetAncestor(host, GA_ROOT)
#define notImplemented() E_NOTIMPL
#define noInterface() E_NOINTERFACE
#define noPointer() E_POINTER
#define failedOperation() E_FAIL
#define outOfMemory() E_OUTOFMEMORY
#define createOnThread(name, index, method, instance) createThreadObject(L##name, index, method, instance)
#define xamlActivate(name) btrcRtActivate(L##name)
#define xamlCompose(name, factory, method) btrcRtCompose(L##name, factory, method)
#include "WinUIXamlPolicy.generated.h"
#undef topWindow
#undef notImplemented
#undef noInterface
#undef noPointer
#undef outOfMemory
#undef failedOperation
#undef createOnThread
#undef xamlActivate
#undef xamlCompose

static XamlSession session;

bool btrcXamlStart(char* reason, size_t size) {
	wchar_t path[MAX_PATH];
	return startXaml(&session, GetCurrentThreadId(), path, MAX_PATH, reason, size);
}

bool btrcXamlIslandOpen(BtrcXamlIsland* island, HWND host, void* content) {
	return openIsland(island, host, content);
}

void btrcXamlIslandClose(BtrcXamlIsland* island) { closeIsland(island); }
void btrcXamlSetStyle(void* element, const char* key) { setElementStyle(session.styleMap, element, key); }
void btrcXamlApplyTheme(void* element) { applyTheme(element); }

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
