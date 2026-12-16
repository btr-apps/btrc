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
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#include <windowsx.h>

struct Host;
struct View;
struct WinRect;
struct WinBox;
struct Toolbar;
struct WinBarLayout;
struct Dialog;
struct Glyphs;
struct ToolItem;
static struct View* viewOf(HWND handle);
static int winGlyphAppend(void* list, unsigned int code, int side);
static int winToolWidth(void* bar, int index);
static void winSetToolWidth(void* bar, int index, int width);
static int winNextSelected(void* list, int from);
static void winSelectRow(void* list, int row, bool focus);
static bool winToolChecked(void* bar, int command);
static void winToolAnchor(void* bar, void* owner, int command, int* x, int* y);

struct Split;
static int winClientWidth(void* handle);

struct Table;
static bool winViewport(void* list, int* first, int* count);
static bool winPostSelection(BtrcShimControl* control);
static void tableEditBegin(struct Table* table, int row, int index, int column);
static void winClearSelection(void* list);
static void winHideFrame(void* frame);

struct Tabs;
struct WinTabLayout;
static void tabsSetText(struct Tabs* tabs, int index);
static void winMarkTab(void* strip, int index);
static int winTabHit(void* strip, int x, int y);
static bool winCloseHit(struct Tabs* tabs, int index, int x, int y);

static bool winClientSize(void* handle, int* width, int* height);
static int glyphIndex(struct Glyphs* glyphs, const char* symbol);
static bool winInsertColumn(void* list, int index, void* title, int width);
static void winSetRowCount(void* list, int count);
static void winRedrawRows(void* list, int first, int last);
static int winCountSelected(void* list);
static void winEnsureRow(void* list, int row);
static void winHeaderSort(void* list, int clearIndex, int markIndex, bool ascending);
static bool winAddPage(void* strip, int index);
static bool winDeletePage(void* strip, int index);
static void* winDialogButton(void* frame, int command, void* text, bool preferred);
static void winDialogResize(void* handle, int change);
static void winDialogCenter(struct Dialog* dialog);
static void winShowDialog(void* handle);
static bool winAddTool(void* bar, const struct ToolItem* item, int command, bool checked, int width, int image);
static void* winAddSearch(void* container, int command);
static void winSearchHint(void* search, void* text);
static void winToolState(void* bar, int command, bool toggle, bool enabled);
static void winToolLabel(void* bar, int index, void* text);
static int winBarHeight(void* bar);
static void winBarPlace(struct Toolbar* toolbar, void* container, const struct WinBarLayout* layout, int width, int height);
static void winSearchPlace(struct Toolbar* toolbar, int index, void* container, const struct WinBarLayout* layout);
static void winPlaceSplit(void* handle, int top, int width, int height);
static void winPlacePage(void* handle, int x, int y, int width, int height, bool shown);
static bool winTreeCreate(struct Split* split, void* container);
static void* winTreeAdd(void* list, void* parent, int item, void* text, int image);
static void winTreeExpand(void* list, void* node);
static void winTreeSelect(void* list, void* node);
static void winStackSplit(void* handle, void* content);
static bool winVisible(void* handle);
static void winOrigin(void* handle, void* reference, int* x, int* y);
static BtrcShimControl* winRegisterView(unsigned int id, struct View* view);
static void winDetachView(void* handle);
static void winDetachHost(void* handle);
static void winRemoveEditor(void* handle);
static void winRemoveStrip(void* handle);
static void glyphsFree(struct Glyphs* glyphs);
static bool winCreateToolbar(struct Toolbar* toolbar, void* container);
static bool winCreateTable(struct Table* table, void* container);
static bool winCreateTabs(struct Tabs* tabs, void* container);
static void* winCreateDialogFrame(void* owner, void* caption);
static void winRootFrame(void* frame, struct View* view);
static void winAttachContent(void* frame, void* handle);
static void winSizeDialog(struct Dialog* dialog, const struct WinRect* initial);
static bool winPopoverFrame(struct Host* host);
static void winFrameSize(void* frame, int width, int height);
static bool winAnchorBounds(void* handle, struct WinRect* box);
static bool winWorkArea(void* relative, struct WinRect* target, struct WinRect* work);
static void winSetOwner(void* frame, void* owner);
static void winShowPopover(void* frame, const struct WinBox* box);
static void winPlaceBox(void* handle, const struct WinBox* box);
static void winShowPage(void* handle);
static void winArrangeStrip(struct Tabs* tabs, const struct WinTabLayout* layout);
#include "Win32ViewsPolicy.generated.h"

_Static_assert((int)BTRC_SHIM_TABLE_RESIZABLE == (int)WIN_RESIZABLE &&
	(int)BTRC_SHIM_TABLE_SORTABLE == (int)WIN_SORTABLE &&
	(int)BTRC_SHIM_TABLE_EDITABLE == (int)WIN_EDITABLE &&
	(int)BTRC_SHIM_TABLE_CHECK_BOX == (int)WIN_CHECK_BOX, "Shim table column flags");
_Static_assert((int)BTRC_SHIM_EDGE_BOTTOM == (int)WIN_BOTTOM && (int)BTRC_SHIM_EDGE_TOP == (int)WIN_TOP &&
	(int)BTRC_SHIM_EDGE_LEADING == (int)WIN_LEADING && (int)BTRC_SHIM_EDGE_TRAILING == (int)WIN_TRAILING, "Shim popover edges");
_Static_assert((int)BTRC_SHIM_DIALOG_CLOSE == (int)WIN_CLOSE && (int)BTRC_SHIM_DIALOG_PRIMARY == (int)WIN_PRIMARY &&
	(int)BTRC_SHIM_DIALOG_SECONDARY == (int)WIN_SECONDARY, "Shim dialog buttons");
_Static_assert((int)BTRC_SHIM_TABS_DOCUMENTS == (int)WIN_TAB_DOCUMENTS, "Shim tab styles");
_Static_assert(BTRC_SHIM_BACKDROP_NONE == 0 && BTRC_SHIM_BACKDROP_BASE == 1 &&
	BTRC_SHIM_BACKDROP_ALTERNATE == 2 && BTRC_SHIM_BACKDROP_TRANSIENT == 3, "Shim backdrop kinds");

static WinRect winRect(RECT area) {
	return (WinRect){area.left, area.top, area.right, area.bottom};
}

#define HOST_CLASS L"BtrcShimHost"
#define VIEW_CLASS L"BtrcShimView"
#define FRAME_CLASS L"BtrcShimFrame"
#define VIEW_PROPERTY L"BtrcWinView"

static View* viewOf(HWND handle) { return handle == NULL ? NULL : GetPropW(handle, VIEW_PROPERTY); }

static COLORREF textColour(void) { return btrcWinIsDark() ? RGB(240, 240, 240) : GetSysColor(COLOR_BTNTEXT); }

static COLORREF lineColour(void) { return btrcWinIsDark() ? RGB(64, 64, 68) : RGB(218, 218, 222); }

static void setFont(HWND handle) { SendMessageW(handle, WM_SETFONT, (WPARAM)btrcWinLookDefaultFont(GetDpiForWindow(handle) == 0u ? 96u : GetDpiForWindow(handle)), FALSE); }

/* ---- Symbols ------------------------------------------------------------ */

/* BTRC's symbol names (Library.UI.Icons.IconSymbols: each symbol's own
 * name, its SF Symbols name and its Material name) and their code points
 * in Segoe Fluent Icons. Keep names in strcmp order for winSymbol. */
static const WinSymbol glyphNames[] = {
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

static unsigned int glyphCode(const char* symbol) {
	return winSymbol(glyphNames, (int)(sizeof glyphNames / sizeof glyphNames[0]), symbol);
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
	winTintGlyph(bits, side, GetRValue(colour), GetGValue(colour), GetBValue(colour));
	SelectObject(drawing, previousFont);
	SelectObject(drawing, previousBitmap);
	DeleteDC(drawing);
	DeleteObject(font);
	return bitmap;
}

/* A view's glyphs: an image list in the text colour at its window's DPI,
 * one image per code point asked for. */
static bool glyphsInit(Glyphs* glyphs, HWND owner) {
	glyphs->side = pixels(owner, 16.0);
	glyphs->list = ImageList_Create(glyphs->side, glyphs->side, ILC_COLOR32, 8, 8);
	return glyphs->list != NULL;
}

static int winGlyphAppend(void* list, unsigned int code, int side) {
	HBITMAP bitmap = glyphBitmap(code, side, textColour());
	if (bitmap == NULL) { return -1; }
	int index = ImageList_Add((HIMAGELIST)list, bitmap, NULL);
	DeleteObject(bitmap);
	return index;
}

static int glyphIndex(Glyphs* glyphs, const char* symbol) { return glyphAdd(glyphs, glyphCode(symbol)); }

/* The same images again after the appearance or the DPI changed. */
static void glyphsRedraw(Glyphs* glyphs, HWND owner) {
	if (glyphs->list == NULL) { return; }
	glyphs->side = pixels(owner, 16.0);
	ImageList_SetIconSize(glyphs->list, glyphs->side, glyphs->side);
	winRebuildGlyphs(glyphs);
}

static void glyphsFree(Glyphs* glyphs) {
	if (glyphs->list != NULL) { ImageList_Destroy(glyphs->list); }
	glyphs->list = NULL;
	glyphs->count = 0;
}

/* ---- Hosts -------------------------------------------------------------- */

/* The callbacks and window class are specific to the native host. */
static BtrcShimControl* winRegisterView(unsigned int id, View* view) {
	static void (*const destroy[])(void*) = {
		[VIEW_HOST] = hostRelease, [VIEW_TOOLBAR] = toolbarRelease, [VIEW_SPLIT] = splitRelease,
		[VIEW_TABLE] = tableRelease, [VIEW_DIALOG] = dialogRelease, [VIEW_TABS] = tabsRelease
	};
	const wchar_t* name = view->kind == VIEW_HOST ? HOST_CLASS : VIEW_CLASS;
	BtrcShimControl* control = btrcWinControlHost(id, name, view, destroy[view->kind]);
	if (control == NULL) { return NULL; }
	view->control = control;
	HWND handle = btrcWinControlHandle(control);
	SetPropW(handle, VIEW_PROPERTY, view);
	switch (view->kind) {
	case VIEW_HOST: {
		Host* host = (Host*)view;
		host->placement.parent = handle;
		SetPropW(handle, L"BtrcWinPlacement", &host->placement);
		SetWindowLongPtrW(handle, GWL_EXSTYLE, GetWindowLongPtrW(handle, GWL_EXSTYLE) | WS_EX_CONTROLPARENT);
		btrcWinControlSetAdopt(control, hostAdopt, true);
		break;
	}
	case VIEW_TABS: btrcWinControlSetAdopt(control, tabsAdopt, true); break;
	case VIEW_DIALOG: btrcWinControlSetAdopt(control, dialogAdopt, true); break;
	case VIEW_SPLIT: btrcWinControlSetAdopt(control, splitAdopt, true); break;
	default: break;
	}
	return control;
}

static void winDetachView(void* handle) { RemovePropW(handle, VIEW_PROPERTY); }
static void winDetachHost(void* handle) { RemovePropW(handle, L"BtrcWinPlacement"); }

static bool winVisible(void* handle) { return (GetWindowLongPtrW(handle, GWL_STYLE) & WS_VISIBLE) != 0; }

static void winOrigin(void* handle, void* reference, int* x, int* y) {
	POINT origin = {0};
	MapWindowPoints(handle, reference, &origin, 1u);
	*x = origin.x;
	*y = origin.y;
}

static LRESULT eraseView(HWND handle, HDC drawing) {
	RECT client;
	if (GetClientRect(handle, &client)) { FillRect(drawing, &client, btrcWinBackgroundBrush()); }
	return 1;
}

static LRESULT CALLBACK hostProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value) {
	View* view = viewOf(handle);
	Host* host = view != NULL && view->kind == VIEW_HOST ? (Host*)view : NULL;
	switch (message) {
	case WM_ERASEBKGND: return eraseView(handle, (HDC)wide);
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

static bool winClientSize(void* handle, int* width, int* height) {
	RECT client;
	if (!GetClientRect(handle, &client)) { return false; }
	*width = client.right - client.left;
	*height = client.bottom - client.top;
	return true;
}

/* ---- Toolbar ------------------------------------------------------------ */

static int winBarHeight(void* bar) { return HIWORD(SendMessageW(bar, TB_GETBUTTONSIZE, 0u, 0)); }

static void winBarPlace(Toolbar* toolbar, void* container, const WinBarLayout* layout, int width, int height) {
	SetWindowPos(container, HWND_TOP, 0, 0, width, layout->height, SWP_NOACTIVATE | SWP_SHOWWINDOW);
	SetWindowPos(toolbar->bar, NULL, layout->pad, layout->barY, layout->width, height, SWP_NOACTIVATE | SWP_NOZORDER);
}

static void winSearchPlace(Toolbar* toolbar, int index, void* container, const WinBarLayout* layout) {
	RECT item;
	if (!SendMessageW(toolbar->bar, TB_GETITEMRECT, (WPARAM)index, (LPARAM)&item)) { return; }
	MapWindowPoints(toolbar->bar, container, (POINT*)&item, 2u);
	SetWindowPos(toolbar->tools.items[index].search, HWND_TOP, item.left, layout->fieldY, item.right - item.left,
		layout->fieldHeight, SWP_NOACTIVATE);
}

static bool winAddTool(void* bar, const ToolItem* item, int command, bool checked, int width, int image) {
	static const BYTE styles[] = {
		[ITEM_BUTTON] = BTNS_BUTTON | BTNS_AUTOSIZE,
		[ITEM_TOGGLE] = BTNS_CHECK | BTNS_AUTOSIZE,
		[ITEM_MENU] = BTNS_WHOLEDROPDOWN | BTNS_AUTOSIZE,
		[ITEM_SEARCH] = BTNS_BUTTON,
		[ITEM_SPACE] = BTNS_BUTTON,
		[ITEM_SEPARATOR] = BTNS_SEP
	};
	TBBUTTON button = {0};
	button.idCommand = command;
	button.fsState = (BYTE)(item->kind <= ITEM_MENU ? TBSTATE_ENABLED | (checked ? TBSTATE_CHECKED : 0) : 0);
	button.fsStyle = (BYTE)(styles[item->kind] | (image < 0 && item->label != NULL ? BTNS_SHOWTEXT : 0));
	button.iBitmap = item->kind == ITEM_SEPARATOR || width > 0 ? width : image >= 0 ? image : I_IMAGENONE;
	button.iString = (INT_PTR)item->label;
	return SendMessageW(bar, TB_ADDBUTTONSW, 1u, (LPARAM)&button) != 0;
}

static int winToolWidth(void* bar, int index) {
	RECT item;
	return SendMessageW((HWND)bar, TB_GETITEMRECT, (WPARAM)index, (LPARAM)&item) ? item.right - item.left : 0;
}

static void winSetToolWidth(void* bar, int index, int width) {
	TBBUTTONINFOW info;
	memset(&info, 0, sizeof info);
	info.cbSize = sizeof info;
	info.dwMask = TBIF_SIZE | TBIF_BYINDEX;
	info.cx = (WORD)width;
	SendMessageW((HWND)bar, TB_SETBUTTONINFOW, (WPARAM)index, (LPARAM)&info);
}

static bool winCreateToolbar(Toolbar* toolbar, void* container) {
	toolbar->bar = CreateWindowExW(0u, TOOLBARCLASSNAMEW, L"", WS_CHILD | WS_VISIBLE | TBSTYLE_FLAT | TBSTYLE_LIST | TBSTYLE_TOOLTIPS | TBSTYLE_TRANSPARENT | CCS_NODIVIDER | CCS_NORESIZE | CCS_NOPARENTALIGN, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	if (toolbar->bar == NULL || !glyphsInit(&toolbar->glyphs, container)) {
		return false;
	}
	SendMessageW(toolbar->bar, TB_BUTTONSTRUCTSIZE, sizeof(TBBUTTON), 0);
	SendMessageW(toolbar->bar, TB_SETEXTENDEDSTYLE, 0u, TBSTYLE_EX_MIXEDBUTTONS | TBSTYLE_EX_DRAWDDARROWS | TBSTYLE_EX_HIDECLIPPEDBUTTONS);
	SendMessageW(toolbar->bar, TB_SETIMAGELIST, 0u, (LPARAM)toolbar->glyphs.list);
	setFont(toolbar->bar);
	btrcWinLookControl(toolbar->bar, BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
	return true;
}

static void* winAddSearch(void* container, int command) {
	HWND search = CreateWindowExW(0u, WC_EDITW, L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_BORDER | ES_AUTOHSCROLL,
		0, 0, 0, 0, container, (HMENU)(INT_PTR)command, btrcWinModule(), NULL);
	if (search != NULL) {
		setFont(search);
		btrcWinLookControl(search, BTRC_WIN_THEME_FIELD, btrcWinIsDark());
	}
	return search;
}

static void winSearchHint(void* search, void* text) { SendMessageW(search, EM_SETCUEBANNER, TRUE, (LPARAM)text); }

static void winToolState(void* bar, int command, bool toggle, bool enabled) {
	SendMessageW(bar, toggle ? TB_CHECKBUTTON : TB_ENABLEBUTTON, (WPARAM)command, MAKELPARAM(enabled ? TRUE : FALSE, 0));
}

static void winToolLabel(void* bar, int index, void* text) {
	TBBUTTONINFOW info = {0};
	info.cbSize = sizeof info;
	info.dwMask = TBIF_TEXT | TBIF_BYINDEX;
	info.pszText = text;
	SendMessageW(bar, TB_SETBUTTONINFOW, (WPARAM)index, (LPARAM)&info);
}

static bool winToolChecked(void* bar, int command) {
	return SendMessageW(bar, TB_ISBUTTONCHECKED, (WPARAM)command, 0) != 0;
}

static void winToolAnchor(void* bar, void* owner, int command, int* x, int* y) {
	RECT item = {0};
	SendMessageW(bar, TB_GETRECT, (WPARAM)command, (LPARAM)&item);
	MapWindowPoints(bar, owner, (POINT*)&item, 2u);
	*x = item.left;
	*y = item.bottom;
}

static bool toolbarMessage(Toolbar* toolbar, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	if (message == WM_COMMAND) {
		if (!winToolAction(toolbar, LOWORD(wide), (HWND)value, HIWORD(wide) == EN_CHANGE)) { return false; }
		*result = 0;
		return true;
	}
	if (message != WM_NOTIFY) { return false; }
	NMHDR* header = (NMHDR*)value;
	if (header->code == TBN_DROPDOWN && header->hwndFrom == toolbar->bar) {
		winOpenToolMenu(toolbar, ((NMTOOLBARW*)value)->iItem);
		*result = TBDDRET_DEFAULT;
		return true;
	}
	if (header->code == TTN_GETDISPINFOW) {
		NMTTDISPINFOW* info = (NMTTDISPINFOW*)value;
		info->lpszText = winToolTip(&toolbar->tools, (int)info->hdr.idFrom, info->lpszText);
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

static int dividerWidth(HWND handle) { return winDividerWidth(btrcWinScale(handle)); }

static int winClientWidth(void* handle) {
	RECT client;
	return GetClientRect(handle, &client) ? client.right : 0;
}

static void winPlaceSplit(void* handle, int top, int width, int height) {
	SetWindowPos(handle, NULL, 0, top, width, height, SWP_NOACTIVATE | SWP_NOZORDER | SWP_SHOWWINDOW);
}

static void winPlacePage(void* handle, int x, int y, int width, int height, bool shown) {
	SetWindowPos(handle, HWND_TOP, x, y, width, height, SWP_NOACTIVATE | (shown ? SWP_SHOWWINDOW : SWP_HIDEWINDOW));
}

static void winStackSplit(void* handle, void* content) {
	HWND above = GetWindow(content, GW_HWNDPREV);
	SetWindowPos(handle, above != NULL ? above : HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
}

static void splitListColours(Split* split) {
	bool dark = btrcWinIsDark();
	COLORREF background = dark ? RGB(32, 32, 32) : GetSysColor(COLOR_WINDOW);
	SendMessageW(split->list, TVM_SETBKCOLOR, 0u, (LPARAM)background);
	SendMessageW(split->list, TVM_SETTEXTCOLOR, 0u, (LPARAM)textColour());
	btrcWinLookControl(split->list, BTRC_WIN_THEME_EXPLORER, dark);
}

static bool winTreeCreate(Split* split, void* container) {
	split->list = CreateWindowExW(0u, WC_TREEVIEWW, L"", WS_CHILD | WS_TABSTOP | TVS_FULLROWSELECT | TVS_SHOWSELALWAYS | TVS_TRACKSELECT | TVS_HASBUTTONS, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	if (split->list == NULL) { return false; }
	if (!glyphsInit(&split->glyphs, container)) {
		DestroyWindow(split->list);
		split->list = NULL;
		return false;
	}
	SendMessageW(split->list, TVM_SETEXTENDEDSTYLE, TVS_EX_DOUBLEBUFFER, TVS_EX_DOUBLEBUFFER);
	SendMessageW(split->list, TVM_SETIMAGELIST, TVSIL_NORMAL, (LPARAM)split->glyphs.list);
	SendMessageW(split->list, TVM_SETITEMHEIGHT, (WPARAM)pixels(container, 36.0), 0);
	setFont(split->list);
	splitListColours(split);
	return true;
}

static void* winTreeAdd(void* list, void* parent, int item, void* text, int image) {
	TVINSERTSTRUCTW insert;
	memset(&insert, 0, sizeof insert);
	insert.hParent = parent != NULL ? parent : TVI_ROOT;
	insert.hInsertAfter = TVI_LAST;
	insert.item.mask = TVIF_TEXT | TVIF_PARAM | TVIF_IMAGE | TVIF_SELECTEDIMAGE;
	insert.item.pszText = text;
	insert.item.lParam = (LPARAM)item;
	insert.item.iImage = image >= 0 ? image : I_IMAGENONE;
	insert.item.iSelectedImage = insert.item.iImage;
	HTREEITEM node = (HTREEITEM)SendMessageW(list, TVM_INSERTITEMW, 0u, (LPARAM)&insert);
	return node;
}

static void winTreeExpand(void* list, void* node) { SendMessageW(list, TVM_EXPAND, TVE_EXPAND, (LPARAM)node); }
static void winTreeSelect(void* list, void* node) { SendMessageW(list, TVM_SELECTITEM, TVGN_CARET, (LPARAM)node); }

static bool splitMessage(Split* split, HWND handle, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	(void)wide;
	switch (message) {
	case WM_SETCURSOR:
		if (LOWORD(value) == HTCLIENT) {
			POINT point;
			GetCursorPos(&point);
			ScreenToClient(handle, &point);
			if (split->model.dragging >= 0 || winDividerAt(&split->model, point.x, dividerWidth(handle)) >= 0) {
				SetCursor(LoadCursorW(NULL, (LPCWSTR)IDC_SIZEWE));
				*result = TRUE;
				return true;
			}
		}
		return false;
	case WM_LBUTTONDOWN:
		if (!winGrabDivider(&split->model, handle, GET_X_LPARAM(value), dividerWidth(handle))) { return false; }
		*result = 0;
		return true;
	case WM_MOUSEMOVE:
		if (!winDragPane(split, handle, GET_X_LPARAM(value))) { return false; }
		*result = 0;
		return true;
	case WM_LBUTTONUP:
	case WM_CAPTURECHANGED:
		if (!winReleaseDivider(&split->model, message == WM_LBUTTONUP)) { return false; }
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
			if (split->model.divider[pane] < 0) { continue; }
			RECT rule = {split->model.divider[pane] + gap / 2, 0, split->model.divider[pane] + gap / 2 + 1, client.bottom};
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
		winTreeSelection(split, change->action != TVC_UNKNOWN, change->itemNew.hItem, (int)change->itemNew.lParam);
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

enum { TABLE_SELECTION_POSTED = WM_APP + 41, TABLE_EDIT_POSTED };

static bool winViewport(void* list, int* first, int* count) {
	RECT client;
	if (!GetClientRect(list, &client) || client.bottom <= 0) { return false; }
	*first = (int)SendMessageW(list, LVM_GETTOPINDEX, 0u, 0);
	*count = (int)SendMessageW(list, LVM_GETCOUNTPERPAGE, 0u, 0);
	return true;
}

static bool winPostSelection(BtrcShimControl* control) {
	return PostMessageW(controlHandle(control), TABLE_SELECTION_POSTED, 0u, 0) != 0;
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

static void winRemoveEditor(void* handle) { RemoveWindowSubclass(handle, editorProcedure, 2u); }

static bool winCreateTable(Table* table, void* container) {
	table->list = CreateWindowExW(0u, WC_LISTVIEWW, L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP | LVS_REPORT | LVS_OWNERDATA | LVS_SHOWSELALWAYS, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	if (table->list == NULL || !glyphsInit(&table->glyphs, container)) {
		return false;
	}
	SendMessageW(table->list, LVM_SETEXTENDEDLISTVIEWSTYLE, 0u, LVS_EX_FULLROWSELECT | LVS_EX_DOUBLEBUFFER | LVS_EX_SUBITEMIMAGES);
	SendMessageW(table->list, LVM_SETIMAGELIST, LVSIL_SMALL, (LPARAM)table->glyphs.list);
	setFont(table->list);
	tableColours(table);
	return true;
}

static bool winInsertColumn(void* list, int index, void* title, int width) {
	LVCOLUMNW added = {0};
	added.mask = LVCF_FMT | LVCF_WIDTH | LVCF_TEXT | LVCF_SUBITEM;
	added.fmt = LVCFMT_LEFT;
	added.cx = width;
	added.pszText = title;
	added.iSubItem = index;
	return SendMessageW(list, LVM_INSERTCOLUMNW, (WPARAM)index, (LPARAM)&added) >= 0;
}

static void winSetRowCount(void* list, int count) { SendMessageW(list, LVM_SETITEMCOUNT, (WPARAM)count, LVSICF_NOSCROLL); }
static void winRedrawRows(void* list, int first, int last) { SendMessageW(list, LVM_REDRAWITEMS, (WPARAM)first, (LPARAM)last); }
static int winCountSelected(void* list) { return (int)SendMessageW(list, LVM_GETSELECTEDCOUNT, 0u, 0); }
static void winEnsureRow(void* list, int row) { SendMessageW(list, LVM_ENSUREVISIBLE, (WPARAM)row, FALSE); }

static void setItemState(HWND list, int item, UINT state, UINT mask) {
	LVITEMW change;
	memset(&change, 0, sizeof change);
	change.stateMask = mask;
	change.state = state;
	SendMessageW(list, LVM_SETITEMSTATE, (WPARAM)item, (LPARAM)&change);
}

static void winSelectRow(void* list, int row, bool focus) {
	UINT state = LVIS_SELECTED | (focus ? LVIS_FOCUSED : 0u);
	setItemState((HWND)list, row, state, state);
}

static int winNextSelected(void* list, int from) {
	return (int)SendMessageW((HWND)list, LVM_GETNEXTITEM, (WPARAM)from, MAKELPARAM(LVNI_SELECTED, 0));
}

static void winClearSelection(void* list) { setItemState(list, -1, 0u, LVIS_SELECTED); }

static void setHeaderSort(HWND header, int index, int sort) {
	if (index < 0) { return; }
	HDITEMW item;
	memset(&item, 0, sizeof item);
	item.mask = HDI_FORMAT;
	if (!SendMessageW(header, HDM_GETITEMW, (WPARAM)index, (LPARAM)&item)) { return; }
	item.fmt = (item.fmt & ~(HDF_SORTUP | HDF_SORTDOWN)) | sort;
	SendMessageW(header, HDM_SETITEMW, (WPARAM)index, (LPARAM)&item);
}

static void winHeaderSort(void* list, int clearIndex, int markIndex, bool ascending) {
	HWND header = (HWND)SendMessageW(list, LVM_GETHEADER, 0u, 0);
	if (header == NULL) { return; }
	setHeaderSort(header, clearIndex, 0);
	setHeaderSort(header, markIndex, ascending ? HDF_SORTUP : HDF_SORTDOWN);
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

static void tableEditBegin(Table* table, int row, int index, int column) {
	tableEditEnd(table, true);
	RECT cell;
	cell.top = index;
	cell.left = LVIR_LABEL;
	if (!SendMessageW(table->list, LVM_GETSUBITEMRECT, (WPARAM)row, (LPARAM)&cell)) { return; }
	HWND container = controlHandle(table->head.control);
	MapWindowPoints(table->list, container, (POINT*)&cell, 2u);
	Cell* source = winCell(&table->model, winRow(&table->model, row), index);
	const wchar_t* text = source != NULL && source->text != NULL ? source->text : L"";
	table->editor = CreateWindowExW(0u, WC_EDITW, text, WS_CHILD | WS_VISIBLE | WS_BORDER | ES_AUTOHSCROLL, cell.left, cell.top, cell.right - cell.left, cell.bottom - cell.top, container, NULL, btrcWinModule(), NULL);
	if (table->editor == NULL) { return; }
	table->editRow = row;
	table->editColumn = column;
	setFont(table->editor);
	btrcWinLookControl(table->editor, BTRC_WIN_THEME_FIELD, btrcWinIsDark());
	SetWindowSubclass(table->editor, editorProcedure, 2u, (DWORD_PTR)table);
	SetWindowPos(table->editor, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE);
	SendMessageW(table->editor, EM_SETSEL, 0u, -1);
	SetFocus(table->editor);
}

static bool tableNotify(Table* table, NMHDR* header, LRESULT* result) {
	switch (header->code) {
	case LVN_GETDISPINFOW: {
		LVITEMW* item = &((NMLVDISPINFOW*)header)->item;
		bool image = (item->mask & LVIF_IMAGE) != 0u;
		bool indent = (item->mask & LVIF_INDENT) != 0u && item->iSubItem == 0;
		WinCellDisplay cell = winDisplayCell(table, item->iItem, item->iSubItem, image, indent, I_IMAGENONE);
		if ((item->mask & LVIF_TEXT) != 0u && item->pszText != NULL && item->cchTextMax > 0) {
			lstrcpynW(item->pszText, cell.text != NULL ? cell.text : L"", item->cchTextMax);
		}
		if (image) { item->iImage = cell.image; }
		if (indent) { item->iIndent = cell.indent; }
		break;
	}
	case LVN_ODCACHEHINT:
	case LVN_ENDSCROLL:
		tableAskShown(table);
		break;
	case LVN_ITEMCHANGED: {
		NMLISTVIEW* change = (NMLISTVIEW*)header;
		if ((change->uChanged & LVIF_STATE) != 0u && ((change->uNewState ^ change->uOldState) & LVIS_SELECTED) != 0u) {
			winSelectChanged(table);
		}
		break;
	}
	case LVN_ODSTATECHANGED:
		winSelectChanged(table);
		break;
	case LVN_ITEMACTIVATE:
		winActivateRow(table, ((NMITEMACTIVATE*)header)->iItem);
		break;
	case NM_CLICK:
	case NM_DBLCLK: {
		LVHITTESTINFO hit = {0};
		hit.pt = ((NMITEMACTIVATE*)header)->ptAction;
		SendMessageW(table->list, LVM_SUBITEMHITTEST, 0u, (LPARAM)&hit);
		if (!winClick(table, hit.iItem, hit.iSubItem, header->code == NM_DBLCLK, (hit.flags & LVHT_ONITEMICON) != 0u)) { return false; }
		break;
	}
	case LVN_KEYDOWN: {
		WORD key = ((NMLVKEYDOWN*)header)->wVKey;
		if (key == VK_RIGHT || key == VK_LEFT) {
			int focused = (int)SendMessageW(table->list, LVM_GETNEXTITEM, (WPARAM)-1, MAKELPARAM(LVNI_FOCUSED, 0));
			tableToggleExpanded(table, focused, key == VK_RIGHT ? 1 : -1);
		}
		break;
	}
	case LVN_COLUMNCLICK:
		if (!winSortRequest(table, ((NMLISTVIEW*)header)->iSubItem)) { return false; }
		break;
	case LVN_BEGINSCROLL:
		tableEditEnd(table, true);
		return false;
	case HDN_BEGINTRACKW:
	case HDN_DIVIDERDBLCLICKW:
		*result = winFixedColumn(&table->model, ((NMHEADERW*)header)->iItem) ? TRUE : FALSE;
		return true;
	default: return false;
	}
	*result = 0;
	return true;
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
		winSelectionPosted(table);
		*result = 0;
		return true;
	case WM_NOTIFY: return tableNotify(table, (NMHDR*)value, result);
	case WM_THEMECHANGED:
		tableColours(table);
		glyphsRedraw(&table->glyphs, handle);
		return false;
	default: return false;
	}
}

/* ---- Popover ------------------------------------------------------------ */

static void winHideFrame(void* frame) { ShowWindow(frame, SW_HIDE); }

static void winFrameSize(void* frame, int width, int height) {
	SetWindowPos(frame, NULL, 0, 0, width, height, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
}

static bool winPopoverFrame(Host* host) {
	host->frame = CreateWindowExW(WS_EX_TOOLWINDOW, FRAME_CLASS, L"", WS_POPUP | WS_CLIPCHILDREN,
		0, 0, 0, 0, NULL, NULL, btrcWinModule(), NULL);
	if (host->frame == NULL) { return false; }
	int corner = 2; /* DWMWCP_ROUND */
	DwmSetWindowAttribute(host->frame, 33 /* DWMWA_WINDOW_CORNER_PREFERENCE */, &corner, sizeof corner);
	winRootFrame(host->frame, &host->head);
	winAttachContent(host->frame, host->placement.parent);
	return true;
}

static bool winAnchorBounds(void* handle, WinRect* box) {
	RECT area;
	if (!IsWindowVisible(handle) || !GetWindowRect(handle, &area)) { return false; }
	*box = winRect(area);
	return true;
}

static bool winWorkArea(void* relative, WinRect* target, WinRect* work) {
	RECT box = {target->left, target->top, target->right, target->bottom};
	if (relative != NULL) { MapWindowPoints(relative, NULL, (POINT*)&box, 2u); }
	MONITORINFO monitor = {0};
	monitor.cbSize = sizeof monitor;
	if (!GetMonitorInfoW(MonitorFromRect(&box, MONITOR_DEFAULTTONEAREST), &monitor)) { return false; }
	*target = winRect(box);
	*work = winRect(monitor.rcWork);
	return true;
}

static void winSetOwner(void* frame, void* owner) { SetWindowLongPtrW(frame, GWLP_HWNDPARENT, (LONG_PTR)owner); }

static void winShowPopover(void* frame, const WinBox* box) {
	SetWindowPos(frame, HWND_TOP, box->x, box->y, box->width, box->height, SWP_SHOWWINDOW);
}

/* ---- Dialog ------------------------------------------------------------- */

static void winPlaceBox(void* handle, const WinBox* box) {
	SetWindowPos(handle, NULL, box->x, box->y, box->width, box->height, SWP_NOZORDER | SWP_NOACTIVATE);
}

static void* winCreateDialogFrame(void* owner, void* caption) {static void* winCreateDialogFrame(void* owner, void* caption) {
	return CreateWindowExW(WS_EX_DLGMODALFRAME, FRAME_CLASS, caption != NULL ? caption : L"",
		WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_CLIPCHILDREN, 0, 0, 0, 0, owner, NULL, btrcWinModule(), NULL);
}

static void winRootFrame(void* frame, View* view) {
	SetPropW(frame, VIEW_PROPERTY, view);
	btrcWinLookWindow(frame, btrcWinIsDark());
}

static void winAttachContent(void* frame, void* handle) {
	SetParent(handle, frame);
	ShowWindow(handle, SW_SHOWNA);
}

static void winSizeDialog(Dialog* dialog, const WinRect* initial) {
	RECT frame = {initial->left, initial->top, initial->right, initial->bottom};
	AdjustWindowRectExForDpi(&frame, WS_POPUP | WS_CAPTION | WS_SYSMENU | WS_THICKFRAME, FALSE, WS_EX_DLGMODALFRAME, GetDpiForWindow(dialog->window->handle));
	winFrameSize(dialog->frame, frame.right - frame.left, frame.bottom - frame.top);
}

static void* winDialogButton(void* frame, int command, void* text, bool preferred) {
	DWORD style = WS_CHILD | WS_VISIBLE | WS_TABSTOP | (preferred ? BS_DEFPUSHBUTTON : BS_PUSHBUTTON);
	HWND button = CreateWindowExW(0u, WC_BUTTONW, text != NULL ? text : L"", style, 0, 0, 0, 0, frame,
		(HMENU)(INT_PTR)command, btrcWinModule(), NULL);
	if (button != NULL) {
		setFont(button);
		btrcWinLookControl(button, BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
	}
	return button;
}

static void winDialogResize(void* handle, int change) {
	RECT frame;
	if (GetWindowRect(handle, &frame)) {
		SetWindowPos(handle, NULL, 0, 0, frame.right - frame.left, frame.bottom - frame.top + change, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
	}
}

static void winDialogCenter(Dialog* dialog) {
	RECT owner, frame;
	if (!GetWindowRect(dialog->window->handle, &owner) || !GetWindowRect(dialog->frame, &frame)) { return; }
	WinBox box = winDialogPosition(winRect(owner), winRect(frame));
	SetWindowPos(dialog->frame, HWND_TOP, box.x, box.y, 0, 0, SWP_NOSIZE);
}

static void winShowDialog(void* handle) { ShowWindow(handle, SW_SHOW); }

/* ---- Tabs --------------------------------------------------------------- */

enum { TABS_ADD_COMMAND = 300 };

static void winShowPage(void* handle) { ShowWindow(handle, SW_SHOWNA); }

static void winArrangeStrip(Tabs* tabs, const WinTabLayout* layout) {
	if (layout->refreshFont) {
		if (tabs->closeFont != NULL) { DeleteObject(tabs->closeFont); }
		tabs->closeFont = glyphFont(tabs->model.closeSize);
	}
	SetWindowPos(tabs->strip, NULL, 0, 0, layout->strip, layout->row, SWP_NOZORDER | SWP_NOACTIVATE);
	if (tabs->add != NULL) {
		SetWindowPos(tabs->add, NULL, layout->addX, 0, layout->addWidth, layout->row,
			SWP_NOZORDER | SWP_NOACTIVATE | (tabs->model.addShown ? SWP_SHOWWINDOW : SWP_HIDEWINDOW));
	}
}

static void tabsSetText(Tabs* tabs, int index) {
	Tab* tab = &tabs->model.tabs[index];
	TCITEMW item;
	memset(&item, 0, sizeof item);
	item.mask = TCIF_TEXT | TCIF_IMAGE | TCIF_PARAM;
	item.pszText = tab->label;
	item.iImage = tab->image;
	item.lParam = (LPARAM)tab->tab;
	SendMessageW(tabs->strip, TCM_SETITEMW, (WPARAM)index, (LPARAM)&item);
}

static void winMarkTab(void* strip, int index) {
	SendMessageW(strip, TCM_SETCURSEL, (WPARAM)index, 0);
}

static int winTabHit(void* strip, int x, int y) {
	TCHITTESTINFO hit = {{x, y}, 0u};
	return (int)SendMessageW(strip, TCM_HITTEST, 0u, (LPARAM)&hit);
}

static RECT tabCloseRect(Tabs* tabs, int index) {
	RECT item = {0};
	if (!SendMessageW(tabs->strip, TCM_GETITEMRECT, (WPARAM)index, (LPARAM)&item)) { return (RECT){0}; }
	WinRect box = winCloseRect(winRect(item), btrcWinScale(tabs->strip));
	return (RECT){box.left, box.top, box.right, box.bottom};
}

static bool winCloseHit(Tabs* tabs, int index, int x, int y) {
	RECT close = tabCloseRect(tabs, index);
	POINT point = {x, y};
	return PtInRect(&close, point) != 0;
}

static LRESULT CALLBACK stripProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value, UINT_PTR subclass, DWORD_PTR data);

static LRESULT CALLBACK stripProcedure(HWND handle, UINT message, WPARAM wide, LPARAM value, UINT_PTR subclass, DWORD_PTR data) {
	Tabs* tabs = (Tabs*)data;
	(void)subclass;
	if (message == WM_NCDESTROY) {
		RemoveWindowSubclass(handle, stripProcedure, 3u);
		return DefSubclassProc(handle, message, wide, value);
	}
	switch (message) {
	case WM_LBUTTONDOWN:
	case WM_MBUTTONUP:
		if (winTabPress(tabs, GET_X_LPARAM(value), GET_Y_LPARAM(value), message == WM_MBUTTONUP)) { return 0; }
		break;
	case WM_MOUSEMOVE:
		if ((wide & MK_LBUTTON) != 0u && winTabDrag(tabs, GET_X_LPARAM(value), GET_Y_LPARAM(value))) { return 0; }
		break;
	case WM_LBUTTONUP:
	case WM_CAPTURECHANGED:
		winTabRelease(&tabs->model, message == WM_LBUTTONUP);
		break;
	default: break;
	}
	return DefSubclassProc(handle, message, wide, value);
}

static void winRemoveStrip(void* handle) { RemoveWindowSubclass(handle, stripProcedure, 3u); }

static bool winCreateTabs(Tabs* tabs, void* container) {
	tabs->strip = CreateWindowExW(0u, WC_TABCONTROLW, L"", WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS | WS_TABSTOP | TCS_OWNERDRAWFIXED | TCS_TABS, 0, 0, 0, 0, container, NULL, btrcWinModule(), NULL);
	tabs->add = CreateWindowExW(0u, WC_BUTTONW, L"+", WS_CHILD | BS_PUSHBUTTON, 0, 0, 0, 0, container, (HMENU)(INT_PTR)TABS_ADD_COMMAND, btrcWinModule(), NULL);
	if (tabs->strip == NULL || tabs->add == NULL || !glyphsInit(&tabs->glyphs, container)) {
		return false;
	}
	setFont(tabs->strip);
	setFont(tabs->add);
	btrcWinLookControl(tabs->add, BTRC_WIN_THEME_EXPLORER, btrcWinIsDark());
	SendMessageW(tabs->strip, TCM_SETIMAGELIST, 0u, (LPARAM)tabs->glyphs.list);
	SendMessageW(tabs->strip, TCM_SETITEMSIZE, 0u, MAKELPARAM(0, winTabHeight(btrcWinScale(tabs->strip))));
	SetWindowSubclass(tabs->strip, stripProcedure, 3u, (DWORD_PTR)tabs);
	return true;
}

static bool winAddPage(void* strip, int index) {
	TCITEMW item = {0};
	item.mask = TCIF_TEXT;
	item.pszText = (wchar_t*)L"";
	return SendMessageW(strip, TCM_INSERTITEMW, (WPARAM)index, (LPARAM)&item) >= 0;
}

static bool winDeletePage(void* strip, int index) { return SendMessageW(strip, TCM_DELETEITEM, (WPARAM)index, 0) != 0; }

static void tabsDraw(Tabs* tabs, DRAWITEMSTRUCT* draw) {
	int index = (int)draw->itemID;
	if (index < 0 || index >= tabs->model.count) { return; }
	Tab* tab = &tabs->model.tabs[index];
	bool selected = (draw->itemState & ODS_SELECTED) != 0u;
	bool dark = btrcWinIsDark();
	FillRect(draw->hDC, &draw->rcItem, selected ? btrcWinLookFieldBrush(dark) : btrcWinBackgroundBrush());
	WinTabDrawing drawing = winTabDrawing(tab, winRect(draw->rcItem), tabs->glyphs.side, btrcWinScale(tabs->strip));
	RECT text = {drawing.text.left, drawing.text.top, drawing.text.right, drawing.text.bottom};
	if (tab->image >= 0) {
		ImageList_Draw(tabs->glyphs.list, tab->image, draw->hDC, drawing.iconX, drawing.iconY, ILD_TRANSPARENT);
	}
	SetBkMode(draw->hDC, TRANSPARENT);
	SetTextColor(draw->hDC, textColour());
	DrawTextW(draw->hDC, tab->label, tab->titleLength, &text, DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | DT_END_ELLIPSIS);
	if (!tab->closable || tabs->closeFont == NULL) { return; }
	RECT close = tabCloseRect(tabs, index);
	HGDIOBJ previous = SelectObject(draw->hDC, tabs->closeFont);
	wchar_t glyph[2] = {(wchar_t)GLYPH_CLOSE, L'\0'};
	DrawTextW(draw->hDC, glyph, 1, &close, DT_SINGLELINE | DT_CENTER | DT_VCENTER | DT_NOPREFIX);
	SelectObject(draw->hDC, previous);
}

static bool tabsMessage(Tabs* tabs, HWND handle, UINT message, WPARAM wide, LPARAM value, LRESULT* result) {
	switch (message) {
	case WM_SIZE:
		tabsLayout(tabs, NULL);
		return false;
	case WM_DRAWITEM:
		if (((DRAWITEMSTRUCT*)value)->hwndItem != tabs->strip) { return false; }
		tabsDraw(tabs, (DRAWITEMSTRUCT*)value);
		*result = TRUE;
		return true;
	case WM_COMMAND:
		if (LOWORD(wide) != TABS_ADD_COMMAND || HIWORD(wide) != BN_CLICKED) { return false; }
		winViewEvent(&tabs->head, BTRC_SHIM_EVENT_TAB_ADD_REQUESTED, 0, 0, 0);
		*result = 0;
		return true;
	case WM_NOTIFY: {
		NMHDR* header = (NMHDR*)value;
		if (header->hwndFrom != tabs->strip || header->code != TCN_SELCHANGE) { return false; }
		int index = (int)SendMessageW(tabs->strip, TCM_GETCURSEL, 0u, 0);
		if (!winSwitchTab(tabs, index, true)) { return false; }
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
	int type = winBackdropType(kind);
	if (type == 0) {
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
		if (message == WM_CTLCOLOREDIT && (view->kind == VIEW_TABLE || view->kind == VIEW_TOOLBAR)) {
			bool dark = btrcWinIsDark();
			SetTextColor((HDC)wide, textColour());
			SetBkColor((HDC)wide, btrcWinLookFieldColour(dark));
			return (LRESULT)btrcWinLookFieldBrush(dark);
		}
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
	if (message == WM_ERASEBKGND) { return eraseView(handle, (HDC)wide); }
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
			if (LOWORD(wide) == IDCANCEL) { popoverHide(host, true, true); return 0; }
			break;
		case WM_CLOSE: popoverHide(host, true, true); return 0;
		case WM_SIZE: SetWindowPos(host->placement.parent, NULL, 0, 0, LOWORD(value), HIWORD(value), SWP_NOZORDER | SWP_NOACTIVATE); return 0;
		default: break;
		}
	} else if (view != NULL && view->kind == VIEW_DIALOG) {
		Dialog* dialog = (Dialog*)view;
		switch (message) {
		case WM_COMMAND:
			if (winDialogCommand(dialog, LOWORD(wide), LOWORD(wide) == IDCANCEL, HIWORD(wide) == BN_CLICKED)) { return 0; }
			break;
		case WM_CLOSE: dialogFinish(dialog, BTRC_SHIM_DIALOG_CLOSE, true); return 0;
		case WM_SIZE: dialogLayout(dialog); return 0;
		case WM_CTLCOLORBTN: return (LRESULT)btrcWinBackgroundBrush();
		default: break;
		}
	}
	if (message == WM_ERASEBKGND) { return eraseView(handle, (HDC)wide); }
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

/* A popover or dialog the window owns lets go of it, so it is not
 * destroyed with the window while BTRC still holds it. */
static BOOL CALLBACK releaseFrame(HWND handle, LPARAM data) {
	BtrcShimWindow* window = (BtrcShimWindow*)data;
	if (GetWindow(handle, GW_OWNER) == window->handle) {
		View* view = viewOf(handle);
		if (view != NULL) {
			winReleaseFrame(view);
			winSetOwner(handle, NULL);
		}
	}
	return TRUE;
}

void btrcWinViewsWindowGone(BtrcShimWindow* window) {
	winRetireViews(window);
	EnumThreadWindows(GetCurrentThreadId(), releaseFrame, (LPARAM)window);
}

bool btrcWinViewsKey(MSG* message) {bool btrcWinViewsKey(MSG* message) {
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
		/* A text field and a button of the content take Return for themselves. */
		wchar_t name[16];
		bool own = GetClassNameW(message->hwnd, name, 16) > 0 && (lstrcmpiW(name, WC_EDITW) == 0 || lstrcmpiW(name, WC_BUTTONW) == 0);
		return winDialogAction(dialog, message->hwnd, own);
	}
	default: return false;
	}
}
