/* The Win32 shim's controls; ../Shim/ShimControls.h is the contract.
 *
 * A control is a child window of the window or host it is placed in, in a
 * window above the content window. Until it is placed, and after it leaves,
 * it lives in a hidden window of the shim's own. Its frame is its window's; the rectangle
 * its ancestors clip it to, and the holes placed after it, are its window
 * region. Every control's messages pass through one procedure that queues
 * what the mouse and keyboard did for the window, and what a person did to
 * the control for the control. */
#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"

#include <windowsx.h>
#include <oleacc.h>

static BtrcShimControl* winAllocateControl(void);
static void* winCreateHandle(const BtrcShimControl* control, const void* title, const void* hostClass);
static void winAttachControl(BtrcShimControl* control, void* handle);
static void winSubclass(BtrcShimControl* control, void* handle);
static void winDestroyHandle(void* handle);
static void winReleaseHost(BtrcShimControl* control);
static void btrcWinForget(BtrcShimControl* control);
static void* winCurrentFont(void* handle);
static void winUseFont(void* handle, void* font, bool redraw);
static void winSetRange(void* handle, bool slider, int range);
static void winSetLevel(void* handle, int position, bool warning, bool critical);
static void winSetScroll(void* handle, int last, uint32_t page, int position);
static void btrcWinSelectApplyHeight(BtrcShimControl* control, int height);
static void winControlVisible(void* handle, bool visible);
static void* winSiblingAbove(void* handle);
static bool winPosition(void** batch, const BtrcShimControl* control, void* above, bool restack);
static void winRaiseToolbar(void* window, void* toolbar);
struct WinRect;
struct WinControlFrame;
struct WinCapture;
static void* winBeginRegion(const struct WinRect* local, int width, int height, int corner);
static void winCutRegion(void* region, const struct WinRect* area);
static void winCutDescendants(void* region, void* handle);
static bool winInstallRegion(void* handle, void* region);
static bool winReadFrame(void* window, void* handle, struct WinRect* frame, struct WinRect* client);
static bool winPrintControl(void* drawing, const struct WinControlFrame* item, const struct WinCapture* capture);
static void winInvalidate(void* handle);
static int winClientWidth(void* handle);
static bool winAltDown(void);
static void winClick(void* handle);
static double btrcWinSliderAt(const BtrcShimControl* slider, int x);
static void winRedrawEnabled(void* handle, bool enabled);
static void winRedrawAll(void* handle);
static void winButtonMargin(void* handle, int margin);
static void winLabelStyle(void* handle, int alignment, bool wrapping);
struct WinTextSelection;
static void winReadSelection(void* handle, struct WinTextSelection* selection);
static void winWriteSelection(void* handle, const struct WinTextSelection* selection);
static void* winCreateEdit(void* old, int alignment, bool borderless, const void* text);
static bool winIsChecked(void* handle);
static int winMenuSelection(void* handle);
static bool winMenuOpen(void* handle);
static bool winEscapeDown(void);
static void winMenuSelect(void* handle, int index);
static int winTrackPosition(void* handle);
static void winSliderShow(void* handle, int position);
static void winSetButtonState(void* handle, bool selected);
static void winSetToolTip(void* handle, void* title);
static void winButtonCenter(void* handle, bool centered);
static void winSpinnerRun(void* handle, bool running, int interval);
static void winSpinnerColor(void* handle, bool custom, uint32_t color);
static void winDismissMenu(void* handle);
static void winSetCheck(void* handle, bool checked);
static void btrcWinAnnounce(BtrcShimControl* control);
static void winSetBorderless(void* handle, bool borderless);
static void winSetCue(void* handle, void* text);
static int winMenuWidth(BtrcShimControl* control, int index);
static int winScrollThickness(bool vertical);
static int winButtonHeight(void* handle);
static int winMeasureLabel(BtrcShimControl* control, const void* label, int width, int* height);
static void winMenuClear(void* handle);
static bool winMenuAdd(void* handle, void* label);
static void winMenuShow(void* handle, int index, void* cue, bool available);
static void winApplyText(void* handle, void* text);
static bool winDifferentText(const void* text, const void* present);
#include "Win32ControlsPolicy.generated.h"

_Static_assert((int)WIN_THEME_NONE == (int)BTRC_WIN_THEME_NONE &&
	(int)WIN_THEME_EXPLORER == (int)BTRC_WIN_THEME_EXPLORER &&
	(int)WIN_THEME_FIELD == (int)BTRC_WIN_THEME_FIELD, "Win32 control themes");
_Static_assert(WIN_VK_TAB == VK_TAB &&
	WIN_VK_RETURN == VK_RETURN &&
	WIN_VK_ESCAPE == VK_ESCAPE &&
	WIN_VK_PRIOR == VK_PRIOR &&
	WIN_VK_NEXT == VK_NEXT &&
	WIN_VK_END == VK_END &&
	WIN_VK_HOME == VK_HOME &&
	WIN_VK_LEFT == VK_LEFT &&
	WIN_VK_UP == VK_UP &&
	WIN_VK_RIGHT == VK_RIGHT &&
	WIN_VK_DOWN == VK_DOWN, "Win32 VK values");
_Static_assert(WIN_WM_SETFOCUS == WM_SETFOCUS &&
	WIN_WM_KILLFOCUS == WM_KILLFOCUS &&
	WIN_WM_KEYDOWN == WM_KEYDOWN &&
	WIN_WM_KEYUP == WM_KEYUP &&
	WIN_WM_CHAR == WM_CHAR &&
	WIN_WM_MOUSEMOVE == WM_MOUSEMOVE &&
	WIN_WM_LBUTTONDOWN == WM_LBUTTONDOWN &&
	WIN_WM_LBUTTONUP == WM_LBUTTONUP &&
	WIN_WM_LBUTTONDBLCLK == WM_LBUTTONDBLCLK &&
	WIN_WM_MOUSEWHEEL == WM_MOUSEWHEEL &&
	WIN_WM_MOUSEHWHEEL == WM_MOUSEHWHEEL &&
	WIN_WM_CAPTURECHANGED == WM_CAPTURECHANGED &&
	WIN_WM_MOUSELEAVE == WM_MOUSELEAVE, "Win32 WM values");
_Static_assert(WIN_CLICKED == BN_CLICKED && WIN_EDIT_CHANGE == EN_CHANGE, "Win32 control notifications");
_Static_assert(WIN_SELECT_CHANGE == CBN_SELCHANGE && WIN_SELECT_OPEN == CBN_DROPDOWN &&
	WIN_SELECT_CLOSE == CBN_CLOSEUP && WIN_SELECT_ACCEPT == CBN_SELENDOK &&
	WIN_SELECT_CANCEL == CBN_SELENDCANCEL, "Win32 combo notification codes");
_Static_assert(WIN_SCROLL_LINE_UP == SB_LINEUP && WIN_SCROLL_LINE_DOWN == SB_LINEDOWN &&
	WIN_SCROLL_PAGE_UP == SB_PAGEUP && WIN_SCROLL_PAGE_DOWN == SB_PAGEDOWN &&
	WIN_SCROLL_POSITION == SB_THUMBPOSITION && WIN_SCROLL_TRACK == SB_THUMBTRACK &&
	WIN_SCROLL_TOP == SB_TOP && WIN_SCROLL_BOTTOM == SB_BOTTOM, "Win32 scroll request codes");

/* Host callbacks share the control allocation. The shim exposes only
 * the first member, whose state is owned by the provider. */
typedef struct WinNativeControl {
	BtrcShimControl control;
	void (*adopt)(BtrcShimControl* control, BtrcShimWindow* window);
	void (*release)(void* extension);
} WinNativeControl;

static HWND btrcWinNursery;
static HWND btrcWinToolTips;

static void winInvalidate(void* handle) { InvalidateRect(handle, NULL, TRUE); }
static bool winAltDown(void) { return GetKeyState(VK_MENU) < 0; }
static void winClick(void* handle) { SendMessageW(handle, BM_CLICK, 0u, 0); }

static int winClientWidth(void* handle) {
	RECT client;
	return GetClientRect(handle, &client) ? client.right - client.left : 0;
}

static BtrcShimControl* btrcWinControlOf(HWND handle) { return handle == NULL ? NULL : (BtrcShimControl*)GetPropW(handle, L"BtrcShimControl"); }

static void* winCurrentFont(void* handle) { return (HFONT)SendMessageW(handle, WM_GETFONT, 0u, 0); }

static void winUseFont(void* handle, void* font, bool redraw) {
	SendMessageW(handle, WM_SETFONT, (WPARAM)font, redraw ? TRUE : FALSE);
}

/* The size a text needs in the control's font, in device pixels: on one
 * line, or wrapped to `width` when that is positive. */
static SIZE btrcWinMeasure(const BtrcShimControl* control, const wchar_t* text, int width) {
	SIZE size = {0, 0};
	HDC screen = GetDC(NULL);
	HGDIOBJ previous = SelectObject(screen, btrcWinControlFont(control));
	RECT bounds = {0, 0, width > 0 ? width : 0, 0};
	DrawTextW(screen, text[0] == L'\0' ? L" " : text, -1, &bounds, DT_CALCRECT | DT_NOPREFIX | (width > 0 ? DT_WORDBREAK : DT_SINGLELINE));
	size.cx = text[0] == L'\0' ? 0 : bounds.right - bounds.left;
	size.cy = bounds.bottom - bounds.top;
	SelectObject(screen, previous);
	ReleaseDC(NULL, screen);
	return size;
}

/* A slider's value at a pointer position along its channel. */
static double btrcWinSliderAt(const BtrcShimControl* slider, int x) {
	RECT channel;
	RECT thumb;
	SendMessageW(slider->handle, TBM_GETCHANNELRECT, 0u, (LPARAM)&channel);
	SendMessageW(slider->handle, TBM_GETTHUMBRECT, 0u, (LPARAM)&thumb);
	return win_slider_at(slider->minimum, slider->maximum, x, channel.left, channel.right, thumb.right - thumb.left);
}

static void winSliderShow(void* handle, int position) {
	SendMessageW(handle, TBM_SETPOS, TRUE, position);
}

/* A button's symbol, antialiased, over what the button already drew in
 * `area` of `drawing`. Shapes are in points from the symbol's corner at
 * (originX, originY), device pixels from the area's corner. */
static void btrcWinDrawShapes(const BtrcShimControl* button, HDC drawing, const RECT* area, double originX, double originY, double scale, COLORREF colour) {
	if (!btrcWinPaintBegin(drawing, area, false, colour)) { return; }
	double x = (double)area->left + originX;
	double y = (double)area->top + originY;
	winPaintShapes(button, x, y, scale, colour);
	btrcWinPaintEnd();
}

static COLORREF btrcWinTextColour(void) { return btrcWinIsDark() ? RGB(240, 240, 240) : GetSysColor(COLOR_BTNTEXT); }

static void btrcWinPaintSegmented(BtrcShimControl* control, HDC drawing, const RECT* client) {
	double scale = btrcWinControlScale(control);
	bool dark = btrcWinIsDark();
	bool enabled = IsWindowEnabled(control->handle) != 0;
	int width = client->right - client->left;
	int height = client->bottom - client->top;
	if (width <= 0 || height <= 0) { return; }
	FillRect(drawing, client, btrcWinBackgroundBrush());
	WinSegmentStyle style = winSegmentStyle(scale, dark);
	HBRUSH trackBrush = CreateSolidBrush(style.background);
	HPEN borderPen = CreatePen(PS_SOLID, 1, style.border);
	HGDIOBJ prevBrush = SelectObject(drawing, trackBrush);
	HGDIOBJ prevPen = SelectObject(drawing, borderPen);
	RoundRect(drawing, client->left, client->top, client->right, client->bottom, style.radius, style.radius);
	SelectObject(drawing, prevPen);
	SelectObject(drawing, prevBrush);
	DeleteObject(borderPen);
	DeleteObject(trackBrush);
	if (control->segments.count <= 0) { return; }
	HGDIOBJ prevFont = SelectObject(drawing, btrcWinControlFont(control));
	SetBkMode(drawing, TRANSPARENT);
	int pad = style.padding;
	for (int i = 0; i < control->segments.count; i++) {
		WinSegmentLayout cell = win_segment_layout(&control->segments, i, client->left, width, enabled);
		int x0 = cell.left;
		int x1 = cell.right;
		if (cell.active) {
			HBRUSH pillBrush = CreateSolidBrush(style.pill);
			HPEN nullPen = (HPEN)GetStockObject(NULL_PEN);
			HGDIOBJ oldB = SelectObject(drawing, pillBrush);
			HGDIOBJ oldP = SelectObject(drawing, nullPen);
			RoundRect(drawing, x0 + pad, client->top + pad, x1 - pad + 1, client->bottom - pad + 1, style.pillRadius, style.pillRadius);
			SelectObject(drawing, oldP);
			SelectObject(drawing, oldB);
			DeleteObject(pillBrush);
		} else if (cell.divider) {
			HPEN divPen = CreatePen(PS_SOLID, 1, style.border);
			HGDIOBJ oldP = SelectObject(drawing, divPen);
			int inset = style.inset;
			MoveToEx(drawing, x0, client->top + inset, NULL);
			LineTo(drawing, x0, client->bottom - inset);
			SelectObject(drawing, oldP);
			DeleteObject(divPen);
		}
		RECT textRect = {x0 + pad, client->top, x1 - pad, client->bottom};
		SetTextColor(drawing, cell.enabled ? btrcWinTextColour() : GetSysColor(COLOR_GRAYTEXT));
		const wchar_t* label = control->segments.items[i].label;
		DrawTextW(drawing, label, -1, &textRect, DT_SINGLELINE | DT_VCENTER | DT_CENTER | DT_NOPREFIX | DT_END_ELLIPSIS);
	}
	SelectObject(drawing, prevFont);
}

static void btrcWinPaintDrawn(BtrcShimControl* control, HDC drawing) {
	RECT client;
	GetClientRect(control->handle, &client);
	if (control->kind == BTRC_WIN_SEGMENTED) {
		btrcWinPaintSegmented(control, drawing, &client);
		return;
	}
	if (!btrcWinPaintBegin(drawing, &client, true, winControlBackground(control, btrcWinIsDark()))) {
		FillRect(drawing, &client, btrcWinBackgroundBrush());
		return;
	}
	if (control->kind == BTRC_WIN_FILL) {
		/* The fill itself is the clear; its corners are the window region's. */
		winPaintBorder(control, client.right, client.bottom);
	} else {
		const WinPicture* picture = &control->picture;
		WinRect box = win_picture_area(picture, client.right, client.bottom);
		if (box.right > box.left) {
			RECT area = {box.left, box.top, box.right, box.bottom};
			btrcWinPaintPictureRect(picture->pixels, picture->width, picture->height, &area,
				picture->active, picture->x, picture->y, picture->cropWidth, picture->cropHeight);
		}
	}
	btrcWinPaintEnd();
}

/* Fills and pictures pass input through. Segmented controls receive it. */
static LRESULT CALLBACK btrcWinDrawnProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	BtrcShimControl* control = btrcWinControlOf(handle);
	switch (message) {
	case WM_NCHITTEST:
		return (control != NULL && control->kind == BTRC_WIN_SEGMENTED) ? HTCLIENT : HTTRANSPARENT;
	case WM_ERASEBKGND: return 1;
	case WM_PAINT: {
		PAINTSTRUCT paint;
		HDC drawing = BeginPaint(handle, &paint);
		if (control != NULL) { btrcWinPaintDrawn(control, drawing); }
		EndPaint(handle, &paint);
		return 0;
	}
	case WM_PRINTCLIENT:
		if (control != NULL) { btrcWinPaintDrawn(control, (HDC)wide); }
		return 0;
	default: return DefWindowProcW(handle, message, wide, value);
	}
}

/* Controls that are in no window still need a parent, and still send it
 * their notifications. */
static LRESULT CALLBACK btrcWinNurseryProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	LRESULT result = 0;
	if (btrcWinControlMessage(NULL, handle, message, wide, value, &result)) { return result; }
	return DefWindowProcW(handle, message, wide, value);
}

bool btrcWinRegisterControls(void) {
	WNDCLASSEXW drawn;
	memset(&drawn, 0, sizeof drawn);
	drawn.cbSize = sizeof drawn;
	drawn.lpfnWndProc = btrcWinDrawnProcedure;
	drawn.hInstance = btrcWinModule();
	drawn.lpszClassName = L"BtrcShimDrawn";
	WNDCLASSEXW nursery = drawn;
	nursery.lpfnWndProc = btrcWinNurseryProcedure;
	nursery.lpszClassName = L"BtrcShimNursery";
	if (!RegisterClassExW(&drawn) || !RegisterClassExW(&nursery)) { return false; }
	btrcWinNursery = CreateWindowExW(0u, L"BtrcShimNursery", L"", WS_OVERLAPPED, 0, 0, 0, 0, NULL, NULL, btrcWinModule(), NULL);
	return btrcWinNursery != NULL;
}

HWND btrcWinNurseryWindow(void) { return btrcWinNursery; }

static bool winIsChecked(void* handle) { return SendMessageW(handle, BM_GETCHECK, 0u, 0) == BST_CHECKED; }
static int winMenuSelection(void* handle) { return (int)SendMessageW(handle, CB_GETCURSEL, 0u, 0); }
static bool winMenuOpen(void* handle) { return SendMessageW(handle, CB_GETDROPPEDSTATE, 0u, 0) != 0; }
static bool winEscapeDown(void) { return GetKeyState(VK_ESCAPE) < 0; }
static void winMenuSelect(void* handle, int index) { SendMessageW(handle, CB_SETCURSEL, (WPARAM)index, 0); }

static int winTrackPosition(void* handle) {
	SCROLLINFO info = {0};
	info.cbSize = sizeof info;
	info.fMask = SIF_TRACKPOS;
	GetScrollInfo(handle, SB_CTL, &info);
	return info.nTrackPos;
}

bool btrcWinControlMessage(BtrcShimWindow* window, HWND handle, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	(void)handle;
	switch (message) {
	case WM_COMMAND:
		if (!winControlCommand(btrcWinControlOf((HWND)value), HIWORD(wide))) { return false; }
		*result = 0;
		return true;
	case WM_HSCROLL:
	case WM_VSCROLL:
		if (!winScrollCommand(btrcWinControlOf((HWND)value), LOWORD(wide))) { return false; }
		*result = 0;
		return true;
	case WM_CTLCOLOREDIT: {
		BtrcShimControl* control = btrcWinControlOf((HWND)value);
		if (control == NULL || control->kind != BTRC_WIN_TEXT || (!control->textBorderless && !btrcWinIsDark())) { return false; }
		HDC drawing = (HDC)wide;
		SetTextColor(drawing, btrcWinTextColour());
		if (control->textBorderless) {
			SetBkMode(drawing, TRANSPARENT);
			*result = (LRESULT)btrcWinBackgroundBrush();
		} else {
			/* A bordered field in the dark is a darker well, as Windows draws its own. */
			SetBkColor(drawing, btrcWinLookFieldColour(true));
			*result = (LRESULT)btrcWinLookFieldBrush(true);
		}
		return true;
	}
	case WM_CTLCOLORLISTBOX: {
		/* A select's list belongs to the system's combo box, not to us. */
		if (!btrcWinIsDark()) { return false; }
		HDC drawing = (HDC)wide;
		SetTextColor(drawing, btrcWinTextColour());
		SetBkColor(drawing, btrcWinLookFieldColour(true));
		*result = (LRESULT)btrcWinLookFieldBrush(true);
		return true;
	}
	case WM_CTLCOLORSTATIC:
	case WM_CTLCOLORBTN: {
		BtrcShimControl* control = btrcWinControlOf((HWND)value);
		if (control == NULL) { return false; }
		HDC drawing = (HDC)wide;
		SetBkMode(drawing, TRANSPARENT);
		COLORREF textColour = control->hasCustomColor ? control->customColor : (control->secondary ? GetSysColor(COLOR_GRAYTEXT) : btrcWinTextColour());
		SetTextColor(drawing, textColour);
		*result = (LRESULT)btrcWinBackgroundBrush();
		return true;
	}
	case WM_NOTIFY: {
		const NMHDR* header = (const NMHDR*)value;
		BtrcShimControl* control = btrcWinControlOf(header->hwndFrom);
		if (control == NULL || header->code != NM_CUSTOMDRAW) { return false; }
		const NMCUSTOMDRAW* draw = (const NMCUSTOMDRAW*)value;
		if (control->kind == BTRC_WIN_SLIDER && (control->hasAccentColor || control->hasTrackColor)) {
			if (draw->dwDrawStage == CDDS_PREPAINT) { *result = CDRF_NOTIFYITEMDRAW; return true; }
			if (draw->dwDrawStage == CDDS_ITEMPREPAINT) {
				if (draw->dwItemSpec == TBCD_CHANNEL) {
					RECT track = draw->rc;
					RECT thumb;
					SendMessageW(control->handle, TBM_GETTHUMBRECT, 0u, (LPARAM)&thumb);
					WinSliderTrack plan = winSliderTrack(control, track.top, track.bottom, track.right,
						thumb.left, thumb.right, btrcWinIsDark());
					HBRUSH trackBrush = CreateSolidBrush(plan.track);
					HPEN nullPen = (HPEN)GetStockObject(NULL_PEN);
					HGDIOBJ prevBrush = SelectObject(draw->hdc, trackBrush);
					HGDIOBJ prevPen = SelectObject(draw->hdc, nullPen);
					RoundRect(draw->hdc, track.left, plan.top, track.right + 1, plan.bottom + 1, plan.height, plan.height);
					if (plan.fillRight > track.left) {
						HBRUSH accentBrush = CreateSolidBrush(plan.accent);
						SelectObject(draw->hdc, accentBrush);
						RoundRect(draw->hdc, track.left, plan.top, plan.fillRight + 1, plan.bottom + 1, plan.height, plan.height);
						SelectObject(draw->hdc, trackBrush);
						DeleteObject(accentBrush);
					}
					SelectObject(draw->hdc, prevPen);
					SelectObject(draw->hdc, prevBrush);
					DeleteObject(trackBrush);
					*result = CDRF_SKIPDEFAULT;
					return true;
				}
				if (draw->dwItemSpec == TBCD_THUMB && control->hasAccentColor) {
					RECT rc = draw->rc;
					HBRUSH thumbBrush = CreateSolidBrush(control->accentColor);
					HPEN borderPen = CreatePen(PS_SOLID, 1, btrcWinIsDark() ? RGB(230, 230, 235) : RGB(255, 255, 255));
					HGDIOBJ prevBrush = SelectObject(draw->hdc, thumbBrush);
					HGDIOBJ prevPen = SelectObject(draw->hdc, borderPen);
					Ellipse(draw->hdc, rc.left, rc.top, rc.right, rc.bottom);
					SelectObject(draw->hdc, prevPen);
					SelectObject(draw->hdc, prevBrush);
					DeleteObject(borderPen);
					DeleteObject(thumbBrush);
					*result = CDRF_SKIPDEFAULT;
					return true;
				}
			}
			*result = CDRF_DODEFAULT;
			return true;
		}
		if (control->kind != BTRC_WIN_BUTTON) { return false; }
		if (draw->dwDrawStage == CDDS_PREERASE && (control->transparent || !control->bordered || control->role != 0)) {
			/* An unbordered button is its title and symbol alone; a
			 * transparent one is nothing at all; semantic roles tint the fill. */
			if (!control->transparent) {
				RECT client = draw->rc;
				bool enabled = IsWindowEnabled(control->handle) != 0;
				bool pressed = (draw->uItemState & CDIS_SELECTED) != 0;
				bool hot = (draw->uItemState & CDIS_HOT) != 0;
				WinButtonStyle style = win_button_style(control->role, enabled, pressed, hot, control->chosen,
					btrcWinIsDark(), enabled ? btrcWinTextColour() : GetSysColor(COLOR_GRAYTEXT));
				COLORREF fg = style.foreground;
				WinButtonLayout layout = winButtonLayout(control, client.right - client.left, client.bottom - client.top,
					control->shapes.count > 0 && GetWindowTextLengthW(control->handle) == 0, false);
				if (style.pill) {
					HBRUSH fillBrush = CreateSolidBrush(style.background);
					HPEN nullPen = (HPEN)GetStockObject(NULL_PEN);
					HGDIOBJ prevBrush = SelectObject(draw->hdc, fillBrush);
					HGDIOBJ prevPen = SelectObject(draw->hdc, nullPen);
					int r = layout.radius;
					RoundRect(draw->hdc, client.left, client.top, client.right + 1, client.bottom + 1, r, r);
					SelectObject(draw->hdc, prevPen);
					SelectObject(draw->hdc, prevBrush);
					DeleteObject(fillBrush);
				} else {
					FillRect(draw->hdc, &client, btrcWinBackgroundBrush());
				}
				wchar_t* title = btrcWinControlText(control->handle);
				HGDIOBJ previous = SelectObject(draw->hdc, btrcWinControlFont(control));
				SetBkMode(draw->hdc, TRANSPARENT);
				SetTextColor(draw->hdc, fg);
				RECT text = client;
				text.left += layout.margin;
				text.right -= layout.inset;
				bool left = (GetWindowLongPtrW(control->handle, GWL_STYLE) & BS_LEFT) != 0;
				if (title != NULL) { DrawTextW(draw->hdc, title, -1, &text, DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | DT_END_ELLIPSIS | (left ? DT_LEFT : DT_CENTER)); }
				SelectObject(draw->hdc, previous);
				free(title);
				if (control->shapes.count > 0) {
					btrcWinDrawShapes(control, draw->hdc, &client, layout.x, layout.y, layout.scale, fg);
				}
			}
			*result = CDRF_SKIPDEFAULT;
			return true;
		}
		if (draw->dwDrawStage == CDDS_PREPAINT && control->shapes.count > 0) { *result = CDRF_NOTIFYPOSTPAINT; return true; }
		if (draw->dwDrawStage == CDDS_POSTPAINT && control->shapes.count > 0) {
			RECT client = draw->rc;
			WinButtonLayout layout = winButtonLayout(control, client.right - client.left, client.bottom - client.top,
				GetWindowTextLengthW(control->handle) == 0, true);
			btrcWinDrawShapes(control, draw->hdc, &client, layout.x, layout.y, layout.scale,
				IsWindowEnabled(control->handle) ? btrcWinTextColour() : GetSysColor(COLOR_GRAYTEXT));
		}
		*result = CDRF_DODEFAULT;
		return true;
	}
	default:
		(void)window;
		return false;
	}
}

static void btrcWinSelectApplyHeight(BtrcShimControl* control, int height) {
	int edges = (int)SendMessageW(control->handle, CB_GETITEMHEIGHT, (WPARAM)-1, 0);
	RECT button;
	edges = GetWindowRect(control->handle, &button) ? button.bottom - button.top - edges : 6;
	int itemHeight = win_select_height(height, edges);
	if (itemHeight > 0) { SendMessageW(control->handle, CB_SETITEMHEIGHT, (WPARAM)-1, itemHeight); }
}

/* Every control's messages. */
static LRESULT CALLBACK btrcWinControlProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value, UINT_PTR subclass, DWORD_PTR data) {
	BtrcShimControl* control = (BtrcShimControl*)data;
	(void)subclass;
	btrcWinCount();
	if (message == WM_NCDESTROY) {
		RemoveWindowSubclass(handle, btrcWinControlProcedure, 1u);
		return DefSubclassProc(handle, message, wide, value);
	}
	bool restacked = message == WM_WINDOWPOSCHANGED && (((WINDOWPOS*)value)->flags & SWP_NOZORDER) == 0u;
	bool metrics = winControlBefore(control, message, (uint32_t)wide, restacked, message == WM_SETFONT || message == WM_THEMECHANGED);
	/* A control in a popover or a dialog is not over the window's content. */
	if (control->window != NULL && IsChild(control->window->handle, handle)) { btrcWinObserve(control->window, handle, message, wide, value); }
	if (winControlInput(control, message, (uint32_t)wide, GET_X_LPARAM(value))) { return 0; }
	if (control->kind == BTRC_WIN_BUTTON && control->transparent && (message == WM_PAINT || message == WM_ERASEBKGND)) {
		if (message == WM_PAINT) { ValidateRect(handle, NULL); return 0; }
		return 1;
	}
	LRESULT result = DefSubclassProc(handle, message, wide, value);
	winControlAfter(control, message, metrics);
	return result;
}

static BtrcShimControl* winAllocateControl(void) {
	WinNativeControl* native = calloc(1, sizeof *native);
	return native == NULL ? NULL : &native->control;
}

typedef struct WinControlClass {
	const wchar_t* name;
	DWORD style;
	DWORD extended;
} WinControlClass;

static void* winCreateHandle(const BtrcShimControl* control, const void* title, const void* hostClass) {
	static const WinControlClass classes[] = {
		[BTRC_WIN_BUTTON] = {WC_BUTTONW, WS_TABSTOP | BS_PUSHBUTTON | BS_CENTER, 0u},
		[BTRC_WIN_LABEL] = {WC_STATICW, SS_LEFTNOWORDWRAP | SS_NOPREFIX, 0u},
		[BTRC_WIN_SPINNER] = {PROGRESS_CLASSW, PBS_MARQUEE, 0u},
		[BTRC_WIN_LEVEL] = {PROGRESS_CLASSW, PBS_SMOOTH, 0u},
		[BTRC_WIN_SLIDER] = {TRACKBAR_CLASSW, WS_TABSTOP | TBS_HORZ | TBS_NOTICKS | TBS_BOTH, 0u},
		[BTRC_WIN_SELECT] = {WC_COMBOBOXW, WS_TABSTOP | WS_VSCROLL | CBS_DROPDOWNLIST | CBS_HASSTRINGS, 0u},
		[BTRC_WIN_TEXT] = {WC_EDITW, WS_TABSTOP | ES_AUTOHSCROLL, WS_EX_CLIENTEDGE},
		[BTRC_WIN_PICTURE] = {L"BtrcShimDrawn", 0u, 0u},
		[BTRC_WIN_FILL] = {L"BtrcShimDrawn", 0u, 0u},
		[BTRC_WIN_SCROLLBAR] = {WC_SCROLLBARW, SBS_HORZ, 0u},
		[BTRC_WIN_SWITCH] = {WC_BUTTONW, WS_TABSTOP | BS_AUTOCHECKBOX, 0u},
		[BTRC_WIN_SEGMENTED] = {L"BtrcShimDrawn", WS_TABSTOP, 0u},
		[BTRC_WIN_HOSTED] = {NULL, WS_CLIPCHILDREN, 0u}
	};
	WinControlClass type = classes[control->kind];
	if (control->kind == BTRC_WIN_HOSTED) { type.name = hostClass; }
	if (control->kind == BTRC_WIN_SCROLLBAR && control->vertical) { type.style = SBS_VERT; }
	return CreateWindowExW(type.extended, type.name, title == NULL ? L"" : title, WS_CHILD | WS_CLIPSIBLINGS | type.style,
		0, 0, 0, 0, btrcWinNursery, NULL, btrcWinModule(), NULL);
}

static void winAttachControl(BtrcShimControl* control, void* handle) { SetPropW(handle, L"BtrcShimControl", control); }

static void winSubclass(BtrcShimControl* control, void* handle) {
	SetWindowSubclass(handle, btrcWinControlProcedure, 1u, (DWORD_PTR)control);
}

BtrcShimControl* btrcWinControlHost(unsigned int id, const wchar_t* class, void* extension, void (*release)(void* extension)) {
	BtrcShimControl* control = winControlNew(id, BTRC_WIN_HOSTED, NULL, false, class);
	if (control == NULL) { return NULL; }
	control->extension = extension;
	((WinNativeControl*)control)->release = release;
	return control;
}

HWND btrcWinControlHandle(BtrcShimControl* control) { return control->handle; }

void* btrcWinControlExtension(BtrcShimControl* control) { return control->extension; }

void btrcWinControlPushText(BtrcShimControl* control, unsigned int type, int data, const char* text) { btrcWinControlPush(control, type, data, 0.0, text); }

void btrcWinControlPushEvent(BtrcShimControl* control, unsigned int type, int data, double value, const char* text) { btrcWinControlPush(control, type, data, value, text); }

static void winReleaseHost(BtrcShimControl* control) {
	WinNativeControl* native = (WinNativeControl*)control;
	if (native->release != NULL) { native->release(control->extension); }
}

static void winDestroyHandle(void* handle) {
	RemovePropW(handle, L"BtrcShimControl");
	RemoveWindowSubclass(handle, btrcWinControlProcedure, 1u);
	DestroyWindow(handle);
}

static void winSetToolTip(void* handle, void* title) {
	if (btrcWinToolTips == NULL) {
		if (title == NULL) { return; }
		btrcWinToolTips = CreateWindowExW(WS_EX_TOPMOST, TOOLTIPS_CLASSW, NULL, WS_POPUP | TTS_NOPREFIX | TTS_ALWAYSTIP, 0, 0, 0, 0, NULL, NULL, btrcWinModule(), NULL);
		if (btrcWinToolTips == NULL) { return; }
	}
	TOOLINFOW tool;
	memset(&tool, 0, sizeof tool);
	tool.cbSize = sizeof tool;
	tool.uFlags = TTF_IDISHWND | TTF_SUBCLASS;
	tool.hwnd = handle;
	tool.uId = (UINT_PTR)handle;
	SendMessageW(btrcWinToolTips, TTM_DELTOOLW, 0u, (LPARAM)&tool);
	if (title == NULL) { return; }
	tool.lpszText = title;
	SendMessageW(btrcWinToolTips, TTM_ADDTOOLW, 0u, (LPARAM)&tool);
}

/* Dynamic annotation (oleacc's IAccPropServices) gives a common control the
 * name and role assistive technology reads through UI Automation's proxy for
 * it, without a provider of our own. */
static const GUID btrcWinAccPropServicesClass = {0xb5f8350b, 0x0548, 0x48b1, {0xa6, 0xee, 0x88, 0xbd, 0x00, 0xb4, 0xa5, 0xe7}};
static const GUID btrcWinAccPropServicesId = {0x6e26e776, 0x04f0, 0x495d, {0x80, 0xe4, 0x33, 0x30, 0x35, 0x2e, 0x31, 0x69}};
static const GUID btrcWinAccName = {0x608d3df8, 0x8128, 0x4aa7, {0xa4, 0x28, 0xf5, 0x5e, 0x49, 0x26, 0x72, 0x91}};
static const GUID btrcWinAccRole = {0xcb905ff2, 0x7bd1, 0x4c05, {0xb3, 0xc8, 0xe6, 0xc2, 0x41, 0x36, 0x4d, 0x70}};

static IAccPropServices* btrcWinAnnotations(void) {
	static IAccPropServices* services;
	static bool tried;
	if (!tried) {
		tried = true;
		/* The UI thread is a single-threaded apartment; another kind keeps its own. */
		HRESULT started = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
		(void)started;
		if (FAILED(CoCreateInstance(&btrcWinAccPropServicesClass, NULL, CLSCTX_INPROC_SERVER, &btrcWinAccPropServicesId, (void**)&services))) { services = NULL; }
	}
	return services;
}

/* Publishes what the control says of itself: its label as its name, and a
 * picture's role, which a window of our own class does not have. */
static void btrcWinAnnounce(BtrcShimControl* control) {
	IAccPropServices* services = btrcWinAnnotations();
	if (services == NULL) { return; }
	MSAAPROPID name = btrcWinAccName;
	if (control->accessibleLabel != NULL) { IAccPropServices_SetHwndPropStr(services, control->handle, (DWORD)OBJID_CLIENT, CHILDID_SELF, name, control->accessibleLabel); }
	else { IAccPropServices_ClearHwndProps(services, control->handle, (DWORD)OBJID_CLIENT, CHILDID_SELF, &name, 1); }
	if (control->kind == BTRC_WIN_PICTURE) {
		VARIANT role;
		memset(&role, 0, sizeof role);
		role.vt = VT_I4;
		role.lVal = ROLE_SYSTEM_GRAPHIC;
		IAccPropServices_SetHwndProp(services, control->handle, (DWORD)OBJID_CLIENT, CHILDID_SELF, btrcWinAccRole, role);
	}
}

static void btrcWinForget(BtrcShimControl* control) {
	IAccPropServices* services = control->accessibleLabel != NULL || control->kind == BTRC_WIN_PICTURE ? btrcWinAnnotations() : NULL;
	if (services == NULL) { return; }
	MSAAPROPID properties[2] = {btrcWinAccName, btrcWinAccRole};
	IAccPropServices_ClearHwndProps(services, control->handle, (DWORD)OBJID_CLIENT, CHILDID_SELF, properties, 2);
}

static BOOL CALLBACK btrcWinRescale(HWND handle, LPARAM unused) {
	(void)unused;
	BtrcShimControl* control = btrcWinControlOf(handle);
	if (control != NULL && control->handle == handle) {
		winControlRescale(control);
	}
	return TRUE;
}

/* Each control in the window, in hosts too, in the font of the window's
 * new DPI. */
void btrcWinControlsRescaled(BtrcShimWindow* window) { EnumChildWindows(window->handle, btrcWinRescale, 0); }

static BOOL CALLBACK btrcWinRestyle(HWND handle, LPARAM unused) {
	(void)unused;
	BtrcShimControl* control = btrcWinControlOf(handle);
	if (control != NULL && control->handle == handle) {
		btrcWinLookControl(handle, btrcWinControlTheme(control), btrcWinIsDark());
		/* A hosted window restyles what it hosts itself. */
		if (control->kind == BTRC_WIN_HOSTED) { SendMessageW(handle, WM_THEMECHANGED, 0u, 0); }
		InvalidateRect(handle, NULL, TRUE);
	}
	return TRUE;
}

/* Every control, placed or not, in the visual style of the appearance now. */
void btrcWinControlsRestyled(void) {
	if (btrcWinNursery != NULL) { EnumChildWindows(btrcWinNursery, btrcWinRestyle, 0); }
	for (BtrcShimWindow* window = btrcWinFirstWindow(); window != NULL; window = window->next) { EnumChildWindows(window->handle, btrcWinRestyle, 0); }
}

static int winButtonHeight(void* handle) {
	SIZE ideal = {0, 0};
	SendMessageW(handle, BCM_GETIDEALSIZE, 0u, (LPARAM)&ideal);
	return ideal.cy;
}

static int winScrollThickness(bool vertical) {
	return GetSystemMetrics(vertical ? SM_CXVSCROLL : SM_CYHSCROLL);
}

static int winMeasureLabel(BtrcShimControl* control, const void* label, int width, int* height) {
	const wchar_t* sample = control->kind == BTRC_WIN_TEXT || control->kind == BTRC_WIN_SELECT ? L"Mg" : L"";
	SIZE size = btrcWinMeasure(control, label == NULL ? sample : label, width);
	*height = size.cy;
	return size.cx;
}

void btrcWinControlSetAdopt(BtrcShimControl* control, void (*adopt)(BtrcShimControl* control, BtrcShimWindow* window), bool containsHosts) {
	((WinNativeControl*)control)->adopt = adopt;
	control->containsHosts = containsHosts;
}

void btrcWinControlAdopt(BtrcShimControl* control, BtrcShimWindow* window) {
	control->window = window;
	WinNativeControl* native = (WinNativeControl*)control;
	if (native->adopt != NULL) { native->adopt(control, window); }
}

BtrcShimWindow* btrcWinControlWindow(BtrcShimControl* control) { return control->window; }

unsigned int btrcWinControlId(BtrcShimControl* control) { return control->id; }

void btrcWinPlacementAdopt(BtrcWinPlacement* placement, BtrcShimWindow* window) {
	winPlacementAdopt(placement, window);
}

void btrcWinPlacementBegin(BtrcWinPlacement* placement) {
	winPlacementBegin(placement);
}

void btrcWinPlacementPlace(BtrcWinPlacement* placement, BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	winPlacementPlace(placement, control, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcWinPlacementHole(BtrcWinPlacement* placement, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	winPlacementHole(placement, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

static void winRaiseToolbar(void* window, void* toolbar) {
	if (GetWindow(window, GW_CHILD) != toolbar) {
		SetWindowPos(toolbar, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
	}
}

/* The holes placed in hosts below `handle`, and in `handle` itself when it
 * is one, in its client coordinates; NULL when there are none. */
typedef struct BtrcWinHoleSearch {
	HWND top;
	HRGN region;
} BtrcWinHoleSearch;

static void btrcWinAddHoles(BtrcWinHoleSearch* search, HWND handle) {
	const BtrcWinPlacement* placement = GetPropW(handle, L"BtrcWinPlacement");
	if (placement == NULL || placement->holeCount == 0) { return; }
	/* A host needs its region before it is shown. Only hidden descendants
	 * such as an inactive tab suppress their holes inside that region. */
	for (HWND at = handle; at != search->top && at != NULL; at = GetParent(at)) {
		if (!(GetWindowLongPtrW(at, GWL_STYLE) & WS_VISIBLE)) { return; }
	}
	for (int index = 0; index < placement->holeCount; index++) {
		RECT area = placement->holes[index].area;
		MapWindowPoints(handle, search->top, (POINT*)&area, 2u);
		HRGN hole = CreateRectRgnIndirect(&area);
		if (search->region == NULL) { search->region = hole; continue; }
		CombineRgn(search->region, search->region, hole, RGN_OR);
		DeleteObject(hole);
	}
}

static BOOL CALLBACK btrcWinFindHoles(HWND handle, LPARAM data) {
	btrcWinAddHoles((BtrcWinHoleSearch*)data, handle);
	return TRUE;
}

static HRGN btrcWinHolesBelow(HWND handle) {
	BtrcWinHoleSearch search = {handle, NULL};
	btrcWinAddHoles(&search, handle);
	EnumChildWindows(handle, btrcWinFindHoles, (LPARAM)&search);
	return search.region;
}

static void* winBeginRegion(const WinRect* local, int width, int height, int corner) {
	HRGN region = CreateRectRgn(local->left, local->top, local->right, local->bottom);
	if (region != NULL && corner > 0) {
		HRGN rounded = CreateRoundRectRgn(0, 0, width + 1, height + 1, corner, corner);
		CombineRgn(region, region, rounded, RGN_AND);
		DeleteObject(rounded);
	}
	return region;
}

static void winCutRegion(void* region, const WinRect* area) {
	HRGN cut = CreateRectRgn(area->left, area->top, area->right, area->bottom);
	CombineRgn(region, region, cut, RGN_DIFF);
	DeleteObject(cut);
}

static void winCutDescendants(void* region, void* handle) {
	HRGN inner = btrcWinHolesBelow(handle);
	if (inner == NULL) { return; }
	CombineRgn(region, region, inner, RGN_DIFF);
	DeleteObject(inner);
}

static bool winInstallRegion(void* handle, void* region) { return SetWindowRgn(handle, region, TRUE) != 0; }

/* After the holes in a host changed: the host and each window above it up
 * to the top-level one leave out the holes below them. A placed control
 * keeps the region its placement gives it besides. */
void btrcWinReshapeAbove(HWND handle) {
	for (HWND at = handle; at != NULL && (GetWindowLongPtrW(at, GWL_STYLE) & WS_CHILD) != 0; at = GetParent(at)) {
		BtrcShimControl* control = btrcWinControlOf(at);
		if (control != NULL && control->handle == at && control->placement != NULL) {
			control->shapeValid = false;
			if (control->placed) { btrcWinShape(control->placement, control); }
			continue;
		}
		HRGN holes = btrcWinHolesBelow(at);
		if (holes == NULL) {
			SetWindowRgn(at, NULL, TRUE);
			continue;
		}
		RECT client;
		GetClientRect(at, &client);
		HRGN region = CreateRectRgnIndirect(&client);
		CombineRgn(region, region, holes, RGN_DIFF);
		DeleteObject(holes);
		SetWindowRgn(at, region, TRUE);
	}
}

static bool winPosition(void** batch, const BtrcShimControl* control, void* above, bool restack) {
	const WinPosition* plan = &control->position;
	UINT flags = SWP_NOACTIVATE | (restack ? 0u : SWP_NOZORDER);
	if (!plan->move) { flags |= SWP_NOMOVE; }
	if (!plan->resize) { flags |= SWP_NOSIZE; }
	if (*batch != NULL) {
		*batch = DeferWindowPos(*batch, control->handle, above, control->frame.left, control->frame.top, plan->width, plan->windowHeight, flags);
		return *batch != NULL;
	}
	return SetWindowPos(control->handle, above, control->frame.left, control->frame.top, plan->width, plan->windowHeight, flags) != 0;
}

static void winControlVisible(void* handle, bool visible) {
	ShowWindow(handle, visible ? SW_SHOWNA : SW_HIDE);
	if (!visible) { SetParent(handle, btrcWinNursery); }
}

static void* winSiblingAbove(void* handle) { return GetWindow(handle, GW_HWNDPREV); }

void btrcWinPlacementEnd(BtrcWinPlacement* placement) { winPlacementEnd(placement); }

static void winRedrawEnabled(void* handle, bool enabled) {
	SendMessageW(handle, WM_SETREDRAW, enabled ? TRUE : FALSE, 0);
}

static void winRedrawAll(void* handle) {
	RedrawWindow(handle, NULL, NULL, RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_ERASE);
}

static bool winReadFrame(void* window, void* handle, WinRect* frame, WinRect* client) {
	RECT area, bounds;
	if (!GetWindowRect(handle, &area) || !GetClientRect(window, &bounds)) { return false; }
	MapWindowPoints(NULL, window, (POINT*)&area, 2u);
	*frame = (WinRect){area.left, area.top, area.right, area.bottom};
	*client = (WinRect){bounds.left, bounds.top, bounds.right, bounds.bottom};
	return true;
}

static RECT nativeRect(WinRect rect) { return (RECT){rect.left, rect.top, rect.right, rect.bottom}; }

bool btrcWinEachPlacedControl(BtrcShimWindow* window, bool (*each)(void* context, HWND handle, const RECT* frame, const RECT* visible, HRGN region), void* context) {
	WinControlCursor cursor = {.window = window};
	WinControlFrame item;
	while (winNextFrame(&cursor, &item, false)) {
		RECT frame = nativeRect(item.frame);
		RECT visible = nativeRect(item.visible);
		HRGN region = CreateRectRgn(0, 0, 0, 0);
		int kind = region == NULL ? ERROR : GetWindowRgn(item.handle, region);
		bool going = kind == NULLREGION || each(context, item.handle, &frame, &visible, kind == ERROR ? NULL : region);
		if (region != NULL) { DeleteObject(region); }
		if (!going) { return false; }
	}
	return true;
}

static bool winPrintControl(void* drawing, const WinControlFrame* item, const WinCapture* capture) {
	const WinRect* frame = &item->frame;
	HWND handle = item->handle;
	int width = frame->right - frame->left;
	int height = frame->bottom - frame->top;
	if (width <= 0 || height <= 0) { return true; }
	BITMAPINFO info;
	memset(&info, 0, sizeof info);
	info.bmiHeader.biSize = sizeof info.bmiHeader;
	info.bmiHeader.biWidth = width;
	info.bmiHeader.biHeight = -height;
	info.bmiHeader.biPlanes = 1;
	info.bmiHeader.biBitCount = 32;
	info.bmiHeader.biCompression = BI_RGB;
	void* bits = NULL;
	HBITMAP bitmap = CreateDIBSection(drawing, &info, DIB_RGB_COLORS, &bits, NULL, 0u);
	if (bitmap == NULL || bits == NULL) { return false; }
	HGDIOBJ previous = SelectObject(drawing, bitmap);
	RECT whole = {0, 0, width, height};
	FillRect(drawing, &whole, btrcWinBackgroundBrush());
	SendMessageW(handle, WM_PRINT, (WPARAM)drawing, PRF_CLIENT | PRF_NONCLIENT | PRF_ERASEBKGND | PRF_CHILDREN);
	GdiFlush();
	HRGN region = CreateRectRgn(0, 0, 0, 0);
	int kind = GetWindowRgn(handle, region);
	if (kind != NULLREGION) {
		RECT box;
		WinRect bounds;
		HRGN mask = kind == ERROR ? NULL : region;
		if (mask != NULL && GetRgnBox(region, &box) != ERROR) {
			OffsetRect(&box, frame->left, frame->top);
			bounds = (WinRect){box.left, box.top, box.right, box.bottom};
			if (kind == SIMPLEREGION) { mask = NULL; }
		} else {
			bounds = item->visible;
		}
		win_blit(capture->pixels, capture->width, capture->height, bits, frame, &item->visible, &bounds, mask);
	}
	DeleteObject(region);
	SelectObject(drawing, previous);
	DeleteObject(bitmap);
	return true;
}

static void winButtonCenter(void* handle, bool centered) {
	LONG_PTR style = GetWindowLongPtrW(handle, GWL_STYLE) & ~(LONG_PTR)(BS_CENTER | BS_LEFT);
	SetWindowLongPtrW(handle, GWL_STYLE, style | (centered ? BS_CENTER : BS_LEFT));
}

static void winButtonMargin(void* handle, int margin) {
	RECT inset = {margin, 0, 0, 0};
	SendMessageW(handle, BCM_SETTEXTMARGIN, 0u, (LPARAM)&inset);
}

static void winSetButtonState(void* handle, bool selected) {
	SendMessageW(handle, BM_SETSTATE, selected ? TRUE : FALSE, 0);
}

static void winLabelStyle(void* handle, int alignment, bool wrapping) {
	LONG_PTR set = alignment == 1 ? SS_CENTER : alignment == 2 ? SS_RIGHT : wrapping ? SS_LEFT : SS_LEFTNOWORDWRAP;
	LONG_PTR style = GetWindowLongPtrW(handle, GWL_STYLE);
	SetWindowLongPtrW(handle, GWL_STYLE, (style & ~(LONG_PTR)SS_TYPEMASK) | set);
	winInvalidate(handle);
}

static void winSpinnerRun(void* handle, bool running, int interval) {
	SendMessageW(handle, PBM_SETMARQUEE, running ? TRUE : FALSE, interval);
}

typedef HRESULT(WINAPI* BtrcSetWindowThemeFn)(HWND, LPCWSTR, LPCWSTR);

static void btrcWinSetTheme(HWND handle, LPCWSTR subApp, LPCWSTR subId) {
	static bool lookedUp;
	static BtrcSetWindowThemeFn fn;
	if (!lookedUp) {
		lookedUp = true;
		HMODULE uxtheme = LoadLibraryW(L"uxtheme.dll");
		if (uxtheme != NULL) {
			FARPROC proc = GetProcAddress(uxtheme, "SetWindowTheme");
			if (proc != NULL) { memcpy(&fn, &proc, sizeof fn); }
		}
	}
	if (fn != NULL) { fn(handle, subApp, subId); }
}

static void winSpinnerColor(void* handle, bool custom, uint32_t color) {
	const wchar_t* theme = custom ? L"" : NULL;
	btrcWinSetTheme(handle, theme, theme);
	SendMessageW(handle, PBM_SETBARCOLOR, 0u, (LPARAM)(custom ? color : CLR_DEFAULT));
}

static void winSetRange(void* handle, bool slider, int range) {
	if (slider) {
		SendMessageW(handle, TBM_SETRANGEMIN, FALSE, 0);
		SendMessageW(handle, TBM_SETRANGEMAX, FALSE, range);
	} else {
		SendMessageW(handle, PBM_SETRANGE32, 0u, range);
	}
}

static void winSetLevel(void* handle, int position, bool warning, bool critical) {
	SendMessageW(handle, PBM_SETSTATE, critical ? PBST_ERROR : warning ? PBST_PAUSED : PBST_NORMAL, 0);
	SendMessageW(handle, PBM_SETPOS, (WPARAM)position, 0);
}

static void winMenuClear(void* handle) { SendMessageW(handle, CB_RESETCONTENT, 0u, 0); }

static bool winMenuAdd(void* handle, void* label) {
	return SendMessageW(handle, CB_ADDSTRING, 0u, (LPARAM)label) >= 0;
}

static void winMenuShow(void* handle, int index, void* cue, bool available) {
	winMenuSelect(handle, index);
	if (cue != NULL) { SendMessageW(handle, CB_SETCUEBANNER, 0u, (LPARAM)cue); }
	EnableWindow(handle, available);
}

static void winDismissMenu(void* handle) { SendMessageW(handle, CB_SHOWDROPDOWN, FALSE, 0); }

static int winMenuWidth(BtrcShimControl* control, int index) {
	wchar_t item[512];
	LRESULT length = SendMessageW(control->handle, CB_GETLBTEXTLEN, (WPARAM)index, 0);
	if (length < 0 || (size_t)length >= sizeof item / sizeof *item) { return 0; }
	if (SendMessageW(control->handle, CB_GETLBTEXT, (WPARAM)index, (LPARAM)item) < 0) { return 0; }
	return btrcWinMeasure(control, item, 0).cx;
}

static bool winDifferentText(const void* text, const void* present) {
	return wcscmp(text, present) != 0;
}

static void winApplyText(void* handle, void* text) {
	SetWindowTextW(handle, text);
	int length = GetWindowTextLengthW(handle);
	SendMessageW(handle, EM_SETSEL, (WPARAM)length, length);
}

static void winSetCue(void* handle, void* text) {
	SendMessageW(handle, EM_SETCUEBANNER, TRUE, (LPARAM)text);
}

static void winReadSelection(void* handle, WinTextSelection* selection) {
	DWORD first = 0u, end = 0u;
	SendMessageW(handle, EM_GETSEL, (WPARAM)&first, (LPARAM)&end);
	selection->first = first;
	selection->end = end;
}

static void winWriteSelection(void* handle, const WinTextSelection* selection) {
	SendMessageW(handle, EM_SETSEL, (WPARAM)selection->first, (LPARAM)selection->end);
}

static void* winCreateEdit(void* old, int alignment, bool borderless, const void* text) {
	HWND parent = GetParent(old);
	RECT rect = {0};
	GetWindowRect(old, &rect);
	if (parent != NULL) { MapWindowPoints(NULL, parent, (POINT*)&rect, 2); }
	DWORD alignStyle = alignment == 1 ? ES_CENTER : (alignment == 2 ? ES_RIGHT : ES_LEFT);
	DWORD style = WS_CHILD | WS_CLIPSIBLINGS | WS_TABSTOP | ES_AUTOHSCROLL | alignStyle;
	return CreateWindowExW(borderless ? 0u : WS_EX_CLIENTEDGE, WC_EDITW, text, style,
		rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top,
		parent != NULL ? parent : btrcWinNursery, NULL, btrcWinModule(), NULL);
}

static void winSetBorderless(void* handle, bool borderless) {
	LONG_PTR ex = GetWindowLongPtrW(handle, GWL_EXSTYLE);
	if (borderless) { ex &= ~(LONG_PTR)WS_EX_CLIENTEDGE; }
	else { ex |= (LONG_PTR)WS_EX_CLIENTEDGE; }
	SetWindowLongPtrW(handle, GWL_EXSTYLE, ex);
	SetWindowPos(handle, NULL, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
	InvalidateRect(handle, NULL, TRUE);
}

static void winSetScroll(void* handle, int last, uint32_t page, int position) {
	SCROLLINFO info = {0};
	info.cbSize = sizeof info;
	info.fMask = SIF_RANGE | SIF_PAGE | SIF_POS;
	info.nMax = last;
	info.nPage = (UINT)page;
	info.nPos = position;
	SetScrollInfo(handle, SB_CTL, &info, TRUE);
}

static void winSetCheck(void* handle, bool checked) {
	SendMessageW(handle, BM_SETCHECK, (WPARAM)(checked ? BST_CHECKED : BST_UNCHECKED), 0);
}
