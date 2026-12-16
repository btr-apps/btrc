/* The Win32 toolkit's composite views; ../Shim/ShimViews.h is the contract
 * (docs/design/native-and-themed-ui.md, 8.7 and 8.8).
 *
 * A host is a child window with a placement of its own
 * (Win32Controls.c), so BTRC places controls in it as in a window. A
 * toolbar and a split view are children of their window that follow its
 * size; a table and a tab view are controls BTRC places. A popover and a
 * dialog are top-level windows owned by their window. Holes placed in a
 * host are left out of the host and of every window above it, so the
 * drawn content beneath shows there. Symbols are glyphs of Segoe Fluent
 * Icons, or Segoe MDL2 Assets on Windows 10. */
#include "../Shim/ShimBuiltinNames.h"
#include "../Shim/ShimViews.h"
#include "Win32ShimPrivate.h"

#include <dwmapi.h>
#include <stdio.h>
#include <wchar.h>
#include <windowsx.h>

enum { VIEW_HOST = 1, VIEW_TOOLBAR, VIEW_SPLIT, VIEW_TABLE, VIEW_DIALOG, VIEW_TABS };

#define HOST_CLASS L"BtrcShimHost"
#define VIEW_CLASS L"BtrcShimView"
#define FRAME_CLASS L"BtrcShimFrame"
#define VIEW_PROPERTY L"BtrcWinView"

/* What every view's state begins with, found from its windows through
 * VIEW_PROPERTY. */
typedef struct View {
	int kind;
	BtrcShimControl* control;
} View;

static View* viewOf(HWND handle) { return handle == NULL ? NULL : GetPropW(handle, VIEW_PROPERTY); }

static View* viewOfControl(BtrcShimControl* control, int kind) {
	View* view = control == NULL ? NULL : viewOf(btrcWinControlHandle(control));
	return view != NULL && view->kind == kind ? view : NULL;
}

static void push(BtrcShimWindow* window, unsigned int control, unsigned int type, int data1, int data2, double x, double y, int down, const char* text) {
	BtrcShimEvent event;
	memset(&event, 0, sizeof event);
	event.type = type;
	event.window = window == NULL ? 0u : window->id;
	event.control = control;
	event.data1 = data1;
	event.data2 = data2;
	event.x = (float)x;
	event.y = (float)y;
	event.down = down;
	btrcWinPush(&event, text);
}

static void pushFrame(BtrcShimWindow* window, unsigned int control, int part, int exposed, double width, double height, double originX, double originY) {
	BtrcShimEvent event;
	memset(&event, 0, sizeof event);
	event.type = BTRC_SHIM_EVENT_HOST_RESIZED;
	event.window = window == NULL ? 0u : window->id;
	event.control = control;
	event.data1 = part;
	event.data2 = exposed;
	event.x = (float)width;
	event.y = (float)height;
	event.wheelX = (float)originX;
	event.wheelY = (float)originY;
	btrcWinPush(&event, NULL);
}

static int pixels(HWND handle, double points) { return (int)(points * btrcWinScale(handle) + 0.5); }

static COLORREF textColour(void) { return btrcWinIsDark() ? RGB(240, 240, 240) : GetSysColor(COLOR_BTNTEXT); }

static COLORREF lineColour(void) { return btrcWinIsDark() ? RGB(64, 64, 68) : RGB(218, 218, 222); }

static void setFont(HWND handle) { SendMessageW(handle, WM_SETFONT, (WPARAM)btrcWinLookDefaultFont(GetDpiForWindow(handle) == 0u ? 96u : GetDpiForWindow(handle)), FALSE); }

static wchar_t* copyWide(const char* text) { return btrcWinWide(text == NULL ? "" : text); }

/* ---- Symbols ------------------------------------------------------------ */

/* BTRC's symbol names (Library.UI.Icons.IconSymbols: each symbol's own
 * name, its SF Symbols name and its Material name) and their code points
 * in Segoe Fluent Icons. */
static const struct {
	const char* name;
	unsigned int code;
} glyphNames[] = {
	{"add", 0xE710}, {"arrow.clockwise", 0xE72C}, {"arrow.down.to.line", 0xE896}, {"arrow.up.left.and.arrow.down.right", 0xE740},
	{"arrow.up.to.line", 0xE898}, {"arrow.uturn.backward", 0xE7A7}, {"arrow.uturn.forward", 0xE7A6}, {"backward.end.fill", 0xE892}, {"bell", 0xEA8F},
	{"calendar", 0xE787}, {"calendar_today", 0xE787}, {"check", 0xE73E}, {"checkmark", 0xE73E}, {"chevron-down", 0xE70D}, {"chevron-left", 0xE76B},
	{"chevron-right", 0xE76C}, {"chevron-up", 0xE70E}, {"chevron.down", 0xE70D}, {"chevron.left", 0xE76B}, {"chevron.right", 0xE76C},
	{"chevron.up", 0xE70E}, {"chevron_left", 0xE76B}, {"chevron_right", 0xE76C}, {"clock", 0xE917}, {"close", 0xE711}, {"content_copy", 0xE8C8},
	{"copy", 0xE8C8}, {"dark_mode", 0xE708}, {"delete", 0xE74D}, {"description", 0xE8A5}, {"desktop_windows", 0xE7F4}, {"display", 0xE7F4},
	{"doc", 0xE8A5}, {"doc.on.doc", 0xE8C8}, {"dock_to_right", 0xE90C}, {"document", 0xE8A5}, {"download", 0xE896}, {"edit", 0xE70F},
	{"ellipsis", 0xE712}, {"error", 0xE783}, {"exclamationmark.triangle", 0xE7BA}, {"expand_less", 0xE70E}, {"expand_more", 0xE70D}, {"eye", 0xE890},
	{"favorite", 0xEB51}, {"fiber_manual_record", 0xE7C8}, {"filter", 0xE71C}, {"filter_list", 0xE71C}, {"folder", 0xE8B7},
	{"forward.end.fill", 0xE893}, {"fullscreen", 0xE740}, {"gearshape", 0xE713}, {"globe", 0xE774}, {"heart", 0xEB51}, {"help", 0xE897},
	{"home", 0xE80F}, {"house", 0xE80F}, {"image", 0xE91B}, {"info", 0xE946}, {"info.circle", 0xE946}, {"language", 0xE774}, {"light_mode", 0xE706},
	{"line.3.horizontal", 0xE700}, {"line.3.horizontal.decrease", 0xE71C}, {"link", 0xE71B}, {"lock", 0xE72E}, {"magnifyingglass", 0xE721},
	{"menu", 0xE700}, {"mic", 0xE720}, {"microphone", 0xE720}, {"minus", 0xE738}, {"minus.magnifyingglass", 0xE71F}, {"moon", 0xE708}, {"more", 0xE712},
	{"more_horiz", 0xE712}, {"music", 0xEC4F}, {"music.note", 0xEC4F}, {"music_note", 0xEC4F}, {"mute", 0xE74F}, {"notifications", 0xEA8F},
	{"pause", 0xE769}, {"pause.fill", 0xE769}, {"pencil", 0xE70F}, {"person", 0xE77B}, {"photo", 0xE91B}, {"play", 0xE768}, {"play.fill", 0xE768},
	{"play_arrow", 0xE768}, {"plus", 0xE710}, {"plus.magnifyingglass", 0xE8A3}, {"questionmark.circle", 0xE897}, {"record", 0xE7C8},
	{"record.circle", 0xE7C8}, {"redo", 0xE7A6}, {"refresh", 0xE72C}, {"remove", 0xE738}, {"repeat", 0xE8EE}, {"schedule", 0xE917}, {"search", 0xE721},
	{"settings", 0xE713}, {"share", 0xE72D}, {"shield", 0xEA18}, {"sidebar", 0xE90C}, {"sidebar.left", 0xE90C}, {"skip-back", 0xE892},
	{"skip-forward", 0xE893}, {"skip_next", 0xE893}, {"skip_previous", 0xE892}, {"slider.horizontal.3", 0xE9E9}, {"sliders", 0xE9E9},
	{"speaker.slash", 0xE74F}, {"speaker.wave.2", 0xE767}, {"square.and.arrow.up", 0xE72D}, {"star", 0xE734}, {"star.fill", 0xE734}, {"stop", 0xE71A},
	{"stop.fill", 0xE71A}, {"sun", 0xE706}, {"sun.max", 0xE706}, {"terminal", 0xE756}, {"trash", 0xE74D}, {"tune", 0xE9E9}, {"undo", 0xE7A7},
	{"upload", 0xE898}, {"visibility", 0xE890}, {"volume", 0xE767}, {"volume_off", 0xE74F}, {"volume_up", 0xE767}, {"warning", 0xE7BA},
	{"xmark", 0xE711}, {"xmark.circle", 0xE783}, {"zoom-in", 0xE8A3}, {"zoom-out", 0xE71F}, {"zoom_in", 0xE8A3}, {"zoom_out", 0xE71F}
};

enum { GLYPH_CHECKBOX = 0xE739, GLYPH_CHECKED = 0xE73A, GLYPH_COLLAPSED = 0xE76C, GLYPH_EXPANDED = 0xE70D, GLYPH_CLOSE = 0xE711 };

static unsigned int glyphCode(const char* symbol) {
	if (symbol == NULL || symbol[0] == '\0') { return 0u; }
	for (size_t index = 0; index < sizeof glyphNames / sizeof glyphNames[0]; index++) {
		if (strcmp(glyphNames[index].name, symbol) == 0) { return glyphNames[index].code; }
	}
	return 0u;
}

/* The symbol font at a height in pixels: Segoe Fluent Icons, else Segoe
 * MDL2 Assets; NULL when neither is installed. The caller owns it. */
static HFONT glyphFont(int height) {
	static const wchar_t* const faces[] = {L"Segoe Fluent Icons", L"Segoe MDL2 Assets"};
	for (int index = 0; index < 2; index++) {
		HFONT font = CreateFontW(-height, 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, ANTIALIASED_QUALITY, DEFAULT_PITCH, faces[index]);
		if (font == NULL) { continue; }
		HDC screen = GetDC(NULL);
		HGDIOBJ previous = SelectObject(screen, font);
		wchar_t face[LF_FACESIZE];
		int length = GetTextFaceW(screen, LF_FACESIZE, face);
		SelectObject(screen, previous);
		ReleaseDC(NULL, screen);
		if (length > 0 && lstrcmpiW(face, faces[index]) == 0) { return font; }
		DeleteObject(font);
	}
	return NULL;
}

/* A glyph as a square 32-bit bitmap with premultiplied alpha, in a colour. */
static HBITMAP glyphBitmap(unsigned int code, int side, COLORREF colour) {
	HFONT font = glyphFont(side);
	if (font == NULL) { return NULL; }
	BITMAPINFO info;
	memset(&info, 0, sizeof info);
	info.bmiHeader.biSize = sizeof info.bmiHeader;
	info.bmiHeader.biWidth = side;
	info.bmiHeader.biHeight = -side;
	info.bmiHeader.biPlanes = 1;
	info.bmiHeader.biBitCount = 32;
	info.bmiHeader.biCompression = BI_RGB;
	void* bits = NULL;
	HDC drawing = CreateCompatibleDC(NULL);
	HBITMAP bitmap = drawing == NULL ? NULL : CreateDIBSection(drawing, &info, DIB_RGB_COLORS, &bits, NULL, 0u);
	if (bitmap == NULL || bits == NULL) {
		if (bitmap != NULL) { DeleteObject(bitmap); }
		if (drawing != NULL) { DeleteDC(drawing); }
		DeleteObject(font);
		return NULL;
	}
	memset(bits, 0, (size_t)side * (size_t)side * 4u);
	HGDIOBJ previousBitmap = SelectObject(drawing, bitmap);
	HGDIOBJ previousFont = SelectObject(drawing, font);
	SetBkMode(drawing, TRANSPARENT);
	SetTextColor(drawing, RGB(255, 255, 255));
	wchar_t text[2] = {(wchar_t)code, L'\0'};
	RECT area = {0, 0, side, side};
	DrawTextW(drawing, text, 1, &area, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);
	GdiFlush();
	unsigned char* pixel = bits;
	for (int index = 0; index < side * side; index++, pixel += 4) {
		unsigned int cover = pixel[0] > pixel[1] ? pixel[0] : pixel[1];
		cover = pixel[2] > cover ? pixel[2] : cover;
		pixel[0] = (unsigned char)(GetBValue(colour) * cover / 255u);
		pixel[1] = (unsigned char)(GetGValue(colour) * cover / 255u);
		pixel[2] = (unsigned char)(GetRValue(colour) * cover / 255u);
		pixel[3] = (unsigned char)cover;
	}
	SelectObject(drawing, previousFont);
	SelectObject(drawing, previousBitmap);
	DeleteDC(drawing);
	DeleteObject(font);
	return bitmap;
}

/* A view's glyphs: an image list in the text colour at its window's DPI,
 * one image per code point asked for. */
typedef struct Glyphs {
	HIMAGELIST list;
	int side;
	int count;
	unsigned int codes[96];
} Glyphs;

static bool glyphsInit(Glyphs* glyphs, HWND owner) {
	glyphs->side = pixels(owner, 16.0);
	glyphs->list = ImageList_Create(glyphs->side, glyphs->side, ILC_COLOR32, 8, 8);
	return glyphs->list != NULL;
}

static int glyphAdd(Glyphs* glyphs, unsigned int code) {
	if (code == 0u || glyphs->list == NULL) { return -1; }
	for (int index = 0; index < glyphs->count; index++) {
		if (glyphs->codes[index] == code) { return index; }
	}
	if (glyphs->count == (int)(sizeof glyphs->codes / sizeof glyphs->codes[0])) { return -1; }
	HBITMAP bitmap = glyphBitmap(code, glyphs->side, textColour());
	if (bitmap == NULL) { return -1; }
	int index = ImageList_Add(glyphs->list, bitmap, NULL);
	DeleteObject(bitmap);
	if (index != glyphs->count) { return -1; }
	glyphs->codes[glyphs->count++] = code;
	return index;
}

static int glyphIndex(Glyphs* glyphs, const char* symbol) { return glyphAdd(glyphs, glyphCode(symbol)); }

/* The same images again after the appearance or the DPI changed. */
static void glyphsRedraw(Glyphs* glyphs, HWND owner) {
	if (glyphs->list == NULL) { return; }
	glyphs->side = pixels(owner, 16.0);
	ImageList_SetIconSize(glyphs->list, glyphs->side, glyphs->side);
	int count = glyphs->count;
	glyphs->count = 0;
	for (int index = 0; index < count; index++) {
		HBITMAP bitmap = glyphBitmap(glyphs->codes[index], glyphs->side, textColour());
		if (bitmap == NULL || ImageList_Add(glyphs->list, bitmap, NULL) != index) {
			if (bitmap != NULL) { DeleteObject(bitmap); }
			break;
		}
		DeleteObject(bitmap);
		glyphs->count = index + 1;
	}
}

static void glyphsFree(Glyphs* glyphs) {
	if (glyphs->list != NULL) { ImageList_Destroy(glyphs->list); }
	glyphs->list = NULL;
	glyphs->count = 0;
}

/* ---- Hosts -------------------------------------------------------------- */

typedef struct Host {
	View head;
	BtrcWinPlacement placement;
	/* The view the host belongs to, and its pane or tab. */
	unsigned int view;
	int part;
	/* The size, origin and exposure last reported, and the holes last cut out. */
	int width;
	int height;
	double frameX;
	double frameY;
	int exposed;
	bool reported;
	unsigned long holes;
	/* A popover: its window, its size in points, where it shows, and
	 * whether it is shown. */
	HWND frame;
	double popoverWidth;
	double popoverHeight;
	BtrcShimWindow* owner;
	bool shown;
	bool closing;
} Host;

static Host* hostOf(BtrcShimControl* control) { return (Host*)viewOfControl(control, VIEW_HOST); }

static bool hostResolveFrame(Host* host, int width, int height, HWND* reference, int* exposed);
static void hostReportFrame(Host* host);

static void hostAdopt(BtrcShimControl* control, BtrcShimWindow* window) {
	Host* host = hostOf(control);
	if (host == NULL) { return; }
	btrcWinPlacementAdopt(&host->placement, window);
	if (window == NULL) { host->reported = false; return; }
	hostReportFrame(host);
}

static void hostRelease(void* extension) {
	Host* host = extension;
	HWND handle = host->placement.parent;
	/* Its controls go back to the nursery before its window goes. */
	btrcWinPlacementBegin(&host->placement);
	btrcWinPlacementEnd(&host->placement);
	free(host->placement.holes);
	RemovePropW(handle, VIEW_PROPERTY);
	RemovePropW(handle, L"BtrcWinPlacement");
	if (host->frame != NULL) {
		SetParent(handle, btrcWinNurseryWindow());
		RemovePropW(host->frame, VIEW_PROPERTY);
		DestroyWindow(host->frame);
	}
	free(host);
}

static BtrcShimControl* hostNew(unsigned int id, unsigned int view, int part) {
	Host* host = calloc(1, sizeof *host);
	if (host == NULL) { return NULL; }
	host->head.kind = VIEW_HOST;
	host->view = view;
	host->part = part;
	BtrcShimControl* control = btrcWinControlHost(id, HOST_CLASS, host, hostRelease);
	if (control == NULL) {
		free(host);
		return NULL;
	}
	host->head.control = control;
	HWND handle = btrcWinControlHandle(control);
	host->placement.parent = handle;
	SetPropW(handle, L"BtrcWinPlacement", &host->placement);
	SetPropW(handle, VIEW_PROPERTY, host);
	/* Tab moves through the controls inside it. */
	SetWindowLongPtrW(handle, GWL_EXSTYLE, GetWindowLongPtrW(handle, GWL_EXSTYLE) | WS_EX_CONTROLPARENT);
	btrcWinControlSetAdopt(control, hostAdopt, true);
	return control;
}

static void hostReportFrame(Host* host) {
	if (host == NULL || host->placement.window == NULL) { return; }
	HWND handle = host->placement.parent;
	RECT client;
	if (!GetClientRect(handle, &client)) { return; }
	int width = client.right;
	int height = client.bottom;
	double scale = btrcWinScale(handle);
	if (!(scale > 0.0)) { scale = 1.0; }
	HWND reference = NULL;
	int exposed = 0;
	double originX = 0.0;
	double originY = 0.0;
	if (hostResolveFrame(host, width, height, &reference, &exposed) && exposed == 1 && reference != NULL) {
		POINT origin = {0, 0};
		MapWindowPoints(handle, reference, &origin, 1u);
		originX = (double)origin.x / scale;
		originY = (double)origin.y / scale;
	}
	if (host->reported && host->width == width && host->height == height && host->frameX == originX && host->frameY == originY && host->exposed == exposed) { return; }
	host->width = width;
	host->height = height;
	host->frameX = originX;
	host->frameY = originY;
	host->exposed = exposed;
	host->reported = true;
	pushFrame(host->placement.window, host->view, host->part, exposed, (double)width / scale, (double)height / scale, originX, originY);
}

static LRESULT CALLBACK hostProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	View* view = viewOf(handle);
	Host* host = view != NULL && view->kind == VIEW_HOST ? (Host*)view : NULL;
	switch (message) {
	case WM_ERASEBKGND: {
		RECT client;
		GetClientRect(handle, &client);
		FillRect((HDC)wide, &client, btrcWinBackgroundBrush());
		return 1;
	}
	case WM_SIZE:
	case WM_MOVE:
	case WM_SHOWWINDOW:
		if (host != NULL) { hostReportFrame(host); }
		break;
	default: break;
	}
	LRESULT result = 0;
	if (host != NULL && btrcWinControlMessage(host->placement.window, handle, message, wide, value, &result)) { return result; }
	return DefWindowProcW(handle, message, wide, value);
}

static unsigned long holeShape(const BtrcWinPlacement* placement) {
	unsigned long shape = 2166136261ul ^ (unsigned long)placement->holeCount;
	for (int index = 0; index < placement->holeCount; index++) {
		const RECT* area = &placement->holes[index].area;
		const LONG parts[4] = {area->left, area->top, area->right, area->bottom};
		for (int part = 0; part < 4; part++) { shape = (shape ^ (unsigned long)parts[part]) * 16777619ul; }
	}
	return shape;
}

void btrcShimHostBeginPlacement(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host != NULL) { btrcWinPlacementBegin(&host->placement); }
}

void btrcShimHostPlace(BtrcShimControl* control, BtrcShimControl* placed, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	Host* host = hostOf(control);
	if (host == NULL || placed == NULL || placed == control) { return; }
	btrcWinPlacementPlace(&host->placement, placed, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcShimHostPlaceHole(BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	Host* host = hostOf(control);
	if (host != NULL) { btrcWinPlacementHole(&host->placement, x, y, width, height, clipX, clipY, clipWidth, clipHeight); }
}

void btrcShimHostEndPlacement(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host == NULL) { return; }
	btrcWinPlacementEnd(&host->placement);
	unsigned long shape = holeShape(&host->placement);
	if (shape != host->holes) {
		host->holes = shape;
		btrcWinReshapeAbove(host->placement.parent);
	}
}

double btrcShimHostWidth(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host == NULL) { return 0.0; }
	RECT client;
	GetClientRect(host->placement.parent, &client);
	return (double)client.right / btrcWinScale(host->placement.parent);
}

double btrcShimHostHeight(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host == NULL) { return 0.0; }
	RECT client;
	GetClientRect(host->placement.parent, &client);
	return (double)client.bottom / btrcWinScale(host->placement.parent);
}

/* ---- Toolbar ------------------------------------------------------------ */

enum { ITEM_BUTTON, ITEM_TOGGLE, ITEM_MENU, ITEM_SEARCH, ITEM_SPACE, ITEM_SEPARATOR };
enum { TOOLBAR_FIRST_COMMAND = 100 };

typedef struct ToolItem {
	int item;
	int kind;
	wchar_t* label;
	wchar_t* tip;
	BtrcShimMenu* menu;
	bool flexible;
	HWND search;
} ToolItem;

typedef struct Toolbar {
	View head;
	BtrcShimWindow* window;
	HWND bar;
	Glyphs glyphs;
	ToolItem* items;
	int count;
	int capacity;
	int silent;
	int height;
} Toolbar;

static Toolbar* toolbarOf(BtrcShimControl* control) { return (Toolbar*)viewOfControl(control, VIEW_TOOLBAR); }

static HWND controlHandle(BtrcShimControl* control) { return control == NULL ? NULL : btrcWinControlHandle(control); }

typedef struct Split Split;
static Split* splitOf(BtrcShimControl* control);
static void splitLayout(Split* split);

static void toolbarLayout(Toolbar* toolbar) {
	HWND container = controlHandle(toolbar->head.control);
	if (toolbar->window == NULL || container == NULL) { return; }
	RECT client;
	GetClientRect(toolbar->window->handle, &client);
	int width = client.right - client.left;
	int pad = pixels(container, 4.0);
	/* Flexible spaces share what the fixed items leave. */
	int fixed = 0;
	int flexible = 0;
	for (int index = 0; index < toolbar->count; index++) {
		if (toolbar->items[index].flexible) {
			flexible++;
			continue;
		}
		RECT item;
		if (SendMessageW(toolbar->bar, TB_GETITEMRECT, (WPARAM)index, (LPARAM)&item)) { fixed += item.right - item.left; }
	}
	int share = flexible > 0 && width - 2 * pad > fixed ? (width - 2 * pad - fixed) / flexible : 0;
	for (int index = 0; index < toolbar->count; index++) {
		if (!toolbar->items[index].flexible) { continue; }
		TBBUTTONINFOW info;
		memset(&info, 0, sizeof info);
		info.cbSize = sizeof info;
		info.dwMask = TBIF_SIZE | TBIF_BYINDEX;
		info.cx = (WORD)share;
		SendMessageW(toolbar->bar, TB_SETBUTTONINFOW, (WPARAM)index, (LPARAM)&info);
	}
	DWORD size = (DWORD)SendMessageW(toolbar->bar, TB_GETBUTTONSIZE, 0u, 0);
	int barHeight = HIWORD(size);
	int fieldHeight = pixels(container, 30.0);
	int height = (barHeight > fieldHeight ? barHeight : fieldHeight) + 2 * pad;
	bool heightChanged = height != toolbar->height;
	toolbar->height = height;
	SetWindowPos(container, HWND_TOP, 0, 0, width, height, SWP_NOACTIVATE | SWP_SHOWWINDOW);
	SetWindowPos(toolbar->bar, NULL, pad, (height - barHeight) / 2, width - 2 * pad, barHeight, SWP_NOACTIVATE | SWP_NOZORDER);
	for (int index = 0; index < toolbar->count; index++) {
		HWND search = toolbar->items[index].search;
		RECT item;
		if (search == NULL || !SendMessageW(toolbar->bar, TB_GETITEMRECT, (WPARAM)index, (LPARAM)&item)) { continue; }
		MapWindowPoints(toolbar->bar, container, (POINT*)&item, 2u);
		SetWindowPos(search, HWND_TOP, item.left, (height - fieldHeight) / 2, item.right - item.left, fieldHeight, SWP_NOACTIVATE);
	}
	if (heightChanged && toolbar->window->split != NULL) {
		Split* split = splitOf(toolbar->window->split);
		if (split != NULL) { splitLayout(split); }
	}
}

static ToolItem* toolbarAdd(Toolbar* toolbar, int item, int kind, const char* label, const char* symbol, BYTE style, BYTE state, int width) {
	if (toolbar->count == toolbar->capacity) {
		int capacity = toolbar->capacity == 0 ? 8 : toolbar->capacity * 2;
		ToolItem* items = realloc(toolbar->items, (size_t)capacity * sizeof *items);
		if (items == NULL) { return NULL; }
		toolbar->items = items;
		toolbar->capacity = capacity;
	}
	ToolItem* added = &toolbar->items[toolbar->count];
	memset(added, 0, sizeof *added);
	added->item = item;
	added->kind = kind;
	added->label = label != NULL ? copyWide(label) : NULL;
	int image = glyphIndex(&toolbar->glyphs, symbol);
	TBBUTTON button;
	memset(&button, 0, sizeof button);
	/* A separator's bitmap is its width. */
	button.iBitmap = (style & BTNS_SEP) != 0 || width > 0 ? width : (image >= 0 ? image : I_IMAGENONE);
	button.idCommand = TOOLBAR_FIRST_COMMAND + toolbar->count;
	button.fsState = state;
	/* A symbol shows alone, its label the tooltip; a label without one shows. */
	button.fsStyle = (BYTE)(style | (image < 0 && added->label != NULL ? BTNS_SHOWTEXT : 0));
	button.iString = added->label != NULL ? (INT_PTR)added->label : 0;
	if (!SendMessageW(toolbar->bar, TB_ADDBUTTONSW, 1u, (LPARAM)&button)) {
		free(added->label);
		return NULL;
	}
	toolbar->count++;
	if (width > 0) {
		TBBUTTONINFOW info;
		memset(&info, 0, sizeof info);
		info.cbSize = sizeof info;
		info.dwMask = TBIF_SIZE | TBIF_BYINDEX;
		info.cx = (WORD)width;
		SendMessageW(toolbar->bar, TB_SETBUTTONINFOW, (WPARAM)(toolbar->count - 1), (LPARAM)&info);
	}
	toolbarLayout(toolbar);
	return added;
}

static int toolbarIndex(Toolbar* toolbar, int item) {
	for (int index = 0; index < toolbar->count; index++) {
		if (toolbar->items[index].item == item && toolbar->items[index].kind != ITEM_SPACE && toolbar->items[index].kind != ITEM_SEPARATOR) { return index; }
	}
	return -1;
}

static void toolbarRelease(void* extension) {
	Toolbar* toolbar = extension;
	if (toolbar->window != NULL && toolbar->window->toolbar == toolbar->head.control) { toolbar->window->toolbar = NULL; }
	for (int index = 0; index < toolbar->count; index++) {
		free(toolbar->items[index].label);
		free(toolbar->items[index].tip);
	}
	free(toolbar->items);
	glyphsFree(&toolbar->glyphs);
	RemovePropW(controlHandle(toolbar->head.control), VIEW_PROPERTY);
	free(toolbar);
}

BtrcShimControl* btrcShimToolbarCreate(BtrcShimWindow* window, unsigned int id) {
	if (window == NULL || window->toolbar != NULL) { return NULL; }
	Toolbar* toolbar = calloc(1, sizeof *toolbar);
	if (toolbar == NULL) { return NULL; }
	toolbar->head.kind = VIEW_TOOLBAR;
	BtrcShimControl* control = btrcWinControlHost(id, VIEW_CLASS, toolbar, toolbarRelease);
	if (control == NULL) {
		free(toolbar);
		return NULL;
	}
	toolbar->head.control = control;
	toolbar->window = window;
	HWND container = btrcWinControlHandle(control);
	SetPropW(container, VIEW_PROPERTY, toolbar);
	SetParent(container, window->handle);
	btrcWinControlAdopt(control, window);
	toolbar->bar = CreateWindowExW(0u, TOOLBARCLASSNAMEW, L"", WS_CHILD | WS_VISIBLE | TBSTYLE_FLAT | TBSTYLE_LIST | TBSTYLE_TOOLTIPS | TBSTYLE_TRANSPARENT | CCS_NODIVIDER | CCS_NORESIZE | CCS_NOPARENTALIGN, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	if (toolbar->bar == NULL || !glyphsInit(&toolbar->glyphs, container)) {
		btrcShimControlDestroy(control);
		return NULL;
	}
	SendMessageW(toolbar->bar, TB_BUTTONSTRUCTSIZE, sizeof(TBBUTTON), 0);
	SendMessageW(toolbar->bar, TB_SETEXTENDEDSTYLE, 0u, TBSTYLE_EX_MIXEDBUTTONS | TBSTYLE_EX_DRAWDDARROWS | TBSTYLE_EX_HIDECLIPPEDBUTTONS);
	SendMessageW(toolbar->bar, TB_SETIMAGELIST, 0u, (LPARAM)toolbar->glyphs.list);
	setFont(toolbar->bar);
	btrcWinLookControl(toolbar->bar, BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
	window->toolbar = control;
	toolbarLayout(toolbar);
	btrcWinViewsResized(window);
	return control;
}

void btrcShimToolbarAddButton(BtrcShimControl* control, int item, const char* label, const char* symbol, const char* toolTip) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	ToolItem* added = toolbarAdd(toolbar, item, ITEM_BUTTON, label, symbol, BTNS_BUTTON | BTNS_AUTOSIZE, TBSTATE_ENABLED, 0);
	if (added != NULL && toolTip != NULL && toolTip[0] != '\0') { added->tip = copyWide(toolTip); }
}

void btrcShimToolbarAddToggle(BtrcShimControl* control, int item, const char* label, const char* symbol, bool checked) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != NULL) { toolbarAdd(toolbar, item, ITEM_TOGGLE, label, symbol, BTNS_CHECK | BTNS_AUTOSIZE, (BYTE)(TBSTATE_ENABLED | (checked ? TBSTATE_CHECKED : 0)), 0); }
}

void btrcShimToolbarAddMenu(BtrcShimControl* control, int item, const char* label, const char* symbol, BtrcShimMenu* menu) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	ToolItem* added = toolbarAdd(toolbar, item, ITEM_MENU, label, symbol, BTNS_WHOLEDROPDOWN | BTNS_AUTOSIZE, TBSTATE_ENABLED, 0);
	if (added != NULL) { added->menu = menu; }
}

void btrcShimToolbarAddSearch(BtrcShimControl* control, int item, const char* placeholder) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	HWND container = btrcWinControlHandle(control);
	/* An empty, disabled item keeps the room the field sits over. */
	ToolItem* added = toolbarAdd(toolbar, item, ITEM_SEARCH, NULL, NULL, BTNS_BUTTON, 0, pixels(container, 220.0));
	if (added == NULL) { return; }
	HWND search = CreateWindowExW(0u, WC_EDITW, L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_BORDER | ES_AUTOHSCROLL, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	if (search == NULL) { return; }
	setFont(search);
	btrcWinLookControl(search, BTRC_WIN_THEME_FIELD, btrcWinIsDark());
	wchar_t* cue = copyWide(placeholder);
	if (cue != NULL) {
		SendMessageW(search, EM_SETCUEBANNER, TRUE, (LPARAM)cue);
		free(cue);
	}
	toolbar->items[toolbar->count - 1].search = search;
	toolbarLayout(toolbar);
}

void btrcShimToolbarAddSpace(BtrcShimControl* control, bool flexible) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	ToolItem* added = toolbarAdd(toolbar, 0, ITEM_SPACE, NULL, NULL, BTNS_BUTTON, 0, pixels(btrcWinControlHandle(control), 12.0));
	if (added != NULL && flexible) {
		toolbar->items[toolbar->count - 1].flexible = true;
		toolbarLayout(toolbar);
	}
}

void btrcShimToolbarAddSeparator(BtrcShimControl* control) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != NULL) { toolbarAdd(toolbar, 0, ITEM_SEPARATOR, NULL, NULL, BTNS_SEP, 0, 0); }
}

void btrcShimToolbarSetItemEnabled(BtrcShimControl* control, int item, bool enabled) {
	Toolbar* toolbar = toolbarOf(control);
	int index = toolbar == NULL ? -1 : toolbarIndex(toolbar, item);
	if (index < 0) { return; }
	if (toolbar->items[index].search != NULL) {
		EnableWindow(toolbar->items[index].search, enabled);
		return;
	}
	SendMessageW(toolbar->bar, TB_ENABLEBUTTON, (WPARAM)(TOOLBAR_FIRST_COMMAND + index), MAKELPARAM(enabled ? TRUE : FALSE, 0));
}

void btrcShimToolbarSetItemChecked(BtrcShimControl* control, int item, bool checked) {
	Toolbar* toolbar = toolbarOf(control);
	int index = toolbar == NULL ? -1 : toolbarIndex(toolbar, item);
	if (index >= 0 && toolbar->items[index].kind == ITEM_TOGGLE) { SendMessageW(toolbar->bar, TB_CHECKBUTTON, (WPARAM)(TOOLBAR_FIRST_COMMAND + index), MAKELPARAM(checked ? TRUE : FALSE, 0)); }
}

void btrcShimToolbarFocusSearch(BtrcShimControl* control, int item) {
	Toolbar* toolbar = toolbarOf(control);
	int index = toolbar == NULL ? -1 : toolbarIndex(toolbar, item);
	HWND search = index < 0 ? NULL : toolbar->items[index].search;
	if (search != NULL && IsWindowEnabled(search)) { SetFocus(search); }
}

void btrcShimToolbarSetSearchText(BtrcShimControl* control, int item, const char* text) {
	Toolbar* toolbar = toolbarOf(control);
	int index = toolbar == NULL ? -1 : toolbarIndex(toolbar, item);
	if (index < 0 || toolbar->items[index].search == NULL) { return; }
	wchar_t* value = copyWide(text);
	if (value == NULL) { return; }
	toolbar->silent++;
	SetWindowTextW(toolbar->items[index].search, value);
	toolbar->silent--;
	free(value);
}

void btrcShimToolbarSetItemLabel(BtrcShimControl* control, int item, const char* label) {
	Toolbar* toolbar = toolbarOf(control);
	int index = toolbar == NULL ? -1 : toolbarIndex(toolbar, item);
	if (index < 0) { return; }
	ToolItem* changed = &toolbar->items[index];
	if (changed->search != NULL) {
		wchar_t* cue = copyWide(label);
		if (cue != NULL) { SendMessageW(changed->search, EM_SETCUEBANNER, TRUE, (LPARAM)cue); }
		free(cue);
		return;
	}
	wchar_t* text = copyWide(label);
	if (text == NULL) { return; }
	TBBUTTONINFOW info;
	memset(&info, 0, sizeof info);
	info.cbSize = sizeof info;
	info.dwMask = TBIF_TEXT | TBIF_BYINDEX;
	info.pszText = text;
	SendMessageW(toolbar->bar, TB_SETBUTTONINFOW, (WPARAM)index, (LPARAM)&info);
	free(changed->label);
	changed->label = text;
	toolbarLayout(toolbar);
}

double btrcShimToolbarContentInset(BtrcShimControl* control) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL || toolbar->window == NULL) { return 0.0; }
	return (double)toolbar->height / btrcWinScale(toolbar->window->handle);
}

static bool toolbarMessage(Toolbar* toolbar, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	BtrcShimWindow* window = toolbar->window;
	unsigned int id = btrcWinControlId(toolbar->head.control);
	if (message == WM_COMMAND && (HWND)value == toolbar->bar) {
		int index = (int)LOWORD(wide) - TOOLBAR_FIRST_COMMAND;
		if (index < 0 || index >= toolbar->count) { return false; }
		ToolItem* item = &toolbar->items[index];
		if (item->kind == ITEM_TOGGLE) {
			bool checked = SendMessageW(toolbar->bar, TB_ISBUTTONCHECKED, LOWORD(wide), 0) != 0;
			push(window, id, BTRC_SHIM_EVENT_TOOLBAR_TOGGLE, item->item, checked ? 1 : 0, 0.0, 0.0, 0, NULL);
		} else if (item->kind == ITEM_BUTTON) {
			push(window, id, BTRC_SHIM_EVENT_TOOLBAR_ITEM, item->item, 0, 0.0, 0.0, 0, NULL);
		}
		*result = 0;
		return true;
	}
	if (message == WM_COMMAND && HIWORD(wide) == EN_CHANGE) {
		for (int index = 0; index < toolbar->count; index++) {
			if (toolbar->items[index].search != (HWND)value) { continue; }
			if (toolbar->silent == 0) {
				int length = GetWindowTextLengthW((HWND)value);
				wchar_t* wideText = calloc((size_t)length + 1u, sizeof *wideText);
				if (wideText != NULL) {
					GetWindowTextW((HWND)value, wideText, length + 1);
					char* text = btrcWinNarrow(wideText);
					push(window, id, BTRC_SHIM_EVENT_TOOLBAR_SEARCH, toolbar->items[index].item, 0, 0.0, 0.0, 0, text);
					free(text);
					free(wideText);
				}
			}
			*result = 0;
			return true;
		}
		return false;
	}
	if (message == WM_CTLCOLOREDIT) {
		bool dark = btrcWinIsDark();
		SetTextColor((HDC)wide, textColour());
		SetBkColor((HDC)wide, btrcWinLookFieldColour(dark));
		*result = (LRESULT)btrcWinLookFieldBrush(dark);
		return true;
	}
	if (message != WM_NOTIFY) { return false; }
	NMHDR* header = (NMHDR*)value;
	if (header->code == TBN_DROPDOWN && header->hwndFrom == toolbar->bar) {
		NMTOOLBARW* drop = (NMTOOLBARW*)value;
		int index = drop->iItem - TOOLBAR_FIRST_COMMAND;
		if (index >= 0 && index < toolbar->count && toolbar->items[index].menu != NULL && window != NULL) {
			RECT item;
			SendMessageW(toolbar->bar, TB_GETRECT, (WPARAM)drop->iItem, (LPARAM)&item);
			MapWindowPoints(toolbar->bar, window->handle, (POINT*)&item, 2u);
			double scale = btrcWinScale(window->handle);
			btrcShimMenuPresent(toolbar->items[index].menu, window, (double)item.left / scale, (double)item.bottom / scale);
		}
		*result = TBDDRET_DEFAULT;
		return true;
	}
	if (header->code == TTN_GETDISPINFOW) {
		NMTTDISPINFOW* info = (NMTTDISPINFOW*)value;
		int index = (int)info->hdr.idFrom - TOOLBAR_FIRST_COMMAND;
		if (index >= 0 && index < toolbar->count) {
			ToolItem* item = &toolbar->items[index];
			info->lpszText = item->tip != NULL ? item->tip : item->label;
		}
		*result = 0;
		return true;
	}
	if (header->code == NM_CUSTOMDRAW && header->hwndFrom == toolbar->bar) {
		NMTBCUSTOMDRAW* draw = (NMTBCUSTOMDRAW*)value;
		if (draw->nmcd.dwDrawStage == CDDS_PREPAINT) {
			*result = CDRF_NOTIFYITEMDRAW;
			return true;
		}
		if (draw->nmcd.dwDrawStage == CDDS_ITEMPREPAINT) {
			draw->clrText = textColour();
			*result = CDRF_DODEFAULT;
			return true;
		}
	}
	return false;
}

/* ---- Split -------------------------------------------------------------- */

typedef struct Pane {
	BtrcShimControl* host;
	double minimum;
	double preferred;
	double maximum;
	double width;
	bool collapsed;
} Pane;

typedef struct SplitItem {
	int item;
	HTREEITEM node;
} SplitItem;

struct Split {
	View head;
	BtrcShimWindow* window;
	int panes;
	Pane pane[3];
	HWND list;
	Glyphs glyphs;
	SplitItem* items;
	int itemCount;
	int itemCapacity;
	/* The divider a person drags: 0 the sidebar's, 2 the inspector's, -1 none. */
	int dragging;
	/* The dividers' left edges in pixels, -1 when not shown. */
	int divider[3];
};

static Split* splitOf(BtrcShimControl* control) { return (Split*)viewOfControl(control, VIEW_SPLIT); }

static int dividerWidth(HWND handle) { return pixels(handle, 5.0); }

/* The panes side by side under the toolbar: the sidebar and the inspector
 * at their widths, the content the rest, a divider between each. */
static void splitLayout(Split* split) {
	HWND container = controlHandle(split->head.control);
	if (split->window == NULL || container == NULL) { return; }
	RECT client;
	GetClientRect(split->window->handle, &client);
	int top = 0;
	if (split->window->toolbar != NULL) {
		Toolbar* toolbar = toolbarOf(split->window->toolbar);
		if (toolbar != NULL) { top = toolbar->height; }
	}
	int width = client.right;
	int height = client.bottom - top > 0 ? client.bottom - top : 0;
	SetWindowPos(container, NULL, 0, top, width, height, SWP_NOACTIVATE | SWP_NOZORDER | SWP_SHOWWINDOW);
	double scale = btrcWinScale(container);
	int gap = dividerWidth(container);
	int sidebar = split->pane[0].collapsed ? 0 : (int)(split->pane[0].width * scale + 0.5);
	int inspector = split->panes < 3 || split->pane[2].collapsed ? 0 : (int)(split->pane[2].width * scale + 0.5);
	int sidebarGap = sidebar > 0 ? gap : 0;
	int inspectorGap = inspector > 0 ? gap : 0;
	int content = width - sidebar - inspector - sidebarGap - inspectorGap;
	if (content < 0) {
		/* Too narrow: the content keeps nothing, and the side panes shrink. */
		int over = -content;
		int fromInspector = inspector < over ? inspector : over;
		inspector -= fromInspector;
		sidebar -= over - fromInspector;
		if (sidebar < 0) { sidebar = 0; }
		content = 0;
	}
	split->divider[0] = sidebar > 0 ? sidebar : -1;
	split->divider[2] = inspector > 0 ? width - inspector - gap : -1;
	int x[3] = {0, sidebar + sidebarGap, width - inspector};
	int w[3] = {sidebar, content, inspector};
	for (int pane = 0; pane < split->panes; pane++) {
		HWND host = controlHandle(split->pane[pane].host);
		bool shown = w[pane] > 0 && !(pane == 0 && split->list != NULL);
		if (host != NULL) {
			SetWindowPos(host, HWND_TOP, x[pane], 0, w[pane], height, SWP_NOACTIVATE | (shown ? SWP_SHOWWINDOW : SWP_HIDEWINDOW));
		}
	}
	if (split->list != NULL) { SetWindowPos(split->list, HWND_TOP, 0, 0, sidebar, height, SWP_NOACTIVATE | (sidebar > 0 ? SWP_SHOWWINDOW : SWP_HIDEWINDOW)); }
	for (int pane = 0; pane < split->panes; pane++) {
		HWND host = controlHandle(split->pane[pane].host);
		if (host != NULL) { btrcWinReshapeAbove(host); }
		hostReportFrame(hostOf(split->pane[pane].host));
	}
	InvalidateRect(container, NULL, TRUE);
}

static void splitAdopt(BtrcShimControl* control, BtrcShimWindow* window) {
	Split* split = splitOf(control);
	if (split == NULL) { return; }
	for (int pane = 0; pane < split->panes; pane++) {
		if (split->pane[pane].host != NULL) { btrcWinControlAdopt(split->pane[pane].host, window); }
	}
}

static void splitRelease(void* extension) {
	Split* split = extension;
	if (split->window != NULL && split->window->split == split->head.control) {
		split->window->split = NULL;
		split->window->placement.bottom = split->window->content;
	}
	for (int pane = 0; pane < split->panes; pane++) { btrcShimControlDestroy(split->pane[pane].host); }
	glyphsFree(&split->glyphs);
	free(split->items);
	RemovePropW(controlHandle(split->head.control), VIEW_PROPERTY);
	free(split);
}

BtrcShimControl* btrcShimSplitCreate(BtrcShimWindow* window, unsigned int id, int panes) {
	if (window == NULL || window->split != NULL || panes < 2 || panes > 3) { return NULL; }
	Split* split = calloc(1, sizeof *split);
	if (split == NULL) { return NULL; }
	split->head.kind = VIEW_SPLIT;
	split->panes = panes;
	split->dragging = -1;
	BtrcShimControl* control = btrcWinControlHost(id, VIEW_CLASS, split, splitRelease);
	if (control == NULL) {
		free(split);
		return NULL;
	}
	split->head.control = control;
	split->window = window;
	HWND container = btrcWinControlHandle(control);
	SetPropW(container, VIEW_PROPERTY, split);
	SetParent(container, window->handle);
	for (int pane = 0; pane < panes; pane++) {
		split->pane[pane].host = hostNew(id, id, pane);
		if (split->pane[pane].host == NULL) {
			btrcShimControlDestroy(control);
			return NULL;
		}
		SetParent(btrcWinControlHandle(split->pane[pane].host), container);
		split->pane[pane].minimum = 160.0;
		split->pane[pane].preferred = 240.0;
		split->pane[pane].maximum = 400.0;
		split->pane[pane].width = 240.0;
	}
	btrcWinControlSetAdopt(control, splitAdopt, true);
	btrcWinControlAdopt(control, window);
	/* Just above the drawn content; what BTRC places in the window stacks
	 * above the split. */
	HWND above = GetWindow(window->content, GW_HWNDPREV);
	SetWindowPos(container, above != NULL ? above : HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
	window->split = control;
	window->placement.bottom = container;
	splitLayout(split);
	return control;
}

BtrcShimControl* btrcShimSplitPane(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	return split == NULL || pane < 0 || pane >= split->panes ? NULL : split->pane[pane].host;
}

static double clampWidth(const Pane* pane, double width) {
	if (width > pane->maximum) { width = pane->maximum; }
	if (width < pane->minimum) { width = pane->minimum; }
	return width;
}

void btrcShimSplitSetWidths(BtrcShimControl* control, int pane, double minimum, double preferred, double maximum) {
	Split* split = splitOf(control);
	if (split == NULL || pane < 0 || pane >= split->panes) { return; }
	Pane* changed = &split->pane[pane];
	changed->minimum = minimum > 0.0 ? minimum : 0.0;
	changed->maximum = maximum >= changed->minimum ? maximum : changed->minimum;
	changed->preferred = preferred;
	changed->width = clampWidth(changed, preferred);
	splitLayout(split);
}

void btrcShimSplitSetCollapsed(BtrcShimControl* control, int pane, bool collapsed) {
	Split* split = splitOf(control);
	/* The content pane always shows. */
	if (split == NULL || pane < 0 || pane >= split->panes || pane == 1) { return; }
	split->pane[pane].collapsed = collapsed;
	splitLayout(split);
}

bool btrcShimSplitCollapsed(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	return split != NULL && pane >= 0 && pane < split->panes && split->pane[pane].collapsed;
}

double btrcShimSplitWidth(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	if (split == NULL || pane < 0 || pane >= split->panes || split->pane[pane].collapsed) { return 0.0; }
	HWND host = controlHandle(split->pane[pane].host);
	RECT client;
	if (pane == 0 && split->list != NULL) { host = split->list; }
	if (host == NULL || !GetClientRect(host, &client)) { return 0.0; }
	return (double)client.right / btrcWinScale(host);
}

static SplitItem* splitItem(Split* split, int item) {
	for (int index = 0; index < split->itemCount; index++) {
		if (split->items[index].item == item) { return &split->items[index]; }
	}
	return NULL;
}

static void splitListColours(Split* split) {
	bool dark = btrcWinIsDark();
	COLORREF background = dark ? RGB(32, 32, 32) : GetSysColor(COLOR_WINDOW);
	SendMessageW(split->list, TVM_SETBKCOLOR, 0u, (LPARAM)background);
	SendMessageW(split->list, TVM_SETTEXTCOLOR, 0u, (LPARAM)textColour());
	btrcWinLookControl(split->list, BTRC_WIN_THEME_EXPLORER, dark);
}

void btrcShimSplitAddItem(BtrcShimControl* control, int item, int parent, const char* label, const char* symbol) {
	Split* split = splitOf(control);
	if (split == NULL || splitItem(split, item) != NULL) { return; }
	HWND container = btrcWinControlHandle(control);
	if (split->list == NULL) {
		split->list = CreateWindowExW(0u, WC_TREEVIEWW, L"", WS_CHILD | WS_TABSTOP | TVS_FULLROWSELECT | TVS_SHOWSELALWAYS | TVS_TRACKSELECT | TVS_HASBUTTONS, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
		if (split->list == NULL || !glyphsInit(&split->glyphs, container)) { return; }
		SendMessageW(split->list, TVM_SETEXTENDEDSTYLE, TVS_EX_DOUBLEBUFFER, TVS_EX_DOUBLEBUFFER);
		SendMessageW(split->list, TVM_SETIMAGELIST, TVSIL_NORMAL, (LPARAM)split->glyphs.list);
		SendMessageW(split->list, TVM_SETITEMHEIGHT, (WPARAM)pixels(container, 36.0), 0);
		setFont(split->list);
		splitListColours(split);
		splitLayout(split);
	}
	if (split->itemCount == split->itemCapacity) {
		int capacity = split->itemCapacity == 0 ? 16 : split->itemCapacity * 2;
		SplitItem* items = realloc(split->items, (size_t)capacity * sizeof *items);
		if (items == NULL) { return; }
		split->items = items;
		split->itemCapacity = capacity;
	}
	SplitItem* parentItem = parent < 0 ? NULL : splitItem(split, parent);
	wchar_t* text = copyWide(label);
	if (text == NULL) { return; }
	int image = glyphIndex(&split->glyphs, symbol);
	TVINSERTSTRUCTW insert;
	memset(&insert, 0, sizeof insert);
	insert.hParent = parentItem != NULL ? parentItem->node : TVI_ROOT;
	insert.hInsertAfter = TVI_LAST;
	insert.item.mask = TVIF_TEXT | TVIF_PARAM | TVIF_IMAGE | TVIF_SELECTEDIMAGE;
	insert.item.pszText = text;
	insert.item.lParam = (LPARAM)item;
	insert.item.iImage = image >= 0 ? image : I_IMAGENONE;
	insert.item.iSelectedImage = insert.item.iImage;
	HTREEITEM node = (HTREEITEM)SendMessageW(split->list, TVM_INSERTITEMW, 0u, (LPARAM)&insert);
	free(text);
	if (node == NULL) { return; }
	if (parentItem != NULL) { SendMessageW(split->list, TVM_EXPAND, TVE_EXPAND, (LPARAM)parentItem->node); }
	split->items[split->itemCount].item = item;
	split->items[split->itemCount].node = node;
	split->itemCount++;
}

void btrcShimSplitSelectItem(BtrcShimControl* control, int item) {
	Split* split = splitOf(control);
	SplitItem* chosen = split == NULL ? NULL : splitItem(split, item);
	/* Chosen by the program, the selection reports nothing (TVC_UNKNOWN). */
	if (chosen != NULL) { SendMessageW(split->list, TVM_SELECTITEM, TVGN_CARET, (LPARAM)chosen->node); }
}

/* Which divider a point in the container is on, or -1. */
static int splitDividerAt(Split* split, int x) {
	int gap = dividerWidth(controlHandle(split->head.control));
	for (int pane = 0; pane < 3; pane += 2) {
		if (split->divider[pane] >= 0 && x >= split->divider[pane] && x < split->divider[pane] + gap) { return pane; }
	}
	return -1;
}

static bool splitMessage(Split* split, HWND handle, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	(void)wide;
	unsigned int id = btrcWinControlId(split->head.control);
	switch (message) {
	case WM_SETCURSOR:
		if (LOWORD(value) == HTCLIENT) {
			POINT point;
			GetCursorPos(&point);
			ScreenToClient(handle, &point);
			if (split->dragging >= 0 || splitDividerAt(split, point.x) >= 0) {
				SetCursor(LoadCursorW(NULL, (LPCWSTR)IDC_SIZEWE));
				*result = TRUE;
				return true;
			}
		}
		return false;
	case WM_LBUTTONDOWN: {
		int pane = splitDividerAt(split, GET_X_LPARAM(value));
		if (pane < 0) { return false; }
		split->dragging = pane;
		SetCapture(handle);
		*result = 0;
		return true;
	}
	case WM_MOUSEMOVE: {
		if (split->dragging < 0) { return false; }
		RECT client;
		GetClientRect(handle, &client);
		double scale = btrcWinScale(handle);
		int x = GET_X_LPARAM(value);
		int gap = dividerWidth(handle);
		Pane* pane = &split->pane[split->dragging];
		double wanted = split->dragging == 0 ? (double)x / scale : (double)(client.right - x - gap) / scale;
		if (wanted < pane->minimum / 2.0) {
			/* Dragged well past its least width, the pane collapses. */
			pane->collapsed = true;
			int dragged = split->dragging;
			split->dragging = -1;
			ReleaseCapture();
			splitLayout(split);
			push(split->window, id, BTRC_SHIM_EVENT_SPLIT_COLLAPSED, dragged, 1, 0.0, 0.0, 0, NULL);
		} else {
			double width = clampWidth(pane, wanted);
			if (width != pane->width) {
				pane->width = width;
				splitLayout(split);
				push(split->window, id, BTRC_SHIM_EVENT_SPLIT_RESIZED, split->dragging, 0, width, 0.0, 0, NULL);
			}
		}
		*result = 0;
		return true;
	}
	case WM_LBUTTONUP:
	case WM_CAPTURECHANGED:
		if (split->dragging < 0) { return false; }
		split->dragging = -1;
		if (message == WM_LBUTTONUP) { ReleaseCapture(); }
		*result = 0;
		return true;
	case WM_PAINT: {
		PAINTSTRUCT paint;
		HDC drawing = BeginPaint(handle, &paint);
		RECT client;
		GetClientRect(handle, &client);
		FillRect(drawing, &client, btrcWinBackgroundBrush());
		HBRUSH line = CreateSolidBrush(lineColour());
		int gap = dividerWidth(handle);
		for (int pane = 0; pane < 3; pane += 2) {
			if (split->divider[pane] < 0) { continue; }
			RECT rule = {split->divider[pane] + gap / 2, 0, split->divider[pane] + gap / 2 + 1, client.bottom};
			FillRect(drawing, &rule, line);
		}
		DeleteObject(line);
		EndPaint(handle, &paint);
		*result = 0;
		return true;
	}
	case WM_NOTIFY: {
		NMHDR* header = (NMHDR*)value;
		if (header->hwndFrom != split->list || header->code != TVN_SELCHANGEDW) { return false; }
		NMTREEVIEWW* change = (NMTREEVIEWW*)value;
		if (change->action != TVC_UNKNOWN && change->itemNew.hItem != NULL) { push(split->window, id, BTRC_SHIM_EVENT_SPLIT_ITEM, (int)change->itemNew.lParam, 0, 0.0, 0.0, 0, NULL); }
		*result = 0;
		return true;
	}
	case WM_THEMECHANGED:
		if (split->list != NULL) {
			splitListColours(split);
			glyphsRedraw(&split->glyphs, handle);
		}
		return false;
	default: return false;
	}
}

/* ---- Table -------------------------------------------------------------- */

typedef struct Cell {
	wchar_t* text;
	int image;
	bool checked;
} Cell;

typedef struct Row {
	Cell* cells;
	int cellCount;
	bool stale;
	int depth;
	bool expandable;
	bool expanded;
} Row;

typedef struct Column {
	int column;
	unsigned int flags;
} Column;

enum { TABLE_SELECTION_POSTED = WM_APP + 41, TABLE_EDIT_POSTED };

typedef struct Table {
	View head;
	HWND list;
	bool outline;
	Column* columns;
	int columnCount;
	Row** rows;
	int rowCount;
	int silent;
	bool selectionPosted;
	int askedFirst;
	int askedCount;
	int sortColumn;
	bool ascending;
	Glyphs glyphs;
	/* A cell being edited. */
	HWND editor;
	int editRow;
	int editColumn;
	bool editing;
} Table;

static Table* tableOf(BtrcShimControl* control) { return (Table*)viewOfControl(control, VIEW_TABLE); }

static int columnIndex(Table* table, int column) {
	for (int index = 0; index < table->columnCount; index++) {
		if (table->columns[index].column == column) { return index; }
	}
	return -1;
}

static void rowFree(Row* row) {
	if (row == NULL) { return; }
	for (int index = 0; index < row->cellCount; index++) { free(row->cells[index].text); }
	free(row->cells);
	free(row);
}

static Row* rowAt(Table* table, int row) {
	if (row < 0 || row >= table->rowCount) { return NULL; }
	if (table->rows[row] == NULL) { table->rows[row] = calloc(1, sizeof(Row)); }
	return table->rows[row];
}

static Cell* cellAt(Row* row, int index) {
	if (row == NULL || index < 0) { return NULL; }
	if (index >= row->cellCount) {
		Cell* cells = realloc(row->cells, (size_t)(index + 1) * sizeof *cells);
		if (cells == NULL) { return NULL; }
		for (int fill = row->cellCount; fill <= index; fill++) {
			cells[fill].text = NULL;
			cells[fill].image = -1;
			cells[fill].checked = false;
		}
		row->cells = cells;
		row->cellCount = index + 1;
	}
	return &row->cells[index];
}

/* Asks BTRC for the rows the list shows, once per range. */
static void tableAsk(Table* table, int first, int count) {
	if (first < 0) { first = 0; }
	if (first + count > table->rowCount) { count = table->rowCount - first; }
	if (count <= 0 || (first == table->askedFirst && count == table->askedCount)) { return; }
	table->askedFirst = first;
	table->askedCount = count;
	push(btrcWinControlWindow(table->head.control), btrcWinControlId(table->head.control), BTRC_SHIM_EVENT_TABLE_VISIBLE, first, count, 0.0, 0.0, 0, NULL);
}

static void tableAskShown(Table* table) {
	int top = (int)SendMessageW(table->list, LVM_GETTOPINDEX, 0u, 0);
	int count = (int)SendMessageW(table->list, LVM_GETCOUNTPERPAGE, 0u, 0) + 1;
	tableAsk(table, top, count);
}

static void tableColours(Table* table) {
	bool dark = btrcWinIsDark();
	COLORREF background = btrcWinLookFieldColour(dark);
	SendMessageW(table->list, LVM_SETBKCOLOR, 0u, (LPARAM)background);
	SendMessageW(table->list, LVM_SETTEXTBKCOLOR, 0u, (LPARAM)background);
	SendMessageW(table->list, LVM_SETTEXTCOLOR, 0u, (LPARAM)textColour());
	btrcWinLookControl(table->list, BTRC_WIN_THEME_EXPLORER, dark);
	HWND header = (HWND)SendMessageW(table->list, LVM_GETHEADER, 0u, 0);
	if (header != NULL) { btrcWinLookControl(header, BTRC_WIN_THEME_EXPLORER, dark); }
}

static LRESULT CALLBACK editorProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value, UINT_PTR subclass, DWORD_PTR data);

static void tableRelease(void* extension) {
	Table* table = extension;
	if (table->editor != NULL) { RemoveWindowSubclass(table->editor, editorProcedure, 2u); }
	for (int row = 0; row < table->rowCount; row++) { rowFree(table->rows[row]); }
	free(table->rows);
	free(table->columns);
	glyphsFree(&table->glyphs);
	RemovePropW(controlHandle(table->head.control), VIEW_PROPERTY);
	free(table);
}

BtrcShimControl* btrcShimTableCreate(unsigned int id, bool outline) {
	Table* table = calloc(1, sizeof *table);
	if (table == NULL) { return NULL; }
	table->head.kind = VIEW_TABLE;
	table->outline = outline;
	table->sortColumn = -1;
	table->askedFirst = -1;
	BtrcShimControl* control = btrcWinControlHost(id, VIEW_CLASS, table, tableRelease);
	if (control == NULL) {
		free(table);
		return NULL;
	}
	table->head.control = control;
	HWND container = btrcWinControlHandle(control);
	SetPropW(container, VIEW_PROPERTY, table);
	table->list = CreateWindowExW(0u, WC_LISTVIEWW, L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP | LVS_REPORT | LVS_OWNERDATA | LVS_SHOWSELALWAYS, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	if (table->list == NULL || !glyphsInit(&table->glyphs, container)) {
		btrcShimControlDestroy(control);
		return NULL;
	}
	SendMessageW(table->list, LVM_SETEXTENDEDLISTVIEWSTYLE, 0u, LVS_EX_FULLROWSELECT | LVS_EX_DOUBLEBUFFER | LVS_EX_SUBITEMIMAGES);
	SendMessageW(table->list, LVM_SETIMAGELIST, LVSIL_SMALL, (LPARAM)table->glyphs.list);
	setFont(table->list);
	tableColours(table);
	return control;
}

void btrcShimTableAddColumn(BtrcShimControl* control, int column, const char* title, double width, unsigned int flags) {
	Table* table = tableOf(control);
	if (table == NULL || columnIndex(table, column) >= 0) { return; }
	Column* columns = realloc(table->columns, (size_t)(table->columnCount + 1) * sizeof *columns);
	if (columns == NULL) { return; }
	table->columns = columns;
	wchar_t* text = copyWide(title);
	if (text == NULL) { return; }
	LVCOLUMNW added;
	memset(&added, 0, sizeof added);
	added.mask = LVCF_FMT | LVCF_WIDTH | LVCF_TEXT | LVCF_SUBITEM;
	added.fmt = LVCFMT_LEFT;
	added.cx = pixels(table->list, width > 0.0 ? width : 120.0);
	added.pszText = text;
	added.iSubItem = table->columnCount;
	int index = (int)SendMessageW(table->list, LVM_INSERTCOLUMNW, (WPARAM)table->columnCount, (LPARAM)&added);
	free(text);
	if (index < 0) { return; }
	table->columns[table->columnCount].column = column;
	table->columns[table->columnCount].flags = flags;
	table->columnCount++;
	if ((flags & BTRC_SHIM_TABLE_CHECK_BOX) != 0u) {
		glyphAdd(&table->glyphs, GLYPH_CHECKBOX);
		glyphAdd(&table->glyphs, GLYPH_CHECKED);
	}
}

void btrcShimTableSetRowCount(BtrcShimControl* control, int rows) {
	Table* table = tableOf(control);
	if (table == NULL || rows < 0) { return; }
	for (int row = rows; row < table->rowCount; row++) { rowFree(table->rows[row]); }
	if (rows > table->rowCount) {
		Row** grown = realloc(table->rows, (size_t)rows * sizeof *grown);
		if (grown == NULL) { return; }
		memset(grown + table->rowCount, 0, (size_t)(rows - table->rowCount) * sizeof *grown);
		table->rows = grown;
	}
	table->rowCount = rows;
	table->askedCount = 0;
	table->silent++;
	SendMessageW(table->list, LVM_SETITEMCOUNT, (WPARAM)rows, LVSICF_NOSCROLL);
	table->silent--;
	InvalidateRect(table->list, NULL, FALSE);
}

void btrcShimTableSetCell(BtrcShimControl* control, int row, int column, const char* text, const char* symbol, bool checked) {
	Table* table = tableOf(control);
	int index = table == NULL ? -1 : columnIndex(table, column);
	Row* line = index < 0 ? NULL : rowAt(table, row);
	Cell* cell = cellAt(line, index);
	if (cell == NULL) { return; }
	free(cell->text);
	cell->text = copyWide(text);
	cell->image = glyphIndex(&table->glyphs, symbol);
	cell->checked = checked;
	line->stale = false;
	SendMessageW(table->list, LVM_REDRAWITEMS, (WPARAM)row, (LPARAM)row);
}

void btrcShimTableReloadRows(BtrcShimControl* control, int first, int count) {
	Table* table = tableOf(control);
	if (table == NULL) { return; }
	if (first < 0) { first = 0; }
	int last = first + count - 1 < table->rowCount - 1 ? first + count - 1 : table->rowCount - 1;
	for (int row = first; row <= last; row++) {
		if (table->rows[row] != NULL) { table->rows[row]->stale = true; }
	}
	table->askedCount = 0;
	if (last >= first) { SendMessageW(table->list, LVM_REDRAWITEMS, (WPARAM)first, (LPARAM)last); }
}

void btrcShimTableSetOutline(BtrcShimControl* control, int row, int depth, bool expandable, bool expanded) {
	Table* table = tableOf(control);
	Row* line = table == NULL ? NULL : rowAt(table, row);
	if (line == NULL) { return; }
	line->depth = depth > 0 ? depth : 0;
	line->expandable = expandable;
	line->expanded = expanded;
	if (expandable) {
		glyphAdd(&table->glyphs, GLYPH_COLLAPSED);
		glyphAdd(&table->glyphs, GLYPH_EXPANDED);
	}
	SendMessageW(table->list, LVM_REDRAWITEMS, (WPARAM)row, (LPARAM)row);
}

static void setItemState(HWND list, int item, UINT state, UINT mask) {
	LVITEMW change;
	memset(&change, 0, sizeof change);
	change.stateMask = mask;
	change.state = state;
	SendMessageW(list, LVM_SETITEMSTATE, (WPARAM)item, (LPARAM)&change);
}

void btrcShimTableSetSelection(BtrcShimControl* control, int first, int count, bool extend) {
	Table* table = tableOf(control);
	if (table == NULL) { return; }
	table->silent++;
	if (!extend) { setItemState(table->list, -1, 0u, LVIS_SELECTED); }
	if (first < 0) { first = 0; }
	for (int row = first; row < first + count && row < table->rowCount; row++) {
		setItemState(table->list, row, LVIS_SELECTED | (row == first ? LVIS_FOCUSED : 0u), LVIS_SELECTED | (row == first ? LVIS_FOCUSED : 0u));
	}
	table->silent--;
}

int btrcShimTableSelectedCount(BtrcShimControl* control) {
	Table* table = tableOf(control);
	return table == NULL ? 0 : (int)SendMessageW(table->list, LVM_GETSELECTEDCOUNT, 0u, 0);
}

int btrcShimTableSelected(BtrcShimControl* control, int index) {
	Table* table = tableOf(control);
	if (table == NULL || index < 0) { return -1; }
	int row = -1;
	for (int seen = 0; seen <= index; seen++) {
		row = (int)SendMessageW(table->list, LVM_GETNEXTITEM, (WPARAM)row, MAKELPARAM(LVNI_SELECTED, 0));
		if (row < 0) { return -1; }
	}
	return row;
}

void btrcShimTableScrollToRow(BtrcShimControl* control, int row) {
	Table* table = tableOf(control);
	if (table != NULL && row >= 0 && row < table->rowCount) { SendMessageW(table->list, LVM_ENSUREVISIBLE, (WPARAM)row, FALSE); }
}

void btrcShimTableSetSort(BtrcShimControl* control, int column, bool ascending) {
	Table* table = tableOf(control);
	if (table == NULL) { return; }
	HWND header = (HWND)SendMessageW(table->list, LVM_GETHEADER, 0u, 0);
	int chosen = columnIndex(table, column);
	for (int index = 0; header != NULL && index < table->columnCount; index++) {
		HDITEMW item;
		memset(&item, 0, sizeof item);
		item.mask = HDI_FORMAT;
		SendMessageW(header, HDM_GETITEMW, (WPARAM)index, (LPARAM)&item);
		item.fmt &= ~(HDF_SORTUP | HDF_SORTDOWN);
		if (index == chosen) { item.fmt |= ascending ? HDF_SORTUP : HDF_SORTDOWN; }
		SendMessageW(header, HDM_SETITEMW, (WPARAM)index, (LPARAM)&item);
	}
	table->sortColumn = chosen >= 0 ? column : -1;
	table->ascending = ascending;
}

static void tableEditEnd(Table* table, bool keep) {
	HWND editor = table->editor;
	if (editor == NULL) { return; }
	table->editor = NULL;
	if (keep) {
		int length = GetWindowTextLengthW(editor);
		wchar_t* wideText = calloc((size_t)length + 1u, sizeof *wideText);
		if (wideText != NULL) {
			GetWindowTextW(editor, wideText, length + 1);
			char* text = btrcWinNarrow(wideText);
			push(btrcWinControlWindow(table->head.control), btrcWinControlId(table->head.control), BTRC_SHIM_EVENT_TABLE_EDITED, table->editRow, table->editColumn, 0.0, 0.0, 0, text);
			free(text);
			free(wideText);
		}
	}
	DestroyWindow(editor);
	SetFocus(table->list);
}

static LRESULT CALLBACK editorProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value, UINT_PTR subclass, DWORD_PTR data) {
	Table* table = (Table*)data;
	(void)subclass;
	if (message == WM_NCDESTROY) {
		RemoveWindowSubclass(handle, editorProcedure, 2u);
		return DefSubclassProc(handle, message, wide, value);
	}
	switch (message) {
	case WM_GETDLGCODE: return DLGC_WANTALLKEYS;
	/* The editor ends once its own message is done. */
	case WM_KEYDOWN:
		if (wide == VK_RETURN || wide == VK_ESCAPE) {
			PostMessageW(controlHandle(table->head.control), TABLE_EDIT_POSTED, wide == VK_RETURN ? 1u : 0u, (LPARAM)handle);
			return 0;
		}
		break;
	case WM_CHAR:
		if (wide == L'\r' || wide == 27) { return 0; }
		break;
	case WM_KILLFOCUS:
		if (table->editor == handle) { PostMessageW(controlHandle(table->head.control), TABLE_EDIT_POSTED, 1u, (LPARAM)handle); }
		break;
	default: break;
	}
	return DefSubclassProc(handle, message, wide, value);
}

static void tableEditBegin(Table* table, int row, int index) {
	tableEditEnd(table, true);
	RECT cell;
	cell.top = index;
	cell.left = LVIR_LABEL;
	if (!SendMessageW(table->list, LVM_GETSUBITEMRECT, (WPARAM)row, (LPARAM)&cell)) { return; }
	HWND container = controlHandle(table->head.control);
	MapWindowPoints(table->list, container, (POINT*)&cell, 2u);
	Row* line = table->rows[row];
	const wchar_t* text = line != NULL && index < line->cellCount && line->cells[index].text != NULL ? line->cells[index].text : L"";
	table->editor = CreateWindowExW(0u, WC_EDITW, text, WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL, cell.left, cell.top, cell.right - cell.left, cell.bottom - cell.top, container, NULL, btrcWinModule(), NULL);
	if (table->editor == NULL) { return; }
	table->editRow = row;
	table->editColumn = table->columns[index].column;
	setFont(table->editor);
	btrcWinLookControl(table->editor, BTRC_WIN_THEME_FIELD, btrcWinIsDark());
	SetWindowSubclass(table->editor, editorProcedure, 2u, (DWORD_PTR)table);
	SetWindowPos(table->editor, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE);
	SendMessageW(table->editor, EM_SETSEL, 0u, -1);
	SetFocus(table->editor);
}

static void tableToggleExpanded(Table* table, int row) {
	Row* line = row >= 0 && row < table->rowCount ? table->rows[row] : NULL;
	if (line == NULL || !line->expandable) { return; }
	push(btrcWinControlWindow(table->head.control), btrcWinControlId(table->head.control), BTRC_SHIM_EVENT_TABLE_EXPANDED, row, line->expanded ? 0 : 1, 0.0, 0.0, 0, NULL);
}

static bool tableNotify(Table* table, NMHDR* header, LRESULT* result) {
	BtrcShimWindow* window = btrcWinControlWindow(table->head.control);
	unsigned int id = btrcWinControlId(table->head.control);
	switch (header->code) {
	case LVN_GETDISPINFOW: {
		LVITEMW* item = &((NMLVDISPINFOW*)header)->item;
		Row* line = item->iItem >= 0 && item->iItem < table->rowCount ? table->rows[item->iItem] : NULL;
		if (line == NULL || line->stale) { tableAskShown(table); }
		int index = item->iSubItem;
		Cell* cell = line != NULL && index < line->cellCount ? &line->cells[index] : NULL;
		unsigned int flags = index < table->columnCount ? table->columns[index].flags : 0u;
		if ((item->mask & LVIF_TEXT) != 0u && item->pszText != NULL && item->cchTextMax > 0) {
			const wchar_t* text = cell != NULL && cell->text != NULL ? cell->text : L"";
			lstrcpynW(item->pszText, text, item->cchTextMax);
		}
		if ((item->mask & LVIF_IMAGE) != 0u) {
			int image = I_IMAGENONE;
			if (index == 0 && table->outline && line != NULL && line->expandable) { image = glyphAdd(&table->glyphs, line->expanded ? GLYPH_EXPANDED : GLYPH_COLLAPSED); }
			else if ((flags & BTRC_SHIM_TABLE_CHECK_BOX) != 0u) { image = glyphAdd(&table->glyphs, cell != NULL && cell->checked ? GLYPH_CHECKED : GLYPH_CHECKBOX); }
			else if (cell != NULL && cell->image >= 0) { image = cell->image; }
			item->iImage = image;
		}
		if ((item->mask & LVIF_INDENT) != 0u && index == 0) { item->iIndent = line != NULL && table->outline ? line->depth : 0; }
		*result = 0;
		return true;
	}
	case LVN_ODCACHEHINT: {
		NMLVCACHEHINT* hint = (NMLVCACHEHINT*)header;
		tableAsk(table, hint->iFrom, hint->iTo - hint->iFrom + 1);
		*result = 0;
		return true;
	}
	case LVN_ITEMCHANGED:
	case LVN_ODSTATECHANGED: {
		bool selection = header->code == LVN_ODSTATECHANGED;
		if (header->code == LVN_ITEMCHANGED) {
			NMLISTVIEW* change = (NMLISTVIEW*)header;
			selection = (change->uChanged & LVIF_STATE) != 0u && ((change->uNewState ^ change->uOldState) & LVIS_SELECTED) != 0u;
		}
		/* One event for however many rows one gesture changed. */
		if (selection && table->silent == 0 && !table->selectionPosted) {
			table->selectionPosted = true;
			PostMessageW(controlHandle(table->head.control), TABLE_SELECTION_POSTED, 0u, 0);
		}
		*result = 0;
		return true;
	}
	case LVN_ITEMACTIVATE: {
		NMITEMACTIVATE* activate = (NMITEMACTIVATE*)header;
		if (!table->editing && activate->iItem >= 0) { push(window, id, BTRC_SHIM_EVENT_TABLE_ACTIVATED, activate->iItem, 0, 0.0, 0.0, 0, NULL); }
		table->editing = false;
		*result = 0;
		return true;
	}
	case NM_CLICK:
	case NM_DBLCLK: {
		NMITEMACTIVATE* click = (NMITEMACTIVATE*)header;
		LVHITTESTINFO hit;
		memset(&hit, 0, sizeof hit);
		hit.pt = click->ptAction;
		SendMessageW(table->list, LVM_SUBITEMHITTEST, 0u, (LPARAM)&hit);
		table->editing = false;
		if (hit.iItem < 0 || hit.iSubItem < 0 || hit.iSubItem >= table->columnCount) { return false; }
		unsigned int flags = table->columns[hit.iSubItem].flags;
		Row* line = table->rows[hit.iItem];
		if (header->code == NM_CLICK && (flags & BTRC_SHIM_TABLE_CHECK_BOX) != 0u) {
			bool checked = line != NULL && hit.iSubItem < line->cellCount && line->cells[hit.iSubItem].checked;
			push(window, id, BTRC_SHIM_EVENT_TABLE_TOGGLED, hit.iItem, table->columns[hit.iSubItem].column, 0.0, 0.0, checked ? 0 : 1, NULL);
		} else if (header->code == NM_CLICK && hit.iSubItem == 0 && table->outline && (hit.flags & LVHT_ONITEMICON) != 0u) {
			tableToggleExpanded(table, hit.iItem);
		} else if (header->code == NM_DBLCLK && (flags & BTRC_SHIM_TABLE_EDITABLE) != 0u) {
			table->editing = true;
			tableEditBegin(table, hit.iItem, hit.iSubItem);
		}
		*result = 0;
		return true;
	}
	case LVN_KEYDOWN: {
		NMLVKEYDOWN* key = (NMLVKEYDOWN*)header;
		int focused = (int)SendMessageW(table->list, LVM_GETNEXTITEM, (WPARAM)-1, MAKELPARAM(LVNI_FOCUSED, 0));
		Row* line = focused >= 0 && focused < table->rowCount ? table->rows[focused] : NULL;
		if (table->outline && line != NULL && line->expandable && ((key->wVKey == VK_RIGHT && !line->expanded) || (key->wVKey == VK_LEFT && line->expanded))) { tableToggleExpanded(table, focused); }
		*result = 0;
		return true;
	}
	case LVN_COLUMNCLICK: {
		NMLISTVIEW* click = (NMLISTVIEW*)header;
		int index = click->iSubItem;
		if (index < 0 || index >= table->columnCount || (table->columns[index].flags & BTRC_SHIM_TABLE_SORTABLE) == 0u) { return false; }
		int column = table->columns[index].column;
		bool ascending = table->sortColumn == column ? !table->ascending : true;
		push(window, id, BTRC_SHIM_EVENT_TABLE_SORT, column, ascending ? 1 : 0, 0.0, 0.0, 0, NULL);
		*result = 0;
		return true;
	}
	case LVN_BEGINSCROLL:
		tableEditEnd(table, true);
		return false;
	case HDN_BEGINTRACKW:
	case HDN_DIVIDERDBLCLICKW: {
		NMHEADERW* track = (NMHEADERW*)header;
		bool fixed = track->iItem >= 0 && track->iItem < table->columnCount && (table->columns[track->iItem].flags & BTRC_SHIM_TABLE_RESIZABLE) == 0u;
		*result = fixed ? TRUE : FALSE;
		return true;
	}
	default: return false;
	}
}

static bool tableMessage(Table* table, HWND handle, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	switch (message) {
	case WM_SIZE:
		SetWindowPos(table->list, NULL, 0, 0, LOWORD(value), HIWORD(value), SWP_NOZORDER | SWP_NOACTIVATE);
		tableAskShown(table);
		return false;
	case WM_SETFOCUS:
		SetFocus(table->list);
		*result = 0;
		return true;
	case TABLE_EDIT_POSTED:
		if ((HWND)value == table->editor) { tableEditEnd(table, wide != 0u); }
		*result = 0;
		return true;
	case TABLE_SELECTION_POSTED:
		table->selectionPosted = false;
		push(btrcWinControlWindow(table->head.control), btrcWinControlId(table->head.control), BTRC_SHIM_EVENT_TABLE_SELECTION, 0, 0, 0.0, 0.0, 0, NULL);
		*result = 0;
		return true;
	case WM_NOTIFY: return tableNotify(table, (NMHDR*)value, result);
	case WM_CTLCOLOREDIT: {
		bool dark = btrcWinIsDark();
		SetTextColor((HDC)wide, textColour());
		SetBkColor((HDC)wide, btrcWinLookFieldColour(dark));
		*result = (LRESULT)btrcWinLookFieldBrush(dark);
		return true;
	}
	case WM_THEMECHANGED:
		tableColours(table);
		glyphsRedraw(&table->glyphs, handle);
		return false;
	default: return false;
	}
}

/* ---- Popover ------------------------------------------------------------ */

static void popoverHide(Host* host, bool dismissed, bool report) {
	if (!host->shown || host->closing) { return; }
	host->closing = true;
	host->shown = false;
	bool active = GetForegroundWindow() == host->frame;
	ShowWindow(host->frame, SW_HIDE);
	if (active && host->owner != NULL) { SetForegroundWindow(host->owner->handle); }
	if (report) { push(host->owner, btrcWinControlId(host->head.control), BTRC_SHIM_EVENT_POPOVER_CLOSED, dismissed ? 1 : 0, 0, 0.0, 0.0, 0, NULL); }
	host->closing = false;
}

BtrcShimControl* btrcShimPopoverCreate(unsigned int id) {
	BtrcShimControl* control = hostNew(id, id, 0);
	Host* host = hostOf(control);
	if (host == NULL) { return NULL; }
	host->frame = CreateWindowExW(WS_EX_TOOLWINDOW, FRAME_CLASS, L"", WS_POPUP | WS_CLIPCHILDREN, 0, 0, 0, 0, NULL, NULL, btrcWinModule(), NULL);
	if (host->frame == NULL) {
		btrcShimControlDestroy(control);
		return NULL;
	}
	SetPropW(host->frame, VIEW_PROPERTY, host);
	/* Windows 11 rounds the corners and draws the border. */
	int corner = 2; /* DWMWCP_ROUND */
	DwmSetWindowAttribute(host->frame, 33 /* DWMWA_WINDOW_CORNER_PREFERENCE */, &corner, sizeof corner);
	btrcWinLookWindow(host->frame, btrcWinIsDark());
	HWND handle = btrcWinControlHandle(control);
	SetParent(handle, host->frame);
	ShowWindow(handle, SW_SHOWNA);
	host->popoverWidth = 320.0;
	host->popoverHeight = 240.0;
	return control;
}

void btrcShimPopoverSetSize(BtrcShimControl* control, double width, double height) {
	Host* host = hostOf(control);
	if (host == NULL || host->frame == NULL) { return; }
	host->popoverWidth = width > 1.0 ? width : 1.0;
	host->popoverHeight = height > 1.0 ? height : 1.0;
	if (host->shown) { SetWindowPos(host->frame, NULL, 0, 0, pixels(host->frame, host->popoverWidth), pixels(host->frame, host->popoverHeight), SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE); }
}

bool btrcShimPopoverShow(BtrcShimControl* control, BtrcShimControl* anchor, BtrcShimWindow* window, double x, double y, double width, double height, int edge) {
	Host* host = hostOf(control);
	if (host == NULL || host->frame == NULL) { return false; }
	BtrcShimWindow* owner = window;
	RECT target;
	if (anchor != NULL) {
		HWND anchorHandle = btrcWinControlHandle(anchor);
		if (!IsWindowVisible(anchorHandle)) { return false; }
		GetWindowRect(anchorHandle, &target);
		if (owner == NULL) { owner = btrcWinControlWindow(anchor); }
	} else {
		if (window == NULL) { return false; }
		double scale = btrcWinScale(window->handle);
		target.left = (LONG)(x * scale + 0.5);
		target.top = (LONG)(y * scale + 0.5);
		target.right = (LONG)((x + width) * scale + 0.5);
		target.bottom = (LONG)((y + height) * scale + 0.5);
		MapWindowPoints(window->handle, NULL, (POINT*)&target, 2u);
	}
	if (owner == NULL || !IsWindowVisible(owner->handle)) { return false; }
	double scale = btrcWinScale(owner->handle);
	int across = (int)(host->popoverWidth * scale + 0.5);
	int down = (int)(host->popoverHeight * scale + 0.5);
	int gap = (int)(4.0 * scale + 0.5);
	MONITORINFO monitor;
	memset(&monitor, 0, sizeof monitor);
	monitor.cbSize = sizeof monitor;
	GetMonitorInfoW(MonitorFromRect(&target, MONITOR_DEFAULTTONEAREST), &monitor);
	RECT work = monitor.rcWork;
	int centerX = (target.left + target.right) / 2 - across / 2;
	int centerY = (target.top + target.bottom) / 2 - down / 2;
	int left = centerX;
	int top = target.bottom + gap;
	/* The preferred edge, or the opposite one where the screen ends. */
	switch (edge) {
	case BTRC_SHIM_EDGE_TOP:
		top = target.top - gap - down;
		if (top < work.top) { top = target.bottom + gap; }
		break;
	case BTRC_SHIM_EDGE_LEADING:
		left = target.left - gap - across;
		top = centerY;
		if (left < work.left) { left = target.right + gap; }
		break;
	case BTRC_SHIM_EDGE_TRAILING:
		left = target.right + gap;
		top = centerY;
		if (left + across > work.right) { left = target.left - gap - across; }
		break;
	default:
		if (top + down > work.bottom) { top = target.top - gap - down; }
		break;
	}
	if (left + across > work.right) { left = work.right - across; }
	if (left < work.left) { left = work.left; }
	if (top + down > work.bottom) { top = work.bottom - down; }
	if (top < work.top) { top = work.top; }
	SetWindowLongPtrW(host->frame, GWLP_HWNDPARENT, (LONG_PTR)owner->handle);
	host->owner = owner;
	btrcWinControlAdopt(control, owner);
	host->shown = true;
	SetWindowPos(host->frame, HWND_TOP, left, top, across, down, SWP_SHOWWINDOW);
	SetForegroundWindow(host->frame);
	SetFocus(host->frame);
	return true;
}

void btrcShimPopoverClose(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host != NULL && host->frame != NULL) { popoverHide(host, false, false); }
}

/* ---- Dialog ------------------------------------------------------------- */

enum { DIALOG_FIRST_COMMAND = 200 };

typedef struct Dialog {
	View head;
	BtrcShimWindow* window;
	HWND frame;
	BtrcShimControl* content;
	HWND buttons[3];
	int defaultButton;
	bool shown;
} Dialog;

static Dialog* dialogOf(BtrcShimControl* control) { return (Dialog*)viewOfControl(control, VIEW_DIALOG); }

static void dialogLayout(Dialog* dialog) {
	RECT client;
	GetClientRect(dialog->frame, &client);
	int margin = pixels(dialog->frame, 24.0);
	int gap = pixels(dialog->frame, 8.0);
	int buttonHeight = pixels(dialog->frame, 32.0);
	int row = buttonHeight + 2 * margin;
	int count = 0;
	for (int button = 0; button < 3; button++) { count += dialog->buttons[button] != NULL ? 1 : 0; }
	int contentHeight = client.bottom - (count > 0 ? row : 0);
	HWND content = controlHandle(dialog->content);
	if (content != NULL) { SetWindowPos(content, NULL, 0, 0, client.right, contentHeight > 0 ? contentHeight : 0, SWP_NOZORDER | SWP_NOACTIVATE); }
	if (count == 0) { return; }
	int each = (client.right - 2 * margin - (count - 1) * gap) / count;
	int x = margin;
	/* Primary, secondary, close: WinUI's order. */
	static const int order[3] = {BTRC_SHIM_DIALOG_PRIMARY, BTRC_SHIM_DIALOG_SECONDARY, BTRC_SHIM_DIALOG_CLOSE};
	for (int at = 0; at < 3; at++) {
		HWND button = dialog->buttons[order[at]];
		if (button == NULL) { continue; }
		SetWindowPos(button, NULL, x, client.bottom - margin - buttonHeight, each, buttonHeight, SWP_NOZORDER | SWP_NOACTIVATE);
		x += each + gap;
	}
}

static void dialogFinish(Dialog* dialog, int button, bool report) {
	if (!dialog->shown) { return; }
	dialog->shown = false;
	/* The owner first, so activation returns to it. */
	if (dialog->window != NULL) { EnableWindow(dialog->window->handle, TRUE); }
	ShowWindow(dialog->frame, SW_HIDE);
	if (dialog->window != NULL) { SetForegroundWindow(dialog->window->handle); }
	if (report) { push(dialog->window, btrcWinControlId(dialog->head.control), BTRC_SHIM_EVENT_DIALOG_CLOSED, button, 0, 0.0, 0.0, 0, NULL); }
}

static void dialogAdopt(BtrcShimControl* control, BtrcShimWindow* window) {
	Dialog* dialog = dialogOf(control);
	/* A dialog stays with the window it was made for. */
	if (dialog != NULL && dialog->content != NULL) { btrcWinControlAdopt(dialog->content, window != NULL ? window : dialog->window); }
}

static void dialogRelease(void* extension) {
	Dialog* dialog = extension;
	dialogFinish(dialog, BTRC_SHIM_DIALOG_CLOSE, false);
	btrcShimControlDestroy(dialog->content);
	RemovePropW(dialog->frame, VIEW_PROPERTY);
	DestroyWindow(dialog->frame);
	RemovePropW(controlHandle(dialog->head.control), VIEW_PROPERTY);
	free(dialog);
}

BtrcShimControl* btrcShimDialogCreate(BtrcShimWindow* window, unsigned int id, const char* title) {
	if (window == NULL) { return NULL; }
	Dialog* dialog = calloc(1, sizeof *dialog);
	if (dialog == NULL) { return NULL; }
	dialog->head.kind = VIEW_DIALOG;
	dialog->window = window;
	dialog->defaultButton = -1;
	wchar_t* caption = copyWide(title);
	dialog->frame = CreateWindowExW(WS_EX_DLGMODALFRAME, FRAME_CLASS, caption != NULL ? caption : L"", WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_CLIPCHILDREN, 0, 0, 0, 0, window->handle, NULL, btrcWinModule(), NULL);
	free(caption);
	if (dialog->frame == NULL) {
		free(dialog);
		return NULL;
	}
	BtrcShimControl* control = btrcWinControlHost(id, VIEW_CLASS, dialog, dialogRelease);
	if (control == NULL) {
		DestroyWindow(dialog->frame);
		free(dialog);
		return NULL;
	}
	dialog->head.control = control;
	SetPropW(btrcWinControlHandle(control), VIEW_PROPERTY, dialog);
	SetPropW(dialog->frame, VIEW_PROPERTY, dialog);
	btrcWinLookWindow(dialog->frame, btrcWinIsDark());
	dialog->content = hostNew(id, id, 0);
	if (dialog->content == NULL) {
		btrcShimControlDestroy(control);
		return NULL;
	}
	SetParent(btrcWinControlHandle(dialog->content), dialog->frame);
	ShowWindow(btrcWinControlHandle(dialog->content), SW_SHOWNA);
	btrcWinControlSetAdopt(control, dialogAdopt, true);
	btrcWinControlAdopt(control, window);
	/* Its content is 448 by 200 points to start; the person may resize it. */
	RECT frame = {0, 0, pixels(window->handle, 448.0), pixels(window->handle, 200.0)};
	AdjustWindowRectExForDpi(&frame, WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_THICKFRAME, FALSE, WS_EX_DLGMODALFRAME, GetDpiForWindow(window->handle));
	SetWindowPos(dialog->frame, NULL, 0, 0, frame.right - frame.left, frame.bottom - frame.top, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
	dialogLayout(dialog);
	return control;
}

void btrcShimDialogSetButtons(BtrcShimControl* control, const char* primary, const char* secondary, const char* close, int defaultButton) {
	Dialog* dialog = dialogOf(control);
	if (dialog == NULL) { return; }
	const char* labels[3] = {close, primary, secondary};
	bool hadRow = dialog->buttons[0] != NULL || dialog->buttons[1] != NULL || dialog->buttons[2] != NULL;
	for (int button = 0; button < 3; button++) {
		if (dialog->buttons[button] != NULL) { DestroyWindow(dialog->buttons[button]); }
		dialog->buttons[button] = NULL;
		if (labels[button] == NULL) { continue; }
		wchar_t* text = copyWide(labels[button]);
		DWORD style = WS_CHILD | WS_VISIBLE | WS_TABSTOP | (button == defaultButton ? BS_DEFPUSHBUTTON : BS_PUSHBUTTON);
		dialog->buttons[button] = CreateWindowExW(0u, WC_BUTTONW, text != NULL ? text : L"", style, 0, 0, 0, 0, dialog->frame, (HMENU)(INT_PTR)(DIALOG_FIRST_COMMAND + button), btrcWinModule(), NULL);
		free(text);
		if (dialog->buttons[button] != NULL) {
			setFont(dialog->buttons[button]);
			btrcWinLookControl(dialog->buttons[button], BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
		}
	}
	dialog->defaultButton = defaultButton >= 0 && defaultButton < 3 && dialog->buttons[defaultButton] != NULL ? defaultButton : -1;
	/* The frame grows by the button row when it gains one, and shrinks when
	 * it loses it, so the content keeps its size. */
	bool hasRow = dialog->buttons[0] != NULL || dialog->buttons[1] != NULL || dialog->buttons[2] != NULL;
	if (hasRow != hadRow) {
		RECT frame;
		GetWindowRect(dialog->frame, &frame);
		int row = pixels(dialog->frame, 80.0);
		SetWindowPos(dialog->frame, NULL, 0, 0, frame.right - frame.left, frame.bottom - frame.top + (hasRow ? row : -row), SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
	}
	dialogLayout(dialog);
}

BtrcShimControl* btrcShimDialogContent(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	return dialog == NULL ? NULL : dialog->content;
}

bool btrcShimDialogShow(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	if (dialog == NULL || dialog->window == NULL) { return false; }
	if (dialog->shown) { return true; }
	RECT owner;
	RECT frame;
	GetWindowRect(dialog->window->handle, &owner);
	GetWindowRect(dialog->frame, &frame);
	int width = frame.right - frame.left;
	int height = frame.bottom - frame.top;
	SetWindowPos(dialog->frame, HWND_TOP, owner.left + (owner.right - owner.left - width) / 2, owner.top + (owner.bottom - owner.top - height) / 2, 0, 0, SWP_NOSIZE);
	dialog->shown = true;
	EnableWindow(dialog->window->handle, FALSE);
	ShowWindow(dialog->frame, SW_SHOW);
	SetForegroundWindow(dialog->frame);
	if (dialog->defaultButton >= 0) { SetFocus(dialog->buttons[dialog->defaultButton]); }
	return true;
}

void btrcShimDialogClose(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	if (dialog != NULL) { dialogFinish(dialog, BTRC_SHIM_DIALOG_CLOSE, false); }
}

/* ---- Tabs --------------------------------------------------------------- */

enum { TABS_ADD_COMMAND = 300 };

typedef struct Tab {
	int tab;
	BtrcShimControl* host;
	wchar_t* label;
	int image;
	bool closable;
} Tab;

typedef struct Tabs {
	View head;
	HWND strip;
	HWND add;
	int style;
	Tab* tabs;
	int count;
	int capacity;
	int selected;
	bool addShown;
	Glyphs glyphs;
	int dragIndex;
} Tabs;

static Tabs* tabsOf(BtrcShimControl* control) { return (Tabs*)viewOfControl(control, VIEW_TABS); }

static int tabIndex(Tabs* tabs, int tab) {
	for (int index = 0; index < tabs->count; index++) {
		if (tabs->tabs[index].tab == tab) { return index; }
	}
	return -1;
}

static int tabsRowHeight(Tabs* tabs) { return pixels(tabs->strip, 34.0); }

static void tabsShowSelected(Tabs* tabs) {
	for (int index = 0; index < tabs->count; index++) {
		HWND host = controlHandle(tabs->tabs[index].host);
		ShowWindow(host, index == tabs->selected ? SW_SHOWNA : SW_HIDE);
	}
	for (int index = 0; index < tabs->count; index++) {
		hostReportFrame(hostOf(tabs->tabs[index].host));
	}
	btrcWinReshapeAbove(controlHandle(tabs->head.control));
}

static void tabsLayout(Tabs* tabs) {
	HWND container = controlHandle(tabs->head.control);
	RECT client;
	GetClientRect(container, &client);
	int row = tabsRowHeight(tabs);
	int add = tabs->addShown ? row : 0;
	SetWindowPos(tabs->strip, NULL, 0, 0, client.right - add > 0 ? client.right - add : 0, row, SWP_NOZORDER | SWP_NOACTIVATE);
	if (tabs->add != NULL) { SetWindowPos(tabs->add, NULL, client.right - add, 0, add, row, SWP_NOZORDER | SWP_NOACTIVATE | (tabs->addShown ? SWP_SHOWWINDOW : SWP_HIDEWINDOW)); }
	for (int index = 0; index < tabs->count; index++) {
		HWND host = controlHandle(tabs->tabs[index].host);
		SetWindowPos(host, HWND_TOP, 0, row, client.right, client.bottom - row > 0 ? client.bottom - row : 0, SWP_NOACTIVATE);
	}
	tabsShowSelected(tabs);
}

/* What the strip keeps as a tab's text: room after the label for the close
 * glyph the tabs draw. */
static void tabsSetText(Tabs* tabs, int index) {
	Tab* tab = &tabs->tabs[index];
	size_t length = wcslen(tab->label);
	wchar_t* text = calloc(length + 8u, sizeof *text);
	if (text == NULL) { return; }
	memcpy(text, tab->label, length * sizeof *text);
	if (tab->closable) { wcscat(text, L"      "); }
	TCITEMW item;
	memset(&item, 0, sizeof item);
	item.mask = TCIF_TEXT | TCIF_IMAGE | TCIF_PARAM;
	item.pszText = text;
	item.iImage = tab->image;
	item.lParam = (LPARAM)tab->tab;
	SendMessageW(tabs->strip, TCM_SETITEMW, (WPARAM)index, (LPARAM)&item);
	free(text);
}

static RECT tabCloseRect(Tabs* tabs, int index) {
	RECT item = {0, 0, 0, 0};
	SendMessageW(tabs->strip, TCM_GETITEMRECT, (WPARAM)index, (LPARAM)&item);
	int side = pixels(tabs->strip, 16.0);
	int inset = pixels(tabs->strip, 6.0);
	RECT close = {item.right - inset - side, (item.top + item.bottom - side) / 2, item.right - inset, (item.top + item.bottom + side) / 2};
	return close;
}

static void tabsAdopt(BtrcShimControl* control, BtrcShimWindow* window) {
	Tabs* tabs = tabsOf(control);
	if (tabs == NULL) { return; }
	for (int index = 0; index < tabs->count; index++) { btrcWinControlAdopt(tabs->tabs[index].host, window); }
}

static LRESULT CALLBACK stripProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value, UINT_PTR subclass, DWORD_PTR data);

static void tabsRelease(void* extension) {
	Tabs* tabs = extension;
	if (tabs->strip != NULL) { RemoveWindowSubclass(tabs->strip, stripProcedure, 3u); }
	for (int index = 0; index < tabs->count; index++) {
		btrcShimControlDestroy(tabs->tabs[index].host);
		free(tabs->tabs[index].label);
	}
	free(tabs->tabs);
	glyphsFree(&tabs->glyphs);
	RemovePropW(controlHandle(tabs->head.control), VIEW_PROPERTY);
	free(tabs);
}

static LRESULT CALLBACK stripProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value, UINT_PTR subclass, DWORD_PTR data) {
	Tabs* tabs = (Tabs*)data;
	(void)subclass;
	if (message == WM_NCDESTROY) {
		RemoveWindowSubclass(handle, stripProcedure, 3u);
		return DefSubclassProc(handle, message, wide, value);
	}
	BtrcShimWindow* window = btrcWinControlWindow(tabs->head.control);
	unsigned int id = btrcWinControlId(tabs->head.control);
	switch (message) {
	case WM_LBUTTONDOWN:
	case WM_MBUTTONUP: {
		TCHITTESTINFO hit;
		hit.pt.x = GET_X_LPARAM(value);
		hit.pt.y = GET_Y_LPARAM(value);
		hit.flags = 0u;
		int index = (int)SendMessageW(handle, TCM_HITTEST, 0u, (LPARAM)&hit);
		if (index < 0) { break; }
		RECT close = tabCloseRect(tabs, index);
		bool onClose = message == WM_MBUTTONUP || PtInRect(&close, hit.pt);
		if (tabs->tabs[index].closable && onClose) {
			push(window, id, BTRC_SHIM_EVENT_TAB_CLOSE_REQUESTED, tabs->tabs[index].tab, 0, 0.0, 0.0, 0, NULL);
			return 0;
		}
		if (message == WM_LBUTTONDOWN && tabs->style == BTRC_SHIM_TABS_DOCUMENTS) {
			tabs->dragIndex = index;
			SetCapture(handle);
		}
		break;
	}
	case WM_MOUSEMOVE: {
		if (tabs->dragIndex < 0 || (wide & MK_LBUTTON) == 0u) { break; }
		TCHITTESTINFO hit;
		hit.pt.x = GET_X_LPARAM(value);
		hit.pt.y = GET_Y_LPARAM(value);
		hit.flags = 0u;
		int target = (int)SendMessageW(handle, TCM_HITTEST, 0u, (LPARAM)&hit);
		if (target < 0 || target == tabs->dragIndex) { break; }
		/* The dragged tab takes the place of the one under the pointer. */
		int from = tabs->dragIndex;
		Tab moved = tabs->tabs[from];
		if (target > from) { memmove(&tabs->tabs[from], &tabs->tabs[from + 1], (size_t)(target - from) * sizeof moved); }
		else { memmove(&tabs->tabs[target + 1], &tabs->tabs[target], (size_t)(from - target) * sizeof moved); }
		tabs->tabs[target] = moved;
		int low = from < target ? from : target;
		int high = from < target ? target : from;
		for (int index = low; index <= high; index++) { tabsSetText(tabs, index); }
		if (tabs->selected == from) { tabs->selected = target; }
		else if (tabs->selected >= low && tabs->selected <= high) { tabs->selected += from < target ? -1 : 1; }
		SendMessageW(handle, TCM_SETCURSEL, (WPARAM)tabs->selected, 0);
		tabs->dragIndex = target;
		push(window, id, BTRC_SHIM_EVENT_TAB_MOVED, moved.tab, target, 0.0, 0.0, 0, NULL);
		return 0;
	}
	case WM_LBUTTONUP:
	case WM_CAPTURECHANGED:
		if (tabs->dragIndex >= 0) {
			tabs->dragIndex = -1;
			if (message == WM_LBUTTONUP) { ReleaseCapture(); }
		}
		break;
	case WM_NCDESTROY: RemoveWindowSubclass(handle, stripProcedure, 3u); break;
	default: break;
	}
	return DefSubclassProc(handle, message, wide, value);
}

BtrcShimControl* btrcShimTabsCreate(unsigned int id, int style) {
	Tabs* tabs = calloc(1, sizeof *tabs);
	if (tabs == NULL) { return NULL; }
	tabs->head.kind = VIEW_TABS;
	tabs->style = style;
	tabs->selected = -1;
	tabs->dragIndex = -1;
	BtrcShimControl* control = btrcWinControlHost(id, VIEW_CLASS, tabs, tabsRelease);
	if (control == NULL) {
		free(tabs);
		return NULL;
	}
	tabs->head.control = control;
	HWND container = btrcWinControlHandle(control);
	SetPropW(container, VIEW_PROPERTY, tabs);
	tabs->strip = CreateWindowExW(0u, WC_TABCONTROLW, L"", WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS | WS_TABSTOP | TCS_OWNERDRAWFIXED | TCS_TABS, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	tabs->add = CreateWindowExW(0u, WC_BUTTONW, L"+", WS_CHILD | BS_PUSHBUTTON, 0, 0, 0, 0, container, (HMENU)(INT_PTR)TABS_ADD_COMMAND, btrcWinModule(), NULL);
	if (tabs->strip == NULL || tabs->add == NULL || !glyphsInit(&tabs->glyphs, container)) {
		btrcShimControlDestroy(control);
		return NULL;
	}
	setFont(tabs->strip);
	setFont(tabs->add);
	btrcWinLookControl(tabs->add, BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
	SendMessageW(tabs->strip, TCM_SETIMAGELIST, 0u, (LPARAM)tabs->glyphs.list);
	SendMessageW(tabs->strip, TCM_SETITEMSIZE, 0u, MAKELPARAM(0, tabsRowHeight(tabs) - pixels(tabs->strip, 4.0)));
	SetWindowSubclass(tabs->strip, stripProcedure, 3u, (DWORD_PTR)tabs);
	btrcWinControlSetAdopt(control, tabsAdopt, true);
	return control;
}

BtrcShimControl* btrcShimTabsInsert(BtrcShimControl* control, int index, int tab, const char* label, const char* symbol, bool closable) {
	Tabs* tabs = tabsOf(control);
	if (tabs == NULL || tabIndex(tabs, tab) >= 0) { return NULL; }
	if (tabs->count == tabs->capacity) {
		int capacity = tabs->capacity == 0 ? 8 : tabs->capacity * 2;
		Tab* grown = realloc(tabs->tabs, (size_t)capacity * sizeof *grown);
		if (grown == NULL) { return NULL; }
		tabs->tabs = grown;
		tabs->capacity = capacity;
	}
	if (index < 0 || index > tabs->count) { index = tabs->count; }
	BtrcShimControl* host = hostNew(btrcWinControlId(control), btrcWinControlId(control), tab);
	wchar_t* text = copyWide(label);
	if (host == NULL || text == NULL) {
		btrcShimControlDestroy(host);
		free(text);
		return NULL;
	}
	HWND container = btrcWinControlHandle(control);
	SetParent(btrcWinControlHandle(host), container);
	btrcWinControlAdopt(host, btrcWinControlWindow(control));
	TCITEMW item;
	memset(&item, 0, sizeof item);
	item.mask = TCIF_TEXT;
	item.pszText = (wchar_t*)L"";
	if (SendMessageW(tabs->strip, TCM_INSERTITEMW, (WPARAM)index, (LPARAM)&item) < 0) {
		btrcShimControlDestroy(host);
		free(text);
		return NULL;
	}
	memmove(&tabs->tabs[index + 1], &tabs->tabs[index], (size_t)(tabs->count - index) * sizeof *tabs->tabs);
	tabs->count++;
	Tab* added = &tabs->tabs[index];
	added->tab = tab;
	added->host = host;
	added->label = text;
	added->image = glyphIndex(&tabs->glyphs, symbol);
	added->closable = closable;
	tabsSetText(tabs, index);
	if (tabs->selected < 0) { tabs->selected = 0; }
	else if (index <= tabs->selected) { tabs->selected++; }
	SendMessageW(tabs->strip, TCM_SETCURSEL, (WPARAM)tabs->selected, 0);
	tabsLayout(tabs);
	return host;
}

void btrcShimTabsRemove(BtrcShimControl* control, int tab) {
	Tabs* tabs = tabsOf(control);
	int index = tabs == NULL ? -1 : tabIndex(tabs, tab);
	if (index < 0) { return; }
	SendMessageW(tabs->strip, TCM_DELETEITEM, (WPARAM)index, 0);
	btrcShimControlDestroy(tabs->tabs[index].host);
	free(tabs->tabs[index].label);
	memmove(&tabs->tabs[index], &tabs->tabs[index + 1], (size_t)(tabs->count - index - 1) * sizeof *tabs->tabs);
	tabs->count--;
	bool wasSelected = index == tabs->selected;
	if (index < tabs->selected) { tabs->selected--; }
	else if (wasSelected) { tabs->selected = index < tabs->count ? index : tabs->count - 1; }
	if (tabs->selected >= 0) { SendMessageW(tabs->strip, TCM_SETCURSEL, (WPARAM)tabs->selected, 0); }
	tabsLayout(tabs);
	/* The tab that now shows in place of the removed one, which BTRC did
	 * not choose. */
	if (wasSelected && tabs->selected >= 0) { push(btrcWinControlWindow(control), btrcWinControlId(control), BTRC_SHIM_EVENT_TAB_SELECTED, tabs->tabs[tabs->selected].tab, 0, 0.0, 0.0, 0, NULL); }
}

void btrcShimTabsSelect(BtrcShimControl* control, int tab) {
	Tabs* tabs = tabsOf(control);
	int index = tabs == NULL ? -1 : tabIndex(tabs, tab);
	if (index < 0) { return; }
	tabs->selected = index;
	SendMessageW(tabs->strip, TCM_SETCURSEL, (WPARAM)index, 0);
	tabsShowSelected(tabs);
}

void btrcShimTabsSetLabel(BtrcShimControl* control, int tab, const char* label) {
	Tabs* tabs = tabsOf(control);
	int index = tabs == NULL ? -1 : tabIndex(tabs, tab);
	wchar_t* text = index < 0 ? NULL : copyWide(label);
	if (text == NULL) { return; }
	free(tabs->tabs[index].label);
	tabs->tabs[index].label = text;
	tabsSetText(tabs, index);
}

void btrcShimTabsSetAddButton(BtrcShimControl* control, bool shown) {
	Tabs* tabs = tabsOf(control);
	if (tabs == NULL) { return; }
	tabs->addShown = shown;
	tabsLayout(tabs);
}

static void tabsDraw(Tabs* tabs, DRAWITEMSTRUCT* draw) {
	int index = (int)draw->itemID;
	if (index < 0 || index >= tabs->count) { return; }
	Tab* tab = &tabs->tabs[index];
	bool selected = (draw->itemState & ODS_SELECTED) != 0u;
	bool dark = btrcWinIsDark();
	FillRect(draw->hDC, &draw->rcItem, selected ? btrcWinLookFieldBrush(dark) : btrcWinBackgroundBrush());
	RECT text = draw->rcItem;
	text.left += pixels(tabs->strip, 10.0);
	if (tab->image >= 0) {
		int side = tabs->glyphs.side;
		ImageList_Draw(tabs->glyphs.list, tab->image, draw->hDC, text.left, (text.top + text.bottom - side) / 2, ILD_TRANSPARENT);
		text.left += side + pixels(tabs->strip, 6.0);
	}
	SetBkMode(draw->hDC, TRANSPARENT);
	SetTextColor(draw->hDC, textColour());
	DrawTextW(draw->hDC, tab->label, -1, &text, DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | DT_END_ELLIPSIS);
	if (!tab->closable) { return; }
	RECT close = tabCloseRect(tabs, index);
	HFONT font = glyphFont(pixels(tabs->strip, 10.0));
	if (font == NULL) { return; }
	HGDIOBJ previous = SelectObject(draw->hDC, font);
	wchar_t glyph[2] = {(wchar_t)GLYPH_CLOSE, L'\0'};
	DrawTextW(draw->hDC, glyph, 1, &close, DT_SINGLELINE | DT_CENTER | DT_VCENTER | DT_NOPREFIX);
	SelectObject(draw->hDC, previous);
	DeleteObject(font);
}

static bool tabsMessage(Tabs* tabs, HWND handle, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	switch (message) {
	case WM_SIZE:
		tabsLayout(tabs);
		return false;
	case WM_DRAWITEM:
		if (((DRAWITEMSTRUCT*)value)->hwndItem != tabs->strip) { return false; }
		tabsDraw(tabs, (DRAWITEMSTRUCT*)value);
		*result = TRUE;
		return true;
	case WM_COMMAND:
		if (LOWORD(wide) != TABS_ADD_COMMAND || HIWORD(wide) != BN_CLICKED) { return false; }
		push(btrcWinControlWindow(tabs->head.control), btrcWinControlId(tabs->head.control), BTRC_SHIM_EVENT_TAB_ADD_REQUESTED, 0, 0, 0.0, 0.0, 0, NULL);
		*result = 0;
		return true;
	case WM_NOTIFY: {
		NMHDR* header = (NMHDR*)value;
		if (header->hwndFrom != tabs->strip || header->code != TCN_SELCHANGE) { return false; }
		int index = (int)SendMessageW(tabs->strip, TCM_GETCURSEL, 0u, 0);
		if (index < 0 || index >= tabs->count) { return false; }
		tabs->selected = index;
		tabsShowSelected(tabs);
		push(btrcWinControlWindow(tabs->head.control), btrcWinControlId(tabs->head.control), BTRC_SHIM_EVENT_TAB_SELECTED, tabs->tabs[index].tab, 0, 0.0, 0.0, 0, NULL);
		*result = 0;
		return true;
	}
	case WM_THEMECHANGED:
		glyphsRedraw(&tabs->glyphs, handle);
		btrcWinLookControl(tabs->add, BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
		InvalidateRect(tabs->strip, NULL, TRUE);
		return false;
	default: return false;
	}
}

static bool hostResolveFrame(Host* host, int width, int height, HWND* reference, int* exposed) {
	HWND handle = host->placement.parent;
	HWND parent = GetParent(handle);
	View* owner = viewOf(parent);
	if (owner == NULL) { return false; }
	if (owner->kind == VIEW_SPLIT) {
		Split* split = (Split*)owner;
		*reference = split->window != NULL ? split->window->handle : NULL;
		bool visible = (GetWindowLongPtrW(handle, GWL_STYLE) & WS_VISIBLE) != 0;
		bool shown = visible && !(host->part == 0 && split->list != NULL) && width > 0 && height > 0 && *reference != NULL;
		*exposed = shown ? 1 : -1;
		return true;
	}
	if (owner->kind == VIEW_TABS) {
		Tabs* tabs = (Tabs*)owner;
		*reference = controlHandle(tabs->head.control);
		bool current = tabs->selected >= 0 && tabs->selected < tabs->count && tabs->tabs[tabs->selected].host == host->head.control;
		bool visible = (GetWindowLongPtrW(handle, GWL_STYLE) & WS_VISIBLE) != 0;
		bool shown = current && visible && width > 0 && height > 0 && *reference != NULL;
		*exposed = shown ? 1 : -1;
		return true;
	}
	return false;
}

/* ---- Backdrop ----------------------------------------------------------- */

static char backdropReason[160];

bool btrcShimWindowSetBackdrop(BtrcShimWindow* window, int kind) {
	if (window == NULL) {
		snprintf(backdropReason, sizeof backdropReason, "there is no window");
		return false;
	}
	DWORD build = btrcWinBuild();
	if (build < 22621u) {
		snprintf(backdropReason, sizeof backdropReason, "Windows 11 22H2 (build 22621) or later draws system backdrops; this is build %lu", (unsigned long)build);
		return false;
	}
	/* DWMSBT_NONE 1, _MAINWINDOW 2, _TRANSIENTWINDOW 3, _TABBEDWINDOW 4. */
	int type;
	switch (kind) {
	case BTRC_SHIM_BACKDROP_NONE: type = 1; break;
	case BTRC_SHIM_BACKDROP_BASE: type = 2; break;
	case BTRC_SHIM_BACKDROP_ALTERNATE: type = 4; break;
	case BTRC_SHIM_BACKDROP_TRANSIENT: type = 3; break;
	default:
		snprintf(backdropReason, sizeof backdropReason, "backdrop %d is not one of BtrcShimBackdrop", kind);
		return false;
	}
	HRESULT result = DwmSetWindowAttribute(window->handle, 38 /* DWMWA_SYSTEMBACKDROP_TYPE */, &type, sizeof type);
	if (FAILED(result)) {
		snprintf(backdropReason, sizeof backdropReason, "the desktop window manager refused the backdrop (0x%08lx)", (unsigned long)result);
		return false;
	}
	/* The title bar keeps it when the appearance changes (Win32Look.c). */
	SetPropW(window->handle, L"BtrcWinBackdrop", (HANDLE)(INT_PTR)type);
	backdropReason[0] = '\0';
	return true;
}

const char* btrcShimBackdropLimitation(void) { return backdropReason; }

/* ---- Windows of the views ----------------------------------------------- */

static LRESULT CALLBACK viewProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	View* view = viewOf(handle);
	LRESULT result = 0;
	if (view != NULL) {
		bool answered = false;
		switch (view->kind) {
		case VIEW_TOOLBAR: answered = toolbarMessage((Toolbar*)view, message, wide, value, &result); break;
		case VIEW_SPLIT: answered = splitMessage((Split*)view, handle, message, wide, value, &result); break;
		case VIEW_TABLE: answered = tableMessage((Table*)view, handle, message, wide, value, &result); break;
		case VIEW_TABS: answered = tabsMessage((Tabs*)view, handle, message, wide, value, &result); break;
		default: break;
		}
		if (answered) { return result; }
		if (view->kind == VIEW_TOOLBAR && message == WM_THEMECHANGED) {
			Toolbar* toolbar = (Toolbar*)view;
			glyphsRedraw(&toolbar->glyphs, handle);
			btrcWinLookControl(toolbar->bar, BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
			InvalidateRect(toolbar->bar, NULL, TRUE);
		}
	}
	if (message == WM_ERASEBKGND) {
		RECT client;
		GetClientRect(handle, &client);
		FillRect((HDC)wide, &client, btrcWinBackgroundBrush());
		return 1;
	}
	return DefWindowProcW(handle, message, wide, value);
}

/* A popover's or a dialog's own window. */
static LRESULT CALLBACK frameProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	View* view = viewOf(handle);
	if (view != NULL && view->kind == VIEW_HOST) {
		Host* host = (Host*)view;
		switch (message) {
		case WM_ACTIVATE:
			if (LOWORD(wide) == WA_INACTIVE) { popoverHide(host, true, true); }
			break;
		case WM_COMMAND:
			if (LOWORD(wide) == IDCANCEL) {
				popoverHide(host, true, true);
				return 0;
			}
			break;
		case WM_CLOSE: popoverHide(host, true, true); return 0;
		case WM_SIZE: SetWindowPos(host->placement.parent, NULL, 0, 0, LOWORD(value), HIWORD(value), SWP_NOZORDER | SWP_NOACTIVATE); return 0;
		default: break;
		}
	} else if (view != NULL && view->kind == VIEW_DIALOG) {
		Dialog* dialog = (Dialog*)view;
		switch (message) {
		case WM_COMMAND: {
			int button = (int)LOWORD(wide) - DIALOG_FIRST_COMMAND;
			if (LOWORD(wide) == IDCANCEL) { button = BTRC_SHIM_DIALOG_CLOSE; }
			else if (button < 0 || button > 2 || HIWORD(wide) != BN_CLICKED) { break; }
			dialogFinish(dialog, button, true);
			return 0;
		}
		case WM_CLOSE: dialogFinish(dialog, BTRC_SHIM_DIALOG_CLOSE, true); return 0;
		case WM_SIZE: dialogLayout(dialog); return 0;
		case WM_CTLCOLORBTN: return (LRESULT)btrcWinBackgroundBrush();
		default: break;
		}
	}
	if (message == WM_ERASEBKGND) {
		RECT client;
		GetClientRect(handle, &client);
		FillRect((HDC)wide, &client, btrcWinBackgroundBrush());
		return 1;
	}
	return DefWindowProcW(handle, message, wide, value);
}

bool btrcWinRegisterViews(void) {
	WNDCLASSEXW host;
	memset(&host, 0, sizeof host);
	host.cbSize = sizeof host;
	host.lpfnWndProc = hostProcedure;
	host.hInstance = btrcWinModule();
	host.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW);
	host.lpszClassName = HOST_CLASS;
	WNDCLASSEXW view = host;
	view.lpfnWndProc = viewProcedure;
	view.lpszClassName = VIEW_CLASS;
	WNDCLASSEXW frame = host;
	frame.lpfnWndProc = frameProcedure;
	frame.lpszClassName = FRAME_CLASS;
	frame.style = CS_DROPSHADOW;
	return RegisterClassExW(&host) && RegisterClassExW(&view) && RegisterClassExW(&frame);
}

void btrcWinViewsResized(BtrcShimWindow* window) {
	if (window->toolbar != NULL) {
		Toolbar* toolbar = toolbarOf(window->toolbar);
		if (toolbar != NULL) { toolbarLayout(toolbar); }
	}
	if (window->split != NULL) {
		Split* split = splitOf(window->split);
		if (split != NULL) { splitLayout(split); }
	}
}

typedef struct FrameSearch {
	BtrcShimWindow* window;
} FrameSearch;

/* A popover or dialog the window owns lets go of it, so it is not
 * destroyed with the window while BTRC still holds it. */
static BOOL CALLBACK releaseFrame(HWND handle, LPARAM data) {
	BtrcShimWindow* window = ((FrameSearch*)data)->window;
	if (GetWindow(handle, GW_OWNER) != window->handle) { return TRUE; }
	View* view = viewOf(handle);
	if (view == NULL) { return TRUE; }
	if (view->kind == VIEW_HOST) {
		Host* host = (Host*)view;
		popoverHide(host, false, true);
		host->owner = NULL;
		btrcWinControlAdopt(host->head.control, NULL);
	} else if (view->kind == VIEW_DIALOG) {
		Dialog* dialog = (Dialog*)view;
		dialogFinish(dialog, BTRC_SHIM_DIALOG_CLOSE, true);
		dialog->window = NULL;
		btrcWinControlAdopt(dialog->head.control, NULL);
		if (dialog->content != NULL) { btrcWinControlAdopt(dialog->content, NULL); }
	}
	SetWindowLongPtrW(handle, GWLP_HWNDPARENT, 0);
	return TRUE;
}

void btrcWinViewsWindowGone(BtrcShimWindow* window) {
	HWND nursery = btrcWinNurseryWindow();
	if (window->toolbar != NULL) {
		Toolbar* toolbar = toolbarOf(window->toolbar);
		HWND handle = btrcWinControlHandle(window->toolbar);
		ShowWindow(handle, SW_HIDE);
		btrcWinControlAdopt(window->toolbar, NULL);
		SetParent(handle, nursery);
		if (toolbar != NULL) { toolbar->window = NULL; }
		window->toolbar = NULL;
	}
	if (window->split != NULL) {
		Split* split = splitOf(window->split);
		HWND handle = btrcWinControlHandle(window->split);
		ShowWindow(handle, SW_HIDE);
		btrcWinControlAdopt(window->split, NULL);
		SetParent(handle, nursery);
		if (split != NULL) { split->window = NULL; }
		window->split = NULL;
		window->placement.bottom = window->content;
	}
	FrameSearch search = {window};
	EnumThreadWindows(GetCurrentThreadId(), releaseFrame, (LPARAM)&search);
}

bool btrcWinViewsKey(MSG* message) {
	if (message->message != WM_KEYDOWN || message->hwnd == NULL) { return false; }
	HWND root = GetAncestor(message->hwnd, GA_ROOT);
	View* view = viewOf(root);
	if (view == NULL || (view->kind != VIEW_HOST && view->kind != VIEW_DIALOG)) { return false; }
	switch (message->wParam) {
	case VK_ESCAPE: SendMessageW(root, WM_COMMAND, IDCANCEL, 0); return true;
	case VK_TAB: return IsDialogMessageW(root, message) != 0;
	case VK_RETURN: {
		if (view->kind != VIEW_DIALOG) { return false; }
		Dialog* dialog = (Dialog*)view;
		for (int button = 0; button < 3; button++) {
			if (dialog->buttons[button] != NULL && dialog->buttons[button] == message->hwnd) {
				dialogFinish(dialog, button, true);
				return true;
			}
		}
		/* A text field and a button of the content take Return for themselves. */
		wchar_t name[16];
		bool own = GetClassNameW(message->hwnd, name, 16) > 0 && (lstrcmpiW(name, WC_EDITW) == 0 || lstrcmpiW(name, WC_BUTTONW) == 0);
		if (dialog->defaultButton < 0 || own) { return false; }
		dialogFinish(dialog, dialog->defaultButton, true);
		return true;
	}
	default: return false;
	}
}
