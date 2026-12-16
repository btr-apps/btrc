/* The WinUI toolkit's controls (../../Shim/ShimControls.h): each a WinUI 3
 * element in a XAML island of its own, in a child window the Win32 window
 * system places, clips and destroys (btrcWinControlHost). A control's
 * setter never queues an event: programmatic changes are made quiet, and
 * text set by the program is not reported back. */
#include "../../Shim/ShimBuiltinNames.h"
#include "WinUIPrivate.h"
#include "WinUIControls.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

typedef struct BtrcXamlControl BtrcXamlControl;
#define XAML_HOST_CLASS L"BtrcXamlHost"

static BtrcXamlControl* xamlOf(BtrcShimControl* control) {
	if (control == NULL) { return NULL; }
	wchar_t name[32];
	if (GetClassNameW(btrcWinControlHandle(control), name, 32) == 0 || wcscmp(name, XAML_HOST_CLASS) != 0) { return NULL; }
	return btrcWinControlExtension(control);
}

typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlThicknessFn)(void* self, BtrcRtThickness value);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlCornersFn)(void* self, BtrcRtCornerRadius value);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlWeightFn)(void* self, BtrcRtFontWeight value);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlMeasureFn)(void* self, BtrcRtSize available);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlSizeFn)(void* self, BtrcRtSize* size);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlFocusFn)(void* self, INT32 state, boolean* focused);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlAttachFn)(void* self, void* element, void* value);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlAttachTextFn)(void* self, void* element, HSTRING value);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlAttachIntFn)(void* self, void* element, INT32 value);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlAttachDoubleFn)(void* self, void* element, double value);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlPointFn)(void* self, BtrcRtPoint point);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlBitmapFn)(void* self, INT32 width, INT32 height, void** bitmap);
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlBytesFn)(void* self, BYTE** bytes);

/* A call taking a struct, on the method's interface. */
#define XAML_STRUCT_CALL(Fn, object, method, value) \
	do { \
		void* self_ = btrcRtAs((object), btrcRtInterfaceOf(method)); \
		if (self_ != NULL) { \
			(void)((Fn)btrcRtMethod(self_, (method)))(self_, (value)); \
			btrcRtRelease(self_); \
		} \
	} while (0)

static void setThickness(void* element, int method, double width) { XAML_STRUCT_CALL(BtrcXamlThicknessFn, element, method, btrcXamlThickness(width)); }

static void setWeight(void* element, int method, int weight) {
	BtrcRtFontWeight value = {(UINT16)weight};
	XAML_STRUCT_CALL(BtrcXamlWeightFn, element, method, value);
}

static void setCorners(void* element, double radius) {
	BtrcRtCornerRadius value = {radius, radius, radius, radius};
	XAML_STRUCT_CALL(BtrcXamlCornersFn, element, BTRC_RT_M_Border_put_CornerRadius, value);
}

/* The attached property setters differ only in the final ABI argument. */
#define XAML_ATTACH(Fn, service, method, target, value) ((Fn)btrcRtMethod(service, method))(service, target, value)
#define attachObject(...) XAML_ATTACH(BtrcXamlAttachFn, __VA_ARGS__)
#define attachInt(...) XAML_ATTACH(BtrcXamlAttachIntFn, __VA_ARGS__)
#define attachDouble(...) XAML_ATTACH(BtrcXamlAttachDoubleFn, __VA_ARGS__)
#define attachText(...) XAML_ATTACH(BtrcXamlAttachTextFn, __VA_ARGS__)
#define createBitmap(factory, method, width, height, bitmap) ((BtrcXamlBitmapFn)btrcRtMethod(factory, method))(factory, width, height, bitmap)

/* IVector<Point>::Append occupies slot 13 for every element type. */
static void appendPoint(void* points, double x, double y) {
	BtrcRtSlot const* const* table = (BtrcRtSlot const* const*)points;
	(void)((BtrcXamlPointFn)(*table)[13])(points, (BtrcRtPoint){(float)x, (float)y});
}

static double clientPixels(BtrcShimControl* control, int* width, int* height) {
	HWND handle = btrcWinControlHandle(control);
	RECT client;
	if (handle == NULL || !GetClientRect(handle, &client)) { return 1.0; }
	*width = client.right - client.left;
	*height = client.bottom - client.top;
	return btrcWinScale(handle);
}

/* IBuffer::get_Capacity is the first method after IInspectable. */
typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlCapacityFn)(void* buffer, UINT32* capacity);

static unsigned int bufferCapacity(void* buffer) {
	BtrcRtSlot const* const* table = (BtrcRtSlot const* const*)buffer;
	UINT32 capacity = 0;
	return SUCCEEDED(((BtrcXamlCapacityFn)(*table)[6])(buffer, &capacity)) ? capacity : 0;
}

/* IBufferByteAccess, the raw bytes of a Windows.Storage.Streams.IBuffer. */
static const IID btrcXamlIBufferByteAccess = {0x905a0fef, 0xbc53, 0x11df, {0x8c, 0x49, 0x00, 0x1e, 0x4f, 0xc6, 0x86, 0xda}};

static unsigned char* bufferBytes(void* buffer, void** access) {
	IUnknown* unknown = buffer;
	if (FAILED(unknown->lpVtbl->QueryInterface(unknown, &btrcXamlIBufferByteAccess, access)) || *access == NULL) { return NULL; }
	BtrcRtSlot const* const* table = (BtrcRtSlot const* const*)*access;
	BYTE* bytes = NULL;
	(void)((BtrcXamlBytesFn)(*table)[3])(*access, &bytes);
	return bytes;
}

/* Native WinUI 3 segmented control: horizontal StackPanel of linked Fluent buttons. */
static const IID btrcXamlIUnknownIid = {0x00000000, 0x0000, 0x0000, {0xc0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46}};

static void* objectIdentity(void* object) {
	IUnknown* unknown = object;
	void* identity = NULL;
	return unknown != NULL && SUCCEEDED(unknown->lpVtbl->QueryInterface(unknown, &btrcXamlIUnknownIid, &identity)) ? identity : NULL;
}

static bool registerHost(void);
static BtrcShimControl* hostControl(unsigned int id, BtrcXamlControl* xaml);
static void hostAdopt(BtrcShimControl* control);
static void* eventHandler(BtrcXamlControl* xaml, int type, int callback);
static void* boxPointer(void* handler);
static void addHandled(void* element, void* event, void* handler);
static void focusElement(void* element);
static bool desiredSize(void* element, int width, double* x, double* y);

/* Runtime class names are literals. Widen them at compile time. */
#define xamlFactory(name, index) btrcRtFactory(L##name, index)
#define xamlActivate(name) btrcRtActivate(L##name)
#define xamlCompose(name, factory, method) btrcRtCompose(L##name, factory, method)
#define copyText(text) _strdup(text)
#define escapeDown() (GetKeyState(VK_ESCAPE) < 0)
#include "WinUIControlsPolicy.generated.h"
#undef xamlFactory
#undef xamlActivate
#undef xamlCompose
#undef copyText
#undef escapeDown

/* The first capture may precede XAML's first layout turn. Visit visible
 * islands, including those inside hosts, without pumping application input. */
static BOOL CALLBACK layoutIsland(HWND handle, LPARAM context) {
	if (GetWindowThreadProcessId(handle, NULL) != GetCurrentThreadId() || !IsWindowVisible(handle)) { return TRUE; }
	BtrcShimControl* control = GetPropW(handle, L"BtrcShimControl");
	BtrcXamlControl* xaml = xamlOf(control);
	if (xaml == NULL) { return TRUE; }
	HRESULT* result = (HRESULT*)context;
	*result = xaml->island.source != NULL ? btrcRtCall(xaml->element, BTRC_RT_M_UIElement_UpdateLayout) : E_UNEXPECTED;
	return SUCCEEDED(*result);
}

HRESULT btrcXamlLayoutForCapture(HWND window) {
	HRESULT result = S_OK;
	EnumChildWindows(window, layoutIsland, (LPARAM)&result);
	return result;
}

static const BtrcRtInvoke callbacks[] = {
	[XAML_FOCUS_GAINED] = onFocusGained,
	[XAML_FOCUS_LOST] = onFocusLost,
	[XAML_CLICK] = onClick,
	[XAML_SLIDER_PRESSED] = onSliderPressed,
	[XAML_SLIDER_RELEASED] = onSliderReleased,
	[XAML_SLIDER_CHANGED] = onSliderChanged,
	[XAML_SLIDER_KEY] = onSliderKey,
	[XAML_SELECT_OPENED] = onSelectOpened,
	[XAML_SELECT_CHANGED] = onSelectChanged,
	[XAML_SELECT_CLOSED] = onSelectClosed,
	[XAML_TEXT_CHANGED] = onTextChanged,
	[XAML_TEXT_KEY] = onTextKey,
	[XAML_SCROLL] = onScroll,
	[XAML_SWITCH_TOGGLED] = onSwitchToggled,
	[XAML_SEGMENTED_CLICK] = onSegmentedClick,
};

static void* eventHandler(BtrcXamlControl* xaml, int type, int callback) {
	const IID* iid = type < 0 ? &btrcRtObjectEventHandler : btrcRtIid(type);
	return btrcRtDelegate(iid, callbacks[callback], xaml);
}

typedef HRESULT(STDMETHODCALLTYPE* BtrcXamlAddHandlerFn)(void* self, void* event, void* handler, boolean handledToo);

/* IReference<PointerEventHandler>, the boxed handler AddHandler takes: the
 * version 5 UUID of
 * "pinterface({61c17706-2d65-11e0-9ae8-d48564015472};delegate({a48a71e1-8bb4-5597-9e31-903a3f6a04fb}))",
 * the second identifier being PointerEventHandler's, in the namespace
 * 11f47ad5-7b73-42c0-abae-878b1e16adee. */
static const IID btrcXamlPointerHandlerReference = {0xa136a7c3, 0xb398, 0x5438, {0x95, 0xce, 0x2b, 0x47, 0xb9, 0x05, 0x2d, 0xb6}};

static void* boxPointer(void* handler) {
	return btrcRtBoxDelegate(&btrcXamlPointerHandlerReference, handler);
}

static void addHandled(void* element, void* event, void* handler) {
	(void)((BtrcXamlAddHandlerFn)btrcRtMethod(element, BTRC_RT_M_UIElement_AddHandler))(element, event, handler, 1);
}

/* Hosts. */

static BtrcShimControl* hostControl(unsigned int id, BtrcXamlControl* xaml) {
	return btrcWinControlHost(id, XAML_HOST_CLASS, xaml, forget);
}

static void hostAdopt(BtrcShimControl* control) {
	btrcWinControlSetAdopt(control, mount, false);
}

static LRESULT CALLBACK hostProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	if (message == WM_THEMECHANGED || message == WM_SIZE) {
		BtrcShimControl* control = GetPropW(handle, L"BtrcShimControl");
		BtrcXamlControl* xaml = control == NULL ? NULL : btrcWinControlExtension(control);
		if (message == WM_THEMECHANGED) {
			if (xaml != NULL) { btrcXamlApplyTheme(xaml->element); }
			return 0;
		}
		syncPictureCrop(xaml);
	}
	return DefWindowProcW(handle, message, wide, value);
}

static bool registerHost(void) {
	static bool registered;
	if (registered) { return true; }
	WNDCLASSEXW host;
	memset(&host, 0, sizeof host);
	host.cbSize = sizeof host;
	host.lpfnWndProc = hostProcedure;
	host.hInstance = btrcWinModule();
	host.lpszClassName = XAML_HOST_CLASS;
	registered = RegisterClassExW(&host) != 0;
	return registered;
}

static void focusElement(void* element) {
	boolean focused = 0;
	(void)((BtrcXamlFocusFn)btrcRtMethod(element, BTRC_RT_M_UIElement_Focus))(element, BTRC_XAML_FOCUS_PROGRAMMATIC, &focused);
}

/* The element's desired size in points for an available width (0 for any). */
static bool desiredSize(void* element, int width, double* x, double* y) {
	BtrcRtSize available = {width > 0 ? (float)width : INFINITY, INFINITY};
	BtrcRtSize desired = {0.0f, 0.0f};
	if (FAILED(((BtrcXamlMeasureFn)btrcRtMethod(element, BTRC_RT_M_UIElement_Measure))(element, available))) { return false; }
	if (FAILED(((BtrcXamlSizeFn)btrcRtMethod(element, BTRC_RT_M_UIElement_get_DesiredSize))(element, &desired))) { return false; }
	*x = desired.width;
	*y = desired.height;
	return true;
}
