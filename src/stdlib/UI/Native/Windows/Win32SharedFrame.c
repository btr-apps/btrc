#include "../Shim/ShimBuiltinNames.h"
#include "../SharedFrameLayout.h"
#include "Win32ShimPrivate.h"
#include "SharedFrameDXGI.h"
#include "../Shim/SharedFrame.h"
#include <d3d11_1.h>
#include <dxgi1_2.h>
#include <stdint.h>
#include <wchar.h>

static void winFrameWatch(void* host, bool start);
static bool winFrameOpenPipe(void* host);
static int winFramePipeStatus(void* pipe);
static unsigned int winFrameClient(void* pipe);
static int winFramePending(void* pipe);
static bool winFrameRead(void* pipe, void* message);
#define winFrameMessageSize() ((unsigned int)sizeof(BtrcDxgiFrameMessage))
static bool winFrameImport(void* host, const void* message);
static bool winFrameReply(void* pipe, bool accepted);
static void winFrameReleaseDevice(void* host);
static bool winFrameOpenDevice(void* host, unsigned int low, int high);
static bool winFrameResize(void* host, unsigned int width, unsigned int height);
static void* winFrameAcquire(void* texture);
static bool winFrameCopy(void* host, void* texture);
static bool winFrameRelease(void* mutex);
static void winFrameLayout(void* host);
static int winFrameSwap(void* host);
static void winFrameHide(void* host);

#include "Win32SharedFramePolicy.generated.h"
#undef winFrameMessageSize

typedef struct {
	HWND host, canvas;
	IDXGIFactory2 *factory;
	ID3D11Device1 *device;
	ID3D11DeviceContext *context;
	IDXGISwapChain1 *chain;
	WinFrame frame;
	HANDLE wait;
} BtrcFrameView;

#define BTRC_FRAME_READY (WM_APP + 0x3F1)

static VOID CALLBACK frameReady(PVOID host, BOOLEAN timedOut) {
	(void)timedOut;
	PostMessageW((HWND)host, BTRC_FRAME_READY, 0, 0);
}

static void watch(BtrcFrameView *view) {
	if (view->wait || !view->frame.ready) { return; }
	if (!RegisterWaitForSingleObject(&view->wait, view->frame.ready, frameReady, view->host, INFINITE, WT_EXECUTEINWAITTHREAD)) { view->wait = NULL; }
}

/* Returns once no callback is running; a posted message that is already
 * queued finds nothing to count. */
static void unwatch(BtrcFrameView *view) {
	if (view->wait) { UnregisterWaitEx(view->wait, INVALID_HANDLE_VALUE); view->wait = NULL; }
}

static void winFrameReleaseDevice(void *host) {
	BtrcFrameView *view = host;
	if (view->chain) { IDXGISwapChain1_Release(view->chain); view->chain = NULL; }
	if (view->context) {
		ID3D11DeviceContext_ClearState(view->context);
		ID3D11DeviceContext_Flush(view->context);
		ID3D11DeviceContext_Release(view->context);
		view->context = NULL;
	}
	if (view->device) { ID3D11Device1_Release(view->device); view->device = NULL; }
	if (view->factory) { IDXGIFactory2_Release(view->factory); view->factory = NULL; }
}

static void releaseView(void *data) {
	BtrcFrameView *view = data;
	winFrameDisconnect(&view->frame, view);
	SetWindowLongPtrW(view->host, GWLP_USERDATA, 0);
	free(view);
}

static void winFrameWatch(void *host, bool start) {
	if (start) { watch(host); } else { unwatch(host); }
}

static void winFrameHide(void *host) {
	BtrcFrameView *view = host;
	if (view->canvas) { ShowWindow(view->canvas, SW_HIDE); }
}

static void winFrameLayout(void *host) {
	BtrcFrameView *view = host;
	RECT area;
	if (!view->frame.width || !view->frame.height || !GetClientRect(view->host, &area)) { return; }
	WinFrameArea fit = winFitFrame(&view->frame, area.right, area.bottom);
	SetWindowPos(view->canvas, NULL, fit.x, fit.y, fit.width, fit.height,
	             SWP_NOACTIVATE | SWP_NOZORDER | SWP_SHOWWINDOW);
}

static LRESULT CALLBACK hostProcedure(HWND window, UINT message, WPARAM w, LPARAM l) {
	BtrcFrameView *view = (void *)GetWindowLongPtrW(window, GWLP_USERDATA);
	if (message == WM_SIZE && view) { winFrameLayout(view); }
	if (message == BTRC_FRAME_READY) { if (view) { winFrameCount(&view->frame); } return 0; }
	return DefWindowProcW(window, message, w, l);
}

static LRESULT CALLBACK canvasProcedure(HWND window, UINT message, WPARAM w, LPARAM l) {
	if (message == WM_NCHITTEST) { return HTTRANSPARENT; }
	if (message == WM_ERASEBKGND) { return 1; }
	return DefWindowProcW(window, message, w, l);
}

static bool registerHost(void) {
	WNDCLASSW wc = {0};
	wc.hInstance = btrcWinModule();
	wc.lpfnWndProc = canvasProcedure;
	wc.lpszClassName = L"BtrcSharedFrameCanvas";
	if (!RegisterClassW(&wc) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) { return false; }
	wc.lpfnWndProc = hostProcedure;
	wc.lpszClassName = L"BtrcSharedFrameHost";
	wc.hbrBackground = GetStockObject(BLACK_BRUSH);
	return RegisterClassW(&wc) || GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
}

const char *btrcShimFrameTransport(void) { return "dxgi"; }

BtrcShimControl *btrcShimFrameCreate(unsigned int id) {
	if (!registerHost()) { return NULL; }
	BtrcFrameView *view = calloc(1, sizeof *view);
	if (!view) { return NULL; }
	BtrcShimControl *control = btrcWinControlHost(id, L"BtrcSharedFrameHost", view, releaseView);
	if (!control) { free(view); return NULL; }
	view->frame.id = id;
	view->host = btrcWinControlHandle(control);
	view->canvas = CreateWindowExW(0, L"BtrcSharedFrameCanvas", L"", WS_CHILD | WS_DISABLED, 0, 0, 0, 0,
	                               view->host, NULL, btrcWinModule(), NULL);
	if (!view->canvas) { btrcShimControlDestroy(control); return NULL; }
	SetWindowLongPtrW(view->host, GWLP_USERDATA, (LONG_PTR)view);
	return control;
}

const char *btrcShimFrameListen(BtrcShimControl *control, int producerPid) {
	BtrcFrameView *view = btrcWinControlExtension(control);
	return winFrameListen(&view->frame, view, producerPid);
}

static bool winFrameOpenPipe(void *host) {
	BtrcFrameView *view = host;
	WinFrame *frame = &view->frame;
	GUID id;
	wchar_t suffix[39], path[96], ready[96];
	if (FAILED(CoCreateGuid(&id)) || !StringFromGUID2(&id, suffix, 39)) { return false; }
	if (swprintf(path, 96, L"\\\\.\\pipe\\BtrcFrame-%ls", suffix) < 0 ||
	    swprintf(ready, 96, BTRC_DXGI_READY_PREFIX L"%ls", suffix) < 0 ||
	    !WideCharToMultiByte(CP_UTF8, 0, path, -1, frame->address, sizeof frame->address, NULL, NULL)) { return false; }
	frame->ready = CreateEventW(NULL, FALSE, FALSE, ready);
	if (!frame->ready || GetLastError() == ERROR_ALREADY_EXISTS) { return false; }
	HANDLE pipe = CreateNamedPipeW(path, PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
	                             PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_NOWAIT | PIPE_REJECT_REMOTE_CLIENTS,
	                             1, 128, 128, 0, NULL);
	if (pipe == INVALID_HANDLE_VALUE) { return false; }
	frame->pipe = pipe;
	return true;
}

static bool winFrameOpenDevice(void *host, unsigned int low, int high) {
	BtrcFrameView *view = host;
	if (FAILED(CreateDXGIFactory1(&IID_IDXGIFactory2, (void **)&view->factory))) { return false; }
	for (UINT i = 0; ; ++i) {
		IDXGIAdapter1 *adapter = NULL;
		if (FAILED(IDXGIFactory2_EnumAdapters1(view->factory, i, &adapter))) { break; }
		DXGI_ADAPTER_DESC1 desc;
		bool match = SUCCEEDED(IDXGIAdapter1_GetDesc1(adapter, &desc)) &&
		             desc.AdapterLuid.LowPart == low && desc.AdapterLuid.HighPart == high;
		if (match) {
			ID3D11Device *device = NULL;
			HRESULT hr = D3D11CreateDevice((IDXGIAdapter *)adapter, D3D_DRIVER_TYPE_UNKNOWN, NULL,
			                               D3D11_CREATE_DEVICE_BGRA_SUPPORT, NULL, 0, D3D11_SDK_VERSION,
			                               &device, NULL, &view->context);
			if (SUCCEEDED(hr)) {
				hr = ID3D11Device_QueryInterface(device, &IID_ID3D11Device1, (void **)&view->device);
				ID3D11Device_Release(device);
			}
			IDXGIAdapter1_Release(adapter);
			if (FAILED(hr)) { break; }
			return true;
		}
		IDXGIAdapter1_Release(adapter);
	}
	return false;
}

static bool winFrameResize(void *host, unsigned int width, unsigned int height) {
	BtrcFrameView *view = host;
	if (view->chain) {
		if (FAILED(IDXGISwapChain1_ResizeBuffers(view->chain, 0, width, height, DXGI_FORMAT_UNKNOWN, 0))) { return false; }
	} else {
		DXGI_SWAP_CHAIN_DESC1 desc = {0};
		desc.Width = width;
		desc.Height = height;
		desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
		desc.SampleDesc.Count = 1;
		desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
		desc.BufferCount = 2;
		desc.Scaling = DXGI_SCALING_STRETCH;
		desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
		if (FAILED(IDXGIFactory2_CreateSwapChainForHwnd(view->factory, (IUnknown *)view->device, view->canvas,
		                                              &desc, NULL, NULL, &view->chain))) { return false; }
	}
	return true;
}

static void *winFrameAcquire(void *data) {
	ID3D11Texture2D *texture = data;
	IDXGIKeyedMutex *mutex = NULL;
	if (FAILED(ID3D11Texture2D_QueryInterface(texture, &IID_IDXGIKeyedMutex, (void **)&mutex))) { return NULL; }
	if (IDXGIKeyedMutex_AcquireSync(mutex, 1, 0) == S_OK) { return mutex; }
	IDXGIKeyedMutex_Release(mutex);
	return NULL;
}

static bool winFrameCopy(void *host, void *texture) {
	BtrcFrameView *view = host;
	ID3D11Texture2D *back = NULL;
	if (FAILED(IDXGISwapChain1_GetBuffer(view->chain, 0, &IID_ID3D11Texture2D, (void **)&back))) { return false; }
	ID3D11DeviceContext_CopyResource(view->context, (ID3D11Resource *)back, (ID3D11Resource *)texture);
	ID3D11Texture2D_Release(back);
	return true;
}

static bool winFrameRelease(void *data) {
	IDXGIKeyedMutex *mutex = data;
	HRESULT result = IDXGIKeyedMutex_ReleaseSync(mutex, 0);
	IDXGIKeyedMutex_Release(mutex);
	return SUCCEEDED(result);
}

static int winFrameSwap(void *host) {
	BtrcFrameView *view = host;
	HRESULT hr = IDXGISwapChain1_Present(view->chain, 0, DXGI_PRESENT_DO_NOT_WAIT);
	if (hr == S_OK) { return WIN_FRAME_SHOWN; }
	if (hr == DXGI_ERROR_DEVICE_REMOVED || hr == DXGI_ERROR_DEVICE_RESET) {
		return WIN_FRAME_LOST;
	}
	return WIN_FRAME_BUSY;
}

static bool winFrameImport(void *host, const void *data) {
	BtrcFrameView *view = host;
	const BtrcDxgiFrameMessage *message = data;
	wchar_t suffix[39], name[64];
	if (message->version != BTRC_DXGI_FRAME_VERSION || !StringFromGUID2(&message->resource, suffix, 39) ||
	    swprintf(name, 64, BTRC_DXGI_RESOURCE_PREFIX L"%ls", suffix) < 0 || !winFrameDevice(&view->frame, view, message->adapter.LowPart, message->adapter.HighPart)) { return false; }
	ID3D11Texture2D *texture = NULL;
	if (FAILED(ID3D11Device1_OpenSharedResourceByName(view->device, name, DXGI_SHARED_RESOURCE_READ,
	                                                 &IID_ID3D11Texture2D, (void **)&texture))) { return false; }
	D3D11_TEXTURE2D_DESC desc;
	ID3D11Texture2D_GetDesc(texture, &desc);
	bool accepted = winFrameTexture(&view->frame, view, texture, desc.Width, desc.Height,
	                               desc.Format == DXGI_FORMAT_B8G8R8A8_UNORM, desc.ArraySize, desc.MipLevels, desc.SampleDesc.Count);
	ID3D11Texture2D_Release(texture);
	return accepted;
}

static int winFramePipeStatus(void *pipe) {
	if (ConnectNamedPipe(pipe, NULL)) { return WIN_PIPE_IDLE; }
	DWORD error = GetLastError();
	if (error == ERROR_NO_DATA) { return WIN_PIPE_CLOSED; }
	return error == ERROR_PIPE_CONNECTED ? WIN_PIPE_CONNECTED : WIN_PIPE_IDLE;
}

static unsigned int winFrameClient(void *pipe) {
	ULONG pid;
	return GetNamedPipeClientProcessId(pipe, &pid) ? pid : 0;
}

static int winFramePending(void *pipe) {
	DWORD bytes;
	return PeekNamedPipe(pipe, NULL, 0, NULL, NULL, &bytes) && bytes <= INT_MAX ? (int)bytes : -1;
}

static bool winFrameRead(void *pipe, void *message) {
	DWORD bytes;
	return ReadFile(pipe, message, sizeof(BtrcDxgiFrameMessage), &bytes, NULL) && bytes == sizeof(BtrcDxgiFrameMessage);
}

static bool winFrameReply(void *pipe, bool accepted) {
	unsigned char ack = accepted ? 1 : 0;
	DWORD bytes;
	return WriteFile(pipe, &ack, 1, &bytes, NULL) && bytes == 1;
}

bool btrcShimFramePresent(BtrcShimControl *control) {
	BtrcFrameView *view = btrcWinControlExtension(control);
	BtrcDxgiFrameMessage message;
	return winFrameReceive(&view->frame, view, &message);
}

void btrcShimFrameAnnounce(BtrcShimControl *control, bool announcing, unsigned int window) {
	BtrcFrameView *view = btrcWinControlExtension(control);
	winFrameAnnounce(&view->frame, view, announcing, window);
}

bool btrcShimFrameTakeAnnouncement(BtrcShimControl *control) {
	BtrcFrameView *view = btrcWinControlExtension(control);
	return winFrameTake(&view->frame);
}

void btrcShimFrameDisconnect(BtrcShimControl *control) {
	BtrcFrameView *view = btrcWinControlExtension(control);
	winFrameDisconnect(&view->frame, view);
}
int btrcShimFrameWidth(BtrcShimControl *control) { return ((BtrcFrameView *)btrcWinControlExtension(control))->frame.width; }
int btrcShimFrameHeight(BtrcShimControl *control) { return ((BtrcFrameView *)btrcWinControlExtension(control))->frame.height; }
