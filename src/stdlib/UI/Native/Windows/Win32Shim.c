/* The Win32 side of the shim provider; ../Shim/Shim.h is the contract.
 *
 * A window is a top-level HWND. Its drawn content is presented on a child
 * window that fills the client area and lies below every control
 * (Win32Surface.c); controls are child windows above it (Win32Controls.c).
 * Window procedures only queue events: BTRC polls them each turn. */
#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include "../Shim/ShimInjectUtil.h"
#include "../Shim/FolderDialogAdapter.h"
#include "../Shim/ShimAccessibility.h"

#include <math.h>
#include <stdint.h>
#include <dwmapi.h>
#include <shobjidl.h>

static bool shimEventAllowed(const void* source, unsigned int index);
static void shimWriteEvent(unsigned int slot, const void* source, unsigned int index, bool stamp);
static void shimReadEvent(unsigned int slot, void* output, const char* text);
static unsigned int shimEventType(unsigned int slot);
static unsigned int shimEventWindow(unsigned int slot);
static void shimShiftEvent(unsigned int from, unsigned int to);

static bool btrcWinSystemPrefersDark(void);
static void btrcWinInvalidateBackground(void);
static void btrcWinApplyCursorNow(BtrcShimWindow* window);

static void btrcWinLockBegin(BtrcShimWindow* window);
static void btrcWinLockEnd(bool report, int reason);
static void btrcWinGrabBegin(BtrcShimWindow* window);
static void btrcWinGrabEnd(bool report, int reason);
static void btrcWinResized(BtrcShimWindow* window);
static bool btrcWinPumpOne(void);
static int btrcWinPop(BtrcShimEvent* out);
void btrcWinPushPointer(BtrcShimWindow* window, HWND source, unsigned int type, LPARAM position, unsigned int button, int clicks);
void btrcWinPushWheel(BtrcShimWindow* window, LPARAM position, double deltaX, double deltaY);
static void btrcWinModesPlaced(BtrcShimWindow* window);
static void btrcWinLockMotion(BtrcShimWindow* window, HRAWINPUT input);
static HCURSOR btrcWinResolveCursor(const BtrcShimWindow* window);

#include "../Shim/ShimEventQueuePolicy.generated.h"
#include "Win32ShimPolicy.generated.h"

_Static_assert(WIN_TIMEOUT == WAIT_TIMEOUT, "display timeout");
_Static_assert(WIN_CP_UTF8 == CP_UTF8, "UTF-8 code page");
_Static_assert(WIN_VK_LWIN == VK_LWIN && WIN_VK_RWIN == VK_RWIN && WIN_VK_PAUSE == VK_PAUSE &&
	WIN_VK_OEM_2 == VK_OEM_2 && WIN_VK_OEM_6 == VK_OEM_6 && WIN_VK_F10 == VK_F10, "virtual keys");
_Static_assert(WIN_IDOK == IDOK && WIN_IDCANCEL == IDCANCEL && WIN_WM_INITDIALOG == WM_INITDIALOG, "dialog commands");
_Static_assert(WIN_WM_MOUSELEAVE == WM_MOUSELEAVE && WIN_WM_MOUSEHWHEEL == WM_MOUSEHWHEEL && WIN_WHEEL_DELTA == WHEEL_DELTA, "pointer messages");
_Static_assert(WIN_WM_DPICHANGED == WM_DPICHANGED && WIN_WM_WINDOWPOSCHANGED == WM_WINDOWPOSCHANGED && WIN_SIZE_MINIMIZED == SIZE_MINIMIZED, "placement messages");
_Static_assert(WIN_WM_SYSCOMMAND == WM_SYSCOMMAND && WIN_SC_KEYMENU == SC_KEYMENU && WIN_HTCLIENT == HTCLIENT, "window commands");

/* What this file keeps for a window beside what Win32ShimPrivate.h shares
 * with the other files. btrcShimWindowCreate makes every window and
 * allocates one of these for it, so a BtrcShimWindow is always the first
 * member of one. */
typedef struct BtrcWinWindowState {
	BtrcShimWindow window;
	/* Full screen: whether it is on, whether the window is being placed for
	 * it right now, and the frame and placement to go back to. */
	WinFullScreen screen;
	LONG_PTR windowedStyle;
	LONG_PTR windowedExStyle;
	WINDOWPLACEMENT windowedPlacement;
	/* The pixel cursor as it was given and the DPI it was last drawn for,
	 * kept to draw it again when the window's DPI changes. */
	WinPixelCursor cursor;
} BtrcWinWindowState;

static BtrcWinWindowState* btrcWinState(BtrcShimWindow* window) { return (BtrcWinWindowState*)window; }

/* The pointer lock. Only the foreground window can hold it, so there is one. */
static WinPointerLock btrcWinLock;

/* The keyboard grab. Only the foreground window can hold it, so there is one. */
static WinKeyboard btrcWinGrab;

static HCURSOR btrcWinResolveCursor(const BtrcShimWindow* window) {
	return winResolveCursor(window, &btrcWinLock);
}

static void* winLoadCursor(int kind) {
	LPCWSTR id = IDC_ARROW;
	switch (kind) {
	case BTRC_SHIM_CURSOR_TEXT: id = IDC_IBEAM; break;
	case BTRC_SHIM_CURSOR_POINTER: id = IDC_HAND; break;
	case BTRC_SHIM_CURSOR_CROSSHAIR: id = IDC_CROSS; break;
	case BTRC_SHIM_CURSOR_RESIZE_EW: id = IDC_SIZEWE; break;
	case BTRC_SHIM_CURSOR_RESIZE_NS: id = IDC_SIZENS; break;
	case BTRC_SHIM_CURSOR_RESIZE_NWSE: id = IDC_SIZENWSE; break;
	case BTRC_SHIM_CURSOR_RESIZE_NESW: id = IDC_SIZENESW; break;
	case BTRC_SHIM_CURSOR_MOVE: id = IDC_SIZEALL; break;
	case BTRC_SHIM_CURSOR_NOT_ALLOWED: id = IDC_NO; break;
	default: id = IDC_ARROW; break;
	}
	return LoadCursorW(NULL, id);
}

static void btrcWinApplyCursorNow(BtrcShimWindow* window) {
	if (window && window->handle && winPointerInside(window->handle)) { SetCursor(btrcWinResolveCursor(window)); }
}

typedef struct BtrcDxgiOutputDesc1 {
	WCHAR DeviceName[32];
	RECT DesktopCoordinates;
	BOOL AttachedToDesktop;
	int Rotation;
	HMONITOR Monitor;
	UINT BitsPerColor;
	int ColorSpace;
	FLOAT RedPrimary[2];
	FLOAT GreenPrimary[2];
	FLOAT BluePrimary[2];
	FLOAT WhitePoint[2];
	FLOAT MinLuminance;
	FLOAT MaxLuminance;
	FLOAT MaxFullFrameLuminance;
} BtrcDxgiOutputDesc1;

typedef HRESULT (WINAPI *BtrcCreateDXGIFactory1Fn)(REFIID riid, void** ppFactory);
typedef HRESULT (WINAPI *BtrcEnumAdapters1Fn)(void* self, UINT idx, void** ppAdapter);
typedef HRESULT (WINAPI *BtrcEnumOutputsFn)(void* self, UINT idx, void** ppOutput);
typedef HRESULT (WINAPI *BtrcQIUnknownFn)(void* self, REFIID riid, void** ppv);
typedef HRESULT (WINAPI *BtrcGetDesc1Fn)(void* self, BtrcDxgiOutputDesc1* pDesc);

static void winReleaseCom(void* object) { IUnknown* unknown = object; unknown->lpVtbl->Release(unknown); }

static void* winDxLibrary(void) { return LoadLibraryW(L"dxgi.dll"); }

static void* winDxFactory(void* module) {
	static const GUID kIIDFactory1 = {0x770aae78u, 0xf26fu, 0x4dbau, {0xa8u, 0x29u, 0x25u, 0x3cu, 0x83u, 0xd1u, 0xb3u, 0x87u}};
	BtrcCreateDXGIFactory1Fn create = (BtrcCreateDXGIFactory1Fn)(void*)GetProcAddress(module, "CreateDXGIFactory1");
	void* factory = NULL;
	return create && SUCCEEDED(create(&kIIDFactory1, &factory)) ? factory : NULL;
}

static void* winDxAdapter(void* factory, unsigned int index) {
	BtrcEnumAdapters1Fn get = (BtrcEnumAdapters1Fn)(*(void***)factory)[12];
	void* adapter = NULL;
	return SUCCEEDED(get(factory, index, &adapter)) ? adapter : NULL;
}

static void* winDxOutput(void* adapter, unsigned int index) {
	BtrcEnumOutputsFn get = (BtrcEnumOutputsFn)(*(void***)adapter)[7];
	void* output = NULL;
	return SUCCEEDED(get(adapter, index, &output)) ? output : NULL;
}

static WinDisplay winDxDescription(void* output) {
	static const GUID kIIDOutput6  = {0x068346e8u, 0xaaecu, 0x4b84u, {0xadu, 0xd7u, 0x13u, 0x7fu, 0x51u, 0x3fu, 0x77u, 0xa1u}};
	WinDisplay display = {0};
	BtrcQIUnknownFn query = (BtrcQIUnknownFn)(*(void***)output)[0];
	void* out6 = NULL;
	if (SUCCEEDED(query(output, &kIIDOutput6, &out6)) && out6) {
		BtrcGetDesc1Fn get = (BtrcGetDesc1Fn)(*(void***)out6)[22];
		BtrcDxgiOutputDesc1 desc = {0};
		if (SUCCEEDED(get(out6, &desc))) {
			display = (WinDisplay){desc.Monitor, desc.ColorSpace, desc.MaxLuminance};
		}
		winReleaseCom(out6);
	}
	return display;
}

#include <windowsx.h>

struct BtrcShimFileDialog {
	volatile LONG refCount;
	volatile LONG state;
	volatile LONG cancelled;
	WinFileSelection file;
};

static struct {
	BtrcShimEvent events[SHIM_QUEUE_CAPACITY];
	ShimEventQueue queue;
	CRITICAL_SECTION lock;
	HANDLE wake;
	bool (*accept)(const BtrcShimEvent* event);
} btrcWinQueue;

static DWORD btrcWinThread;
static HINSTANCE btrcWinInstance;
static BtrcShimWindow* btrcWinWindows;
BtrcShimWindow *btrcWinFirstWindow(void) { return btrcWinWindows; }
static unsigned int btrcWinNextId = 1u;
static unsigned long btrcWinSerial;
static char btrcWinFailure[160];
static WinAppearance btrcWinAppearance;
static HBRUSH btrcWinBackground;
static UINT btrcWinSizeMove;
static BtrcShimLiveResizeFn btrcWinLiveResize;

static bool btrcWinSystemPrefersDark(void) {
	DWORD value = 1u;
	DWORD size = sizeof value;
	if (RegGetValueW(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", L"AppsUseLightTheme", RRF_RT_REG_DWORD, NULL, &value, &size) == ERROR_SUCCESS) {
		return value == 0u;
	}
	return false;
}

static void winRedraw(void* handle) {
	RedrawWindow(handle, NULL, NULL, RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
}

void btrcShimSetLiveResizeCallback(BtrcShimLiveResizeFn callback) { btrcWinLiveResize = callback; }

void btrcWinFail(const char* message) { lstrcpynA(btrcWinFailure, message, (int)sizeof btrcWinFailure); }

const char* btrcShimError(void) { return btrcWinFailure; }

/* UTF-8 in the contract, UTF-16 in Win32. Both return malloc'd copies. */
wchar_t* btrcWinWide(const char* text) { return winWide(text); }
char* btrcWinNarrow(const wchar_t* text) { return winNarrow(text); }

/* Keep the event ABI and indirect application filter in this translation unit. */
static bool shimEventAllowed(const void* source, unsigned int index) {
	return !btrcWinQueue.accept || btrcWinQueue.accept((const BtrcShimEvent*)source + index);
}

static void shimWriteEvent(unsigned int slot, const void* source, unsigned int index, bool stamp) {
	BtrcShimEvent* event = &btrcWinQueue.events[slot];
	*event = ((const BtrcShimEvent*)source)[index];
	if (stamp && !event->timestampNs) { event->timestampNs = btrcShimTicksNS(); }
	event->text = NULL;
}

static void shimReadEvent(unsigned int slot, void* output, const char* text) {
	BtrcShimEvent* event = output;
	*event = btrcWinQueue.events[slot];
	event->text = text;
}

static unsigned int shimEventType(unsigned int slot) { return btrcWinQueue.events[slot].type; }
static unsigned int shimEventWindow(unsigned int slot) { return btrcWinQueue.events[slot].window; }
static void shimShiftEvent(unsigned int from, unsigned int to) { btrcWinQueue.events[to] = btrcWinQueue.events[from]; }

bool btrcWinPush(const BtrcShimEvent* event, const char* text) {
	EnterCriticalSection(&btrcWinQueue.lock);
	bool queued = shimEnqueue(&btrcWinQueue.queue, event, 1u, text, false);
	LeaveCriticalSection(&btrcWinQueue.lock);
	return queued;
}

void btrcWinPushTouchFrame(const BtrcShimEvent* events, unsigned int count) {
	EnterCriticalSection(&btrcWinQueue.lock);
	shimEnqueue(&btrcWinQueue.queue, events, count, NULL, true);
	LeaveCriticalSection(&btrcWinQueue.lock);
}

int btrcWinQueued(unsigned int firstType, unsigned int lastType) {
	EnterCriticalSection(&btrcWinQueue.lock);
	int found = shimQueued(&btrcWinQueue.queue, firstType, lastType);
	LeaveCriticalSection(&btrcWinQueue.lock);
	return found;
}

void btrcWinQueueFlush(void) {
	EnterCriticalSection(&btrcWinQueue.lock);
	shimDiscard(&btrcWinQueue.queue, true, 0u, BTRC_SHIM_EVENT_USER);
	LeaveCriticalSection(&btrcWinQueue.lock);
}

void btrcWinQueueFilter(bool (*accept)(const BtrcShimEvent* event)) {
	EnterCriticalSection(&btrcWinQueue.lock);
	btrcWinQueue.accept = accept;
	LeaveCriticalSection(&btrcWinQueue.lock);
}

void btrcWinPushWindow(BtrcShimWindow* window, unsigned int type) {
	winWindowEvent(window, type);
}

BtrcShimWindow* btrcWinWindowOf(HWND handle) {
	return winWindowByHandle(btrcWinWindows, handle);
}

double btrcWinScale(HWND handle) {
	return winDensity(GetDpiForWindow(handle));
}

unsigned int btrcShimModState(void) { return winModifierState(&btrcWinGrab); }

static bool winRightShift(unsigned int scan) { return MapVirtualKeyW(scan, MAPVK_VSC_TO_VK_EX) == VK_RSHIFT; }

void btrcWinPushKey(BtrcShimWindow* window, bool down, WPARAM virtualKey, LPARAM flags) {
	winPushKey(window, down, (unsigned int)virtualKey, (unsigned int)flags);
}

/* A character a key typed: the text that follows that key. Control
 * characters are keys, not text. */
void btrcWinPushCharacter(BtrcShimWindow* window, WPARAM unit) {
	winTextEvent(window, (unsigned int)unit);
}

/* A pointer position in a window's content, in logical points. `source` is
 * the window the message was for: the top-level window or a control. */
void btrcWinPushPointer(BtrcShimWindow* window, HWND source, unsigned int type, LPARAM position, unsigned int button, int clicks) {
	POINT point = {GET_X_LPARAM(position), GET_Y_LPARAM(position)};
	if (source != window->handle) { MapWindowPoints(source, window->handle, &point, 1); }
	double scale = btrcWinScale(window->handle);
	LPARAM extra = GetMessageExtraInfo();
	bool direct = ((unsigned long)extra & 0xFFFFFF00UL) == 0xFF515700UL;
	winPointerEvent(window, type, point.x, point.y, scale, button, clicks, direct);
}

/* A wheel message says where the pointer is, in screen pixels. */
void btrcWinPushWheel(BtrcShimWindow* window, LPARAM position, double deltaX, double deltaY) {
	POINT point = {GET_X_LPARAM(position), GET_Y_LPARAM(position)};
	double scale = btrcWinScale(window->handle);
	ScreenToClient(window->handle, &point);
	winWheelEvent(window, point.x, point.y, scale, deltaX, deltaY);
}

static bool winTrackLeave(void* source) {
	TRACKMOUSEEVENT track = {sizeof track, TME_LEAVE, source, 0};
	return TrackMouseEvent(&track) != 0;
}

static bool winPointerInside(void* handle) {
	POINT cursor;
	HWND under = GetCursorPos(&cursor) ? WindowFromPoint(cursor) : NULL;
	return under && (under == handle || IsChild(handle, under));
}

bool btrcWinObserve(BtrcShimWindow* window, HWND source, UINT message, WPARAM wide, LPARAM value) {
	return winObserve(window, source, message, wide, value, &btrcWinLock.window);
}

static void btrcWinResized(BtrcShimWindow* window) {
	RECT client;
	if (!GetClientRect(window->handle, &client)) { return; }
	double scale = btrcWinScale(window->handle);
	if (window->content != NULL) { MoveWindow(window->content, 0, 0, client.right - client.left, client.bottom - client.top, FALSE); }
	btrcWinViewsResized(window);
	winClientSize(window, client.right - client.left, client.bottom - client.top, scale);
}

static void winLiveResize(BtrcShimWindow* window) {
	if (btrcWinLiveResize == NULL) { return; }
	btrcWinLiveResize(window->id, window->width, window->height);
	RedrawWindow(window->handle, NULL, NULL, RDW_UPDATENOW | RDW_ALLCHILDREN);
}

_Static_assert(WIN_HIDE == SW_HIDE && WIN_MINIMIZED == SW_SHOWMINIMIZED && WIN_MAXIMIZED == SW_SHOWMAXIMIZED &&
	WIN_NOACTIVATE == SW_SHOWNOACTIVATE && WIN_MINNOACTIVE == SW_SHOWMINNOACTIVE, "window placement");

/* Only the frame bits change. Preserve unrelated styles set while full screen. */
static const LONG_PTR btrcWinFrameStyle = WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MAXIMIZEBOX;
/* The extended styles that draw an edge, taken off with the frame. */
static const LONG_PTR btrcWinFrameExStyle = WS_EX_DLGMODALFRAME | WS_EX_WINDOWEDGE | WS_EX_CLIENTEDGE | WS_EX_STATICEDGE;

static bool winMonitorBounds(void* handle, WinScreenRect* area) {
	MONITORINFO info = {.cbSize = sizeof info};
	HMONITOR monitor = winMonitor(handle);
	if (monitor == NULL || !GetMonitorInfoW(monitor, &info)) { return false; }
	RECT rect = info.rcMonitor;
	*area = (WinScreenRect){rect.left, rect.top, rect.right, rect.bottom};
	return true;
}

static bool winNeedsFit(void* handle, WinScreenRect area) {
	RECT frame, bounds = {area.left, area.top, area.right, area.bottom};
	return GetWindowRect(handle, &frame) && !EqualRect(&bounds, &frame);
}

static bool winSaveFrame(BtrcShimWindow* window, bool* maximized) {
	BtrcWinWindowState* state = btrcWinState(window);
	WINDOWPLACEMENT placement = {.length = sizeof placement};
	if (!GetWindowPlacement(window->handle, &placement)) { return false; }
	state->windowedStyle = GetWindowLongPtrW(window->handle, GWL_STYLE);
	state->windowedExStyle = GetWindowLongPtrW(window->handle, GWL_EXSTYLE);
	state->windowedPlacement = placement;
	*maximized = placement.showCmd == SW_SHOWMAXIMIZED;
	return true;
}

static void winCoverMonitor(BtrcShimWindow* window, WinScreenRect area, bool entering) {
	UINT flags = SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_NOACTIVATE;
	if (entering) {
		BtrcWinWindowState* state = btrcWinState(window);
		SetWindowLongPtrW(window->handle, GWL_STYLE, state->windowedStyle & ~(btrcWinFrameStyle | (LONG_PTR)WS_MAXIMIZE));
		SetWindowLongPtrW(window->handle, GWL_EXSTYLE, state->windowedExStyle & ~btrcWinFrameExStyle);
		flags |= SWP_FRAMECHANGED;
	}
	SetWindowPos(window->handle, NULL, area.left, area.top, area.right - area.left, area.bottom - area.top, flags);
}

static void winRestoreFrame(BtrcShimWindow* window, int show, bool restoreMaximized) {
	BtrcWinWindowState* state = btrcWinState(window);
	WINDOWPLACEMENT placement = state->windowedPlacement;
	placement.showCmd = show;
	placement.flags = restoreMaximized ? WPF_RESTORETOMAXIMIZED : 0u;
	LONG_PTR style = GetWindowLongPtrW(window->handle, GWL_STYLE);
	SetWindowLongPtrW(window->handle, GWL_STYLE, (style & ~btrcWinFrameStyle) | (state->windowedStyle & btrcWinFrameStyle));
	LONG_PTR exStyle = GetWindowLongPtrW(window->handle, GWL_EXSTYLE);
	SetWindowLongPtrW(window->handle, GWL_EXSTYLE, (exStyle & ~btrcWinFrameExStyle) | (state->windowedExStyle & btrcWinFrameExStyle));
	SetWindowPlacement(window->handle, &placement);
	SetWindowPos(window->handle, NULL, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
}

/* Usage page 1, usage 2 registers the mouse. Keep ordinary messages for
 * buttons and the wheel while reading raw motion. */
static bool winRawInput(void* target) {
	RAWINPUTDEVICE mouse = {0x01, 0x02, target != NULL ? 0u : RIDEV_REMOVE, target};
	return RegisterRawInputDevices(&mouse, 1u, sizeof mouse) != FALSE;
}

static WinPoint winCursorPoint(void) {
	POINT point = {0};
	BOOL valid = GetCursorPos(&point);
	return (WinPoint){point.x, point.y, valid != FALSE};
}

static WinScreenRect winClientScreen(void* handle) {
	RECT content;
	POINT origin = {0};
	if (!GetClientRect(handle, &content) || !ClientToScreen(handle, &origin)) { return (WinScreenRect){0}; }
	OffsetRect(&content, origin.x, origin.y);
	return (WinScreenRect){content.left, content.top, content.right, content.bottom};
}

static WinScreenRect winClipArea(void) {
	RECT clip;
	if (!GetClipCursor(&clip)) { return (WinScreenRect){0}; }
	return (WinScreenRect){clip.left, clip.top, clip.right, clip.bottom};
}

static bool winClipPoint(int x, int y) {
	RECT pixel = {x, y, x + 1, y + 1};
	return ClipCursor(&pixel) != FALSE;
}

static void btrcWinLockEnd(bool report, int reason) { winEndLock(&btrcWinLock, report, reason); }
static void btrcWinLockAtExit(void) { btrcWinLockEnd(false, BTRC_SHIM_WINDOW_MODE_REQUESTED); }
static bool winLockOnExit(void) { return atexit(btrcWinLockAtExit) == 0; }
static void btrcWinLockBegin(BtrcShimWindow* window) { winBeginLock(&btrcWinLock, window); }

static void btrcWinLockMotion(BtrcShimWindow* window, HRAWINPUT input) {
	RAWINPUT raw;
	UINT size = sizeof raw;
	if (GetRawInputData(input, RID_INPUT, &raw, &size, sizeof(RAWINPUTHEADER)) == (UINT)-1 || raw.header.dwType != RIM_TYPEMOUSE) { return; }
	const RAWMOUSE* mouse = &raw.data.mouse;
	bool absolute = (mouse->usFlags & MOUSE_MOVE_ABSOLUTE) != 0;
	bool everywhere = (mouse->usFlags & MOUSE_VIRTUAL_DESKTOP) != 0;
	winRawMotion(&btrcWinLock, window, mouse->lLastX, mouse->lLastY, absolute,
		absolute ? GetSystemMetrics(everywhere ? SM_CXVIRTUALSCREEN : SM_CXSCREEN) : 0,
		absolute ? GetSystemMetrics(everywhere ? SM_CYVIRTUALSCREEN : SM_CYSCREEN) : 0);
}

/* Only the foreground window can take a key. A negative hook code must
 * always go straight to the next hook, without inspecting the key. */
static LRESULT CALLBACK btrcWinGrabProcedure(int code, WPARAM message, LPARAM value) {
	if (code == HC_ACTION) {
		const KBDLLHOOKSTRUCT* key = (const KBDLLHOOKSTRUCT*)value;
		if (winGrabMessage(&btrcWinGrab, (UINT)message, key->vkCode, key->scanCode,
		                   (key->flags & LLKHF_EXTENDED) != 0, (key->flags & LLKHF_ALTDOWN) != 0)) { return 1; }
	}
	return CallNextHookEx(NULL, code, message, value);
}

static void* winInstallHook(void) { return SetWindowsHookExW(WH_KEYBOARD_LL, btrcWinGrabProcedure, btrcWinInstance, 0u); }

static void btrcWinGrabEnd(bool report, int reason) { winEndGrab(&btrcWinGrab, report, reason); }

static void btrcWinGrabBegin(BtrcShimWindow* window) { winBeginGrab(&btrcWinGrab, window); }

/* The window moved, changed size or monitor, or the displays changed: full
 * screen and the confined pointer follow it. */
static void btrcWinModesPlaced(BtrcShimWindow* window) {
	winFitFullScreen(window, &btrcWinState(window)->screen);
	if (btrcWinLock.window == window) { winConfine(&btrcWinLock, btrcWinLock.held); }
}

bool btrcShimWindowSupportsMode(BtrcShimWindow* window, int mode) {
	(void)window;
	return winSupportsMode(mode);
}

bool btrcShimWindowModeActive(BtrcShimWindow* window, int mode) {
	return window != NULL && winModeActive(mode, btrcWinState(window)->screen.active,
	                                      btrcWinLock.window == window, btrcWinGrab.window == window);
}

void btrcShimWindowRequestMode(BtrcShimWindow* window, int mode, bool on) {
	if (window != NULL) { winRequestMode(window, &btrcWinState(window)->screen, mode, on, btrcShimWindowModeActive(window, mode)); }
}

static void winApplyFrame(void* handle, intptr_t frame) {
	const RECT* r = (const RECT*)frame;
	SetWindowPos(handle, NULL, r->left, r->top, r->right - r->left, r->bottom - r->top, SWP_NOZORDER | SWP_NOACTIVATE);
}

static void* winMonitor(void* handle) { return MonitorFromWindow(handle, MONITOR_DEFAULTTONEAREST); }

static void winInvalidateRate(BtrcShimWindow* window) { InterlockedExchange(&window->refreshMillihertz, 0); }

static void winTrackSize(BtrcShimWindow* window, intptr_t value) {
	MINMAXINFO* limits = (MINMAXINFO*)value;
	HWND handle = window->handle;
	double scale = btrcWinScale(handle);
	RECT frame = {0, 0, (LONG)((double)window->minimumWidth * scale), (LONG)((double)window->minimumHeight * scale)};
	AdjustWindowRectExForDpi(&frame, (DWORD)GetWindowLongPtrW(handle, GWL_STYLE), GetMenu(handle) != NULL, (DWORD)GetWindowLongPtrW(handle, GWL_EXSTYLE), GetDpiForWindow(handle));
	limits->ptMinTrackSize.x = frame.right - frame.left;
	limits->ptMinTrackSize.y = frame.bottom - frame.top;
}

static void winValidatePaint(void* handle) {
	PAINTSTRUCT paint;
	BeginPaint(handle, &paint);
	EndPaint(handle, &paint);
}

static LRESULT CALLBACK btrcWinWindowProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	BtrcShimWindow* window = btrcWinWindowOf(handle);
	if (window == NULL) { return DefWindowProcW(handle, message, wide, value); }
	return winWindowMessage(window, handle, message, wide, value, &btrcWinLock.window, &btrcWinGrab.window, &btrcWinState(window)->cursor);
}

/* The content window: where the window's driver surface is. It takes no
 * input; what falls on it falls on the window. */
static LRESULT CALLBACK btrcWinContentProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	switch (message) {
	case WM_NCHITTEST: return HTTRANSPARENT;
	case WM_ERASEBKGND: {
		RECT client;
		GetClientRect(handle, &client);
		BtrcShimWindow* owner = btrcWinWindowOf(GetParent(handle));
		if (owner != NULL && owner->hasCustomAppearance) {
			HBRUSH brush = CreateSolidBrush(owner->darkAppearance ? RGB(30, 30, 33) : RGB(238, 238, 240));
			if (brush != NULL) { FillRect((HDC)wide, &client, brush); DeleteObject(brush); return 1; }
		}
		FillRect((HDC)wide, &client, btrcWinBackgroundBrush());
		return 1;
	}
	case WM_PAINT: winValidatePaint(handle); return 0;
	default: return DefWindowProcW(handle, message, wide, value);
	}
}

HBRUSH btrcWinBackgroundBrush(void) {
	if (btrcWinBackground == NULL) { btrcWinBackground = CreateSolidBrush(btrcWinAppearance.dark ? RGB(30, 30, 33) : RGB(238, 238, 240)); }
	return btrcWinBackground;
}

bool btrcWinIsDark(void) { return btrcWinAppearance.dark; }

HINSTANCE btrcWinModule(void) { return btrcWinInstance; }

void* btrcWinContentWindow(BtrcShimWindow* window) { return window->content; }

void* btrcWinContentModule(void) { return btrcWinInstance; }

unsigned long btrcWinCount(void) { return ++btrcWinSerial; }

static bool winPrepareDpi(void) {
	btrcWinInstance = GetModuleHandleW(NULL);
	/* Per-monitor DPI awareness is process-wide and set once. A process that
	 * already chose another keeps it, and its coordinates would be scaled
	 * wrongly here. */
	return SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) ||
	       AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(), DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
}

static bool winActivateControls(void) {
	/* Themed controls, cue banners and ideal sizes are Common Controls 6,
	 * which a program reaches through a manifest of its own
	 * (Application.manifest, which the builder embeds) or an activation
	 * context. For a program linked without that manifest, this activates
	 * the manifest shell32.dll carries as resource 124, and keeps it active
	 * on this thread for the life of the process, so each control class
	 * resolves to version 6's, which the system loads on first use; with
	 * the manifest it names the same version. InitCommonControlsEx is not
	 * called: without the manifest, the comctl32 this program imports is
	 * the unversioned one, which knows nothing of version 6. */
	wchar_t system[MAX_PATH];
	ACTCTXW request;
	ULONG_PTR cookie = 0u;
	memset(&request, 0, sizeof request);
	request.cbSize = sizeof request;
	request.dwFlags = ACTCTX_FLAG_RESOURCE_NAME_VALID | ACTCTX_FLAG_ASSEMBLY_DIRECTORY_VALID;
	request.lpSource = L"shell32.dll";
	request.lpAssemblyDirectory = system;
	request.lpResourceName = MAKEINTRESOURCEW(124);
	HANDLE activation = GetSystemDirectoryW(system, MAX_PATH) > 0u ? CreateActCtxW(&request) : INVALID_HANDLE_VALUE;
	return activation != INVALID_HANDLE_VALUE && ActivateActCtx(activation, &cookie);
}

static bool winRegisterWindows(void) {
	InitializeCriticalSection(&btrcWinQueue.lock);
	btrcWinQueue.wake = CreateEventW(NULL, FALSE, FALSE, NULL);
	WNDCLASSEXW top;
	memset(&top, 0, sizeof top);
	top.cbSize = sizeof top;
	top.style = CS_DBLCLKS;
	top.lpfnWndProc = btrcWinWindowProcedure;
	top.hInstance = btrcWinInstance;
	top.hCursor = LoadCursorW(NULL, IDC_ARROW);
	top.lpszClassName = L"BtrcShimWindow";
	WNDCLASSEXW content = top;
	content.style = 0;
	content.lpfnWndProc = btrcWinContentProcedure;
	content.lpszClassName = L"BtrcShimContent";
	return btrcWinQueue.wake != NULL && RegisterClassExW(&top) && RegisterClassExW(&content);
}

static void winRegisterResize(void) { btrcWinSizeMove = RegisterWindowMessageW(L"BtrcShimSizeMove"); }

bool btrcShimInit(void) { return winInitialize(&btrcWinThread); }

bool btrcShimIsMainThread(void) { return btrcWinThread == 0u || btrcWinThread == GetCurrentThreadId(); }

unsigned long long btrcShimTicksNS(void) {
	static LARGE_INTEGER frequency;
	LARGE_INTEGER now;
	if (frequency.QuadPart == 0) { QueryPerformanceFrequency(&frequency); }
	QueryPerformanceCounter(&now);
	return winTicksNs(now.QuadPart, frequency.QuadPart);
}

static void btrcWinInvalidateBackground(void) {
	if (btrcWinBackground != NULL) { DeleteObject(btrcWinBackground); btrcWinBackground = NULL; }
}

void btrcShimSetDarkAppearance(bool dark) {
	winRestyleApplication(&btrcWinAppearance, btrcWinWindows, dark);
}

void btrcShimWindowSetDarkAppearance(BtrcShimWindow* window, bool dark) {
	winRestyleWindow(&btrcWinAppearance, window, dark, false);
}

void btrcShimWindowInheritAppearance(BtrcShimWindow* window) {
	winRestyleWindow(&btrcWinAppearance, window, false, true);
}

static void btrcWinFrame(HWND handle, DWORD style, int width, int height, int* frameWidth, int* frameHeight) {
	UINT dpi = handle != NULL ? GetDpiForWindow(handle) : GetDpiForSystem();
	double scale = winDensity(dpi);
	RECT frame = {0, 0, (LONG)((double)width * scale + 0.5), (LONG)((double)height * scale + 0.5)};
	AdjustWindowRectExForDpi(&frame, style, handle && GetMenu(handle), 0u, dpi == 0u ? 96u : dpi);
	*frameWidth = frame.right - frame.left;
	*frameHeight = frame.bottom - frame.top;
}

static void* winCreateTop(const wchar_t* name, int width, int height) {
	int frameWidth = 0;
	int frameHeight = 0;
	btrcWinFrame(NULL, WS_OVERLAPPEDWINDOW, width, height, &frameWidth, &frameHeight);
	return CreateWindowExW(0u, L"BtrcShimWindow", name, WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, CW_USEDEFAULT, CW_USEDEFAULT, frameWidth, frameHeight, NULL, NULL, btrcWinInstance, NULL);
}

static void winCreateContent(BtrcShimWindow* window) {
	RECT client;
	GetClientRect(window->handle, &client);
	window->content = CreateWindowExW(0u, L"BtrcShimContent", L"", WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS, 0, 0, client.right, client.bottom, window->handle, NULL, btrcWinInstance, NULL);
	window->placement.parent = window->handle;
	window->placement.bottom = window->content;
	window->placement.window = window;
}

static void winSizeFrame(void* handle, int width, int height, bool initial) {
	DWORD style = initial ? WS_OVERLAPPEDWINDOW : (DWORD)GetWindowLongPtrW(handle, GWL_STYLE);
	int frameWidth = 0;
	int frameHeight = 0;
	btrcWinFrame(handle, style, width, height, &frameWidth, &frameHeight);
	SetWindowPos(handle, NULL, 0, 0, frameWidth, frameHeight, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
}

BtrcShimWindow* btrcShimWindowCreate(const char* title, int width, int height) {
	return winCreate(&btrcWinWindows, &btrcWinNextId, &btrcWinAppearance, sizeof(BtrcWinWindowState), title, width, height);
}

/* A window's own creation queues sizes for a window nothing has yet. */
void btrcWinQueueDiscardWindow(unsigned int id) {
	EnterCriticalSection(&btrcWinQueue.lock);
	shimDiscard(&btrcWinQueue.queue, false, id, BTRC_SHIM_EVENT_USER);
	LeaveCriticalSection(&btrcWinQueue.lock);
}

static void winReleaseSurfaces(BtrcShimWindow* window) {
	if (window->releaseChildSurfaces != NULL) { window->releaseChildSurfaces(window); }
	window->childSurfaces = NULL;
	window->releaseChildSurfaces = NULL;
	if (window->releaseComposition != NULL) { window->releaseComposition(window->composition); }
	window->composition = NULL;
	window->releaseComposition = NULL;
}

void btrcShimWindowDestroy(BtrcShimWindow* window) {
	if (window == NULL) { return; }
	winDestroy(&btrcWinWindows, window, &btrcWinLock.window, &btrcWinGrab.window, &btrcWinState(window)->cursor);
	free(window->placement.holes);
	free(window);
}

unsigned int btrcShimWindowId(BtrcShimWindow* window) { return window->id; }

bool btrcShimWindowShow(BtrcShimWindow* window) {
	ShowWindow(window->handle, window->minimized ? SW_RESTORE : SW_SHOW);
	SetForegroundWindow(window->handle);
	UpdateWindow(window->handle);
	return true;
}

static void winSheetOwner(void* handle, void* parent) {
	SetWindowLongPtrW(handle, GWLP_HWNDPARENT, (LONG_PTR)parent);
}

static void winCenterSheet(void* handle, void* parent) {
	RECT pr, wr;
	if (GetWindowRect(parent, &pr) && GetWindowRect(handle, &wr)) {
		int x = winSheetOrigin(pr.left, pr.right, wr.right - wr.left);
		int y = winSheetOrigin(pr.top, pr.bottom, wr.bottom - wr.top);
		SetWindowPos(handle, NULL, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
	}
}

bool btrcShimWindowPresentSheet(BtrcShimWindow* window, BtrcShimWindow* parent) {
	return winPresentSheet(window, parent);
}

bool btrcShimWindowHide(BtrcShimWindow* window) {
	winUnparent(window, false);
	ShowWindow(window->handle, SW_HIDE);
	return true;
}

bool btrcShimWindowIsHidden(BtrcShimWindow* window) { return !IsWindowVisible(window->handle); }

bool btrcShimWindowIsMinimized(BtrcShimWindow* window) { return IsIconic(window->handle) != 0; }

void btrcShimWindowSetTitle(BtrcShimWindow* window, const char* title) {
	winSetTitle(window, title);
}

void btrcShimWindowSetSize(BtrcShimWindow* window, int width, int height) {
	winResize(window, width, height);
}

void btrcShimWindowSetMinimumSize(BtrcShimWindow* window, int width, int height) {
	winMinimumSize(window, width, height);
}

int btrcShimWindowWidth(BtrcShimWindow* window) { return window->width; }

int btrcShimWindowHeight(BtrcShimWindow* window) { return window->height; }

int btrcShimWindowPixelWidth(BtrcShimWindow* window) {
	RECT client;
	return GetClientRect(window->handle, &client) ? client.right - client.left : 0;
}

int btrcShimWindowPixelHeight(BtrcShimWindow* window) {
	RECT client;
	return GetClientRect(window->handle, &client) ? client.bottom - client.top : 0;
}

double btrcShimWindowPixelDensity(BtrcShimWindow* window) { return btrcWinScale(window->handle); }

/* The monitor's refresh rate, read from the display settings. */
static unsigned int winReadHertz(void* monitor) {
	MONITORINFOEXW info = {0};
	info.cbSize = sizeof info;
	DEVMODEW mode = {0};
	mode.dmSize = sizeof mode;
	if (!GetMonitorInfoW(monitor, (MONITORINFO*)&info) || !EnumDisplaySettingsW(info.szDevice, ENUM_CURRENT_SETTINGS, &mode)) { return 0; }
	return mode.dmDisplayFrequency;
}

static void winStoreRate(BtrcShimWindow* window, int rate) { InterlockedExchange(&window->refreshMillihertz, rate); }

int btrcShimWindowRefreshRateMillihertz(BtrcShimWindow* window) { return winWindowRate(window); }

long long btrcShimWindowDisplayId(BtrcShimWindow* window) {
	if (window == NULL || window->handle == NULL) { return 0; }
	HMONITOR mon = MonitorFromWindow(window->handle, MONITOR_DEFAULTTONEAREST);
	return (long long)(intptr_t)mon;
}

void btrcShimWindowSafeAreaInsets(BtrcShimWindow* window, double* top, double* bottom, double* left, double* right) {
	(void)window;
	if (top != NULL) { *top = 0.0; }
	if (bottom != NULL) { *bottom = 0.0; }
	if (left != NULL) { *left = 0.0; }
	if (right != NULL) { *right = 0.0; }
}

int btrcShimInputModality(void) {
#ifdef SM_DIGITIZER
	int digitizer = GetSystemMetrics(SM_DIGITIZER);
	bool hasTouch = (digitizer & (0x01 | 0x02)) != 0 && (digitizer & 0x80) != 0;
#else
	bool hasTouch = false;
#endif
	return winInputModality(hasTouch, GetSystemMetrics(SM_MOUSEPRESENT) != 0);
}

static DWORD WINAPI btrcWinDisplayThread(LPVOID param) {
	winRunDisplay(param);
	return 0u;
}

static void* winStartDisplayThread(BtrcShimWindow* window) {
	return CreateThread(NULL, 0u, btrcWinDisplayThread, window, 0u, NULL);
}

void btrcShimWindowSetDisplayFrameActive(BtrcShimWindow* window, bool active) { winDisplayActive(window, active); }

void btrcShimWindowSetCursor(BtrcShimWindow* window, int cursor) {
	if (window == NULL) { return; }
	window->cursor = cursor;
	winDropCursor(window, &btrcWinState(window)->cursor);
}

static void* winCursorBuffer(int width, int height, unsigned char** pixels) {
	BITMAPV5HEADER bi;
	memset(&bi, 0, sizeof(bi));
	bi.bV5Size = sizeof(bi);
	bi.bV5Width = width;
	bi.bV5Height = -height;
	bi.bV5Planes = 1;
	bi.bV5BitCount = 32;
	bi.bV5Compression = BI_BITFIELDS;
	bi.bV5RedMask = 0x00FF0000u;
	bi.bV5GreenMask = 0x0000FF00u;
	bi.bV5BlueMask = 0x000000FFu;
	bi.bV5AlphaMask = 0xFF000000u;
	void* bits = NULL;
	HDC dc = GetDC(NULL);
	HBITMAP colorBmp = CreateDIBSection(dc, (BITMAPINFO*)&bi, DIB_RGB_COLORS, &bits, NULL, 0);
	ReleaseDC(NULL, dc);
	if (colorBmp == NULL || bits == NULL) {
		if (colorBmp != NULL) { DeleteObject(colorBmp); }
		return NULL;
	}
	*pixels = bits;
	return colorBmp;
}

/* CreateIconIndirect copies both bitmaps. */
static void* winCursorIcon(void* bitmap, int width, int height, int x, int y) {
	HBITMAP maskBmp = CreateBitmap(width, height, 1, 1, NULL);
	ICONINFO ii;
	memset(&ii, 0, sizeof(ii));
	ii.fIcon = FALSE;
	ii.xHotspot = (DWORD)x;
	ii.yHotspot = (DWORD)y;
	ii.hbmMask = maskBmp;
	ii.hbmColor = bitmap;
	HICON icon = CreateIconIndirect(&ii);
	DeleteObject(bitmap);
	if (maskBmp != NULL) { DeleteObject(maskBmp); }
	return icon;
}

bool btrcShimWindowSetPixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale) {
	return window != NULL && winSetPixelCursor(window, &btrcWinState(window)->cursor, rgba, width, height, hotX, hotY, scale);
}

typedef HRESULT (WINAPI *BtrcTaskDialogIndirectFn)(const TASKDIALOGCONFIG* pTaskConfig, int* pnButton, int* pnRadioButton, BOOL* pfVerificationFlagChecked);

static int winTaskDialog(void* owner, const wchar_t* heading, const wchar_t* body, wchar_t** labels, int parsed) {
	TASKDIALOG_BUTTON* btns = calloc((size_t)parsed, sizeof *btns);
	if (btns == NULL) { parsed = 0; }
	for (int i = 0; i < parsed; i++) {
		btns[i].nButtonID = WIN_FIRST_BUTTON + i;
		btns[i].pszButtonText = labels[i] != NULL ? labels[i] : L"OK";
	}
	int chosen = -1;
	HMODULE comctl = LoadLibraryW(L"comctl32.dll");
	BtrcTaskDialogIndirectFn tdIndirect = comctl ? (BtrcTaskDialogIndirectFn)(void*)GetProcAddress(comctl, "TaskDialogIndirect") : NULL;
	if (tdIndirect != NULL && parsed > 0) {
		TASKDIALOGCONFIG cfg;
		memset(&cfg, 0, sizeof(cfg));
		cfg.cbSize = sizeof(cfg);
		cfg.hwndParent = owner;
		cfg.dwFlags = TDF_ALLOW_DIALOG_CANCELLATION;
		cfg.pszWindowTitle = heading ? heading : L"";
		cfg.pszContent = body ? body : L"";
		cfg.cButtons = (UINT)parsed;
		cfg.pButtons = btns;
		cfg.nDefaultButton = WIN_FIRST_BUTTON;
		int pressed = 0;
		if (SUCCEEDED(tdIndirect(&cfg, &pressed, NULL, NULL))) { chosen = winButtonIndex(pressed, parsed); }
	} else {
		UINT flags = (parsed >= 3 ? MB_YESNOCANCEL : (parsed == 2 ? MB_OKCANCEL : MB_OK)) | MB_ICONQUESTION;
		int res = MessageBoxW(owner, body ? body : L"", heading ? heading : L"", flags);
		chosen = winMessageChoice(parsed, res == IDOK || res == IDYES, res == IDNO, res == IDCANCEL);
	}
	if (comctl != NULL) { FreeLibrary(comctl); }
	free(btns);
	return chosen;
}

int btrcShimWindowConfirm(BtrcShimWindow* window, const char* title, const char* message, const char* packedButtons, int count) {
	return winConfirm(window, title, message, packedButtons, count);
}

static void winPromptHint(void* edit, const wchar_t* placeholder) {
	SendMessageW(edit, EM_SETCUEBANNER, (WPARAM)TRUE, (LPARAM)placeholder);
}

static void winPromptSelect(void* edit) { SendMessageW(edit, EM_SETSEL, 0, -1); }

static void winPromptButton(void* dialog, int id, const wchar_t* text) {
	SetDlgItemTextW(dialog, id, text && *text ? text : (id == IDOK ? L"OK" : L"Cancel"));
}

static INT_PTR CALLBACK btrcWinPromptProc(HWND dlg, UINT msg, WPARAM wp, LPARAM lp) {
	if (msg == WM_INITDIALOG) { SetWindowLongPtrW(dlg, DWLP_USER, (LONG_PTR)lp); }
	WinPrompt* prompt = (WinPrompt*)GetWindowLongPtrW(dlg, DWLP_USER);
	return winPromptMessage(dlg, prompt, msg, LOWORD(wp));
}

/* An indirect dialog is a sequence of DWORD-aligned items. Class atoms
 * 0x82, 0x81 and 0x80 denote static text, edit and button controls. */
typedef struct WinPromptItem {
	DLGITEMTEMPLATE item;
	WORD marker, atom, title, extra, padding;
} WinPromptItem;

typedef struct WinPromptDialog {
	DLGTEMPLATE header;
	WORD menu, dialogClass, title;
	WinPromptItem controls[4];
} WinPromptDialog;

_Static_assert(offsetof(WinPromptDialog, controls) == 24 && sizeof(WinPromptItem) == 28, "indirect dialog layout");

static bool winShowPrompt(void* owner, WinPrompt* prompt) {
	#define BTRC_PROMPT_ITEM(flags, x, y, cx, cy, id, atom) {{WS_CHILD | WS_VISIBLE | (flags), 0, x, y, cx, cy, id}, 0xffffu, atom, 0, 0, 0}
	static _Alignas(DWORD) const WinPromptDialog layout = {
		.header = {.style = DS_MODALFRAME | DS_CENTER | WS_POPUP | WS_CAPTION | WS_SYSMENU, .cdit = 4, .cx = 220, .cy = 88},
		.controls = {
			BTRC_PROMPT_ITEM(SS_LEFT, 10, 10, 200, 22, WIN_PROMPT_LABEL, 0x82),
			BTRC_PROMPT_ITEM(WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL, 10, 36, 200, 14, WIN_PROMPT_EDIT, 0x81),
			BTRC_PROMPT_ITEM(WS_TABSTOP | BS_DEFPUSHBUTTON, 104, 62, 50, 16, IDOK, 0x80),
			BTRC_PROMPT_ITEM(WS_TABSTOP | BS_PUSHBUTTON, 160, 62, 50, 16, IDCANCEL, 0x80)
		}
	};
	#undef BTRC_PROMPT_ITEM
	return DialogBoxIndirectParamW(btrcWinModule(), &layout.header, owner, btrcWinPromptProc, (LPARAM)prompt) == IDOK;
}

char* btrcShimWindowPrompt(BtrcShimWindow* window, const char* title, const char* message, const char* defaultValue, const char* placeholder, const char* confirmLabel, const char* cancelLabel) {
	return winPrompt(window, title, message, defaultValue, placeholder, confirmLabel, cancelLabel);
}

void btrcShimWindowSetExtendedDynamicRange(BtrcShimWindow* window, bool enabled) {
	if (window != NULL) { window->edrEnabled = enabled; }
}

double btrcShimWindowCurrentEdrHeadroom(BtrcShimWindow* window) {
	return winDisplayHeadroom(window, false);
}

/* The Vulkan swapchain carries its color space to the desktop compositor.
 * What is kept here is whether frames carry values above SDR white, which
 * decides the headroom the window reports. */
void btrcShimWindowSetColorSpace(BtrcShimWindow* window, int colorSpace) {
	if (window != NULL) { window->extendedSpace = colorSpace == 3; }
}

double btrcShimWindowPotentialEdrHeadroom(BtrcShimWindow* window) {
	return winDisplayHeadroom(window, true);
}

static void winMessageBox(void* owner, const wchar_t* title, const wchar_t* message) {
	MessageBoxW(owner, message, title, MB_OK | MB_ICONINFORMATION);
}

void btrcShimWindowShowMessage(BtrcShimWindow* window, const char* title, const char* message) {
	winMessage(window, title, message);
}

/* Frames are presented on the content window's surface, never as pictures. */
bool btrcShimWindowSupportsSoftware(BtrcShimWindow* window) { (void)window; return false; }

bool btrcShimWindowShowsPictures(BtrcShimWindow* window) { (void)window; return false; }

void btrcShimWindowShowPicture(BtrcShimWindow* window, const unsigned char* pixels, int pixelWidth, int pixelHeight) {
	(void)window;
	(void)pixels;
	(void)pixelWidth;
	(void)pixelHeight;
}

static void* winClipboardBlock(size_t bytes) { return GlobalAlloc(GMEM_MOVEABLE, bytes); }

static void* winClipboardText(void) { return GetClipboardData(CF_UNICODETEXT); }

static bool winClipboardPublish(void* memory) {
	return EmptyClipboard() && SetClipboardData(CF_UNICODETEXT, memory) != NULL;
}

bool btrcShimSetClipboardText(const char* text) { return winSetClipboard(btrcWinWindows, text); }

bool btrcShimHasClipboardText(void) { return IsClipboardFormatAvailable(CF_UNICODETEXT) != 0; }

char* btrcShimGetClipboardText(void) { return winGetClipboard(btrcWinWindows); }

void btrcShimFree(char* text) { free(text); }

static void* winTextFont(int pixels, bool bold) {
	return CreateFontW(-pixels, 0, 0, 0, bold ? FW_BOLD : FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, ANTIALIASED_QUALITY, DEFAULT_PITCH | FF_DONTCARE, L"Segoe UI");
}

static void winTextMeasure(void* dc, const wchar_t* text, int length, int* width, int* height) {
	SIZE extent = {0, 0};
	GetTextExtentPoint32W(dc, text, length, &extent);
	*width = extent.cx;
	*height = extent.cy;
}

static void winTextDraw(void* dc, const wchar_t* text, int length, int top) {
	SetBkMode(dc, TRANSPARENT);
	SetTextColor(dc, RGB(255, 255, 255));
	TextOutW(dc, 0, top, text, length);
	GdiFlush();
}

/* Text and window captures both use a top-down, 32-bit BGRA surface. */
static void* winDib(void* dc, int width, int height, unsigned char** pixels) {
	BITMAPINFO info = {0};
	info.bmiHeader.biSize = sizeof info.bmiHeader;
	info.bmiHeader.biWidth = width;
	info.bmiHeader.biHeight = -height;
	info.bmiHeader.biPlanes = 1;
	info.bmiHeader.biBitCount = 32;
	info.bmiHeader.biCompression = BI_RGB;
	void* bits = NULL;
	HBITMAP bitmap = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &bits, NULL, 0u);
	if (bitmap && !bits) { DeleteObject(bitmap); return NULL; }
	*pixels = bits;
	return bitmap;
}

unsigned char* btrcShimRasterizeText(const char* text, double pixelSize, bool bold, int lineHeight, int* width, int* height) {
	return winRasterize(text, pixelSize, bold, lineHeight, width, height);
}

void btrcShimFreePixels(unsigned char* pixels) { free(pixels); }

static bool btrcWinPumpOne(void) {
	MSG message;
	if (!PeekMessageW(&message, NULL, 0u, 0u, PM_REMOVE)) { return false; }
	btrcWinSerial++;
	if (btrcWinMenuShortcut(&message)) return true;
	if (btrcWinViewsKey(&message)) { return true; }
	TranslateMessage(&message);
	DispatchMessageW(&message);
	return true;
}

static void winWaitMessages(bool wake, int timeout) {
	MsgWaitForMultipleObjectsEx(wake ? 1u : 0u, wake ? &btrcWinQueue.wake : NULL,
	                            timeout < 0 ? INFINITE : (DWORD)timeout, QS_ALLINPUT, MWMO_INPUTAVAILABLE);
}

static int btrcWinPop(BtrcShimEvent* out) {
	EnterCriticalSection(&btrcWinQueue.lock);
	int popped = shimDequeue(&btrcWinQueue.queue, out);
	LeaveCriticalSection(&btrcWinQueue.lock);
	return popped;
}

int btrcShimPollEvent(BtrcShimEvent* out) {
	return winPoll(out);
}

int btrcShimWaitEvent(BtrcShimEvent* out, int timeoutMilliseconds) {
	return winWait(out, timeoutMilliseconds);
}

bool btrcShimPushWake(void) {
	bool queued = winWake();
	SetEvent(btrcWinQueue.wake);
	return queued;
}

/* EnumWindows walks top-level windows front to back: the first visible,
 * unowned one of this process is the one the person last had in front. */
static BOOL CALLBACK btrcWinFrontmostOwnWindow(HWND handle, LPARAM found) {
	DWORD process = 0;
	GetWindowThreadProcessId(handle, &process);
	if (process != GetCurrentProcessId() || !IsWindowVisible(handle) || GetWindow(handle, GW_OWNER) != NULL) { return TRUE; }
	*(HWND *)found = handle;
	return FALSE;
}

/* Windows lets a process take the foreground while it handles the person's
 * last input, which covers a choice from its tray menu; otherwise the
 * taskbar button flashes instead. */
bool btrcShimApplicationActivate(void) {
	HWND front = NULL;
	EnumWindows(btrcWinFrontmostOwnWindow, (LPARAM)&front);
	if (front == NULL) { return false; }
	if (IsIconic(front)) { ShowWindow(front, SW_RESTORE); }
	SetForegroundWindow(front);
	return true;
}

static void* winPickerCreate(bool save) {
	const CLSID* kind = save ? &CLSID_FileSaveDialog : &CLSID_FileOpenDialog;
	IFileDialog* picker = NULL;
	return SUCCEEDED(CoCreateInstance(kind, NULL, CLSCTX_INPROC_SERVER, &IID_IFileDialog, (void**)&picker)) ? picker : NULL;
}

static void winPickerFilters(void* handle, const COMDLG_FILTERSPEC* items, unsigned int count, const wchar_t* extension) {
	IFileDialog* picker = handle;
	picker->lpVtbl->SetFileTypes(picker, count, items);
	picker->lpVtbl->SetFileTypeIndex(picker, 1u);
	if (extension && *extension) { picker->lpVtbl->SetDefaultExtension(picker, extension); }
}

static void winPickerOptions(void* handle, bool save, bool folders, bool multiple) {
	IFileDialog* picker = handle;
	DWORD options = 0;
	picker->lpVtbl->GetOptions(picker, &options);
	options |= FOS_FORCEFILESYSTEM;
	options |= save ? FOS_OVERWRITEPROMPT : folders ? FOS_PICKFOLDERS : FOS_FILEMUSTEXIST;
	if (multiple) { options |= FOS_ALLOWMULTISELECT; }
	picker->lpVtbl->SetOptions(picker, options);
}

static void winPickerTitle(void* handle, const wchar_t* title) { IFileDialog* picker = handle; picker->lpVtbl->SetTitle(picker, title); }
static void winPickerName(void* handle, const wchar_t* name) { IFileDialog* picker = handle; picker->lpVtbl->SetFileName(picker, name); }

static void winPickerDirectory(void* handle, const wchar_t* directory) {
	IFileDialog* picker = handle;
	IShellItem* folder = NULL;
	if (SUCCEEDED(SHCreateItemFromParsingName(directory, NULL, &IID_IShellItem, (void**)&folder))) {
		picker->lpVtbl->SetFolder(picker, folder);
		folder->lpVtbl->Release(folder);
	}
}

static bool winPickerCancelled(void* dialog) {
	return InterlockedCompareExchange(&((BtrcShimFileDialog*)dialog)->cancelled, 0, 0) != 0;
}

static int winPickerShow(void* handle) {
	IFileDialog* picker = handle;
	HRESULT shown = picker->lpVtbl->Show(picker, NULL);
	if (shown == HRESULT_FROM_WIN32(ERROR_CANCELLED)) { return WIN_PICKER_CANCELLED; }
	return SUCCEEDED(shown) ? WIN_PICKER_ACCEPTED : WIN_PICKER_FAILED;
}

/* Only a multi-select result needs the derived IFileOpenDialog interface. */
static void* winPickerResults(void* handle) {
	IFileDialog* picker = handle;
	IFileOpenDialog* multi = NULL;
	if (FAILED(picker->lpVtbl->QueryInterface(picker, &IID_IFileOpenDialog, (void**)&multi))) { return NULL; }
	IShellItemArray* items = NULL;
	HRESULT result = multi->lpVtbl->GetResults(multi, &items);
	multi->lpVtbl->Release(multi);
	return SUCCEEDED(result) ? items : NULL;
}

static unsigned int winPickerCount(void* array) {
	IShellItemArray* items = array;
	DWORD count = 0;
	return SUCCEEDED(items->lpVtbl->GetCount(items, &count)) ? count : 0;
}

static wchar_t* winPickerPath(void* handle, void* array, unsigned int index) {
	IFileDialog* picker = handle;
	IShellItemArray* items = array;
	IShellItem* item = NULL;
	HRESULT result = items ? items->lpVtbl->GetItemAt(items, index, &item) : picker->lpVtbl->GetResult(picker, &item);
	if (item == NULL) { return NULL; }
	wchar_t* path = NULL;
	if (SUCCEEDED(result)) { result = item->lpVtbl->GetDisplayName(item, SIGDN_FILESYSPATH, &path); }
	item->lpVtbl->Release(item);
	if (FAILED(result)) { CoTaskMemFree(path); return NULL; }
	return path;
}

static void btrcWinFileDialogDrop(BtrcShimFileDialog* dialog) {
	if (dialog == NULL) { return; }
	if (InterlockedDecrement(&dialog->refCount) > 0) { return; }
	winFileDrop(&dialog->file);
	free(dialog);
}

static DWORD WINAPI btrcWinFileDialogThread(LPVOID param) {
	BtrcShimFileDialog* dialog = (BtrcShimFileDialog*)param;
	HRESULT initialized = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
	LONG finalState = winChooseFiles(dialog, &dialog->file);
	if (SUCCEEDED(initialized)) { CoUninitialize(); }
	InterlockedExchange(&dialog->state, finalState);
	btrcShimPushWake();
	btrcWinFileDialogDrop(dialog);
	return 0;
}

BtrcShimFileDialog* btrcShimFileDialogOpen(BtrcShimWindow* window, int mode, const char* title, const char* initialDirectory, const char* defaultName, const char* filters, bool canCreateDirectories) {
	(void)window;
	(void)canCreateDirectories;
	BtrcShimFileDialog* dialog = calloc(1, sizeof *dialog);
	if (dialog == NULL) { return NULL; }
	dialog->refCount = 1;
	int state = winFileConfigure(&dialog->file, mode, title, initialDirectory, defaultName, filters);
	if (state != 0) {
		btrcWinFail(state == 4 ? "Windows file dialogs cannot select files and folders together" : "invalid file picker mode");
		dialog->state = state;
		return dialog;
	}
	dialog->refCount = 2;
	dialog->state = 0;
	HANDLE thread = CreateThread(NULL, 0, btrcWinFileDialogThread, dialog, 0, NULL);
	if (thread == NULL) {
		dialog->refCount = 1;
		dialog->state = 3;
		btrcWinFail("cannot start file dialog thread");
		return dialog;
	}
	CloseHandle(thread);
	return dialog;
}

int btrcShimFileDialogState(BtrcShimFileDialog* dialog) { return dialog == NULL ? 3 : (int)InterlockedCompareExchange(&dialog->state, 0, 0); }

int btrcShimFileDialogPathCount(const BtrcShimFileDialog* dialog) { return dialog == NULL ? 0 : dialog->file.pathCount; }

const char* btrcShimFileDialogPathAt(const BtrcShimFileDialog* dialog, int index) {
	return dialog == NULL ? "" : winFilePath(&dialog->file, index);
}

void btrcShimFileDialogRelease(BtrcShimFileDialog* dialog) {
	if (dialog == NULL) { return; }
	InterlockedExchange(&dialog->cancelled, 1);
	btrcWinFileDialogDrop(dialog);
}

int btrcShimAutomationDisplay(void) { return BTRC_SHIM_DISPLAY_WIN32; }

unsigned int btrcShimWindowNamed(const char* title) {
	return winNamed(btrcWinWindows, title);
}

unsigned long btrcShimAutomationSerial(void) { return btrcWinSerial; }

int btrcShimAutomationAwait(unsigned long serial, int timeoutMilliseconds) {
	return winAwait(serial, timeoutMilliseconds);
}

/* Asked of the system and not remembered from messages: over a web view
 * the pointer's messages go to the engine's own window. */
int btrcShimAutomationPointer(unsigned int window, double* x, double* y) {
	BtrcShimWindow* candidate = winWindowById(btrcWinWindows, window);
	if (candidate == NULL) { return 0; }
	POINT cursor;
	RECT client;
	if (!GetCursorPos(&cursor)) { return 0; }
	HWND under = WindowFromPoint(cursor);
	if (under == NULL || GetAncestor(under, GA_ROOT) != candidate->handle) { return 0; }
	if (!ScreenToClient(candidate->handle, &cursor) || !GetClientRect(candidate->handle, &client) || !PtInRect(&client, cursor)) { return 0; }
	double scale = btrcWinScale(candidate->handle);
	*x = (double)cursor.x / scale;
	*y = (double)cursor.y / scale;
	return 1;
}

int btrcShimAutomationWindows(void) {
	return winWindowCount(btrcWinWindows);
}

int btrcShimAutomationTextFocused(unsigned int window) {
	BtrcShimWindow* candidate = winWindowById(btrcWinWindows, window);
	if (candidate == NULL) { return 0; }
	HWND focus = GetFocus();
	wchar_t name[32];
	return focus != NULL && IsChild(candidate->handle, focus) && GetClassNameW(focus, name, 32) > 0 && lstrcmpiW(name, L"Edit") == 0 ? 1 : 0;
}

static bool btrcWinInjectEmit(void* ctx, const BtrcShimEvent* event, const char* text) {
	(void)ctx;
	return btrcWinPush(event, text);
}

bool btrcShimInjectClick(unsigned int windowId, double x, double y, int button, int clickCount) {
	if (winWindowById(btrcWinWindows, windowId) == NULL) { return false; }
	return btrcShimEmitClickEvents(btrcWinInjectEmit, NULL, windowId, x, y, button, clickCount);
}

bool btrcShimInjectDrag(unsigned int windowId, double fromX, double fromY, double toX, double toY, int steps) {
	if (winWindowById(btrcWinWindows, windowId) == NULL) { return false; }
	return btrcShimEmitDragEvents(btrcWinInjectEmit, NULL, windowId, fromX, fromY, toX, toY, steps);
}

bool btrcShimInjectScroll(unsigned int windowId, double x, double y, double dx, double dy, bool momentum) {
	if (winWindowById(btrcWinWindows, windowId) == NULL) { return false; }
	return btrcShimEmitScrollEvents(btrcWinInjectEmit, NULL, windowId, x, y, dx, dy, momentum);
}

bool btrcShimInjectTwoFingerSwipe(unsigned int windowId, double x, double y, double dx, double dy, int steps) {
	if (winWindowById(btrcWinWindows, windowId) == NULL) { return false; }
	double nowSec = (double)btrcShimTicksNS() / 1e9;
	return btrcShimEmitTwoFingerSwipeEvents(btrcWinInjectEmit, NULL, windowId, x, y, dx, dy, steps, nowSec);
}

bool btrcShimInjectPinch(unsigned int windowId, double x, double y, double magnification, int steps) {
	if (winWindowById(btrcWinWindows, windowId) == NULL) { return false; }
	double nowSec = (double)btrcShimTicksNS() / 1e9;
	return btrcShimEmitPinchEvents(btrcWinInjectEmit, NULL, windowId, x, y, magnification, steps, nowSec);
}

bool btrcShimInjectKey(unsigned int windowId, const char* keyName, const char* text, unsigned int modifiers) {
	if (winWindowById(btrcWinWindows, windowId) == NULL) { return false; }
	return btrcShimEmitKeyEvents(btrcWinInjectEmit, NULL, windowId, keyName, text, modifiers);
}

#ifndef PW_CLIENTONLY
#define PW_CLIENTONLY 0x00000001u
#endif
#ifndef PW_RENDERFULLCONTENT
#define PW_RENDERFULLCONTENT 0x00000002u
#endif

static bool winPrintClient(void* handle, void* dc, bool full) {
	return PrintWindow(handle, dc, PW_CLIENTONLY | (full ? PW_RENDERFULLCONTENT : 0u)) != 0;
}

static bool winCopyClient(void* dc, void* source, int width, int height) {
	return BitBlt(dc, 0, 0, width, height, source, 0, 0, SRCCOPY) != 0;
}

unsigned char* btrcShimCaptureWindowRgba(unsigned int windowId, int* outWidth, int* outHeight) {
	return winCapture(btrcWinWindows, windowId, outWidth, outHeight);
}
