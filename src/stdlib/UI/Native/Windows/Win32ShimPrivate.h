#ifndef BTRC_WIN32_SHIM_PRIVATE_H
#define BTRC_WIN32_SHIM_PRIVATE_H
/* What the Win32 shim's source files share. Nothing here is the provider's:
 * BTRC sees only ../Shim/Shim.h, ShimControls.h and ShimWeb.h. */
#include "../Shim/ShimControls.h"

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <commctrl.h>
#include <ole2.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

/* A rectangle of a window's content where the drawn content shows through
 * the controls placed before it, in device pixels. */
typedef struct BtrcWinHole {
	RECT area;
	/* How many controls were placed before it. */
	int after;
} BtrcWinHole;

/* Where BTRC places controls: a window's content, or a host
 * (Win32Views.c). The placement in progress and the one before it. */
typedef struct BtrcWinPlacement {
	struct BtrcShimControl* placed;
	/* Current pass in front-to-back order, using the controls' own links. */
	struct BtrcShimControl* ordered;
	double scale;
	bool stackChanged;
	int placedCount;
	BtrcWinHole* holes;
	int holeCount;
	int holeCapacity;
	/* The window the controls are children of, and the child they stack
	 * above (NULL: they are its lowest children). */
	HWND parent;
	HWND bottom;
	/* The window whose events and DPI the controls take: the host's window,
	 * or NULL while the host is in none. */
	struct BtrcShimWindow* window;
} BtrcWinPlacement;

struct BtrcShimWindow {
	BtrcShimWindow* next;
	unsigned int id;
	HWND handle;
	/* The child below every control, where the drawn content is presented. */
	HWND content;
	/* The content's size in logical points, and the least it may be. */
	int width;
	int height;
	int minimumWidth;
	int minimumHeight;
	bool shown;
	bool minimized;
	/* Whether the window is the one the keyboard goes to. */
	bool active;
	bool inSizeMove;
	bool programmaticResize;
	bool hasCustomAppearance;
	bool darkAppearance;
	bool textInput;
	/* Drawn text input: the caret in client pixels, and whether a
	 * composition is open (Win32Accessibility.c). */
	RECT textArea;
	bool composing;
	struct BtrcWinPad *pads;
	bool pointerPadActive;
	HANDLE lastPointerDevice;
	UINT32 lastPointerFrame;
	int cursor;
	HCURSOR customCursor;
	HMONITOR lastMonitor;
	/* The refresh rate of the window's monitor in millihertz, read when the
	 * window moves to another monitor or the display changes, never per
	 * frame; 0 until read. The display link's thread reads it too. */
	volatile LONG refreshMillihertz;
	bool edrEnabled;
	/* The swapchain's frames are extended linear (btrcShimWindowSetColorSpace). */
	bool extendedSpace;
	BtrcShimWindow* sheetParent;
	wchar_t surrogate;
	/* The pointer: whether it is over the window, where, and which of the
	 * window's windows reports when it leaves. */
	bool inside;
	bool tracking;
	HWND tracked;
	double pointerX;
	double pointerY;
	BtrcWinPlacement placement;
	/* The window's toolbar and split view (Win32Views.c), or NULL. */
	struct BtrcShimControl* toolbar;
	struct BtrcShimControl* split;
	/* Demand-driven DWM vblank display-link worker state. */
	bool displayFrameActive;
	HANDLE displayThread;
	HANDLE displayStopEvent;
	unsigned long long displayFrameSeq;
	int batchDepth;
	bool batchRedrawPending;
	/* What shows the window's composition swap chain, made by the toolkit's
	 * surface source (Win32Surface.c, or WinUI's panel), and how to release
	 * it when the window goes. */
	void* composition;
	void (*releaseComposition)(void* composition);
	void* childSurfaces;
	void (*releaseChildSurfaces)(BtrcShimWindow* window);
};

void btrcWinFail(const char* message);
wchar_t* btrcWinWide(const char* text);
char* btrcWinNarrow(const wchar_t* text);
double btrcWinScale(HWND handle);
HINSTANCE btrcWinModule(void);
HBRUSH btrcWinBackgroundBrush(void);
bool btrcWinIsDark(void);
unsigned long btrcWinCount(void);
BtrcShimWindow* btrcWinWindowOf(HWND handle);

/* How windows and controls look (Win32Look.btrc exports these). */
enum { BTRC_WIN_THEME_NONE = 0, BTRC_WIN_THEME_EXPLORER, BTRC_WIN_THEME_FIELD };
/* The installed build of Windows, whatever the program's manifest says. */
DWORD btrcWinBuild(void);
/* The system's UI font at a DPI: its message font, in Segoe UI Variable's
 * optical size where Windows 11 has it. `size` in points of 1/96 inch, or
 * 0 for the system's. The caller owns the font. */
HFONT btrcWinLookFont(double size, bool bold, UINT dpi);
/* The default UI font at a DPI, owned by the toolkit. */
HFONT btrcWinLookDefaultFont(UINT dpi);
/* A top-level window's title bar: dark or light, with Mica behind it on
 * Windows 11 22H2 and later. */
void btrcWinLookWindow(HWND handle, bool dark);
/* Applies a system backdrop the program chose and keeps it for the title
 * bar's later appearance changes. Returns DwmSetWindowAttribute's HRESULT. */
int btrcWinLookBackdrop(HWND handle, int type);
/* A common control's visual style, dark or light where Windows has both. */
void btrcWinLookControl(HWND handle, int theme, bool dark);
/* The background of a text field and a list, and its brush (the toolkit's). */
COLORREF btrcWinLookFieldColour(bool dark);
HBRUSH btrcWinLookFieldBrush(bool dark);
/* What one wheel notch scrolls, in multiples of the default three lines,
 * after the person's own setting. */
double btrcWinWheelNotch(bool horizontal);

/* Antialiased drawing into a device context through Direct2D (Win32Paint.c),
 * for what the toolkit draws itself: fills, pictures and button symbols.
 * Coordinates are device pixels. Begin returns false when Direct2D cannot
 * draw there, and the caller draws nothing more. */
bool btrcWinPaintBegin(HDC drawing, const RECT* area, bool opaque, COLORREF background);
void btrcWinPaintRectangle(double x, double y, double width, double height, double radius, COLORREF colour, int alpha, double stroke);
void btrcWinPaintLine(double x0, double y0, double x1, double y1, double width, COLORREF colour);
void btrcWinPaintTriangle(double x0, double y0, double x1, double y1, double x2, double y2, COLORREF colour);
void btrcWinPaintCircle(double centerX, double centerY, double radius, COLORREF colour, double stroke);
/* RGBA rows, straight alpha, scaled into the rectangle (optional normalized crop). */
void btrcWinPaintPicture(const unsigned char* rgba, int width, int height, const RECT* into);
void btrcWinPaintPictureRect(const unsigned char* rgba, int width, int height, const RECT* into, bool cropActive, double cropX, double cropY, double cropW, double cropH);
void btrcWinPaintEnd(void);

/* Placing controls in a window or a host (Win32Controls.c): the window
 * calls of Shim.h for either. Adopt gives the controls placed, and the
 * hosts among them, the window they are now in. */
void btrcWinPlacementBegin(BtrcWinPlacement* placement);
void btrcWinPlacementPlace(BtrcWinPlacement* placement, struct BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcWinPlacementHole(BtrcWinPlacement* placement, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcWinPlacementEnd(BtrcWinPlacement* placement);
void btrcWinPlacementAdopt(BtrcWinPlacement* placement, struct BtrcShimWindow* window);
/* The controls placed in a window's content, back to front, for a toolkit
 * that pictures them itself: each one's window, its frame in client pixels,
 * the part its clip shows, and its window region in its own pixels (NULL
 * when it has none; one whose region is empty is left out). Stops when
 * `each` returns false, and returns what it last returned. */
bool btrcWinEachPlacedControl(BtrcShimWindow* window, bool (*each)(void* context, HWND handle, const RECT* frame, const RECT* visible, HRGN region), void* context);
/* A control adopts a window after reparenting and releases it before
 * leaving. Hosts pass the window to their children. Set containsHosts
 * when descendants can introduce new holes in the control's clip. */
void btrcWinControlSetAdopt(struct BtrcShimControl* control, void (*adopt)(struct BtrcShimControl* control, struct BtrcShimWindow* window), bool containsHosts);
void btrcWinControlAdopt(struct BtrcShimControl* control, struct BtrcShimWindow* window);
struct BtrcShimWindow* btrcWinControlWindow(struct BtrcShimControl* control);
unsigned int btrcWinControlId(struct BtrcShimControl* control);
void btrcWinReshapeAbove(HWND handle);

/* The controls of a window after its DPI changed (Win32Controls.c). */
void btrcWinControlsRescaled(BtrcShimWindow* window);
/* The controls of every window after the appearance changed. */
void btrcWinControlsRestyled(void);

/* The composite views (Win32Views.c): a window's toolbar and split view
 * follow its size, and leave it before it is destroyed. */
void btrcWinViewsResized(BtrcShimWindow* window);
void btrcWinViewsWindowGone(BtrcShimWindow* window);
bool btrcWinRegisterViews(void);
/* Escape, Tab and Return in a popover or a dialog, before the message is
 * dispatched; true when the view took it. */
bool btrcWinViewsKey(MSG* message);
/* Where controls in no window or host wait (Win32Controls.c). */
HWND btrcWinNurseryWindow(void);

/* What the driver surface of the window's drawn content is made on (Win32Surface.c). */
void* btrcWinContentWindow(BtrcShimWindow* window);
void* btrcWinContentModule(void);

/* The queue (Win32Shim.c). Push is what every window procedure does with
 * what happened; the other three are for tests that watch the queue being
 * drained. */
bool btrcWinPush(const BtrcShimEvent* event, const char* text);
void btrcWinPushTouchFrame(const BtrcShimEvent *events, unsigned int count);
int btrcWinQueued(unsigned int firstType, unsigned int lastType);
void btrcWinQueueFlush(void);
void btrcWinQueueFilter(bool (*accept)(const BtrcShimEvent* event));
void btrcWinQueueDiscardWindow(unsigned int id);
void btrcWinPushWindow(BtrcShimWindow* window, unsigned int type);
/* Queue what a mouse or keyboard message says, for the window, whichever of
 * its windows the message was for; false when the message is neither. */
bool btrcWinObserve(BtrcShimWindow* window, HWND source, UINT message, WPARAM wide, LPARAM value);

/* Drawn elements and drawn text input (Win32Accessibility.c): WM_GETOBJECT
 * and the IME messages; true when the message was answered. */
bool btrcWinAccessibilityObject(BtrcShimWindow* window, WPARAM wide, LPARAM value, LRESULT* result);
bool btrcWinImeMessage(BtrcShimWindow* window, UINT message, WPARAM wide, LPARAM value, LRESULT* result);

/* The controls (Win32Controls.c). */
void btrcWinTouchInit(void);
void btrcWinTouchAttach(BtrcShimWindow *window);
void btrcWinTouchReset(BtrcShimWindow *window);
void btrcWinObserveTouch(BtrcShimWindow *window, UINT message, WPARAM w, LPARAM l);
/* A pointer notification identifies a frame. Its reader is the touch
 * screen or precision touchpad function with the same two-call ABI. */
typedef BOOL (WINAPI *BtrcWinGetTouchFrame)(UINT32, UINT32 *, POINTER_TOUCH_INFO *);
void btrcWinReadTouchFrame(BtrcShimWindow *window, const POINTER_INFO *info, BtrcWinGetTouchFrame readFrame);
BtrcShimWindow *btrcWinFirstWindow(void);
bool btrcWinMenuAttach(HWND window);
void btrcWinMenuDetach(HWND window);
bool btrcWinMenuMessage(HWND window, UINT message, WPARAM w, LPARAM l);
bool btrcWinMenuShortcut(MSG *message);
bool btrcWinRegisterControls(void);
/* A notification a control sent its parent; true when it was one. */
bool btrcWinControlMessage(BtrcShimWindow* window, HWND handle, UINT message, WPARAM wide, LPARAM value, LRESULT* result);
/* For a kind of control that has a source file of its own (Win32Web.c): a
 * control that is a window of the given class, what its owner keeps for it
 * (let go when the control is destroyed), its window, and an event from it. */
BtrcShimControl* btrcWinControlHost(unsigned int id, const wchar_t* class, void* extension, void (*release)(void* extension));
HWND btrcWinControlHandle(BtrcShimControl* control);
void* btrcWinControlExtension(BtrcShimControl* control);
void btrcWinControlPushText(BtrcShimControl* control, unsigned int type, int data, const char* text);
void btrcWinControlPushEvent(BtrcShimControl* control, unsigned int type, int data, double value, const char* text);
#endif
