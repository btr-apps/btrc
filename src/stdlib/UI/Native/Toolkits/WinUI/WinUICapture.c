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
enum { CAPTURE_BGRA = 87, CAPTURE_MILLISECONDS = 2000 };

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

static bool start(void) {
	if (reader.tried) { return reader.direct3d != NULL || fail("no Direct3D 11 device for Windows.Graphics.Capture", E_FAIL); }
	reader.tried = true;
	char reason[256] = "";
	if (!btrcRtResolve("Windows.Graphics.Capture.", reason, sizeof reason)) {
		char message[320];
		(void)snprintf(message, sizeof message, "Cannot capture the WinUI controls: %s", reason);
		btrcWinFail(message);
		return false;
	}
	HRESULT made = D3D11CreateDevice(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL, D3D11_CREATE_DEVICE_BGRA_SUPPORT, NULL, 0u, D3D11_SDK_VERSION, &reader.device, NULL, &reader.context);
	if (FAILED(made)) { made = D3D11CreateDevice(NULL, D3D_DRIVER_TYPE_WARP, NULL, D3D11_CREATE_DEVICE_BGRA_SUPPORT, NULL, 0u, D3D11_SDK_VERSION, &reader.device, NULL, &reader.context); }
	if (FAILED(made)) { return fail("D3D11CreateDevice", made); }
	HMODULE library = GetModuleHandleW(L"d3d11.dll");
	FARPROC address = library == NULL ? NULL : GetProcAddress(library, "CreateDirect3D11DeviceFromDXGIDevice");
	BtrcCreateDirect3DDeviceFn wrap = NULL;
	if (address != NULL) { memcpy(&wrap, &address, sizeof wrap); }
	IDXGIDevice* dxgi = NULL;
	made = wrap == NULL ? E_NOTIMPL : ID3D11Device_QueryInterface(reader.device, &IID_IDXGIDevice, (void**)&dxgi);
	IInspectable* direct3d = NULL;
	if (SUCCEEDED(made)) { made = wrap(dxgi, &direct3d); }
	if (dxgi != NULL) { IDXGIDevice_Release(dxgi); }
	if (FAILED(made)) { return fail("CreateDirect3D11DeviceFromDXGIDevice", made); }
	reader.direct3d = direct3d;
	return true;
}

/* One composed frame of a window, mapped, and where its client area starts
 * in it. */
typedef struct BtrcXamlFrame {
	ID3D11Texture2D* staging;
	const unsigned char* bits;
	size_t pitch;
	int width;
	int height;
	int originX;
	int originY;
} BtrcXamlFrame;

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

static HRESULT capture(HWND window, BtrcXamlFrame* frame) {
	void* interop = btrcRtFactoryAs(L"Windows.Graphics.Capture.GraphicsCaptureItem", &captureItemInterop);
	void* statics = btrcRtFactory(L"Windows.Graphics.Capture.Direct3D11CaptureFramePool", BTRC_RT_CaptureFramePoolStatics2);
	void* item = NULL;
	void* pool = NULL;
	void* session = NULL;
	void* shot = NULL;
	void* surface = NULL;
	void* access = NULL;
	ID3D11Texture2D* texture = NULL;
	BtrcRtSizeInt32 size = {0, 0};
	HRESULT result = interop == NULL || statics == NULL ? REGDB_E_CLASSNOTREG : S_OK;
	if (SUCCEEDED(result)) { result = (*(BtrcCaptureItemInteropVtbl**)interop)->CreateForWindow(interop, window, btrcRtIid(BTRC_RT_GraphicsCaptureItem), &item); }
	if (SUCCEEDED(result)) { result = ((BtrcCaptureSizeFn)btrcRtMethod(item, BTRC_RT_M_GraphicsCaptureItem_get_Size))(item, &size); }
	if (SUCCEEDED(result) && (size.width <= 0 || size.height <= 0)) { result = E_UNEXPECTED; }
	if (SUCCEEDED(result) && !origin(window, size.width, size.height, frame)) { result = E_HANDLE; }
	if (SUCCEEDED(result)) { result = ((BtrcCapturePoolFn)btrcRtMethod(statics, BTRC_RT_M_CaptureFramePoolStatics2_CreateFreeThreaded))(statics, reader.direct3d, CAPTURE_BGRA, 1, size, &pool); }
	if (SUCCEEDED(result)) { result = ((BtrcCaptureSessionFn)btrcRtMethod(pool, BTRC_RT_M_CaptureFramePool_CreateCaptureSession))(pool, item, &session); }
	/* A system before IGraphicsCaptureSession2 shows the pointer it is over. */
	if (SUCCEEDED(result)) { (void)btrcRtSetBool(session, BTRC_RT_M_CaptureSession2_put_IsCursorCaptureEnabled, false); }
	if (SUCCEEDED(result)) { result = btrcRtCall(session, BTRC_RT_M_CaptureSession_StartCapture); }
	/* The pool is free-threaded: frames arrive without this thread's loop. */
	ULONGLONG deadline = GetTickCount64() + CAPTURE_MILLISECONDS;
	while (SUCCEEDED(result) && shot == NULL) {
		result = btrcRtGetObject(pool, BTRC_RT_M_CaptureFramePool_TryGetNextFrame, &shot);
		if (SUCCEEDED(result) && shot == NULL) {
			if (GetTickCount64() >= deadline) { result = HRESULT_FROM_WIN32(ERROR_TIMEOUT); }
			else { Sleep(1u); }
		}
	}
	if (SUCCEEDED(result)) { result = btrcRtGetObject(shot, BTRC_RT_M_CaptureFrame_get_Surface, &surface); }
	if (SUCCEEDED(result)) { result = (*(BtrcDxgiInterfaceAccessVtbl**)surface)->QueryInterface(surface, &dxgiInterfaceAccess, &access); }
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
		result = ID3D11Device_CreateTexture2D(reader.device, &description, NULL, &frame->staging);
		if (SUCCEEDED(result)) {
			ID3D11DeviceContext_CopyResource(reader.context, (ID3D11Resource*)frame->staging, (ID3D11Resource*)texture);
			D3D11_MAPPED_SUBRESOURCE mapped;
			result = ID3D11DeviceContext_Map(reader.context, (ID3D11Resource*)frame->staging, 0u, D3D11_MAP_READ, 0u, &mapped);
			if (SUCCEEDED(result)) {
				frame->bits = mapped.pData;
				frame->pitch = mapped.RowPitch;
				frame->width = (int)description.Width < size.width ? (int)description.Width : size.width;
				frame->height = (int)description.Height < size.height ? (int)description.Height : size.height;
			}
		}
	}
	if (texture != NULL) { ID3D11Texture2D_Release(texture); }
	btrcRtRelease(access);
	btrcRtRelease(surface);
	if (shot != NULL) { (void)btrcRtCall(shot, BTRC_RT_M_Closable_Close); }
	btrcRtRelease(shot);
	if (session != NULL) { (void)btrcRtCall(session, BTRC_RT_M_Closable_Close); }
	btrcRtRelease(session);
	if (pool != NULL) { (void)btrcRtCall(pool, BTRC_RT_M_Closable_Close); }
	btrcRtRelease(pool);
	btrcRtRelease(item);
	btrcRtRelease(statics);
	btrcRtRelease(interop);
	return result;
}

typedef struct BtrcXamlCopy {
	const BtrcXamlFrame* frame;
	unsigned char* pixels;
	int width;
	int height;
} BtrcXamlCopy;

/* A control's visible pixels, from the frame into the capture's RGBA. */
static bool copy(void* context, HWND handle, const RECT* placed, const RECT* visible, HRGN region) {
	(void)handle;
	const BtrcXamlCopy* into = context;
	const BtrcXamlFrame* frame = into->frame;
	for (int y = visible->top; y < visible->bottom; y++) {
		int sourceY = frame->originY + y;
		if (y < 0 || y >= into->height || sourceY < 0 || sourceY >= frame->height) { continue; }
		const unsigned char* row = frame->bits + (size_t)sourceY * frame->pitch;
		for (int x = visible->left; x < visible->right; x++) {
			int sourceX = frame->originX + x;
			if (x < 0 || x >= into->width || sourceX < 0 || sourceX >= frame->width) { continue; }
			if (region != NULL && !PtInRegion(region, x - placed->left, y - placed->top)) { continue; }
			const unsigned char* source = row + (size_t)sourceX * 4u;
			unsigned char* target = into->pixels + ((size_t)y * (size_t)into->width + (size_t)x) * 4u;
			target[0] = source[2];
			target[1] = source[1];
			target[2] = source[0];
			target[3] = 255u;
		}
	}
	return true;
}

bool btrcXamlWindowDrawControls(BtrcShimWindow* window, unsigned char* pixels, int pixelWidth, int pixelHeight) {
	if (window == NULL || pixels == NULL || pixelWidth <= 0 || pixelHeight <= 0) { return false; }
	if (window->placement.placedCount <= 0 && window->split == NULL && window->toolbar == NULL) { return true; }
	if (!IsWindowVisible(window->handle) || IsIconic(window->handle)) {
		btrcWinFail("Cannot capture the WinUI controls of a window that is not on the screen");
		return false;
	}
	if (!start()) { return false; }
	HRESULT layout = btrcXamlLayoutForCapture(window->handle);
	if (FAILED(layout)) { return fail("XAML could not lay out the window's controls", layout); }
	/* This synchronous snapshot needs the newly placed controls in the
	 * compositor's frame. Ordinary presentation never waits here. */
	HRESULT flushed = DwmFlush();
	if (FAILED(flushed)) { return fail("the compositor could not present the controls", flushed); }
	BtrcXamlFrame frame;
	memset(&frame, 0, sizeof frame);
	HRESULT captured = capture(window->handle, &frame);
	if (FAILED(captured)) {
		if (frame.staging != NULL) { ID3D11Texture2D_Release(frame.staging); }
		return fail("Windows.Graphics.Capture gave no frame of the window", captured);
	}
	BtrcXamlCopy into = {&frame, pixels, pixelWidth, pixelHeight};
	bool copied = btrcWinEachPlacedControl(window, copy, &into);
	ID3D11DeviceContext_Unmap(reader.context, (ID3D11Resource*)frame.staging, 0u);
	ID3D11Texture2D_Release(frame.staging);
	return copied;
}
