/* The controls of a WinUI window's capture (windowDrawControls in
 * ../../Shim/ShimToolkit.h). XAML draws each island through the system's
 * compositor, where WM_PRINT does not reach, so a capture takes the
 * controls from the window as the system composes it: one frame of the
 * top-level window through Windows.Graphics.Capture, read back through
 * Direct3D 11. Each placed control's visible part is copied from that
 * frame over the drawn content, where Win32 copies its printed controls
 * (Win32Controls.c). The capture leaves the pointer out. */
#include "../../Shim/ShimBuiltinNames.h"
#include "WinUIPrivate.h"
#include <d3d11_1.h>
#include <dwmapi.h>
#include <stdio.h>
#include <string.h>

/* COM interop interfaces, which have no metadata: IGraphicsCaptureItemInterop
 * (windows.graphics.capture.interop.h) makes a capture item for a window,
 * and IDirect3DDxgiInterfaceAccess
 * (windows.graphics.directx.direct3d11.interop.h) gives a frame's texture. */
static const IID captureItemInterop = {0x3628e81b, 0x3cac, 0x4c60, {0xb7, 0xf4, 0x23, 0xce, 0x0e, 0x0c, 0x33, 0x56}};
static const IID dxgiInterfaceAccess = {0xa9b3d012, 0x3df2, 0x4ee3, {0xb8, 0xd1, 0x86, 0x95, 0xf4, 0x57, 0xd3, 0xc1}};

typedef struct BtrcCaptureItemInteropVtbl {
	HRESULT(STDMETHODCALLTYPE* QueryInterface)(void* self, REFIID iid, void** object);
	ULONG(STDMETHODCALLTYPE* AddRef)(void* self);
	ULONG(STDMETHODCALLTYPE* Release)(void* self);
	HRESULT(STDMETHODCALLTYPE* CreateForWindow)(void* self, HWND window, REFIID iid, void** item);
} BtrcCaptureItemInteropVtbl;

typedef struct BtrcDxgiInterfaceAccessVtbl {
	HRESULT(STDMETHODCALLTYPE* QueryInterface)(void* self, REFIID iid, void** object);
	ULONG(STDMETHODCALLTYPE* AddRef)(void* self);
	ULONG(STDMETHODCALLTYPE* Release)(void* self);
	HRESULT(STDMETHODCALLTYPE* GetInterface)(void* self, REFIID iid, void** object);
} BtrcDxgiInterfaceAccessVtbl;

typedef struct BtrcRtSizeInt32 { INT32 width, height; } BtrcRtSizeInt32;
typedef HRESULT(WINAPI* BtrcCreateDirect3DDeviceFn)(IDXGIDevice* device, IInspectable** direct3d);
typedef HRESULT(STDMETHODCALLTYPE* BtrcCaptureSizeFn)(void* self, BtrcRtSizeInt32* size);
typedef HRESULT(STDMETHODCALLTYPE* BtrcCapturePoolFn)(void* self, void* device, INT32 format, INT32 buffers, BtrcRtSizeInt32 size, void** pool);
typedef HRESULT(STDMETHODCALLTYPE* BtrcCaptureSessionFn)(void* self, void* item, void** session);

/* DirectXPixelFormat.B8G8R8A8UIntNormalized. */
enum { CAPTURE_BGRA = 87 };

/* The device every capture reads back through, made by the first. */
static struct {
	bool tried;
	ID3D11Device* device;
	ID3D11DeviceContext* context;
	void* direct3d;
} reader;

static bool fail(const char* what, HRESULT result) {
	char message[256];
	(void)snprintf(message, sizeof message, "Cannot capture the WinUI controls: %s (0x%08lx)", what, (unsigned long)result);
	btrcWinFail(message);
	return false;
}

struct BtrcXamlFrame;
static HRESULT createReadbackDevice(bool software);
static HRESULT wrapReadbackDevice(void);
static HRESULT createCaptureSession(HWND window, struct BtrcXamlFrame* frame);
static HRESULT mapCaptureSurface(void* surface, struct BtrcXamlFrame* frame);
static void releaseStaging(void* staging, bool mapped);
static bool copyIslands(BtrcShimWindow* window, struct BtrcXamlFrame* frame);
#include "WinUICapturePolicy.generated.h"

static HRESULT createReadbackDevice(bool software) {
	return D3D11CreateDevice(NULL, software ? D3D_DRIVER_TYPE_WARP : D3D_DRIVER_TYPE_HARDWARE, NULL,
		D3D11_CREATE_DEVICE_BGRA_SUPPORT, NULL, 0u, D3D11_SDK_VERSION, &reader.device, NULL, &reader.context);
}

static HRESULT wrapReadbackDevice(void) {
	HMODULE library = GetModuleHandleW(L"d3d11.dll");
	FARPROC address = library == NULL ? NULL : GetProcAddress(library, "CreateDirect3D11DeviceFromDXGIDevice");
	BtrcCreateDirect3DDeviceFn wrap = NULL;
	if (address != NULL) { memcpy(&wrap, &address, sizeof wrap); }
	IDXGIDevice* dxgi = NULL;
	HRESULT made = wrap == NULL ? E_NOTIMPL : ID3D11Device_QueryInterface(reader.device, &IID_IDXGIDevice, (void**)&dxgi);
	IInspectable* direct3d = NULL;
	if (SUCCEEDED(made)) { made = wrap(dxgi, &direct3d); }
	if (dxgi != NULL) { IDXGIDevice_Release(dxgi); }
	if (SUCCEEDED(made)) {
		reader.direct3d = direct3d;
	} else {
		ID3D11DeviceContext_Release(reader.context);
		ID3D11Device_Release(reader.device);
		reader.context = NULL;
		reader.device = NULL;
	}
	return made;
}

/* Where the client area is in a frame of `size`: the frame is the window's
 * visible bounds, without the resize borders the system leaves invisible,
 * or its whole rectangle. */
static bool origin(HWND window, int width, int height, BtrcXamlFrame* frame) {
	POINT client = {0, 0};
	RECT bounds;
	RECT whole;
	if (!ClientToScreen(window, &client)) { return false; }
	bool extended = SUCCEEDED(DwmGetWindowAttribute(window, DWMWA_EXTENDED_FRAME_BOUNDS, &bounds, sizeof bounds));
	if (GetWindowRect(window, &whole)) {
		if (!extended || (whole.right - whole.left == width && whole.bottom - whole.top == height)) { bounds = whole; }
	} else if (!extended) { return false; }
	frame->originX = client.x - bounds.left;
	frame->originY = client.y - bounds.top;
	return true;
}

static HRESULT createCaptureSession(HWND window, BtrcXamlFrame* frame) {
	frame->interop = btrcRtFactoryAs(L"Windows.Graphics.Capture.GraphicsCaptureItem", &captureItemInterop);
	frame->statics = btrcRtFactory(L"Windows.Graphics.Capture.Direct3D11CaptureFramePool", BTRC_RT_CaptureFramePoolStatics2);
	if (frame->interop == NULL || frame->statics == NULL) { return REGDB_E_CLASSNOTREG; }
	BtrcRtSizeInt32 size = {0, 0};
	HRESULT result = (*(BtrcCaptureItemInteropVtbl**)frame->interop)->CreateForWindow(frame->interop, window, btrcRtIid(BTRC_RT_GraphicsCaptureItem), &frame->item);
	if (SUCCEEDED(result)) { result = ((BtrcCaptureSizeFn)btrcRtMethod(frame->item, BTRC_RT_M_GraphicsCaptureItem_get_Size))(frame->item, &size); }
	if (FAILED(result)) { return result; }
	if (size.width <= 0 || size.height <= 0) { return E_UNEXPECTED; }
	if (!origin(window, size.width, size.height, frame)) { return E_HANDLE; }
	frame->width = size.width;
	frame->height = size.height;
	result = ((BtrcCapturePoolFn)btrcRtMethod(frame->statics, BTRC_RT_M_CaptureFramePoolStatics2_CreateFreeThreaded))(frame->statics, reader.direct3d, CAPTURE_BGRA, 1, size, &frame->pool);
	if (SUCCEEDED(result)) { result = ((BtrcCaptureSessionFn)btrcRtMethod(frame->pool, BTRC_RT_M_CaptureFramePool_CreateCaptureSession))(frame->pool, frame->item, &frame->session); }
	return result;
}

static HRESULT mapCaptureSurface(void* surface, BtrcXamlFrame* frame) {
	void* access = NULL;
	ID3D11Texture2D* texture = NULL;
	ID3D11Texture2D* staging = NULL;
	HRESULT result = (*(BtrcDxgiInterfaceAccessVtbl**)surface)->QueryInterface(surface, &dxgiInterfaceAccess, &access);
	if (SUCCEEDED(result)) { result = (*(BtrcDxgiInterfaceAccessVtbl**)access)->GetInterface(access, &IID_ID3D11Texture2D, (void**)&texture); }
	if (SUCCEEDED(result)) {
		D3D11_TEXTURE2D_DESC description;
		ID3D11Texture2D_GetDesc(texture, &description);
		description.Usage = D3D11_USAGE_STAGING;
		description.BindFlags = 0u;
		description.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
		description.MiscFlags = 0u;
		description.MipLevels = 1u;
		description.ArraySize = 1u;
		result = ID3D11Device_CreateTexture2D(reader.device, &description, NULL, &staging);
		if (SUCCEEDED(result)) {
			ID3D11DeviceContext_CopyResource(reader.context, (ID3D11Resource*)staging, (ID3D11Resource*)texture);
			D3D11_MAPPED_SUBRESOURCE mapped;
			result = ID3D11DeviceContext_Map(reader.context, (ID3D11Resource*)staging, 0u, D3D11_MAP_READ, 0u, &mapped);
			if (SUCCEEDED(result)) {
				frame->bits = mapped.pData;
				frame->pitch = mapped.RowPitch;
				frame->width = (int)description.Width < frame->width ? (int)description.Width : frame->width;
				frame->height = (int)description.Height < frame->height ? (int)description.Height : frame->height;
			}
		}
	}
	if (texture != NULL) { ID3D11Texture2D_Release(texture); }
	btrcRtRelease(access);
	frame->staging = staging;
	return result;
}

static void releaseStaging(void* staging, bool mapped) {
	ID3D11Texture2D* texture = staging;
	if (mapped) { ID3D11DeviceContext_Unmap(reader.context, (ID3D11Resource*)texture, 0u); }
	ID3D11Texture2D_Release(texture);
}

static bool copy(void* context, HWND handle, const RECT* placed, const RECT* visible, HRGN region) {
	(void)handle;
	copyVisibleIsland(context, placed->left, placed->top, visible->left, visible->top, visible->right, visible->bottom, region);
	return true;
}

static bool copyIslands(BtrcShimWindow* window, BtrcXamlFrame* frame) {
	return btrcWinEachPlacedControl(window, copy, frame);
}

bool btrcXamlWindowDrawControls(BtrcShimWindow* window, unsigned char* pixels, int pixelWidth, int pixelHeight) {
	if (window == NULL || pixels == NULL || pixelWidth <= 0 || pixelHeight <= 0) { return false; }
	if (window->placement.placedCount <= 0 && window->split == NULL && window->toolbar == NULL) { return true; }
	return drawCapturedControls(window, window->handle, pixels, pixelWidth, pixelHeight,
		&reader.tried, reader.direct3d != NULL, E_FAIL, HRESULT_FROM_WIN32(ERROR_TIMEOUT));
}
